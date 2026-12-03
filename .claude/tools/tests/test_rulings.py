"""Tests for ``rulings.py`` — the per-verb slicer over the schedule skill's rulings."""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import rulings

FIXTURE = """\
# `schedule` rulings and doctrine

Preamble the slice never prints.

## Reading by verb

| Verb      | Rulings | Sections        |
| --------- | ------- | --------------- |
| curate    | 1, 3    | Fleet doctrine  |
| architect | 2       | —               |

## The numbered rulings

1. **First.** The first ruling,
   continued on a second line.

1. ~~**Second.**~~ Struck, but it keeps its number.

1. **Third.** The third ruling.

## Fleet doctrine

1. **Dispatch** through the tool.

## Standing decisions

- **Product** facts only.
"""


class Slices(unittest.TestCase):
    def test_numbered_counts_by_position_and_keeps_continuations(self):
        items = rulings.numbered(FIXTURE)
        self.assertEqual(len(items), 3)
        self.assertIn("continued on a second line", items[0])
        self.assertIn("Struck", items[1])

    def test_a_verb_slice_prints_its_rulings_numbered_and_its_sections(self):
        out = rulings.verb_slice(FIXTURE, "curate")
        self.assertIn("1. **First.**", out)
        self.assertIn("3. **Third.**", out)
        self.assertNotIn("Second", out)
        self.assertIn("## Fleet doctrine", out)
        self.assertNotIn("Standing decisions", out)
        self.assertNotIn("Preamble", out)
        self.assertTrue(out.startswith("rulings | curate: rulings 1, 3;"))

    def test_a_dash_means_no_sections(self):
        out = rulings.verb_slice(FIXTURE, "architect")
        self.assertIn("2. ~~**Second.**~~", out)
        self.assertIn("sections none", out)

    def test_an_unknown_verb_is_refused(self):
        with self.assertRaisesRegex(rulings.RulingsError, "unknown verb"):
            rulings.verb_slice(FIXTURE, "chore")

    def test_check_names_a_missing_ruling_and_section(self):
        bad = FIXTURE.replace("| 1, 3    | Fleet doctrine  |", "| 1, 9 | Gone |")
        self.assertEqual(
            rulings.check(bad),
            [
                "curate: no ruling 9",
                "curate: no section 'Gone'",
                "ruling 3 is in no verb's row",
            ],
        )

    def test_check_names_a_live_ruling_no_verb_reads(self):
        # Ruling 2 is struck, so leaving it out of every row is not a gap.
        unread = FIXTURE.replace("| curate    | 1, 3    |", "| curate    | 1       |")
        self.assertEqual(rulings.check(unread), ["ruling 3 is in no verb's row"])
        self.assertEqual(
            rulings.check(
                FIXTURE.replace("| architect | 2       |", "| architect | 1 |")
            ),
            [],
        )

    def test_check_failure_exits_two_from_the_cli(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "rulings.md"
            path.write_text(FIXTURE.replace("| 1, 3 ", "| 1, 9 "), encoding="utf-8")
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(rulings.main(["--check", "--file", str(path)]), 2)

    def test_the_cli_prints_one_ruling_alone(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "rulings.md"
            path.write_text(FIXTURE, encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                code = rulings.main(["--ruling", "3", "--file", str(path)])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "3. **Third.** The third ruling.\n")


class CommittedFile(unittest.TestCase):
    """The committed table must resolve, so a renumber or a renamed section
    fails the tools suite rather than a bootstrap."""

    def test_the_committed_table_resolves(self):
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = rulings.main(["--check"])
        self.assertEqual(code, 0, err.getvalue())

    def test_every_slice_is_smaller_than_the_file(self):
        text = rulings.RULINGS.read_text(encoding="utf-8")
        for verb in rulings.verb_table(text):
            self.assertLess(len(rulings.verb_slice(text, verb)), len(text), verb)


if __name__ == "__main__":
    unittest.main()
