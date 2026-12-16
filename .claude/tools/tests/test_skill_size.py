#!/usr/bin/env python3
"""Unit tests for ``skill_size.py`` (stdlib ``unittest``; no pytest).

The load-bearing property is the **cap**: an entry file, description or
``CLAUDE.md`` over its cap fails with nothing to excuse it, and the watch below
the cap notes without failing. A bounded doc fails at the same cap unless the
closed doc baseline freezes it, and that baseline only ratchets down: slack and
under-cap entries fail. Each case builds a small embedded fixture tree in a temp
directory so nothing depends on the real skills' sizes.
"""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import skill_size as ss


def skill(description: str, body_bytes: int) -> str:
    """A ``SKILL.md`` with a one-line description and a padded body."""
    head = f"---\nname: x\ndescription: {description}\n---\n\n"
    return head + "a" * max(0, body_bytes - len(head))


def cold(size: int) -> str:
    """A cold file of ``size`` bytes: the marker on its third line."""
    head = "# ledger\n\n<!-- cold-file: provenance only -->\n"
    return head + "h" * max(0, size - len(head))


class Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.put("CLAUDE.md", "p" * 100)
        self.put(".claude/skills/big/SKILL.md", skill("short", ss.ENTRY_CAP + 500))
        self.put(".claude/skills/small/SKILL.md", skill("short", 1_000))
        # A sibling must never be measured as an entry file, and a cold one is
        # skipped by the bounded-file cap.
        self.put(".claude/skills/small/history.md", cold(ss.DOC_CAP + 1))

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
        # `--admit` stays refused: the doc baseline is closed after its seeding.
        for args in (["--admit", "x=ENG-1"], ["--baseline", "b"]):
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


DOC = "docs/conventions/big.md"


