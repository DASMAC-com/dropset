#!/usr/bin/env python3
"""Unit tests for ``firm_core.py`` (stdlib ``unittest``; no pytest)."""

# cspell:word subcommandless

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import firm_core as fc


class GeneralizeBash(unittest.TestCase):
    def test_keeps_program_and_subcommand(self):
        self.assertEqual(
            fc.generalize("Bash", {"command": "git add -A"}), "Bash(git add:*)"
        )
        self.assertEqual(
            fc.generalize("Bash", {"command": "cargo test -p dropset"}),
            "Bash(cargo test:*)",
        )
        self.assertEqual(
            fc.generalize("Bash", {"command": "git commit -S -m msg"}),
            "Bash(git commit:*)",
        )

    def test_git_dash_c_worktree_path_kept_verbatim(self):
        # Collapsing the tag to `*` minted a rule the harness never matches.
        cmd = "git -C /repo/.claude/worktrees/eng-1 status --short"
        self.assertEqual(
            fc.generalize("Bash", {"command": cmd}),
            "Bash(git -C /repo/.claude/worktrees/eng-1 status:*)",
        )

    def test_a_literal_star_in_the_prefix_yields_no_rule(self):
        cmd = "pnpm --dir * lint"
        self.assertIsNone(fc.generalize("Bash", {"command": cmd}))

    def test_value_flag_dir_kept(self):
        self.assertEqual(
            fc.generalize("Bash", {"command": "pnpm --dir frontend lint"}),
            "Bash(pnpm --dir frontend lint:*)",
        )

    def test_subcommandless_program_is_ok(self):
        self.assertEqual(
            fc.generalize("Bash", {"command": "ls -la /tmp"}), "Bash(ls:*)"
        )

    def test_compound_and_unfirmable_shapes_return_none(self):
        for cmd in [
            "grep foo bar | head",
            "cd /repo && git status",
            "echo hi > /tmp/x",
            "cat a; cat b",
            "echo $(date)",
            "echo `date`",
            "jq '.a' f.json",
            "cd /somewhere",
            "git status\nrm -rf /tmp",
        ]:
            with self.subTest(cmd=cmd):
                self.assertIsNone(fc.generalize("Bash", {"command": cmd}))

    def test_quoted_operator_is_not_a_compound(self):
        # A `;` inside quotes is text, so the command is still firmable.
        self.assertEqual(
            fc.generalize("Bash", {"command": "git log --grep 'a; b'"}),
            "Bash(git log:*)",
        )

    def test_interpreter_keeps_script_path(self):
        self.assertEqual(
            fc.generalize(
                "Bash", {"command": "python3 .claude/tools/allowlist.py exact"}
            ),
            "Bash(python3 .claude/tools/allowlist.py:*)",
        )
        self.assertEqual(
            fc.generalize("Bash", {"command": "bash scripts/deploy.sh a b"}),
            "Bash(bash scripts/deploy.sh:*)",
        )

    def test_interpreter_inline_or_module_refused(self):
        # A bare interpreter or any leading flag (-c/-m/-e) can't reduce to a
        # rule narrower than the whole interpreter, so it is refused.
        for cmd in [
            "python3 -c 'print(1)'",
            "python3 -m pytest",
            "node -e 'x'",
            "python3",
        ]:
            with self.subTest(cmd=cmd):
                self.assertIsNone(fc.generalize("Bash", {"command": cmd}))

    def test_command_runners_refused(self):
        for cmd in [
            "sudo rm -rf /tmp/x",
            "sudo -v",
            "env FOO=1 cargo test",
            "xargs rm",
            "nohup cargo run",
            "timeout 5 cargo test",
            "command ls",
            "command -p ls",
        ]:
            with self.subTest(cmd=cmd):
                self.assertIsNone(fc.generalize("Bash", {"command": cmd}))
                self.assertIsNone(fc.generalize("Bash", {"command": cmd}, exact=True))

    def test_a_command_lookup_is_firmed(self):
        for cmd, rule in [
            ("command -v pnpm", "Bash(command -v:*)"),
            ("command -V cargo", "Bash(command -V:*)"),
        ]:
            with self.subTest(cmd=cmd):
                self.assertEqual(fc.generalize("Bash", {"command": cmd}), rule)
                self.assertEqual(
                    fc.generalize("Bash", {"command": cmd}, exact=True),
                    f"Bash({cmd}:*)",
                )

    def test_global_flag_kept_before_subcommand(self):
        self.assertEqual(
            fc.generalize("Bash", {"command": "git --no-pager diff --stat"}),
            "Bash(git --no-pager diff:*)",
        )

    def test_exact_mode_keeps_command_verbatim(self):
        self.assertEqual(
            fc.generalize("Bash", {"command": "cargo test -p dropset"}, exact=True),
            "Bash(cargo test -p dropset:*)",
        )

    def test_exact_mode_keeps_the_worktree_path(self):
        cmd = "git -C /r/.claude/worktrees/eng-9 diff"
        self.assertEqual(
            fc.generalize("Bash", {"command": cmd}, exact=True),
            "Bash(git -C /r/.claude/worktrees/eng-9 diff:*)",
        )

    def test_exact_mode_refuses_a_literal_star(self):
        self.assertIsNone(
            fc.generalize("Bash", {"command": "gh api /r/issues/*/x"}, exact=True)
        )


