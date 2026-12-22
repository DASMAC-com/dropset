#!/usr/bin/env python3
"""Unit tests for spec_markers.py, over embedded spec fixtures.

The measured failure is an index-only draft: markers listed at the top and
absent where the input is wanted. Each failure case below is one way the index
and the inline markers can disagree; the clear cases pin down that a correct
spec, and one with no markers at all, pass.
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

import spec_markers as sm
from tests import dev_config_fixture

CLEAR = """# 2217 curator

## Open items

- §2 Pricing — NEEDS-CONFIRM fair = FX × basis
- NEEDS-FEEDBACK the [rollout order](#rollout-order)
- NEEDS-CONFIRM drop the stale-quote tier entirely

## 1. Context

Settled text carries no marker.

## 2. Pricing

NEEDS-CONFIRM: fair = FX × basis, with basis from the venue mid.

## Rollout order

NEEDS-FEEDBACK: which market goes first?

## Tiers

We propose to drop the stale-quote tier entirely. NEEDS-CONFIRM

```text
NEEDS-CONFIRM inside a fence is an example, not an open item
```
"""

INDEX_ONLY = """# 2217 curator

## Open items

- NEEDS-CONFIRM §2 Pricing
- NEEDS-FEEDBACK §3 Rollout

## 2. Pricing

Fair = FX × basis.

## 3. Rollout

AUD first.
"""

UNLISTED = """# Spec

## Open items

- NEEDS-CONFIRM §1 Pricing

## 1. Pricing

NEEDS-CONFIRM: fair = FX × basis.

## 2. Rollout

NEEDS-FEEDBACK: which market goes first?
"""

NO_INDEX = """# Spec

## 1. Pricing

NEEDS-CONFIRM: fair = FX × basis.
"""

SAYS_NONE = """# Spec

## Open items

- None.

## 1. Pricing

NEEDS-CONFIRM: fair = FX × basis.
"""

PREAMBLE_LIST = """# Spec

- NEEDS-CONFIRM §1 Pricing

## 1. Pricing

NEEDS-CONFIRM: fair = FX × basis.
"""

KIND_MISMATCH = """# Spec

## Open items

- NEEDS-FEEDBACK §1 Pricing

## 1. Pricing

NEEDS-CONFIRM: fair = FX × basis.
"""


class CheckTests(unittest.TestCase):
    def test_clear_spec_agrees(self):
        count, failures = sm.check(CLEAR)
        self.assertEqual(failures, [])
        self.assertEqual(count, 3)

    def test_no_markers_is_clear(self):
        self.assertEqual(sm.check("# Spec\n\n## 1. Pricing\n\nSettled.\n"), (0, []))

    def test_none_with_no_inline_is_clear(self):
        text = "# Spec\n\n## Open items\n\nNone.\n\n## 1. Pricing\n\nSettled.\n"
        self.assertEqual(sm.check(text), (0, []))

    def test_index_only_names_each_entry(self):
        _, failures = sm.check(INDEX_ONLY)
        self.assertEqual(len(failures), 2)
        self.assertTrue(all("no inline occurrence" in f for f in failures))
        self.assertIn("line 5", failures[0])
        self.assertIn("§3 Rollout", failures[1])

    def test_inline_marker_with_no_entry(self):
        _, failures = sm.check(UNLISTED)
        self.assertEqual(len(failures), 1)
        self.assertIn("line 13: inline NEEDS-FEEDBACK has no index entry", failures[0])

    def test_markers_without_an_index(self):
        count, failures = sm.check(NO_INDEX)
        self.assertEqual(count, 1)
        self.assertEqual(len(failures), 1)
        self.assertIn("no open-items index", failures[0])

    def test_index_says_none_while_inline_remains(self):
        _, failures = sm.check(SAYS_NONE)
        self.assertTrue(any("says None" in f for f in failures))
        self.assertTrue(any("has no index entry" in f for f in failures))

    def test_preamble_list_is_the_index(self):
        self.assertEqual(sm.check(PREAMBLE_LIST), (1, []))

    def test_kind_must_agree(self):
        _, failures = sm.check(KIND_MISMATCH)
        self.assertEqual(len(failures), 2)
        self.assertIn("index entry NEEDS-FEEDBACK has no inline", failures[0])
        self.assertIn("inline NEEDS-CONFIRM has no index entry", failures[1])

    def test_fenced_marker_is_ignored(self):
        text = "# Spec\n\n```\nNEEDS-CONFIRM example\n```\n"
        self.assertEqual(sm.check(text), (0, []))

    def test_title_alone_matches(self):
        text = (
            "# Spec\n\n## Open items\n\n- NEEDS-CONFIRM the Pricing model\n\n"
            "## Pricing\n\nNEEDS-CONFIRM: fair = FX × basis.\n"
        )
        self.assertEqual(sm.check(text), (1, []))

    def test_explicit_reference_does_not_fall_back_to_title_words(self):
        # One inline marker in §2 must not satisfy an entry citing §3 merely
        # because the §3 entry's text mentions pricing.
        text = (
            "# Spec\n\n## Open items\n\n- NEEDS-CONFIRM §2 Pricing basis\n"
            "- NEEDS-CONFIRM §3 Rollout of the new pricing order\n\n"
            "## 2. Pricing\n\nNEEDS-CONFIRM: fair = FX × basis.\n\n"
            "## 3. Rollout\n\nAUD first.\n"
        )
        _, failures = sm.check(text)
        self.assertEqual(len(failures), 1)
        self.assertIn("§3 Rollout", failures[0])

    def test_entry_covers_a_subsection_marker(self):
        text = (
            "# Spec\n\n## Open items\n\n- NEEDS-CONFIRM §2 Pricing\n\n"
            "## 2. Pricing\n\n### 2.1 Fees\n\nNEEDS-CONFIRM: a 2 bps fee.\n"
        )
        self.assertEqual(sm.check(text), (1, []))

    def test_lazy_continuation_stays_in_preamble_list(self):
        text = (
            "# Spec\n\n- NEEDS-CONFIRM §1 Pricing which wraps\nlazily here\n"
            "- NEEDS-FEEDBACK §2 Rollout\n\n## 1. Pricing\n\nNEEDS-CONFIRM: x.\n\n"
            "## 2. Rollout\n\nNEEDS-FEEDBACK: y.\n"
        )
        self.assertEqual(sm.check(text), (2, []))

    def test_none_under_one_group_is_not_the_index_saying_none(self):
        text = (
            "# Spec\n\n## Open items\n\n### Confirm\n\n- NEEDS-CONFIRM §1 Pricing\n\n"
            "### Feedback\n\n- None.\n\n## 1. Pricing\n\nNEEDS-CONFIRM: x.\n"
        )
        self.assertEqual(sm.check(text), (1, []))

    def test_unclosed_fence_hiding_a_marker_fails(self):
        text = "# Spec\n\n```\n## Open items\n\n- NEEDS-CONFIRM §1 Pricing\n"
        _, failures = sm.check(text)
        self.assertEqual(len(failures), 1)
        self.assertIn("line 3: code fence never closed", failures[0])

    def test_longer_fence_closes_only_on_its_own_length(self):
        text = "# Spec\n\n````\n```\nNEEDS-CONFIRM example\n```\n````\n"
        self.assertEqual(sm.check(text), (0, []))

    def test_two_entries_cannot_share_one_inline_marker(self):
        # §2 covers a marker under §2.1, but that marker is §2.1's own entry's;
        # the §2 entry still needs one of its own.
        text = (
            "# Spec\n\n## Open items\n\n- NEEDS-CONFIRM §2 Pricing model\n"
            "- NEEDS-CONFIRM §2.1 Fee level\n\n## 2. Pricing\n\nFX × basis.\n\n"
            "### 2.1 Fees\n\nNEEDS-CONFIRM: a 2 bps fee.\n"
        )
        _, failures = sm.check(text)
        self.assertEqual(len(failures), 1)
        self.assertIn("§2 Pricing model", failures[0])

    def test_reference_to_no_section_falls_back_to_title(self):
        text = (
            "# Spec\n\n## Open items\n\n- NEEDS-CONFIRM §1 Pricing\n\n"
            "## Pricing\n\nNEEDS-CONFIRM: fair = FX × basis.\n"
        )
        self.assertEqual(sm.check(text), (1, []))

    def test_level_one_sections_without_a_title(self):
        text = (
            "- NEEDS-CONFIRM §1 Pricing\n\n# 1. Pricing\n\nNEEDS-CONFIRM: x.\n\n"
            "# 2. Rollout\n\nSettled.\n"
        )
        self.assertEqual(sm.check(text), (1, []))

    def test_level_one_open_items_ends_at_the_section_level(self):
        text = (
            "# Open items\n\n- NEEDS-CONFIRM §1 Pricing\n\n## 1. Pricing\n\n"
            "NEEDS-CONFIRM: x.\n"
        )
        self.assertEqual(sm.check(text), (1, []))

    def test_info_string_line_does_not_close_a_fence(self):
        text = "# Spec\n\n```\n```rust\nNEEDS-CONFIRM example\n```\n"
        self.assertEqual(sm.check(text), (0, []))

    def test_one_entry_cannot_cover_two_inline_markers(self):
        text = (
            "# Spec\n\n## Open items\n\n- NEEDS-CONFIRM §2 Pricing\n\n"
            "## 2. Pricing\n\nNEEDS-CONFIRM: the fee level?\n\n"
            "NEEDS-CONFIRM: a wholly separate new item.\n"
        )
        _, failures = sm.check(text)
        self.assertEqual(len(failures), 1)
        self.assertIn("has no index entry of its own", failures[0])

    def test_trailing_level_one_heading_keeps_the_title(self):
        text = (
            "# Spec\n\n- NEEDS-CONFIRM §1 Pricing\n\n## 1. Pricing\n\n"
            "NEEDS-CONFIRM: x.\n\n# Appendix\n\nSettled.\n"
        )
        self.assertEqual(sm.check(text), (1, []))

    def test_trailing_level_one_open_items_keeps_its_groups(self):
        text = (
            "# 1. Pricing\n\nNEEDS-CONFIRM: x.\n\n# Open items\n\n## Confirm\n\n"
            "- NEEDS-CONFIRM §1 Pricing\n"
        )
        self.assertEqual(sm.check(text), (1, []))

    def test_stale_section_reference_is_not_hidden_by_text(self):
        text = (
            "# Spec\n\n## Open items\n\n- NEEDS-CONFIRM §3 fair equals FX times basis\n\n"
            "## 2. Pricing\n\nNEEDS-CONFIRM fair equals FX times basis\n\n"
            "## 3. Rollout\n\nSettled.\n"
        )
        _, failures = sm.check(text)
        self.assertEqual(len(failures), 2)

    def test_title_below_front_matter_is_not_a_section(self):
        text = (
            "Status: draft\n\n# Spec\n\n- NEEDS-CONFIRM §1 Pricing\n\n"
            "## 1. Pricing\n\nNEEDS-CONFIRM: x.\n"
        )
        self.assertEqual(sm.check(text), (1, []))


PROSE = "word " * 20  # 100 columns, a space past column 80

# Every line here runs past 80 columns, yet none could have been wrapped.
EXEMPT = (
    "# Spec\n\n"
    f"## A heading {PROSE}\n\n"
    f"| a table row | {'cell ' * 20}|\n"
    f"--- | {'--- | ' * 15}---\n\n"
    "```text\n"
    f"{PROSE}\n"
    "```\n\n"
    f"See https://example.com/{'a' * 90}\n"
    f"See <https://example.com/{'a' * 90}>\n"
    f"Ends in [a link {'whose text ' * 9}](https://example.com/a)\n"
    f"Ends in [a reference link {'whose text ' * 9}][ref]\n"
    f"[ref]: https://example.com/{'a' * 90}\n"
    f"Ends in `a code span {'with spaces ' * 8}`\n"
)


class WidthTests(unittest.TestCase):
    def test_unwrapped_paragraph_fails(self):
        text = f"# Spec\n\n{PROSE}\n\nshort\n\n{PROSE}\n"
        count, failures = sm.check(text)
        self.assertEqual(count, 0)
        self.assertEqual(len(failures), 1)
        self.assertIn("2 prose line(s) over 80 columns: 3, 7", failures[0])
        self.assertIn("rewrap.py", failures[0])

    def test_unbreakable_lines_pass(self):
        self.assertEqual(sm.check(EXEMPT), (0, []))

    def test_front_matter_is_exempt(self):
        text = f"---\ndescription: {PROSE}\n---\n\n# Spec\n"
        self.assertEqual(sm.check(text), (0, []))
        # A rule later in the body is no front matter.
        self.assertEqual(len(sm.check(f"# Spec\n\n---\n{PROSE}\n---\n")[1]), 1)

    def test_eighty_columns_exactly_passes(self):
        line = "word " * 15 + "x" * 5  # 80 columns
        self.assertEqual(len(line), 80)
        self.assertEqual(sm.check(line + "\n"), (0, []))

    def test_trailing_space_is_no_break_point(self):
        self.assertFalse(sm.could_wrap("x" * 80 + "   "))

    def test_space_after_an_atom_is_a_break_point(self):
        # A link ending past the cap still leaves prose that wraps after it.
        line = f"See [it](https://example.com/{'a' * 70}) and more words"
        self.assertTrue(sm.could_wrap(line))
        line = f"`{'code ' * 18}` and more words"
        self.assertTrue(sm.could_wrap(line))

    def test_table_rows_without_pipes_are_exempt(self):
        table = f"head | {PROSE}\n--- | ---\nrow | {PROSE}\n"
        # Lines 3-5 are the table; only the paragraph after it, line 7, fails.
        _, failures = sm.check(f"# Spec\n\n{table}\n{PROSE}\n")
        self.assertEqual(len(failures), 1)
        self.assertIn("1 prose line(s) over 80 columns: 7 ", failures[0])

    def test_table_header_is_one_line_above_the_delimiter(self):
        # A paragraph line glued above the header stays prose (line 3).
        table = f"{PROSE}\nhead | {PROSE}\n--- | ---\n"
        _, failures = sm.check(f"# Spec\n\n{table}")
        self.assertIn("1 prose line(s) over 80 columns: 3 ", failures[0])

    def test_quoted_table_rows_are_exempt(self):
        quoted = f"> | head | {PROSE}|\n> | --- | --- |\n> | row | {PROSE}|\n"
        self.assertEqual(sm.check(f"# Spec\n\n{quoted}"), (0, []))

    def test_atoms_follow_commonmark(self):
        # Bracketed prose is no link.
        self.assertTrue(sm.could_wrap(f"[{PROSE}]"))
        # A span opens on a whole backtick run: the unmatched `` is literal,
        # so the span is the single-backtick one over the prose, not ``x`.
        self.assertFalse(sm.could_wrap(f"``x` {PROSE}`"))
        # A backtick inside a URL opens no span over the prose after it.
        self.assertTrue(sm.could_wrap(f"See https://example.com/a`b {PROSE}`c`"))

    def test_unclosed_fence_hiding_a_long_line_fails(self):
        _, failures = sm.check(f"# Spec\n\n```text\n{PROSE}\n")
        self.assertEqual(len(failures), 1)
        self.assertIn("line 3: code fence never closed", failures[0])
        # One fence failure, not two, when a marker follows it as well.
        _, failures = sm.check(f"# Spec\n\n```text\nNEEDS-CONFIRM {PROSE}\n")
        self.assertEqual(sum("never closed" in f for f in failures), 1)

    def test_listed_line_numbers_cap_at_ten(self):
        failure = sm.width_failure([PROSE] * 12, list(range(1, 13)))
        self.assertIn("12 prose line(s)", failure)
        self.assertIn("1, 2, 3, 4, 5, 6, 7, 8, 9, 10, …", failure)

    def test_width_follows_index_failures(self):
        count, failures = sm.check(INDEX_ONLY + f"\n{PROSE}\n")
        self.assertIn("columns", failures[-1])
        self.assertTrue(all("columns" not in f for f in failures[:-1]))

    def test_run_exits_one_without_the_index_example(self):
        path = os.path.join(self.tmp(), "spec.md")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(f"# Spec\n\n{PROSE}\n")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = sm.run(["spec_markers.py", "--quiet", path])
        self.assertEqual(code, 1)
        self.assertNotIn(sm.INDEX_EXAMPLE, out.getvalue())

    def tmp(self) -> str:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return tmp.name


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def spec(self, text: str) -> str:
        path = os.path.join(self.tmp.name, "spec.md")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def invoke(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = sm.run(["spec_markers.py", *argv])
        return code, out.getvalue()

    def test_clear_prints_one_line(self):
        code, out = self.invoke(self.spec(CLEAR))
        self.assertEqual(code, 0)
        lines = len(CLEAR.splitlines())
        self.assertEqual(
            out,
            "spec-markers | 3 open item(s); index and inline agree; "
            f"lines {lines}/400, open 3/8, ticks 0/20, rounds 0/8\n",
        )

    def test_quiet_prints_nothing(self):
        self.assertEqual(self.invoke("--quiet", self.spec(CLEAR)), (0, ""))

    def test_failure_exits_one_naming_each(self):
        code, out = self.invoke("--quiet", self.spec(INDEX_ONLY))
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Two failures, the one example line of the expected entry, then the
        # size counts.
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[2], f"spec-markers | {sm.INDEX_EXAMPLE}")
        self.assertIn("open 0/8", lines[3])

    def test_example_entry_is_itself_a_valid_index_entry(self):
        entry = sm.INDEX_EXAMPLE.split("'")[1]
        text = (
            f"# Spec\n\n## Open items\n\n{entry}\n\n## 3. Rollout order\n\n"
            "AUD first. NEEDS-CONFIRM\n"
        )
        self.assertEqual(sm.check(text), (1, []))

    def test_no_index_prints_the_example(self):
        code, out = self.invoke(self.spec("# T\n\n## 1. A\n\nNEEDS-CONFIRM x\n"))
        self.assertEqual(code, 1)
        self.assertIn(sm.INDEX_EXAMPLE, out)

    def test_inline_marker_missing_from_the_index_prints_the_example(self):
        text = "# T\n\n## Open items\n\n- None\n\n## 1. A\n\nNEEDS-CONFIRM x\n"
        _, failures = sm.check(text)
        self.assertTrue(any("has no index entry" in f for f in failures))
        code, out = self.invoke(self.spec(text))
        self.assertEqual(code, 1)
        self.assertIn(sm.INDEX_EXAMPLE, out)

    def test_fence_failure_alone_prints_no_example(self):
        code, out = self.invoke(self.spec("# T\n\n```\nNEEDS-CONFIRM x\n"))
        self.assertEqual(code, 1)
        self.assertNotIn(sm.INDEX_EXAMPLE, out)

    def test_unreadable_exits_two(self):
        code, _ = self.invoke(os.path.join(self.tmp.name, "missing.md"))
        self.assertEqual(code, 2)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "2494-spec.md")
        self.store = os.path.join(self.tmp.name, "scratch", "snapshots")
        self.write("# Spec\n\nline one\nline two\n")

    def write(self, text: str) -> None:
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def invoke(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = sm.run(["spec_markers.py", *argv])
        return code, out.getvalue(), err.getvalue()

    def test_snapshot_creates_the_store_and_copies(self):
        code, out, _ = self.invoke("snapshot", self.path, "--store", self.store)
        self.assertEqual(code, 0)
        target = os.path.join(self.store, "2494-spec.md.snapshot")
        self.assertEqual(out, f"spec-markers | snapshot {target}\n")
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "# Spec\n\nline one\nline two\n")

    def test_comments_list_and_resolve_by_id(self):
        self.invoke("snapshot", self.path, "--store", self.store)
        self.write("# Spec\n\nNOTE A\n\nline one\nline two\nNOTE B\n")
        code, out, _ = self.invoke("comments", self.path, "--store", self.store)
        self.assertEqual(code, 0)
        rows = [line.split() for line in out.splitlines()]
        self.assertEqual([r[1] for r in rows], ["L2-3", "L7"])
        pairs = os.path.join(self.tmp.name, "pairs.json")
        with open(pairs, "w", encoding="utf-8") as handle:
            json.dump({rows[1][0]: "folded B"}, handle)
        code, _, _ = self.invoke(
            "resolve",
            self.path,
            "--store",
            self.store,
            "--drop",
            rows[0][0],
            "--pairs",
            pairs,
        )
        self.assertEqual(code, 0)
        with open(self.path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "# Spec\n\nline one\nline two\nfolded B\n")

    def test_resolve_pairs_keeps_the_blank_line_before_a_heading(self):
        base = "# Spec\n\nline one\n\n## Next\n\nline two\n"
        self.write(base)
        self.invoke("snapshot", self.path, "--store", self.store)
        self.write("# Spec\n\nline one\n\nNOTE\n\n## Next\n\nline two\n")
        _, out, _ = self.invoke("comments", self.path, "--store", self.store)
        pairs = os.path.join(self.tmp.name, "pairs.json")
        with open(pairs, "w", encoding="utf-8") as handle:
            json.dump({out.split()[0]: "folded"}, handle)
        code, _, _ = self.invoke(
            "resolve", self.path, "--store", self.store, "--pairs", pairs
        )
        self.assertEqual(code, 0)
        with open(self.path, encoding="utf-8") as handle:
            self.assertEqual(
                handle.read(),
                "# Spec\n\nline one\n\nfolded\n\n## Next\n\nline two\n",
            )

    def test_resolve_pairs_keeps_the_blank_line_above_the_comment(self):
        self.write("# Spec\n\nline one\n")
        self.invoke("snapshot", self.path, "--store", self.store)
        self.write("# Spec\n\nline one\n\nNOTE\n")
        _, out, _ = self.invoke("comments", self.path, "--store", self.store)
        pairs = os.path.join(self.tmp.name, "pairs.json")
        with open(pairs, "w", encoding="utf-8") as handle:
            json.dump({out.split()[0]: "folded"}, handle)
        code, _, _ = self.invoke(
            "resolve", self.path, "--store", self.store, "--pairs", pairs
        )
        self.assertEqual(code, 0)
        with open(self.path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "# Spec\n\nline one\n\nfolded\n")

    def test_comments_preview_skips_blank_lines_and_ids_stay_unique(self):
        self.invoke("snapshot", self.path, "--store", self.store)
        self.write("# Spec\n\nSAME\n\nline one\nline two\nSAME\n")
        _, out, _ = self.invoke("comments", self.path, "--store", self.store)
        self.assertIn("SAME", out.splitlines()[0])
        ids = [line.split()[0] for line in out.splitlines()]
        self.assertEqual(len(set(ids)), 2)

    def test_comments_with_nothing_new_and_no_snapshot(self):
        code, _, err = self.invoke("comments", self.path, "--store", self.store)
        self.assertEqual((code, "no snapshot" in err), (2, True))
        self.invoke("snapshot", self.path, "--store", self.store)
        code, out, _ = self.invoke("comments", self.path, "--store", self.store)
        self.assertEqual(code, 0)
        self.assertIn("no comments", out)

    def test_resolve_refuses_to_drop_an_edit_of_a_spec_line(self):
        self.invoke("snapshot", self.path, "--store", self.store)
        self.write("# Spec\n\nline one (why?)\nline two\n")
        _, out, _ = self.invoke("comments", self.path, "--store", self.store)
        self.assertIn("[edit]", out)
        ident = out.split()[0]
        code, _, err = self.invoke(
            "resolve", self.path, "--store", self.store, "--drop", ident
        )
        self.assertEqual(code, 2)
        self.assertIn("edit existing spec lines", err)
        pairs = os.path.join(self.tmp.name, "empty.json")
        with open(pairs, "w", encoding="utf-8") as handle:
            json.dump({ident: ""}, handle)
        code, _, _ = self.invoke(
            "resolve", self.path, "--store", self.store, "--pairs", pairs
        )
        self.assertEqual(code, 2)

    def test_resolve_needs_a_target(self):
        self.invoke("snapshot", self.path, "--store", self.store)
        code, _, _ = self.invoke("resolve", self.path, "--store", self.store)
        self.assertEqual(code, 2)

    def test_resolve_refuses_an_unknown_id(self):
        self.invoke("snapshot", self.path, "--store", self.store)
        code, _, err = self.invoke(
            "resolve", self.path, "--store", self.store, "--drop", "c000000"
        )
        self.assertEqual(code, 2)
        self.assertIn("no comment c000000", err)

    def test_diff_unchanged_is_one_line(self):
        self.invoke("snapshot", self.path, "--store", self.store)
        code, out, _ = self.invoke("diff", self.path, "--store", self.store)
        self.assertEqual(code, 0)
        self.assertEqual(
            out, f"spec-markers | {self.path}: unchanged since the snapshot\n"
        )

    def test_diff_prints_only_the_operator_edit(self):
        self.invoke("snapshot", self.path, "--store", self.store)
        self.write("# Spec\n\nline one\nline 2, edited\n")
        code, out, _ = self.invoke("diff", self.path, "--store", self.store)
        self.assertEqual(code, 0)
        changed = [
            line
            for line in out.splitlines()
            if line[:1] in "+-" and not line.startswith(("+++", "---"))
        ]
        self.assertEqual(changed, ["-line two", "+line 2, edited"])

    def test_diff_never_advances_the_snapshot(self):
        self.invoke("snapshot", self.path, "--store", self.store)
        self.write("# Spec\n\nchanged\n")
        self.invoke("diff", self.path, "--store", self.store)
        _, out, _ = self.invoke("diff", self.path, "--store", self.store)
        self.assertIn("+changed", out)

    def test_diff_without_a_snapshot_exits_two_naming_the_fix(self):
        code, out, err = self.invoke("diff", self.path, "--store", self.store)
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("spec_markers.py snapshot", err)
        self.assertIn(f"--store {self.store}", err)

    def test_the_default_store_is_the_specs_own_directory(self):
        # Beside the spec, so it survives a park that clears the scratchpad.
        code, out, _ = self.invoke("snapshot", self.path)
        self.assertEqual(code, 0)
        target = os.path.join(self.tmp.name, "2494-spec.md.snapshot")
        self.assertEqual(out, f"spec-markers | snapshot {target}\n")
        self.write("# Spec\n\nline one\nline 2, edited\n")
        code, out, _ = self.invoke("diff", self.path)
        self.assertEqual(code, 0)
        self.assertIn("+line 2, edited", out)

    def test_a_relative_spec_defaults_beside_itself(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.tmp.name)
        code, _, _ = self.invoke("snapshot", "2494-spec.md")
        self.assertEqual(code, 0)
        self.assertTrue(
            os.path.exists(os.path.join(self.tmp.name, "2494-spec.md.snapshot"))
        )

    def test_inside_a_worktree_the_default_store_is_its_scratch(self):
        # A linked worktree's `.git` is a file; the snapshot goes to the
        # git-ignored scratch, which a park keeps, not the session scratchpad.
        with open(os.path.join(self.tmp.name, ".git"), "w", encoding="utf-8"):
            pass
        code, out, _ = self.invoke("snapshot", self.path)
        self.assertEqual(code, 0)
        scratch = os.path.join(self.tmp.name, ".claude", "scratch")
        target = os.path.join(scratch, "2494-spec.md.snapshot")
        self.assertEqual(out, f"spec-markers | snapshot {target}\n")
        self.write("# Spec\n\nedited\n")
        code, out, _ = self.invoke("diff", self.path)
        self.assertEqual(code, 0)
        self.assertIn("+edited", out)
        self.assertTrue(os.path.exists(os.path.join(scratch, "2494-spec.md.rounds")))

    def test_a_legacy_snapshot_beside_the_spec_is_still_read(self):
        # An in-flight session snapshotted under the old default; its resume
        # must keep that diff base rather than exit on a missing snapshot.
        self.invoke("snapshot", self.path)
        os.mkdir(os.path.join(self.tmp.name, ".git"))
        self.write("# Spec\n\nedited\n")
        code, out, _ = self.invoke("diff", self.path)
        self.assertEqual(code, 0)
        self.assertIn("+edited", out)

    def test_a_missing_default_snapshot_names_no_store(self):
        code, _, err = self.invoke("diff", self.path)
        self.assertEqual(code, 2)
        self.assertIn(f"snapshot {self.path}` after", err)

    def test_missing_final_newline_keeps_lines_apart(self):
        patch = sm.diff_text("a\nb", "a\nc\n", "f")
        lines = patch.splitlines()
        self.assertIn("-b", lines)
        self.assertIn("+c", lines)
        self.assertIn("\\ No newline at end of file", lines)
        self.assertTrue(patch.endswith("\n"))

    def test_diff_of_an_unreadable_spec_exits_two(self):
        self.invoke("snapshot", self.path, "--store", self.store)
        os.remove(self.path)
        code, out, err = self.invoke("diff", self.path, "--store", self.store)
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertNotIn("no snapshot", err)

    def test_non_utf8_spec_exits_two(self):
        self.invoke("snapshot", self.path, "--store", self.store)
        with open(self.path, "wb") as handle:
            handle.write(b"\xff\xfe bad bytes\n")
        code, _, _ = self.invoke("diff", self.path, "--store", self.store)
        self.assertEqual(code, 2)

    def test_snapshot_of_a_missing_spec_exits_two(self):
        missing = os.path.join(self.tmp.name, "missing.md")
        code, _, _ = self.invoke("snapshot", missing, "--store", self.store)
        self.assertEqual(code, 2)


class LimitTests(unittest.TestCase):
    """The four knobs: the dev config's value, then the manifest default."""

    def test_the_committed_manifest_carries_every_knob(self):
        limits, notes = sm.resolve_limits()
        self.assertEqual(notes, [])
        self.assertEqual(
            limits,
            {
                "spec.max_lines": 400,
                "spec.max_open_items": 8,
                "spec.max_ticks": 20,
                "spec.max_rounds": 8,
            },
        )

    def test_the_file_overrides_the_manifest(self):
        dev_config_fixture.use(
            self,
            {
                "spec.max_lines": 7,
                "spec.max_open_items": 2,
                "spec.max_ticks": 3,
                "spec.max_rounds": 1,
            },
        )
        limits, notes = sm.resolve_limits()
        self.assertEqual(list(limits.values()), [7, 2, 3, 1])
        self.assertEqual(notes, [])

    def test_a_bad_value_falls_back_with_a_note(self):
        for raw in (0, -2, "five", 2.5):
            dev_config_fixture.use(self, {"spec.max_rounds": raw})
            limits, notes = sm.resolve_limits()
            self.assertEqual(limits["spec.max_rounds"], 8, raw)
            self.assertEqual(len(notes), 1)
            self.assertIn("spec.max_rounds", notes[0])

    def test_an_unreadable_file_resolves_nothing_with_one_note(self):
        dev_config_fixture.use(self).write_text("[spec\n", encoding="utf-8")
        limits, notes = sm.resolve_limits()
        self.assertEqual(set(limits.values()), {None})
        self.assertEqual(len(notes), 1)
        self.assertIn("no limit applies", notes[0])

    def test_report_marks_at_and_over(self):
        limits = {
            "spec.max_lines": 400,
            "spec.max_open_items": 8,
            "spec.max_ticks": 20,
            "spec.max_rounds": 5,
        }
        counts = {"lines": 540, "open": 8, "ticks": 21, "rounds": 5}
        report, tripped = sm.size_report(counts, limits)
        self.assertEqual(
            report, "lines 540/400 OVER, open 8/8 AT, ticks 21/20 OVER, rounds 5/5 AT"
        )
        # The caps are failures, never a break-down.
        self.assertEqual(tripped, ["spec.max_lines", "spec.max_rounds"])

    def test_report_without_a_limit_trips_nothing(self):
        report, tripped = sm.size_report(
            {"lines": 9, "open": 0, "ticks": 0, "rounds": 0},
            {"spec.max_open_items": 1},
        )
        self.assertEqual(report, "lines 9/?, open 0/1, ticks 0/?, rounds 0/?")
        self.assertEqual(tripped, [])

    def test_open_counts_inline_markers_only(self):
        # CLEAR indexes three markers and carries three inline; a fenced one
        # is not open.
        text = CLEAR + "\n```\nNEEDS-CONFIRM fenced\n```\n"
        self.assertEqual(sm.open_markers(text), 3)
        self.assertEqual(sm.open_markers(INDEX_ONLY), 0)


class ReportTests(unittest.TestCase):
    """The counts on the check's line, and the break-down notice."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "spec.md")
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(CLEAR)

    def invoke(self, *argv: str, config=None) -> tuple[int, str, str]:
        dev_config_fixture.use(self, config)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = sm.run(["spec_markers.py", *argv])
        return code, out.getvalue(), err.getvalue()

    def test_the_lines_count_trips_its_knob(self):
        lines = len(CLEAR.splitlines())
        code, out, _ = self.invoke(self.path, config={"spec.max_lines": lines})
        self.assertEqual(code, 0)
        self.assertEqual(
            out.splitlines()[-1], "spec-markers | BREAK-DOWN DUE: spec.max_lines"
        )

    def test_open_markers_at_the_cap_pass_and_over_it_fail(self):
        # CLEAR carries three inline markers.
        code, out, _ = self.invoke(self.path, config={"spec.max_open_items": 3})
        self.assertEqual(code, 0)
        self.assertIn("open 3/3 AT", out)
        self.assertNotIn("BREAK-DOWN DUE", out)
        code, out, _ = self.invoke(self.path, config={"spec.max_open_items": 2})
        self.assertEqual(code, 1)
        self.assertIn("3 open marker(s), over the cap of 2 (spec.max_open_items)", out)

    def test_rounds_trip_from_the_counter_file(self):
        with open(self.path + ".rounds", "w", encoding="utf-8") as handle:
            handle.write("a\nb\n")
        code, out, _ = self.invoke(self.path, config={"spec.max_rounds": 2})
        self.assertEqual(code, 0)
        self.assertIn("rounds 2/2 AT", out)
        self.assertIn("BREAK-DOWN DUE: spec.max_rounds", out)

    def test_quiet_still_prints_a_due_break_down(self):
        code, out, _ = self.invoke("--quiet", self.path, config={"spec.max_lines": 1})
        self.assertEqual(code, 0)
        self.assertEqual(len(out.splitlines()), 2)
        self.assertIn("OVER", out)

    def test_over_never_changes_a_failing_exit(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(INDEX_ONLY)
        code, out, _ = self.invoke(self.path, config={"spec.max_lines": 1})
        self.assertEqual(code, 1)
        self.assertIn("BREAK-DOWN DUE: spec.max_lines", out)

    def test_a_bad_value_is_noted_on_stderr(self):
        code, out, err = self.invoke(self.path, config={"spec.max_lines": "x"})
        self.assertEqual(code, 0)
        self.assertIn("spec.max_lines is 'x'", err)
        self.assertIn("/400", out)


def boxes(ticked: int, unticked: int) -> str:
    """A marker-free spec carrying ``ticked`` and ``unticked`` task boxes."""
    rows = ["- [x] decided"] * ticked + ["- [ ] to tick"] * unticked
    return "# Spec\n\n## 1. Types\n\n" + "\n".join(rows) + "\n"


#: A section asking a question and offering boxes in one round, beside a
#: section whose boxes stand alone and one whose box is ticked.
BOXED_MARKER = """# Spec

## Open items

- §1 Types — NEEDS-CONFIRM the key shape
- [ ] an index line is never counted

## 1. Types

The key is a pair. NEEDS-CONFIRM the key shape

- [ ] the pair is ordered
- [x] the pair is copied
- [ ] the pair is hashed

## 2. Methods

- [ ] `get` returns a copy
"""


class TickTests(unittest.TestCase):
    """The tick count, its cap, and a box under an open marker."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "spec.md")

    def invoke(self, text: str, config=None) -> tuple[int, str]:
        dev_config_fixture.use(self, config)
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(text)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = sm.run(["spec_markers.py", self.path])
        return code, out.getvalue()

    def test_only_unticked_boxes_count(self):
        # A box glued to its text is no GFM task item.
        text = boxes(2, 3) + "- [X] upper-case\n* [ ] star\n1. [ ] numbered\n"
        text += "- [ ]glued\n- [ ]\n"
        self.assertEqual(len(sm.unticked_boxes(text)), 6)

    def test_fenced_and_indexed_boxes_do_not_count(self):
        fenced = boxes(0, 1) + "\n```\n- [ ] an example\n```\n"
        self.assertEqual(sm.unticked_boxes(fenced), [5])
        # The index's box (line 6) is skipped; three boxes outside it count.
        self.assertEqual(sm.unticked_boxes(BOXED_MARKER), [12, 14, 18])

    def test_twenty_one_unticked_boxes_fail_and_one_ticked_passes(self):
        code, out = self.invoke(boxes(0, 21))
        self.assertEqual(code, 1, out)
        self.assertIn("21 unticked box(es), over the cap of 20 (spec.max_ticks)", out)
        self.assertIn("ticks 21/20 OVER", out)
        code, out = self.invoke(boxes(1, 20))
        self.assertEqual(code, 0, out)
        self.assertIn("ticks 20/20 AT", out)
        self.assertNotIn("BREAK-DOWN DUE", out)

    def test_the_dev_config_sets_the_tick_cap(self):
        code, out = self.invoke(boxes(0, 3), config={"spec.max_ticks": 2})
        self.assertEqual(code, 1)
        self.assertIn("over the cap of 2", out)

    def test_a_box_under_an_open_marker_fails(self):
        code, out = self.invoke(BOXED_MARKER)
        self.assertEqual(code, 1, out)
        self.assertIn(
            "line 8: section '1. Types' holds an open marker and unticked "
            "box(es) at line(s) 12, 14",
            out,
        )
        # The section with no marker is not named.
        self.assertNotIn("2. Methods", out)

    def test_answering_the_marker_clears_its_section(self):
        answered = BOXED_MARKER.replace(" NEEDS-CONFIRM the key shape", "")
        self.assertEqual(sm.boxed_markers(answered), [])

    def test_the_preamble_is_a_section_too(self):
        text = "Pick one. NEEDS-FEEDBACK which\n- [ ] this\n"
        self.assertEqual(len(sm.boxed_markers(text)), 1)
        self.assertIn("the preamble", sm.boxed_markers(text)[0])

    def test_task_boxes_never_share_a_round_with_spec_boxes(self):
        for heading in ("Tasks this session will file", "Tasks this spec will file"):
            text = f"## Queries\n- [ ] one\n\n## {heading}\n- [ ] file it\n"
            failures = sm.mixed_round(text)
            self.assertEqual(len(failures), 1, heading)
            self.assertIn("line(s) 5 share a round", failures[0])

    def test_boxes_under_a_task_sub_heading_count_as_task_boxes(self):
        text = (
            "## Queries\n- [ ] one\n\n## Tasks this session will file\n"
            "### Task A\n- [ ] file it\n"
        )
        self.assertEqual(len(sm.mixed_round(text)), 1)
        done = text.replace("- [ ] one", "- [x] one")
        self.assertEqual(sm.mixed_round(done), [])

    def test_a_numbered_task_heading_is_still_found(self):
        for heading in (
            "7. Tasks this session will file",
            "§7 Tasks this session will file",
        ):
            text = f"## Queries\n- [ ] one\n\n## {heading}\n- [ ] file it\n"
            self.assertEqual(len(sm.mixed_round(text)), 1, heading)

    def test_the_task_round_alone_is_clear(self):
        text = "## Queries\n- [x] one\n\n## Tasks this session will file\n- [ ] a\n"
        self.assertEqual(sm.mixed_round(text), [])

    def test_a_spec_round_without_task_boxes_is_clear(self):
        text = "## Queries\n- [ ] one\n\n## Tasks this session will file\n- [x] a\n"
        self.assertEqual(sm.mixed_round(text), [])

    def test_fold_never_writes_an_over_cap_spec(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(boxes(0, 21))
        writes: list[str] = []
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = sm.run_fold(
                [self.path, "--store", self.tmp.name, "--issue", "ENG-1"],
                lambda identifier, spec: writes.append(identifier) or "written",
            )
        self.assertEqual(code, 1)
        self.assertEqual(writes, [])
        self.assertIn("ENG-1 NOT replaced", out.getvalue())


class RoundTests(unittest.TestCase):
    """One round per distinct operator edit, kept beside the snapshot."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "2571-spec.md")
        self.store = os.path.join(self.tmp.name, "store")
        self.counter = os.path.join(self.store, "2571-spec.md.rounds")
        self.write("# Spec\n\nline one\n")
        self.invoke("snapshot", self.path, "--store", self.store)

    def write(self, text: str) -> None:
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def invoke(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = sm.run(["spec_markers.py", *argv])
        return code, out.getvalue()

    def rounds(self) -> int:
        return len(sm.recorded_rounds(self.counter))

    def test_a_missing_counter_is_zero_rounds(self):
        self.assertFalse(os.path.exists(self.counter))
        _, out = self.invoke(self.path, "--store", self.store)
        self.assertIn("rounds 0/8", out)

    def test_an_unchanged_diff_records_nothing(self):
        self.invoke("diff", self.path, "--store", self.store)
        self.assertFalse(os.path.exists(self.counter))

    def test_the_same_edit_counts_once(self):
        self.write("# Spec\n\nline one, edited\n")
        self.invoke("diff", self.path, "--store", self.store)
        self.invoke("diff", self.path, "--store", self.store)
        self.assertEqual(self.rounds(), 1)

    def test_each_distinct_edit_is_a_round(self):
        self.write("# Spec\n\nedit one\n")
        self.invoke("diff", self.path, "--store", self.store)
        self.invoke("snapshot", self.path, "--store", self.store)
        self.write("# Spec\n\nedit two\n")
        self.invoke("diff", self.path, "--store", self.store)
        self.assertEqual(self.rounds(), 2)
        _, out = self.invoke(self.path, "--store", self.store)
        self.assertIn("rounds 2/8", out)

    def test_reset_restarts_the_count(self):
        self.write("# Spec\n\nedited\n")
        self.invoke("diff", self.path, "--store", self.store)
        code, out = self.invoke("reset-rounds", self.path, "--store", self.store)
        self.assertEqual(code, 0)
        self.assertIn("rounds reset to 0", out)
        self.assertEqual(self.rounds(), 0)
        # Resetting with no counter is not an error: the count is already 0.
        code, out = self.invoke("reset-rounds", self.path, "--store", self.store)
        self.assertEqual(code, 0)
        self.assertIn("rounds already 0", out)

    def test_reset_before_any_counted_round_is_benign(self):
        # An outline folded but never diffed with edits has a snapshot and no
        # counter (setUp's state): the reset says the count is already zero.
        code, out = self.invoke("reset-rounds", self.path, "--store", self.store)
        self.assertEqual(code, 0)
        self.assertIn("rounds already 0 (nothing to reset)", out)

    def test_reset_with_no_snapshot_names_the_store(self):
        # Neither file: a mistyped spec or store, so the store is named.
        other = os.path.join(self.tmp.name, "other")
        code, out = self.invoke("reset-rounds", self.path, "--store", other)
        self.assertEqual(code, 0)
        self.assertIn(f"no snapshot or counter in {other}", out)

    def test_the_default_counter_sits_beside_the_spec(self):
        self.invoke("snapshot", self.path)
        self.write("# Spec\n\nedited\n")
        self.invoke("diff", self.path)
        self.assertTrue(os.path.exists(self.path + ".rounds"))


class StripTests(unittest.TestCase):
    def test_an_inline_line_strips_its_marker_and_drops_its_entry(self):
        text, stripped, dropped = sm.strip_answered(CLEAR, [15])
        self.assertEqual((stripped, dropped), (1, 1))
        self.assertIn("\nfair = FX × basis, with basis from the venue mid.\n", text)
        self.assertNotIn("§2 Pricing", text)
        self.assertEqual(sm.check(text), (2, []))

    def test_an_entry_line_names_the_same_pair(self):
        text, _, _ = sm.strip_answered(CLEAR, [7])
        self.assertIn("drop the stale-quote tier entirely.\n", text)
        self.assertNotIn("- NEEDS-CONFIRM drop", text)
        self.assertEqual(sm.check(text), (2, []))

    def test_the_fenced_example_is_never_a_marker(self):
        with self.assertRaises(sm.FoldError):
            sm.strip_answered(CLEAR, [26])

    def test_a_line_with_no_marker_is_refused(self):
        with self.assertRaises(sm.FoldError):
            sm.strip_answered(CLEAR, [11])

    def test_every_answer_clears_the_index_check(self):
        text, stripped, dropped = sm.strip_answered(CLEAR, [15, 19, 23])
        self.assertEqual((stripped, dropped), (3, 3))
        self.assertEqual(sm.check(text), (0, []))
        self.assertNotIn("NEEDS-", text.split("```")[0])

    def test_token_forms(self):
        cases = {
            "- NEEDS-CONFIRM: ship AUD": "- ship AUD",
            "Ship AUD first. NEEDS-CONFIRM": "Ship AUD first.",
            "Ship `NEEDS-FEEDBACK` which venue?": "Ship which venue?",
            "**NEEDS-CONFIRM** ship AUD": "ship AUD",
        }
        for line, want in cases.items():
            kind = "NEEDS-FEEDBACK" if "FEEDBACK" in line else "NEEDS-CONFIRM"
            self.assertEqual(sm.strip_token(line, kind), want, line)

    def test_only_the_seam_loses_spaces(self):
        """Table padding, a code span's spaces and a hard break survive."""
        cases = {
            "| a  | NEEDS-CONFIRM b |": "| a  | b |",
            "Keep `x  y` here. NEEDS-CONFIRM": "Keep `x  y` here.",
            "NEEDS-CONFIRM: break here  ": "break here  ",
        }
        for line, want in cases.items():
            self.assertEqual(sm.strip_token(line, "NEEDS-CONFIRM"), want, line)


class FoldTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "2748-spec.md")
        self.store = os.path.join(self.tmp.name, "scratch")
        self.writes: list[tuple[str, str]] = []
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(CLEAR)

    def writer(self, identifier: str, spec: str) -> str:
        self.writes.append((identifier, spec))
        return f"SPEC replaced in {identifier}"

    def fold(self, *argv: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = sm.run_fold([self.path, "--store", self.store, *argv], self.writer)
        return code, out.getvalue() + err.getvalue()

    def read(self, path: str) -> str:
        with open(path, encoding="utf-8") as handle:
            return handle.read()

    def test_one_call_strips_checks_snapshots_and_replaces(self):
        code, out = self.fold("--answered", "15", "--issue", "ENG-1")
        self.assertEqual(code, 0, out)
        spec = self.read(self.path)
        self.assertNotIn("NEEDS-CONFIRM: fair", spec)
        snapshot = os.path.join(self.store, "2748-spec.md.snapshot")
        self.assertEqual(self.read(snapshot), spec)
        self.assertEqual(self.writes, [("ENG-1", spec)])
        self.assertIn("1 marker(s) stripped, 1 index entry dropped", out)
        self.assertIn("2 open item(s); index and inline agree", out)
        self.assertIn("SPEC replaced in ENG-1", out)

    def test_a_failed_check_neither_snapshots_nor_replaces(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(UNLISTED)
        code, out = self.fold("--issue", "ENG-1")
        self.assertEqual(code, 1)
        self.assertEqual(self.writes, [])
        self.assertIn("ENG-1 NOT replaced", out)
        self.assertIn("snapshot NOT taken", out)
        self.assertFalse(
            os.path.exists(os.path.join(self.store, "2748-spec.md.snapshot"))
        )

    def test_a_failed_check_with_no_issue_keeps_the_old_snapshot(self):
        snapshot = os.path.join(self.store, "2748-spec.md.snapshot")
        os.makedirs(self.store)
        with open(snapshot, "w", encoding="utf-8") as handle:
            handle.write("old\n")
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(UNLISTED)
        code, _ = self.fold()
        self.assertEqual(code, 1)
        self.assertEqual(self.read(snapshot), "old\n")

    def test_a_bad_line_writes_nothing(self):
        code, out = self.fold("--answered", "11", "--issue", "ENG-1")
        self.assertEqual(code, 2)
        self.assertIn("line 11 holds no paired NEEDS- marker", out)
        self.assertEqual(self.read(self.path), CLEAR)
        self.assertFalse(os.path.exists(self.store))
        self.assertEqual(self.writes, [])

    def test_no_issue_is_strip_check_and_snapshot(self):
        code, _ = self.fold("--answered", "19")
        self.assertEqual(code, 0)
        self.assertEqual(self.writes, [])

    def test_a_failed_write_exits_two_with_the_snapshot_kept(self):
        def broken(identifier: str, spec: str) -> str:
            raise RuntimeError("network down")

        self.writer = broken
        code, out = self.fold("--issue", "ENG-1")
        self.assertEqual(code, 2)
        self.assertIn("RuntimeError: network down", out)

    def test_run_routes_the_subcommand(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = sm.run(["spec_markers.py", "fold", self.path, "--store", self.store])
        self.assertEqual(code, 0)
        self.assertIn("0 marker(s) stripped", out.getvalue())


if __name__ == "__main__":
    unittest.main()
