"""Tests for the interpreter-class floor: the ``firm_core`` classifier, its
reach into ``add`` / ``cruft`` / ``covers``, and the ``remove`` and
``would-prompt`` subcommands.

Run via ``make tools-test T=test_allowlist_interpreter_floor``.
"""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

import allowlist
import firm_core

# The live rule texts the floor was built against.
_FLAGGED = [
    "Bash(python3 *)",
    "Bash(python3:*)",
    "Bash(bash /private/tmp/claude-501/-Users-alex-repos-dropset/*)",
    "Bash(node /private/tmp/claude-501/bundled-skills:*)",
]
_FINE = [
    "Bash(python3 .claude/tools/:*)",
    "Bash(zsh -n:*)",
    "Bash(node frontend/scripts/setup-fee-atas.mjs:*)",
    "Bash(xargs basename -a)",
]
_BASE = "/Users/me/repos/dropset"


def _reason(rule, base=_BASE):
    return firm_core.interpreter_wildcard_reason(rule, main_checkout_dir=base)


def _settings_file(d, allow):
    path = Path(d) / "settings.local.json"
    path.write_text(json.dumps({"permissions": {"allow": allow}}), encoding="utf-8")
    return path


class ClassifierTests(unittest.TestCase):
    def test_the_live_flagged_rules_are_refused(self):
        for rule in _FLAGGED:
            with self.subTest(rule=rule):
                self.assertIsNotNone(_reason(rule))

    def test_the_live_fine_rules_stand(self):
        for rule in _FINE:
            with self.subTest(rule=rule):
                self.assertIsNone(_reason(rule))

    def test_each_refused_form_is_named(self):
        cases = {
            "Bash(python3 *)": "bare interpreter",
            "Bash(env:*)": "bare command-runner",
            "Bash(python3 -c:*)": "flag-led",
            "Bash(python3 -m:*)": "flag-led",
            "Bash(python3 -I:*)": "flag-led",
            "Bash(bash -c:*)": "flag-led",
            "Bash(node -e:*)": "flag-led",
            "Bash(python3 scripts/:*)": "directory or script glob",
            "Bash(python3 .claude/skills/*)": "directory or script glob",
            "Bash(python3 scripts/x*)": "directory or script glob",
            "Bash(py*)": "program word",
            "Bash(pyth* *)": "program word",
            "Bash(/usr/bin/py*)": "program word",
            "Bash(python3 /tmp/x.py)": "temp or scratchpad",
            "Bash(python3 /var/folders/ab/x.py:*)": "temp or scratchpad",
            "Bash(python3 /Users/me/.claude/scratchpad/x.py:*)": "temp or scratchpad",
            "Bash(python3 .claude/scratch/x.py:*)": "temp or scratchpad",
            "Bash(python3 ./.claude/scratch/x.py)": "temp or scratchpad",
            "Bash(python3 .claude/tools/x.py --out .claude/scratch)": (
                "temp or scratchpad"
            ),
            "Bash(python3 /r/.claude/worktrees/9/.claude/scratch/x.py:*)": (
                "temp or scratchpad"
            ),
            "Bash(timeout 60 cargo test:*)": "command runner",
            "Bash(xargs basename:*)": "command runner",
            "Bash(bash /private/var/folders/xx/T/s.sh:*)": "temp or scratchpad",
            "Bash(python3.12 *)": "bare interpreter",
            "Bash(/usr/bin/python3:*)": "bare interpreter",
            "Bash(FOO=1 python3:*)": "bare interpreter",
            "Bash(FOO=1 node -e:*)": "flag-led",
            "Bash(FOO=* python3 x.py)": "leading assignment",
            "Bash(FOO=1:*)": "leading assignment",
            "Bash(/*/python3 x.py)": "program word",
            "Bash(pyth*n3 x)": "program word",
            "Bash(*3 -c *)": "program word",
            "Bash(FOO=1 *)": "program word",
        }
        for rule, needle in cases.items():
            with self.subTest(rule=rule):
                self.assertIn(needle, _reason(rule))

    def test_the_allowed_forms(self):
        for rule in (
            "Bash(python3 .claude/hooks/:*)",
            "Bash(python3 .claude/tools/ *)",
            "Bash(python3 .claude/tools/*)",
            f"Bash(python3 {_BASE}/.claude/tools/:*)",
            "Bash(python3 .claude/tools/allowlist.py cruft:*)",
            "Bash(sh -n:*)",
            "Bash(bash -n:*)",
            "Bash(python3 --version:*)",
            "Bash(node -V:*)",
            "Bash(python3 -c 'print(1)')",
        ):
            with self.subTest(rule=rule):
                self.assertIsNone(_reason(rule))

    def test_a_command_lookup_stands(self):
        for rule in (
            "Bash(command -v:*)",
            "Bash(command -v *)",
            "Bash(command -V:*)",
            "Bash(command -v python3:*)",
        ):
            with self.subTest(rule=rule):
                self.assertIsNone(_reason(rule))
                self.assertIsNone(allowlist._over_broad_reason(rule))

    def test_every_other_command_form_is_still_refused(self):
        for rule in (
            "Bash(command:*)",
            "Bash(command -p:*)",
            "Bash(command python3:*)",
            "Bash(command -p -v:*)",
            "Bash(command -v*)",
            "Bash(env -v:*)",
        ):
            with self.subTest(rule=rule):
                self.assertIsNotNone(_reason(rule))

    def test_parse_only_is_a_shell_flag_alone(self):
        self.assertIsNotNone(_reason("Bash(python3 -n:*)"))
        self.assertIsNotNone(_reason("Bash(zsh -n -c:*)"))

    def test_an_absolute_committed_dir_needs_the_main_checkout(self):
        rule = f"Bash(python3 {_BASE}/.claude/tools/:*)"
        self.assertIsNotNone(_reason(rule, base="/elsewhere"))
        self.assertIsNotNone(_reason(rule, base=None))
        worktree = f"Bash(python3 {_BASE}/.claude/worktrees/9/.claude/tools/:*)"
        self.assertIsNotNone(_reason(worktree))

    def test_a_rule_outside_both_sets_is_unaffected(self):
        for rule in ("Bash(grep:*)", "Bash(git status:*)", "Read(/tmp/**)", "Bash"):
            with self.subTest(rule=rule):
                self.assertIsNone(_reason(rule))

    def test_the_floor_is_the_same_classifier(self):
        for rule in _FLAGGED:
            with self.subTest(rule=rule):
                self.assertEqual(
                    allowlist._over_broad_reason(rule),
                    firm_core.interpreter_wildcard_reason(rule),
                )
        self.assertIsNone(allowlist._over_broad_reason("Bash(grep:*)"))


