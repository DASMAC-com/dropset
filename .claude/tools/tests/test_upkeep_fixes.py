"""Tests for upkeep_fixes.py: the analyst's plan, deny and wire paths."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import hook_wiring  # noqa: E402
import upkeep_fixes  # noqa: E402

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
        self.shared = self.repo / upkeep_fixes.SHARED_FILE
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
        result = upkeep_fixes.plan(self.repo, self.user, [])
        rules = [i["rule"] for i in result["inline_deny"]]
        self.assertNotIn("Bash(python3 -c:*)", rules)
        self.assertIn("Bash(node -e:*)", rules)
        self.assertEqual({i["file"] for i in result["inline_deny"]}, {str(self.user)})
        guards = {i["script"]: i for i in result["guards"]}
        self.assertEqual(set(guards), set(GUARDS))
        self.assertEqual(guards["no_compound_bash.py"]["file"], str(self.shared))
        self.assertEqual(guards["mystery_guard.py"]["fix"], "wire by hand")

    def test_an_unwired_guard_goes_where_the_others_are_wired(self):
        entry = upkeep_fixes.guard_entry("no_compound_bash.py")
        self.write(self.user, {"hooks": {"PreToolUse": [entry]}})
        result = upkeep_fixes.plan(self.repo, self.user, [])
        guards = {i["script"]: i for i in result["guards"]}
        self.assertNotIn("no_compound_bash.py", guards)
        self.assertEqual(guards["worktree_edit_guard.py"]["file"], str(self.user))

    def test_a_mismatched_guard_is_fixed_in_the_file_that_names_it(self):
        entry = upkeep_fixes.guard_entry("worktree_edit_guard.py")
        entry["matcher"] = "Bash"
        self.write(self.user, {"hooks": {"PreToolUse": [entry]}})
        guards = {
            i["script"]: i
            for i in upkeep_fixes.plan(self.repo, self.user, [])["guards"]
        }
        item = guards["worktree_edit_guard.py"]
        self.assertEqual((item["state"], item["file"]), ("mismatched", str(self.user)))


class OrderGuardTests(Fixture):
    TOOL_CALL = "python3 .claude/tools/lint_paths.py --changed"

    def items(self, allow, commands):
        self.write(self.shared, {"permissions": {"allow": allow}})
        result = upkeep_fixes.plan(self.repo, self.user, commands)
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
        result = upkeep_fixes.add_deny(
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
        result = upkeep_fixes.wire(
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
        result = upkeep_fixes.add_deny(self.repo, self.user, ["Bash(rm -rf:*)"])
        self.assertEqual(result["refused"], ["Bash(rm -rf:*)"])
        self.assertFalse(self.user.exists())

    def test_a_guard_already_wired_is_a_success_not_a_refusal(self):
        upkeep_fixes.wire(self.repo, self.user, ["no_compound_bash.py"])
        result = upkeep_fixes.wire(self.repo, self.user, ["no_compound_bash.py"])
        self.assertEqual(
            (result["already_wired"], result["refused"]), (["no_compound_bash.py"], [])
        )
        self.assertEqual(len(self.read(self.shared)["hooks"]["PreToolUse"]), 1)

    def test_a_guard_asked_twice_is_wired_once(self):
        upkeep_fixes.wire(
            self.repo, self.user, ["no_compound_bash.py", "no_compound_bash.py"]
        )
        self.assertEqual(len(self.read(self.shared)["hooks"]["PreToolUse"]), 1)


class RunTests(Fixture):
    def run_cli(self, *argv):
        self.addCleanup(
            setattr, hook_wiring, "USER_SETTINGS", hook_wiring.USER_SETTINGS
        )
        hook_wiring.USER_SETTINGS = self.user
        out = io.StringIO()
        with mock.patch.object(upkeep_fixes.sys, "stdout", out):
            rc = upkeep_fixes.run(["upkeep_fixes.py", "--repo", str(self.repo), *argv])
        return rc, json.loads(out.getvalue())

    def test_a_fixed_deny_exits_0_and_a_refused_guard_exits_1(self):
        rc, result = self.run_cli("deny", "Bash(node -e:*)")
        self.assertEqual((rc, result["still_missing"]), (0, []))
        rc, result = self.run_cli("wire", "mystery_guard.py")
        self.assertEqual((rc, result["refused"]), (1, ["mystery_guard.py"]))

    def test_an_unreadable_settings_file_exits_2(self):
        self.user.write_text("{not json", encoding="utf-8")
        argv = ["upkeep_fixes.py", "--repo", str(self.repo), "deny", "Bash(sh -c:*)"]
        self.addCleanup(
            setattr, hook_wiring, "USER_SETTINGS", hook_wiring.USER_SETTINGS
        )
        hook_wiring.USER_SETTINGS = self.user
        with (
            mock.patch.object(upkeep_fixes.sys, "argv", argv),
            mock.patch.object(upkeep_fixes.sys, "stderr", io.StringIO()),
        ):
            self.assertEqual(upkeep_fixes.main(), 2)


if __name__ == "__main__":
    unittest.main()
