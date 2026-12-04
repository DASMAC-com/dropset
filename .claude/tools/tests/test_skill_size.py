#!/usr/bin/env python3
"""Unit tests for ``skill_size.py`` (stdlib ``unittest``; no pytest).

The load-bearing property is the **cap**: a subject over its cap fails, with
no baseline or ceiling to excuse it, and the watch below the cap notes
without failing. Each case builds a small embedded fixture tree in a temp
directory so nothing depends on the real skills' sizes.
"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import skill_size as ss


def skill(description: str, body_bytes: int) -> str:
    """A ``SKILL.md`` with a one-line description and a padded body."""
    head = f"---\nname: x\ndescription: {description}\n---\n\n"
    return head + "a" * max(0, body_bytes - len(head))


class Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.put("CLAUDE.md", "p" * 100)
        self.put(".claude/skills/big/SKILL.md", skill("short", ss.ENTRY_CAP + 500))
        self.put(".claude/skills/small/SKILL.md", skill("short", 1_000))
        # A sibling must never be measured as an entry file.
        self.put(".claude/skills/small/history.md", "h" * (ss.ENTRY_CAP + 1))

    def tearDown(self):
        self._tmp.cleanup()

    def put(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def run_tool(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ss.main(["--root", str(self.root), *args])
        return code, out.getvalue(), err.getvalue()

    def big_key(self) -> str:
        return ".claude/skills/big/SKILL.md"

    def shrink_big(self, size: int = 1_000) -> None:
        self.put(self.big_key(), skill("short", size))


class Collect(Fixture):
    def test_only_entry_files_and_descriptions_are_measured(self):
        keys = {s.key for s in ss.collect(self.root)}
        self.assertEqual(
            keys,
            {
                "CLAUDE.md",
                ".claude/skills/big/SKILL.md",
                ".claude/skills/big/SKILL.md#description",
                ".claude/skills/small/SKILL.md",
                ".claude/skills/small/SKILL.md#description",
            },
        )

    def test_entry_size_is_wc_c_bytes(self):
        sizes = {s.key: s.size for s in ss.collect(self.root)}
        self.assertEqual(sizes[self.big_key()], ss.ENTRY_CAP + 500)

    def test_description_bytes_count_utf8(self):
        self.put(".claude/skills/small/SKILL.md", skill("é" * 10, 200))
        sizes = {s.key: s.size for s in ss.collect(self.root)}
        self.assertEqual(sizes[".claude/skills/small/SKILL.md#description"], 20)


class DescriptionValue(unittest.TestCase):
    def test_plain_one_line(self):
        self.assertEqual(
            ss.description_value("---\ndescription: a b c\n---\n"), "a b c"
        )

    def test_folded_block_scalar(self):
        text = "---\ndescription: >-\n  first line\n  second\nname: x\n---\n"
        self.assertEqual(ss.description_value(text), "first line second")

    def test_every_wrapped_form_is_measured_in_full(self):
        # Under-measuring a wrapped description is the gate's one fail-open
        # path, so each way of wrapping a long line must fold its body.
        forms = {
            "plain continued": "description: first line\n  second\n",
            "empty then indented": "description:\n  first line\n  second\n",
            "indent then chomp": "description: >2-\n  first line\n  second\n",
            "header comment": "description: | # note\n  first line\n  second\n",
        }
        for label, field in forms.items():
            with self.subTest(form=label):
                text = f"---\nname: x\n{field}user-invocable: true\n---\n"
                self.assertEqual(ss.description_value(text), "first line second")

    def test_no_frontmatter(self):
        self.assertIsNone(ss.description_value("# heading\ndescription: no\n"))

    def test_key_outside_frontmatter_is_ignored(self):
        self.assertIsNone(ss.description_value("---\nname: x\n---\ndescription: y\n"))


class Check(Fixture):
    def test_an_over_cap_entry_file_fails(self):
        code, _, err = self.run_tool("--check")
        self.assertEqual(code, 1)
        self.assertIn(f"{self.big_key()}: {ss.ENTRY_CAP + 500:,} bytes", err)

    def test_check_is_the_default_mode(self):
        self.assertEqual(self.run_tool()[0], 1)

    def test_a_file_at_its_cap_passes_and_one_byte_more_fails(self):
        self.shrink_big(ss.ENTRY_CAP)
        self.assertEqual(self.run_tool("--check")[0], 0)
        self.shrink_big(ss.ENTRY_CAP + 1)
        self.assertEqual(self.run_tool("--check")[0], 1)

    def test_an_over_cap_description_fails(self):
        self.shrink_big()
        self.put(
            ".claude/skills/small/SKILL.md",
            skill("d" * (ss.DESCRIPTION_CAP + 1), 2_000),
        )
        code, _, err = self.run_tool("--check")
        self.assertEqual(code, 1)
        self.assertIn("small/SKILL.md#description", err)

    def test_an_over_cap_project_file_fails_at_its_own_cap(self):
        self.shrink_big()
        self.put("CLAUDE.md", "p" * (ss.PROJECT_CAP + 1))
        code, _, err = self.run_tool("--check")
        self.assertEqual(code, 1)
        self.assertIn(f"CLAUDE.md: {ss.PROJECT_CAP + 1:,} bytes", err)

    def test_a_baseline_file_excuses_nothing(self):
        # The exception mechanism is retired: a leftover baseline is ignored.
        self.put(
            "cfg/skill-size-baseline.json",
            '{"exceptions": {"%s": {"ceiling": 99999, "issue": "ENG-1"}}}'
            % self.big_key(),
        )
        self.assertEqual(self.run_tool("--check")[0], 1)

    def test_the_retired_flags_are_refused(self):
        for args in (["--write"], ["--admit", "x=ENG-1"], ["--baseline", "b"]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    ss.main(["--root", str(self.root), *args])

    def test_a_subject_above_the_watch_is_a_note_not_a_failure(self):
        self.shrink_big(ss.ENTRY_CAP * ss.WATCH_PERCENT // 100 + 1)
        code, _, err = self.run_tool("--check")
        self.assertEqual(code, 0)
        self.assertIn(f"note: {self.big_key()}", err)
        self.assertIn(f"watch {ss.WATCH_PERCENT}%", err)

    def test_a_subject_at_the_watch_is_quiet(self):
        self.shrink_big(ss.ENTRY_CAP * ss.WATCH_PERCENT // 100)
        self.assertEqual(self.run_tool("--check"), (0, "", ""))


class Report(Fixture):
    def test_report_ranks_entries_and_counts_siblings(self):
        code, out, _ = self.run_tool("--report")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("* big"))
        self.assertIn(f"siblings {ss.ENTRY_CAP + 1:>8,} (1)", lines[1])


class Utilization(Fixture):
    def test_every_subject_is_listed_highest_percent_first(self):
        self.shrink_big()
        code, out, err = self.run_tool("--utilization")
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        keys = [line.split()[-1] for line in lines]
        self.assertEqual(
            sorted(keys),
            sorted(subject.key for subject in ss.collect(self.root)),
        )
        percents = [float(line[1:].split("%")[0]) for line in lines]
        self.assertEqual(percents, sorted(percents, reverse=True))

    def test_utilization_divides_by_the_cap(self):
        _, out, _ = self.run_tool("--utilization")
        big = next(line for line in out.splitlines() if line.endswith(self.big_key()))
        self.assertEqual(
            big.split()[-4:-1], [f"{ss.ENTRY_CAP + 500:,}", "/", f"{ss.ENTRY_CAP:,}"]
        )

    def test_a_subject_above_the_watch_threshold_fails_and_is_named(self):
        code, out, err = self.run_tool("--utilization")
        self.assertEqual(code, 1)
        flagged = [
            line for line in err.splitlines() if line.startswith("skill-size:   ")
        ]
        self.assertEqual(flagged, [f"skill-size:   {self.big_key()}"])
        self.assertTrue(out.splitlines()[0].startswith("!"))

    def test_equal_percents_tie_break_by_key(self):
        # Both descriptions are "short": the same bytes against the same cap.
        lines, _ = ss.utilization(list(reversed(ss.collect(self.root))))
        tied = [line.split()[-1] for line in lines if line.endswith("#description")]
        self.assertEqual(len(tied), 2)
        self.assertEqual(tied, sorted(tied))

    def test_the_threshold_is_strictly_above(self):
        at = ss.ENTRY_CAP * ss.WATCH_PERCENT // 100
        self.shrink_big(at)
        self.assertEqual(self.run_tool("--utilization")[0], 0)
        self.shrink_big(at + 1)
        self.assertEqual(self.run_tool("--utilization")[0], 1)


if __name__ == "__main__":
    unittest.main()