class FloorReachTests(unittest.TestCase):
    def test_add_refuses_with_a_non_zero_exit(self):
        with tempfile.TemporaryDirectory() as d:
            path = _settings_file(d, [])
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = allowlist.run(
                    ["allowlist.py", "--settings", str(path), "add", "Bash(python3 *)"]
                )
            self.assertEqual(rc, 1)
            self.assertIn("bare interpreter", json.loads(buf.getvalue())["refused"])
            self.assertEqual(allowlist.load_allow(path), [])

    def test_cruft_reports_over_broad(self):
        allow = _FLAGGED + ["Bash(grep:*)"]
        flagged = {f["rule"]: f["category"] for f in allowlist.cruft(allow)["flagged"]}
        for rule in _FLAGGED:
            self.assertEqual(flagged.get(rule), "over-broad")
        self.assertNotIn("Bash(grep:*)", flagged)

    def test_the_fine_rules_pass_the_whole_floor(self):
        # Not just the classifier: the bare-verb and file-root checks too.
        self.assertEqual(allowlist.cruft(_FINE)["flagged"], [])
        with tempfile.TemporaryDirectory() as d:
            path = _settings_file(d, [])
            for rule in _FINE:
                with self.subTest(rule=rule):
                    self.assertIsNone(allowlist.add(rule, path)["refused"])

    def test_covers_names_the_shadowing_blanket(self):
        allow = ["Bash(python3 *)", "Bash(git:*)"]
        out = allowlist.covers("Bash(python3 .claude/tools/x.py:*)", allow)
        self.assertFalse(out["covered"])
        self.assertEqual(out["shadowed_by"], ["Bash(python3 *)"])
        # The bare-verb rule still counts as coverage; only the class changed.
        self.assertTrue(allowlist.covers("Bash(git status:*)", allow)["covered"])
        self.assertEqual(
            allowlist.covers("Bash(git status:*)", allow)["shadowed_by"], []
        )

    def test_the_slash_star_directory_rule_is_coverage(self):
        allow = ["Bash(python3 .claude/tools/*)"]
        out = allowlist.covers("Bash(python3 .claude/tools/x.py:*)", allow)
        self.assertTrue(out["covered"])
        self.assertEqual(out["shadowed_by"], [])
        # A glob that does not end in `*` covers only a literal it matches.
        glob = ["Bash(gh api repos/*/pulls)"]
        self.assertTrue(firm_core.is_covered("Bash(gh api repos/o/r/pulls)", glob))
        self.assertFalse(firm_core.is_covered("Bash(gh api repos/o/r/pulls:*)", glob))
        # One with a trailing ` *` marker takes arguments at a space.
        taking = ["Bash(gh api repos/*/pulls *)"]
        for rule in (
            "Bash(gh api repos/o/r/pulls:*)",
            "Bash(gh api repos/o/r/pulls -X GET)",
        ):
            with self.subTest(rule=rule):
                self.assertTrue(firm_core.is_covered(rule, taking))
        self.assertFalse(firm_core.is_covered("Bash(gh api repos/o/r/pullsX)", taking))
        # And cruft reports the per-script rule beneath it as dead weight.
        both = ["Bash(python3 .claude/tools/*)", "Bash(python3 .claude/tools/a.py:*)"]
        categories = {
            f["rule"]: f["category"] for f in allowlist.cruft(both)["flagged"]
        }
        self.assertEqual(categories, {both[1]: "subsumed"})

    def test_add_writes_a_narrow_rule_under_a_blanket(self):
        with tempfile.TemporaryDirectory() as d:
            path = _settings_file(d, ["Bash(python3:*)"])
            out = allowlist.add("Bash(python3 scripts/build.py:*)", path)
            self.assertTrue(out["added"])
            self.assertEqual(
                allowlist.load_allow(path),
                ["Bash(python3:*)", "Bash(python3 scripts/build.py:*)"],
            )