class GeneralizeOtherTools(unittest.TestCase):
    def test_webfetch_domain(self):
        self.assertEqual(
            fc.generalize("WebFetch", {"url": "https://example.com/a/b?q=1"}),
            "WebFetch(domain:example.com)",
        )

    def test_mcp_verbatim(self):
        self.assertEqual(
            fc.generalize("mcp__github__create_pull_request", {"x": 1}),
            "mcp__github__create_pull_request",
        )

    def test_skill_rule(self):
        self.assertEqual(fc.generalize("Skill", {"skill": "plan"}), "Skill(plan)")

    def test_read_path_worktree_collapsed(self):
        self.assertEqual(
            fc.generalize("Read", {"file_path": "/r/.claude/worktrees/eng-2/src/a.rs"}),
            "Read(/r/.claude/worktrees/*/src/a.rs)",
        )

    def test_unknown_tool_returns_none(self):
        self.assertIsNone(fc.generalize("TaskCreate", {"subject": "x"}))


class IsCovered(unittest.TestCase):
    def test_exact_match(self):
        self.assertTrue(fc.is_covered("Bash(git add:*)", ["Bash(git add:*)"]))

    def test_bash_prefix_subsumption(self):
        allow = ["Bash(git:*)"]
        self.assertTrue(fc.is_covered("Bash(git status:*)", allow))

    def test_bash_not_covered_by_sibling(self):
        allow = ["Bash(git status:*)"]
        self.assertFalse(fc.is_covered("Bash(git add:*)", allow))

    def test_space_star_equivalent_to_colon_star(self):
        self.assertTrue(fc.is_covered("Bash(git status:*)", ["Bash(git *)"]))

    def test_read_glob_subsumption(self):
        allow = ["Read(/r/.claude/worktrees/**)"]
        self.assertTrue(fc.is_covered("Read(/r/.claude/worktrees/eng-1/a.rs)", allow))

    def test_not_covered_when_absent(self):
        self.assertFalse(fc.is_covered("Bash(cargo test:*)", ["Bash(git add:*)"]))

    def test_a_dead_glob_covers_nothing(self):
        dead = "Bash(git -C /r/.claude/worktrees/* status:*)"
        live = "Bash(git -C /r/.claude/worktrees/eng-1 status:*)"
        self.assertFalse(fc.is_covered(live, [dead]))
        # Not even its exact twin: it grants nothing at run time.
        self.assertFalse(fc.is_covered(dead, [dead]))


# The three real shapes that reached the allowlist and warned at every startup.
_DEAD_GLOB_FIXTURE = [
    "Bash(git -C /Users/me/repos/dropset/.claude/worktrees/* status:*)",
    "Bash(pnpm --dir * lint:*)",
    "Bash(gh api repos/o/r/issues/*/subscription:*)",
]


class DeadGlob(unittest.TestCase):
    def test_flags_the_real_shapes(self):
        for rule in _DEAD_GLOB_FIXTURE:
            with self.subTest(rule=rule):
                self.assertTrue(fc.is_dead_glob(rule))

    def test_a_trailing_glob_alone_is_live(self):
        for rule in ["Bash(git status:*)", "Bash(git *)", "Bash(ls)"]:
            with self.subTest(rule=rule):
                self.assertFalse(fc.is_dead_glob(rule))

    def test_the_probed_pair(self):
        """The 12-06 harness probe (recorded on ``is_dead_glob``): the same
        mid-pattern star is dead with the ``:*`` suffix and live without it."""
        self.assertTrue(fc.is_dead_glob("Bash(cksum -o * README.md:*)"))
        self.assertFalse(fc.is_dead_glob("Bash(cksum -o * README.md)"))
        self.assertTrue(
            fc.is_covered("Bash(cksum -o 1 README.md)", ["Bash(cksum -o * README.md)"])
        )
        self.assertFalse(
            fc.is_covered(
                "Bash(cksum -o 1 README.md:*)", ["Bash(cksum -o * README.md:*)"]
            )
        )

    def test_file_access_globs_are_real(self):
        self.assertFalse(fc.is_dead_glob("Read(/r/.claude/worktrees/*/src/**)"))

    def test_a_non_string_is_not_dead(self):
        for entry in (None, 1, {"x": 1}):
            with self.subTest(entry=entry):
                self.assertFalse(fc.is_dead_glob(entry))