class Bounded(Fixture):
    """The bounded class: convention docs, skill side files, shared prose."""

    def setUp(self):
        super().setUp()
        self.shrink_big()

    def baseline(self, entries: dict[str, tuple[int, str]]) -> None:
        files = {
            key: {"ceiling": ceiling, "issue": issue}
            for key, (ceiling, issue) in entries.items()
        }
        self.put(ss.DOC_BASELINE, json.dumps({"files": files}))

    def stored(self) -> dict:
        text = (self.root / ss.DOC_BASELINE).read_text(encoding="utf-8")
        return json.loads(text)["files"]

    def test_each_bounded_tree_is_measured_and_entry_files_are_not(self):
        for rel in (
            "docs/conventions/a.md",
            ".claude/skills/small/lenses/b.md",
            ".claude/shared/c.md",
            "docs/product.md",  # out of scope: not under conventions/
            ".claude/skills/small/notes.txt",  # not markdown
        ):
            self.put(rel, "x" * 10)
        bounded = {s.key for s in ss.collect(self.root) if s.bounded}
        self.assertEqual(
            bounded,
            {
                "docs/conventions/a.md",
                ".claude/skills/small/lenses/b.md",
                ".claude/shared/c.md",
            },
        )

    def test_an_over_cap_bounded_file_fails_at_the_doc_cap(self):
        self.put(DOC, "x" * ss.DOC_CAP)
        self.assertEqual(self.run_tool("--check")[0], 0)
        self.put(DOC, "x" * (ss.DOC_CAP + 1))
        code, _, err = self.run_tool("--check")
        self.assertEqual(code, 1)
        self.assertIn(f"{DOC}: {ss.DOC_CAP + 1:,} bytes > cap", err)

    def test_a_cold_file_is_skipped(self):
        self.assertEqual(self.run_tool("--check")[0], 0)
        keys = {s.key for s in ss.collect(self.root)}
        self.assertNotIn(".claude/skills/small/history.md", keys)

    def test_the_cold_marker_counts_only_in_the_first_lines(self):
        late = "\n" * ss.COLD_LINES + "<!-- cold-file: too late -->\n"
        self.put(DOC, late + "x" * ss.DOC_CAP)
        self.assertEqual(self.run_tool("--check")[0], 1)

    def test_a_frozen_file_passes_at_its_ceiling_and_fails_above(self):
        self.put(DOC, "x" * 40_000)
        self.baseline({DOC: (40_000, "ENG-7")})
        self.assertEqual(self.run_tool("--check")[0], 0)
        self.put(DOC, "x" * 40_001)
        code, _, err = self.run_tool("--check")
        self.assertEqual(code, 1)
        self.assertIn("frozen 40,000-byte ceiling", err)
        self.assertIn("cold sibling", err)

    def test_slack_beyond_the_headroom_fails_naming_the_fix(self):
        self.put(DOC, "x" * 40_000)
        self.baseline({DOC: (44_000, "ENG-7")})  # exactly size + 10%
        self.assertEqual(self.run_tool("--check")[0], 0)
        self.baseline({DOC: (44_001, "ENG-7")})
        code, _, err = self.run_tool("--check")
        self.assertEqual(code, 1)
        self.assertIn(ss.WRITE_COMMAND, err)
        self.assertIn("lower it to 44,000", err)

    def test_an_entry_under_the_cap_fails_naming_the_fix(self):
        self.put(DOC, "x" * ss.DOC_CAP)
        self.baseline({DOC: (ss.DOC_CAP, "ENG-7")})
        code, _, err = self.run_tool("--check")
        self.assertEqual(code, 1)
        self.assertIn("now under the", err)
        self.assertIn(ss.WRITE_COMMAND, err)

    def test_an_entry_naming_no_bounded_file_fails(self):
        self.baseline({"docs/conventions/gone.md": (40_000, "ENG-7")})
        code, _, err = self.run_tool("--check")
        self.assertEqual(code, 1)
        self.assertIn("gone.md: doc-baseline entry names no bounded file", err)

    def test_a_malformed_baseline_fails(self):
        self.baseline({DOC: (40_000, "not-an-issue")})
        self.assertEqual(self.run_tool("--check")[0], 1)

    def test_write_lowers_to_the_headroom_and_never_raises(self):
        self.put(DOC, "x" * 40_000)
        self.put("docs/conventions/near.md", "x" * 40_000)
        self.baseline(
            {DOC: (60_000, "ENG-7"), "docs/conventions/near.md": (41_000, "ENG-8")}
        )
        self.assertEqual(self.run_tool("--write")[0], 0)
        self.assertEqual(
            self.stored(),
            {
                DOC: {"ceiling": 44_000, "issue": "ENG-7"},
                "docs/conventions/near.md": {"ceiling": 41_000, "issue": "ENG-8"},
            },
        )
        self.assertEqual(self.run_tool("--check")[0], 0)

    def test_write_drops_under_cap_and_missing_entries_and_adds_none(self):
        self.put(DOC, "x" * 1_000)
        self.put("docs/conventions/over.md", "x" * (ss.DOC_CAP + 1))
        self.baseline(
            {DOC: (40_000, "ENG-7"), "docs/conventions/gone.md": (1, "ENG-8")}
        )
        self.assertEqual(self.run_tool("--write")[0], 0)
        self.assertEqual(self.stored(), {})
        # The over-cap file was never admitted, so it still fails.
        self.assertEqual(self.run_tool("--check")[0], 1)

    def test_report_and_utilization_list_bounded_files(self):
        self.put(DOC, "x" * 40_000)
        self.baseline({DOC: (40_000, "ENG-7")})
        _, out, _ = self.run_tool("--report")
        self.assertIn(f"{DOC}  (ceiling 40,000)", out)
        # A frozen file is listed, marked `=`, and never flagged by the watch.
        code, out, err = self.run_tool("--utilization")
        self.assertEqual((code, err), (0, ""))
        first = out.splitlines()[0]
        self.assertTrue(first.startswith("=") and first.endswith(DOC))

    def test_an_unfrozen_bounded_file_above_the_watch_is_flagged(self):
        self.put(DOC, "x" * (ss.DOC_CAP * ss.WATCH_PERCENT // 100 + 1))
        code, out, err = self.run_tool("--utilization")
        self.assertEqual(code, 1)
        self.assertIn(f"skill-size:   {DOC}", err)
        self.assertTrue(out.splitlines()[0].startswith("!"))

    def test_an_under_cap_entry_drops_even_below_a_hand_set_ceiling(self):
        # A ceiling below the cap only comes from a hand edit; the fix is still
        # dropping the entry, never making room.
        self.put(DOC, "x" * 20_000)
        self.baseline({DOC: (10_000, "ENG-7")})
        _, _, err = self.run_tool("--check")
        self.assertIn("now under the", err)
        self.assertNotIn("Make room", err)

    def test_write_leaves_an_unchanged_baseline_untouched(self):
        self.put(DOC, "x" * 40_000)
        self.put(
            ss.DOC_BASELINE,
            '{"files": {"%s": {"ceiling": 40000, "issue": "ENG-7"}}}' % DOC,
        )
        before = (self.root / ss.DOC_BASELINE).read_bytes()
        self.assertEqual(self.run_tool("--write")[0], 0)
        self.assertEqual((self.root / ss.DOC_BASELINE).read_bytes(), before)


class Changed(Fixture):
    """``--changed`` against a real git history in the fixture tree."""

    def git(self, *args: str) -> None:
        subprocess.run(
            ["git", "-C", str(self.root), *args],
            check=True,
            capture_output=True,
        )

    def setUp(self):
        super().setUp()
        self.put("docs/conventions/a.md", "a" * 1_000)
        self.put("docs/conventions/b.md", "b" * 500)
        self.git("init", "-q", "-b", "main")
        self.commit("base")
        self.git("checkout", "-q", "-b", "work")

    def run_tool(self, *args: str) -> tuple[int, str, str]:
        # The fixture has no remote, so its base is the local `main`.
        if not any(a.startswith("--base") for a in args):
            args = (*args, "--base", "main")
        return super().run_tool(*args)

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        identity = ("-c", "user.name=t", "-c", "user.email=t@t")
        self.git(*identity, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message)

    def test_a_committed_change_is_measured_like_a_working_one(self):
        self.put("docs/conventions/a.md", "a" * 1_030)
        self.commit("grow a")
        _, out, _ = self.run_tool("--changed")
        self.assertIn("+30", out.splitlines()[0])
        self.assertTrue(out.splitlines()[0].endswith("docs/conventions/a.md"))

    def test_a_frozen_file_reads_against_its_ceiling_and_names_the_write(self):
        key = "docs/conventions/frozen.md"
        ceiling = ss.DOC_CAP + 105
        self.git("checkout", "-q", "main")
        self.put(key, "f" * (ss.DOC_CAP + 100))
        self.put(
            ss.DOC_BASELINE,
            json.dumps({"files": {key: {"ceiling": ceiling, "issue": "ENG-1"}}}),
        )
        self.commit("freeze")
        self.git("checkout", "-q", "-B", "work")
        self.put(key, "f" * (ss.DOC_CAP + 50))
        code, out, _ = self.run_tool("--changed")
        self.assertEqual(code, 0)
        row = out.splitlines()[0]
        self.assertIn("-50", row)
        self.assertIn(f"{ceiling:>9,} ceiling", row)
        self.assertIn(f"room {55:>8,}", row)
        self.assertIn("a frozen file shrank", out)

    def test_a_dash_led_base_is_refused_not_read_as_a_flag(self):
        # `--octopus` alone resolves to HEAD as a flag, which would measure
        # every delta against HEAD; as a ref name it does not resolve.
        code, _, err = self.run_tool("--changed", "--base=--octopus")
        self.assertEqual(code, 2)
        self.assertIn("no merge base", err)

    def test_nothing_touched_prints_only_the_summary(self):
        code, out, _ = self.run_tool("--changed")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("changed | 0 capped subject(s)"))

    def test_reports_only_touched_subjects_with_delta_and_room(self):
        self.put("docs/conventions/a.md", "a" * 1_009)
        self.put("docs/conventions/new.md", "n" * 40)
        code, out, _ = self.run_tool("--changed")
        self.assertEqual(code, 0)
        rows = {line.split()[-1]: line for line in out.splitlines()[:-1]}
        self.assertEqual(
            set(rows), {"docs/conventions/a.md", "docs/conventions/new.md"}
        )
        self.assertIn("+9", rows["docs/conventions/a.md"])
        self.assertIn(f"room {ss.DOC_CAP - 1_009:>8,}", rows["docs/conventions/a.md"])
        self.assertIn("new", rows["docs/conventions/new.md"])
        self.assertIn("2 capped subject(s) vs main", out)

    def test_a_shrink_reads_negative(self):
        self.put("docs/conventions/b.md", "b" * 480)
        _, out, _ = self.run_tool("--changed")
        self.assertIn("-20", out.splitlines()[0])

    def test_a_description_change_is_its_own_row(self):
        self.put(".claude/skills/small/SKILL.md", skill("a longer one", 1_000))
        _, out, _ = self.run_tool("--changed")
        desc = [ln for ln in out.splitlines() if ln.endswith("#description")]
        self.assertEqual(len(desc), 1)
        self.assertIn("+7", desc[0])

    def test_over_its_limit_fails_and_is_marked(self):
        self.put(self.big_key(), skill("short", ss.ENTRY_CAP + 600))
        code, out, _ = self.run_tool("--changed")
        self.assertEqual(code, 1)
        self.assertTrue(out.splitlines()[0].startswith("!"))

    def test_an_unknown_base_is_a_usage_error(self):
        code, _, err = self.run_tool("--changed", "--base", "nope")
        self.assertEqual(code, 2)
        self.assertIn("no merge base", err)


class PathHeadroom(Fixture):
    def test_an_over_cap_file_reports_its_overage(self):
        code, out, _ = self.run_tool("--path", str(self.root / self.big_key()))
        self.assertEqual(code, 0)
        self.assertIn("500 bytes over", out)

    def test_a_file_past_the_watch_mark_warns(self):
        self.shrink_big(int(ss.ENTRY_CAP * 0.96))
        _, out, _ = self.run_tool("--path", str(self.root / self.big_key()))
        self.assertIn("past 95%", out)
        self.assertIn("room", out)

    def test_a_roomy_file_reports_room_without_a_warning(self):
        small = self.root / ".claude/skills/small/SKILL.md"
        _, out, _ = self.run_tool("--path", str(small))
        self.assertIn("1,000 / 32,000 cap", out)
        self.assertNotIn("past", out)

    def test_an_uncapped_or_outside_file_prints_nothing(self):
        self.put("notes.md", "x")
        for target in (self.root / "notes.md", Path("/elsewhere/x.md")):
            code, out, _ = self.run_tool("--path", str(target))
            self.assertEqual((code, out), (0, ""))

    def test_a_cited_doc_reports_its_pointer_budget_room(self):
        self.put("docs/conventions/doc.md", "# Doc\n\n" + "w" * 7_000 + "\n")
        self.put("CLAUDE.md", "See `docs/conventions/doc.md`.\n")
        _, out, _ = self.run_tool("--path", str(self.root / "docs/conventions/doc.md"))
        self.assertIn("pointer-budget: docs/conventions/doc.md", out)
        self.assertIn("/ 8,000, room", out)

    def test_a_cited_doc_past_the_budget_says_lint_will_fail(self):
        self.put("docs/conventions/doc.md", "# Doc\n\n" + "w" * 8_100 + "\n")
        self.put("CLAUDE.md", "See `docs/conventions/doc.md`.\n")
        _, out, _ = self.run_tool("--path", str(self.root / "docs/conventions/doc.md"))
        self.assertIn("bytes over, lint will fail", out)

    def test_a_doc_nothing_cites_has_no_pointer_line(self):
        self.put("docs/conventions/doc.md", "# Doc\n\nbody\n")
        _, out, _ = self.run_tool("--path", str(self.root / "docs/conventions/doc.md"))
        self.assertNotIn("pointer-budget", out)

    def test_the_default_base_is_origin_main(self):
        with mock.patch.object(ss, "changed", return_value=0) as changed:
            self.run_tool("--changed")
        self.assertEqual(changed.call_args.args[1], "origin/main")


if __name__ == "__main__":
    unittest.main()
