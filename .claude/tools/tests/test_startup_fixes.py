"""Tests for startup_fixes.py: the auditor's plan, deny, wire and disk paths."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock


import disk_report
import hook_wiring
import startup_fixes

GUARDS = ("no_compound_bash.py", "worktree_edit_guard.py", "mystery_guard.py")


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.repo = root / "repo"
        hooks = self.repo / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        for guard in GUARDS:
            (hooks / guard).write_text("", encoding="utf-8")
        self.user = root / "home" / "settings.json"
        self.user.parent.mkdir()
        self.shared = self.repo / startup_fixes.SHARED_FILE
        # The iTerm drift check reads the real deploy dirs unless pointed away.
        for name in ("ITERM_SCRIPTS_DIR", "ITERM_AUTOLAUNCH_DIR"):
            self.addCleanup(setattr, hook_wiring, name, getattr(hook_wiring, name))
            setattr(hook_wiring, name, root / name)

    def write(self, path: Path, data: dict) -> None:
        path.write_text(json.dumps(data), encoding="utf-8")

    def read(self, path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8"))


class PlanTests(Fixture):
    def test_inline_deny_and_inert_guards_are_items_with_their_files(self):
        self.write(self.user, {"permissions": {"deny": ["Bash(python3 -c:*)"]}})
        result = startup_fixes.plan(self.repo, self.user, [])
        rules = [i["rule"] for i in result["inline_deny"]]
        self.assertNotIn("Bash(python3 -c:*)", rules)
        self.assertIn("Bash(node -e:*)", rules)
        self.assertEqual({i["file"] for i in result["inline_deny"]}, {str(self.user)})
        guards = {i["script"]: i for i in result["guards"]}
        self.assertEqual(set(guards), set(GUARDS))
        self.assertEqual(guards["no_compound_bash.py"]["file"], str(self.shared))
        self.assertEqual(guards["mystery_guard.py"]["fix"], "wire by hand")

    def test_an_unwired_guard_goes_where_the_others_are_wired(self):
        entry = startup_fixes.guard_entries("no_compound_bash.py")["PreToolUse"]
        self.write(self.user, {"hooks": {"PreToolUse": [entry]}})
        result = startup_fixes.plan(self.repo, self.user, [])
        guards = {i["script"]: i for i in result["guards"]}
        self.assertNotIn("no_compound_bash.py", guards)
        self.assertEqual(guards["worktree_edit_guard.py"]["file"], str(self.user))

    def test_a_mismatched_guard_is_fixed_in_the_file_that_names_it(self):
        entry = startup_fixes.guard_entries("worktree_edit_guard.py")["PreToolUse"]
        entry["matcher"] = "Bash"
        self.write(self.user, {"hooks": {"PreToolUse": [entry]}})
        guards = {
            i["script"]: i
            for i in startup_fixes.plan(self.repo, self.user, [])["guards"]
        }
        item = guards["worktree_edit_guard.py"]
        self.assertEqual((item["state"], item["file"]), ("mismatched", str(self.user)))


class OrderGuardTests(Fixture):
    TOOL_CALL = "python3 .claude/tools/lint_paths.py --changed"

    def items(self, allow, commands):
        self.write(self.shared, {"permissions": {"allow": allow}})
        result = startup_fixes.plan(self.repo, self.user, commands)
        return {i["rule"]: i for i in result["over_broad"]}

    def test_the_only_cover_is_not_offered_for_removal(self):
        item = self.items(["Bash(python3 *)"], [self.TOOL_CALL])["Bash(python3 *)"]
        self.assertEqual(item["offer"], "add-narrow")
        self.assertEqual(item["narrow"], ["Bash(python3 .claude/tools/*)"])
        self.assertEqual(item["file"], str(self.shared))

    def test_a_narrow_cover_frees_the_removal(self):
        allow = ["Bash(python3 *)", "Bash(python3 .claude/tools/*)"]
        item = self.items(allow, [self.TOOL_CALL])["Bash(python3 *)"]
        self.assertEqual((item["offer"], item["narrow"]), ("remove", []))

    def test_a_prompt_by_design_never_holds_a_removal(self):
        item = self.items(["Bash(python3 *)"], ["python3 -c 'print(1)'"])
        self.assertEqual(item["Bash(python3 *)"]["offer"], "remove")

    def test_a_bare_wildcard_that_is_the_only_cover_holds_too(self):
        item = self.items(["Bash(*)"], [self.TOOL_CALL])["Bash(*)"]
        self.assertEqual(item["offer"], "add-narrow")

    def test_a_narrow_rule_in_the_project_settings_counts_as_cover(self):
        self.write(
            self.repo / ".claude" / "settings.json",
            {"permissions": {"allow": ["Bash(python3 .claude/tools/*)"]}},
        )
        item = self.items(["Bash(python3 *)"], [self.TOOL_CALL])["Bash(python3 *)"]
        self.assertEqual(item["offer"], "remove")

    def test_a_narrow_rule_is_no_item(self):
        self.assertEqual(self.items(["Bash(make lint:*)"], []), {})


class ApplyTests(Fixture):
    def test_deny_adds_to_the_user_file_and_scans_again(self):
        self.write(
            self.user, {"model": "kept", "permissions": {"deny": ["Bash(op:*)"]}}
        )
        result = startup_fixes.add_deny(
            self.repo, self.user, ["Bash(node -e:*)", "Bash(sh -c:*)"]
        )
        self.assertEqual((result["parse_ok"], result["still_missing"]), (True, []))
        data = self.read(self.user)
        self.assertEqual(data["model"], "kept")
        self.assertEqual(
            data["permissions"]["deny"],
            ["Bash(op:*)", "Bash(node -e:*)", "Bash(sh -c:*)"],
        )

    def test_wire_writes_the_fail_open_entry_and_the_guard_fires(self):
        self.write(self.shared, {"permissions": {"allow": ["Bash(make lint:*)"]}})
        result = startup_fixes.wire(
            self.repo, self.user, ["worktree_edit_guard.py", "mystery_guard.py"]
        )
        self.assertEqual(result["refused"], ["mystery_guard.py"])
        self.assertEqual(result["still_inert"], ["mystery_guard.py"])
        self.assertTrue(result["parse_ok"])
        data = self.read(self.shared)
        self.assertEqual(data["permissions"]["allow"], ["Bash(make lint:*)"])
        (entry,) = data["hooks"]["PreToolUse"]
        self.assertEqual(entry["matcher"], "Edit|MultiEdit|NotebookEdit|Write")
        command = entry["hooks"][0]["command"]
        self.assertTrue(
            hook_wiring.fails_open(
                command, "$CLAUDE_PROJECT_DIR/.claude/hooks/worktree_edit_guard.py"
            )
        )
        after = hook_wiring.scan(self.repo, self.user)
        self.assertIn("worktree_edit_guard.py", after["wired"])
        self.assertNotIn("worktree_edit_guard.py", after["fail_closed"])

    def test_an_unknown_deny_rule_is_refused_and_not_written(self):
        result = startup_fixes.add_deny(self.repo, self.user, ["Bash(rm -rf:*)"])
        self.assertEqual(result["refused"], ["Bash(rm -rf:*)"])
        self.assertFalse(self.user.exists())

    def test_a_guard_already_wired_is_a_success_not_a_refusal(self):
        startup_fixes.wire(self.repo, self.user, ["no_compound_bash.py"])
        result = startup_fixes.wire(self.repo, self.user, ["no_compound_bash.py"])
        self.assertEqual(
            (result["already_wired"], result["refused"]), (["no_compound_bash.py"], [])
        )
        self.assertEqual(len(self.read(self.shared)["hooks"]["PreToolUse"]), 1)

    def test_a_guard_asked_twice_is_wired_once(self):
        startup_fixes.wire(
            self.repo, self.user, ["no_compound_bash.py", "no_compound_bash.py"]
        )
        self.assertEqual(len(self.read(self.shared)["hooks"]["PreToolUse"]), 1)


class EventGuardTests(Fixture):
    GUARD = "discussion_pending.py"

    def setUp(self):
        super().setUp()
        (self.repo / ".claude" / "hooks" / self.GUARD).write_text("", encoding="utf-8")

    def item(self):
        items = startup_fixes.plan(self.repo, self.user, [])["guards"]
        return {i["script"]: i for i in items}[self.GUARD]

    def test_the_plan_offers_a_wiring_per_event(self):
        item = self.item()
        self.assertEqual(item["fix"], "wire it")
        self.assertEqual(set(item["entries"]), {"UserPromptSubmit", "Stop"})

    def test_wire_writes_both_events_and_leaves_nothing_to_offer(self):
        result = startup_fixes.wire(self.repo, self.user, [self.GUARD])
        self.assertEqual((result["refused"], result["still_inert"]), ([], []))
        hooks = self.read(self.shared)["hooks"]
        self.assertEqual(set(hooks), {"UserPromptSubmit", "Stop"})
        for (entry,) in hooks.values():
            self.assertNotIn("matcher", entry)
            self.assertEqual(entry["hooks"][0]["timeout"], 20)
        guards = startup_fixes.plan(self.repo, self.user, [])["guards"]
        self.assertNotIn(self.GUARD, [i["script"] for i in guards])

    def test_a_half_wired_guard_gets_only_the_missing_event(self):
        stop = startup_fixes.guard_entries(self.GUARD)["Stop"]
        self.write(self.shared, {"hooks": {"Stop": [stop]}})
        item = self.item()
        self.assertEqual(item["state"], "mismatched")
        self.assertEqual(set(item["entries"]), {"UserPromptSubmit"})
        startup_fixes.wire(self.repo, self.user, [self.GUARD])
        hooks = self.read(self.shared)["hooks"]
        self.assertEqual([len(hooks["Stop"]), len(hooks["UserPromptSubmit"])], [1, 1])

    def test_an_event_entry_under_a_narrower_matcher_is_still_missing(self):
        script = "cycle_due.py"
        (self.repo / ".claude" / "hooks" / script).write_text("", encoding="utf-8")
        entries = startup_fixes.guard_entries(script)
        entries["SessionStart"]["matcher"] = "startup"
        self.write(self.shared, {"hooks": {e: [v] for e, v in entries.items()}})
        scan = hook_wiring.scan(self.repo, self.user)
        self.assertEqual(scan["uncovered"][script], ["SessionStart"])
        startup_fixes.wire(self.repo, self.user, [script])
        first, added = self.read(self.shared)["hooks"]["SessionStart"]
        self.assertEqual(added["matcher"], "resume|compact")

    def test_split_matchers_cover_an_event_between_them(self):
        script = "cycle_due.py"
        (self.repo / ".claude" / "hooks" / script).write_text("", encoding="utf-8")
        entries = startup_fixes.guard_entries(script)
        hooks = {e: [v] for e, v in entries.items()}
        start = entries["SessionStart"]
        hooks["SessionStart"] = [
            {**start, "matcher": m} for m in ("startup", "resume|compact")
        ]
        self.write(self.shared, {"hooks": hooks})
        self.assertIn(script, hook_wiring.scan(self.repo, self.user)["wired"])

    def test_the_headroom_hook_counts_only_after_the_tool_call(self):
        script = "skill_size_headroom.py"
        (self.repo / ".claude" / "hooks" / script).write_text("", encoding="utf-8")
        entry = startup_fixes.guard_entries(script)["PostToolUse"]
        self.assertEqual(entry["matcher"], "Edit|Write|MultiEdit")
        self.assertNotIn("timeout", entry["hooks"][0])
        self.write(self.shared, {"hooks": {"PreToolUse": [entry]}})
        scan = hook_wiring.scan(self.repo, self.user)
        self.assertNotIn(script, scan["wired"])
        self.assertEqual(scan["uncovered"][script], ["PostToolUse"])
        startup_fixes.wire(self.repo, self.user, [script])
        self.assertEqual(self.read(self.shared)["hooks"]["PostToolUse"], [entry])
        self.assertIn(script, hook_wiring.scan(self.repo, self.user)["wired"])

    def test_every_committed_hook_has_an_entry_to_write(self):
        # An inert hook with none would be offered as a fix that `wire` refuses.
        repo = Path(__file__).resolve().parents[3]
        for script in hook_wiring.committed_hooks(repo):
            self.assertIsNotNone(startup_fixes.guard_entries(script), script)

    def test_the_cycle_due_entries_are_the_documented_block(self):
        doc = Path(__file__).resolve().parents[3] / "docs" / "conventions"
        text = (doc / "cycle-due-hook.md").read_text(encoding="utf-8")
        block = json.loads(text.split("```json\n", 1)[1].split("```", 1)[0])
        entries = startup_fixes.guard_entries("cycle_due.py")
        self.assertEqual({e: [v] for e, v in entries.items()}, block["hooks"])


class RunTests(Fixture):
    def run_cli(self, *argv):
        self.addCleanup(
            setattr, hook_wiring, "USER_SETTINGS", hook_wiring.USER_SETTINGS
        )
        hook_wiring.USER_SETTINGS = self.user
        out = io.StringIO()
        with mock.patch.object(startup_fixes.sys, "stdout", out):
            rc = startup_fixes.run(
                ["startup_fixes.py", "--repo", str(self.repo), *argv]
            )
        return rc, json.loads(out.getvalue())

    def test_a_fixed_deny_exits_0_and_a_refused_guard_exits_1(self):
        rc, result = self.run_cli("deny", "Bash(node -e:*)")
        self.assertEqual((rc, result["still_missing"]), (0, []))
        rc, result = self.run_cli("wire", "mystery_guard.py")
        self.assertEqual((rc, result["refused"]), (1, ["mystery_guard.py"]))

    def test_an_unreadable_settings_file_exits_2(self):
        self.user.write_text("{not json", encoding="utf-8")
        argv = ["startup_fixes.py", "--repo", str(self.repo), "deny", "Bash(sh -c:*)"]
        self.addCleanup(
            setattr, hook_wiring, "USER_SETTINGS", hook_wiring.USER_SETTINGS
        )
        hook_wiring.USER_SETTINGS = self.user
        with (
            mock.patch.object(startup_fixes.sys, "argv", argv),
            mock.patch.object(startup_fixes.sys, "stderr", io.StringIO()),
        ):
            self.assertEqual(startup_fixes.main(), 2)


# An embedded item list, as a pass writes it beside the stamp.
ITEMS = {
    "ran_at": "2026-12-10T08:00:00+00:00",
    "items": [
        {"id": 1, "row": "board", "kind": "hand", "text": "board: x"},
        {
            "id": 2,
            "row": "disk",
            "kind": "fix",
            "text": "disk: Homebrew: 8.0 GB",
            "fixes": [["brew-cleanup", None]],
            "command": ["python3", ".claude/tools/startup_fixes.py", "disk", "2"],
        },
        {"id": 3, "row": "disk", "kind": "operator", "text": "disk: TM"},
        {
            "id": 4,
            "row": "disk",
            "kind": "fix",
            "text": "disk: edited",
            "fixes": [["sh", "-c"]],
        },
    ],
}


class DiskItemTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / ".startup-items.json").write_text(json.dumps(ITEMS))
        self.ran: list[list[str]] = []
        self.frees = iter([10 * 1024**3, 18 * 1024**3])

    def runner(self, rc_of=lambda argv: 0):
        def run(argv, cwd):
            self.ran.append(argv)
            self.assertEqual(cwd, self.repo)
            return rc_of(argv), "boom"

        return run

    def item(self, item_id, run=None, now=None):
        return startup_fixes.disk_item(
            self.repo,
            item_id,
            run=run or self.runner(),
            free=lambda volume: next(self.frees),
            home=Path("/h"),
            now=now or datetime(2026, 12, 10, 12, tzinfo=timezone.utc),
        )

    def test_a_list_from_a_day_the_pass_missed_is_refused(self):
        line, rc = self.item(2, now=datetime(2026, 12, 11, 9, tzinfo=timezone.utc))
        self.assertEqual(rc, 1)
        self.assertIn("is from 2026-12-10T08:00:00+00:00; run the pass", line)
        self.assertEqual(self.ran, [])

    def test_the_cli_prints_the_line_and_exits_with_its_code(self):
        out = io.StringIO()
        # The real clock, so the list's age must not be what refuses it.
        with (
            mock.patch.object(startup_fixes.sys, "stdout", out),
            mock.patch.object(
                startup_fixes, "DISK_LIST_MAX_AGE", timedelta(days=36500)
            ),
        ):
            rc = startup_fixes.run(
                ["startup_fixes.py", "--repo", str(self.repo), "disk", "3"]
            )
        self.assertEqual(rc, 1)
        self.assertTrue(out.getvalue().startswith("disk 3: refused — the pass of"))

    def test_a_fix_runs_its_sequence_and_reports_the_bytes_freed(self):
        line, rc = self.item(2)
        self.assertEqual(rc, 0)
        self.assertEqual(self.ran, [["brew", "cleanup", "-s"], ["brew", "autoremove"]])
        self.assertEqual(
            line,
            f"disk 2: freed 8.0 GB ({8 * 1024**3} bytes) (free 10.0 GB -> 18.0 GB)"
            " — disk: Homebrew: 8.0 GB",
        )

    def test_a_delete_that_frees_nothing_says_so(self):
        self.frees = iter([10 * 1024**3, 10 * 1024**3])
        line, rc = self.item(2)
        self.assertEqual(rc, 0)
        self.assertIn("freed nothing (free 10.0 GB -> 10.0 GB)", line)

    def test_a_snapshot_date_is_the_only_argument_the_table_takes(self):
        argv = disk_report.expand([["tm-snapshot", "2026-12-02-091510"]], Path("/h"))
        self.assertEqual(
            argv, [["tmutil", "deletelocalsnapshots", "2026-12-02-091510"]]
        )
        for bad in ("/", "2026-12-02", "x; rm -rf /", "--all"):
            with self.subTest(bad), self.assertRaises(disk_report.FixRefused):
                disk_report.expand([["tm-snapshot", bad]], Path("/h"))

    def test_a_failed_command_stops_the_sequence(self):
        line, rc = self.item(2, self.runner(lambda argv: 1))
        self.assertEqual(rc, 1)
        self.assertEqual(self.ran, [["brew", "cleanup", "-s"]])
        self.assertIn("`brew cleanup -s` failed (rc 1: boom)", line)

    def test_an_id_the_pass_did_not_emit_as_a_disk_fix_is_refused(self):
        for item_id in (1, 3, 99):
            with self.subTest(item_id):
                line, rc = self.item(item_id)
                self.assertEqual(rc, 1)
                self.assertIn("refused", line)
        self.assertEqual(self.ran, [])

    def test_a_pair_outside_the_table_is_refused_before_anything_runs(self):
        line, rc = self.item(4)
        self.assertEqual(rc, 1)
        self.assertIn("not in the fixed table", line)
        self.assertEqual(self.ran, [])

    def test_no_item_list_is_a_refusal(self):
        (self.repo / ".claude" / ".startup-items.json").unlink()
        line, rc = self.item(2)
        self.assertEqual(rc, 1)
        self.assertIn("no pass item list", line)


if __name__ == "__main__":
    unittest.main()