class RemoveTests(unittest.TestCase):
    def test_removes_one_exact_rule(self):
        with tempfile.TemporaryDirectory() as d:
            path = _settings_file(d, ["Bash(python3 *)", "Bash(grep:*)"])
            out = allowlist.remove("Bash(python3 *)", path)
            self.assertTrue(out["removed"])
            self.assertEqual(out["count"], 1)
            self.assertEqual(allowlist.load_allow(path), ["Bash(grep:*)"])

    def test_absent_rule_is_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as d:
            path = _settings_file(d, ["Bash(grep:*)"])
            out = allowlist.remove("Bash(python3 *)", path)
            self.assertFalse(out["removed"])
            self.assertIn("not present", out["reason"])
            self.assertEqual(allowlist.load_allow(path), ["Bash(grep:*)"])

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            path = _settings_file(d, ["Bash(python3 *)"])
            before = path.read_text(encoding="utf-8")
            out = allowlist.remove("Bash(python3 *)", path, dry_run=True)
            self.assertTrue(out["removed"])
            self.assertTrue(out["dry_run"])
            self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_cli_dispatch_exits_zero_when_absent(self):
        with tempfile.TemporaryDirectory() as d:
            path = _settings_file(d, [])
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = allowlist.run(
                    ["allowlist.py", "--settings", str(path), "remove", "Bash(x)"]
                )
            self.assertEqual(rc, 0)
            self.assertFalse(json.loads(buf.getvalue())["removed"])

    def test_cli_dry_run_flag_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            path = _settings_file(d, ["Bash(python3 *)"])
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = allowlist.run(
                    [
                        "allowlist.py",
                        "--settings",
                        str(path),
                        "remove",
                        "--dry-run",
                        "Bash(python3 *)",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(buf.getvalue())["dry_run"])
            self.assertEqual(allowlist.load_allow(path), ["Bash(python3 *)"])


class RuleMatchesTests(unittest.TestCase):
    def test_prefix_glob_and_literal_forms(self):
        m = allowlist.rule_matches
        # `:*` is exactly ` *`: the space is part of the rule, so a `:*` on a
        # directory matches no script in it, and slash-star does.
        self.assertFalse(
            m("Bash(python3 .claude/tools/:*)", "python3 .claude/tools/a.py x")
        )
        self.assertFalse(
            m("Bash(python3 .claude/tools/ *)", "python3 .claude/tools/a.py x")
        )
        self.assertTrue(
            m("Bash(python3 .claude/tools/*)", "python3 .claude/tools/a.py x")
        )
        self.assertTrue(m("Bash(python3 x.py:*)", "python3 x.py --flag"))
        self.assertTrue(m("Bash(python3 x.py:*)", "python3 x.py"))
        self.assertTrue(m("Bash(python3 *)", "python3 -c 'x'"))
        self.assertTrue(m("Bash(gh api repos/*/pulls *)", "gh api repos/o/r/pulls -X"))
        self.assertFalse(m("Bash(python3:*)", "python3x run"))
        self.assertTrue(m("Bash(bash /tmp/s/*)", "bash /tmp/s/run.sh"))
        self.assertTrue(m("Bash(xargs basename -a)", "xargs basename -a"))
        self.assertFalse(m("Bash(xargs basename -a)", "xargs basename -a b"))
        self.assertFalse(m("Read(/**)", "python3 x"))


def _transcript_line(command, when):
    return json.dumps(
        {
            "type": "assistant",
            "timestamp": when.isoformat(),
            "message": {
                "content": [
                    {"type": "tool_use", "name": "Bash", "input": {"command": command}}
                ]
            },
        }
    )


class WouldPromptTests(unittest.TestCase):
    NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)

    def _projects(self, d, commands, when=None):
        when = when or self.NOW - timedelta(hours=1)
        slug = Path(d) / "projects" / "-repo"
        slug.mkdir(parents=True)
        lines = [_transcript_line(c, when) for c in commands] + ["not json"]
        transcript = slug / "s1.jsonl"
        transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
        # Pin the mtime to the fixture clock, so the file mtime filter agrees.
        os.utime(transcript, (when.timestamp(), when.timestamp()))
        return Path(d) / "projects"

    def test_missing_and_empty_directories_are_a_zero_summary(self):
        with tempfile.TemporaryDirectory() as d:
            for projects in (Path(d) / "absent", Path(d)):
                with self.subTest(projects=projects):
                    out = allowlist.would_prompt([], projects, 7, now=self.NOW)
                    self.assertEqual(out["replayed"], 0)
                    self.assertEqual(out["uncovered"], 0)
                    self.assertEqual(out["shapes"], [])

    def test_ranks_uncovered_shapes_without_the_over_broad_rules(self):
        allow = ["Bash(python3 *)", "Bash(python3 .claude/tools/*)"]
        commands = [
            "python3 .claude/tools/allowlist.py cruft",  # covered narrowly
            "python3 -c 'print(1)'",
            "python3 -c 'print(2)'",
            "python3 scripts/gen.py --out x",
            "bash /private/tmp/claude-501/run.sh",
            "env FOO=1 make lint",
            "git status",  # not interpreter-led: never replayed
        ]
        with tempfile.TemporaryDirectory() as d:
            projects = self._projects(d, commands)
            out = allowlist.would_prompt(allow, projects, 7, now=self.NOW)
        self.assertEqual(out["excluded_over_broad"], ["Bash(python3 *)"])
        self.assertEqual(out["replayed"], 6)
        self.assertEqual(out["uncovered"], 5)
        by_shape = {s["shape"]: s for s in out["shapes"]}
        self.assertEqual(out["shapes"][0]["shape"], "python3 -c")
        self.assertEqual(by_shape["python3 -c"]["count"], 2)
        self.assertEqual(by_shape["python3 -c"]["note"], allowlist.NO_RULE_BY_DESIGN)
        firmable = by_shape["Bash(python3 scripts/gen.py:*)"]
        self.assertEqual(firmable["rule"], "Bash(python3 scripts/gen.py:*)")
        self.assertIsNone(by_shape["bash <temp-root script>"]["rule"])
        self.assertIsNone(by_shape["env <child command>"]["rule"])

    def test_a_committed_dir_script_suggests_the_directory_rule(self):
        commands = [
            "python3 .claude/tools/a.py x",
            "python3 .claude/tools/b.py",
            "python3 .claude/hooks/no_git_grep.py",
        ]
        with tempfile.TemporaryDirectory() as d:
            projects = self._projects(d, commands)
            out = allowlist.would_prompt(["Bash(python3 *)"], projects, 7, now=self.NOW)
        self.assertEqual(
            [(s["rule"], s["count"]) for s in out["shapes"]],
            [
                ("Bash(python3 .claude/tools/*)", 2),
                ("Bash(python3 .claude/hooks/*)", 1),
            ],
        )
        self.assertEqual(out["firmable"], 2)

    def test_a_command_lookup_suggests_its_rule_and_others_do_not(self):
        commands = ["command -v pnpm", "command -v cargo", "command ls"]
        with tempfile.TemporaryDirectory() as d:
            projects = self._projects(d, commands)
            out = allowlist.would_prompt([], projects, 7, now=self.NOW)
        by_shape = {s["shape"]: s for s in out["shapes"]}
        self.assertEqual(by_shape["Bash(command -v:*)"]["count"], 2)
        self.assertEqual(by_shape["Bash(command -v:*)"]["rule"], "Bash(command -v:*)")
        self.assertIsNone(by_shape["command <child command>"]["rule"])

    def test_the_window_excludes_older_commands(self):
        with tempfile.TemporaryDirectory() as d:
            projects = self._projects(
                d, ["python3 -c 1"], when=self.NOW - timedelta(days=30)
            )
            out = allowlist.would_prompt([], projects, 7, now=self.NOW)
        self.assertEqual(out["replayed"], 0)

    def test_top_truncates_and_all_does_not(self):
        commands = [f"python3 scripts/s{i}.py" for i in range(5)]
        with tempfile.TemporaryDirectory() as d:
            projects = self._projects(d, commands)
            top = allowlist.would_prompt([], projects, 7, top=2, now=self.NOW)
            full = allowlist.would_prompt([], projects, 7, top=None, now=self.NOW)
        self.assertEqual(len(top["shapes"]), 2)
        self.assertTrue(top["truncated"])
        self.assertEqual(len(full["shapes"]), 5)
        self.assertFalse(full["truncated"])

    def test_cli_all_flag_prints_the_full_series(self):
        commands = [f"python3 scripts/s{i}.py" for i in range(20)]
        with tempfile.TemporaryDirectory() as d:
            projects = self._projects(d, commands, when=datetime.now(timezone.utc))
            path = _settings_file(d, [])
            outputs = {}
            for flags in ([], ["--all"]):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    allowlist.run(
                        ["allowlist.py", "--settings", str(path), "would-prompt"]
                        + ["--projects", str(projects), *flags]
                    )
                outputs[bool(flags)] = json.loads(buf.getvalue())
        self.assertEqual(
            len(outputs[False]["shapes"]), allowlist.DEFAULT_WOULD_PROMPT_TOP
        )
        self.assertEqual(len(outputs[True]["shapes"]), 20)

    def test_versioned_and_env_led_commands_are_replayed(self):
        commands = [
            "python3.12 -c 1",
            "FOO=1 python3 -c 2",
            "/usr/bin/python3 .claude/tools/a.py",
            "python3.12 scripts/gen.py --x",
        ]
        with tempfile.TemporaryDirectory() as d:
            projects = self._projects(d, commands)
            out = allowlist.would_prompt([], projects, 7, now=self.NOW)
        self.assertEqual(out["replayed"], 4)
        by_shape = {s["shape"]: s for s in out["shapes"]}
        # Inline code is labeled as such, whatever leads it.
        self.assertEqual(by_shape["python -c"]["count"], 1)
        self.assertEqual(by_shape["python3 -c"]["count"], 1)
        # A suggestion keeps the program word as typed, so it matches.
        for rule in (
            "Bash(/usr/bin/python3 .claude/tools/*)",
            "Bash(python3.12 scripts/gen.py:*)",
        ):
            self.assertEqual(by_shape[rule]["rule"], rule)
        self.assertTrue(
            allowlist.rule_matches(
                "Bash(/usr/bin/python3 .claude/tools/*)", commands[2]
            )
        )
        self.assertTrue(
            allowlist.rule_matches("Bash(python3.12 scripts/gen.py:*)", commands[3])
        )

    def test_cli_dispatch(self):
        with tempfile.TemporaryDirectory() as d:
            path = _settings_file(d, [])
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = allowlist.run(
                    [
                        "allowlist.py",
                        "--settings",
                        str(path),
                        "would-prompt",
                        "--days",
                        "3",
                        "--projects",
                        os.path.join(d, "absent"),
                    ]
                )
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())["uncovered"], 0)


if __name__ == "__main__":
    unittest.main()