class BareVerbWildcard(unittest.TestCase):
    def test_flags_dangerous_bare_verbs(self):
        for rule in [
            "Bash(git:*)",
            "Bash(pnpm:*)",
            "Bash(rm:*)",
            "Bash(cargo *)",
            "Bash(curl:*)",
            "Bash(dd:*)",
            "Bash(cp:*)",
            "Bash(chmod:*)",
        ]:
            with self.subTest(rule=rule):
                self.assertTrue(fc.is_bareverb_wildcard(rule))

    def test_allows_subcommandless_and_specific(self):
        for rule in ["Bash(ls:*)", "Bash(git status:*)", "Bash(pwd:*)"]:
            with self.subTest(rule=rule):
                self.assertFalse(fc.is_bareverb_wildcard(rule))

    def test_non_bash_never_flagged(self):
        self.assertFalse(fc.is_bareverb_wildcard("WebFetch(domain:x.com)"))


class CollapseWorktree(unittest.TestCase):
    def test_collapse(self):
        self.assertEqual(
            fc.collapse_worktree_tags("/a/.claude/worktrees/eng-42/b"),
            "/a/.claude/worktrees/*/b",
        )

    def test_no_worktree_unchanged(self):
        self.assertEqual(fc.collapse_worktree_tags("/a/b/c"), "/a/b/c")


class SettingsIO(unittest.TestCase):
    """The settings reader/writer, over a real temp file.

    These moved here from ``test_firm_last.py`` when the fast-firm tool was
    retired: they were always tests of ``firm_core``'s writer, which survives,
    and only reached it through the retired module's re-exports.
    """

    def test_round_trip_preserves_other_keys(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.local.json"
            path.write_text(
                json.dumps(
                    {
                        "permissions": {"allow": ["Bash(ls:*)"], "deny": ["x"]},
                        "other": 1,
                    }
                )
            )
            settings, allow = fc.load_settings(path)
            allow.append("Bash(git add:*)")
            fc.write_settings(path, settings, allow)
            reloaded = json.loads(path.read_text())
            self.assertEqual(reloaded["other"], 1)
            self.assertEqual(reloaded["permissions"]["deny"], ["x"])
            self.assertIn("Bash(git add:*)", reloaded["permissions"]["allow"])

    def test_firm_into_is_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.local.json"
            self.assertTrue(fc.firm_into(path, "Bash(git add:*)"))
            self.assertFalse(fc.firm_into(path, "Bash(git add:*)"))

    def test_firm_into_skips_when_covered_by_broader(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.local.json"
            path.write_text(json.dumps({"permissions": {"allow": ["Bash(git:*)"]}}))
            self.assertFalse(fc.firm_into(path, "Bash(git status:*)"))

    def test_creates_missing_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "nested" / "settings.local.json"
            self.assertTrue(fc.firm_into(path, "Bash(cargo test:*)"))
            self.assertTrue(path.is_file())

    def test_firm_into_prunes_subsumed_existing(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.local.json"
            path.write_text(
                json.dumps(
                    {
                        "permissions": {
                            "allow": ["Bash(cargo test -p dropset:*)", "Bash(ls:*)"]
                        }
                    }
                )
            )
            self.assertTrue(fc.firm_into(path, "Bash(cargo test:*)"))
            allow = json.loads(path.read_text())["permissions"]["allow"]
            self.assertIn("Bash(cargo test:*)", allow)
            self.assertNotIn("Bash(cargo test -p dropset:*)", allow)  # pruned
            self.assertIn("Bash(ls:*)", allow)  # untouched


class ConcurrentWrites(unittest.TestCase):
    """Parallel adds must not lose rules: the measured failure was three
    parallel ``allowlist.py add`` calls, two reporting the same count."""

    RULES = [f"Bash(tool-{i} run:*)" for i in range(8)]

    def _allow(self, path):
        return json.loads(path.read_text())["permissions"]["allow"]

    def test_parallel_allowlist_adds_all_land(self):
        tool = Path(fc.__file__).with_name("allowlist.py")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.local.json"
            path.write_text(json.dumps({"permissions": {"allow": ["Bash(ls:*)"]}}))
            children = [
                subprocess.Popen(
                    [sys.executable, str(tool), "--settings", str(path), "add", rule],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                for rule in self.RULES
            ]
            for proc in children:
                _, err = proc.communicate(timeout=60)
                self.assertEqual(proc.returncode, 0, err)
            allow = self._allow(path)
            for rule in self.RULES + ["Bash(ls:*)"]:
                self.assertIn(rule, allow)
            self.assertEqual(len(allow), len(self.RULES) + 1)
            leftovers = [p.name for p in Path(d).iterdir() if p.suffix == ".tmp"]
            self.assertEqual(leftovers, [])

    def test_a_held_lock_blocks_a_writer_until_released(self):
        # Deterministic: a writer started while the lock is held must not
        # write, and must write once it is released.
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.local.json"
            done = threading.Event()

            def writer():
                fc.firm_into(path, "Bash(cargo test:*)")
                done.set()

            with fc.settings_lock(path):
                thread = threading.Thread(target=writer)
                thread.start()
                self.assertFalse(done.wait(0.3))
                self.assertFalse(path.exists())
            self.assertTrue(done.wait(10))
            thread.join()
            self.assertEqual(self._allow(path), ["Bash(cargo test:*)"])


if __name__ == "__main__":
    unittest.main()
