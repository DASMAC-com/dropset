#!/usr/bin/env python3
"""Unit tests for ``planning_doc.py`` (stdlib ``unittest``; no pytest).

The property that matters is the one the tool exists for: a scoped read must
print **only** the requested sections, never the whole document. A
`get_document` was one measured session's largest single main-loop result at
≈7.9k, consumed for four short passages.
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import planning_doc as pd
from tests import dev_config_fixture

DOC = "\n".join(
    [
        "# Board schema",
        "",
        "read this first",
        "",
        "# Metrics state",
        "",
        "| unit | last | findings |",
        "| ---- | ---- | -------- |",
        "| seam | 09-01 | 8 |",
        "",
        "# Standing decisions",
        "",
        "never hardcode slot duration",
        "",
        "## Program and timing",
        "",
        "the no-level-price-bound rule is ratified",
    ]
)

ENV = {"DROPSET_LINEAR_API_KEY": "k"}


class _Stubbed(unittest.TestCase):
    def setUp(self):
        self._post = mock.patch.object(
            pd.linear_api,
            "post",
            return_value={"document": {"title": "Planning", "content": DOC}},
        )
        self._post.start()
        self.addCleanup(self._post.stop)

    def _run(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, ENV, clear=True):
            with redirect_stdout(out), redirect_stderr(err):
                code = pd.run(["planning_doc.py", *args])
        return code, out.getvalue(), err.getvalue()


class ScopedReads(_Stubbed):
    def test_headings_prints_the_map_and_no_content(self):
        code, out, err = self._run("--headings")
        self.assertEqual(code, 0)
        self.assertIn("Metrics state", out)
        # The map is not the document: body prose must not come along.
        self.assertNotIn("never hardcode slot duration", out)
        # The accounting line goes to stderr, so stdout stays consumable.
        self.assertIn("Planning", err)
        self.assertIn("heading(s)", err)

    def test_headings_print_each_section_s_size_in_bytes(self):
        code, out, err = self._run("--headings")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        # `# Board schema` runs to `# Metrics state`: four lines, each with
        # its newline — 15 + 1 + 16 + 1 bytes.
        self.assertEqual(lines[0], "1:Board schema | 33 B")
        # A parent's size takes in its subsection.
        decisions = next(line for line in lines if "Standing decisions" in line)
        program = next(line for line in lines if "Program and timing" in line)
        sizes = [int(line.split(" | ")[1].split()[0]) for line in (decisions, program)]
        self.assertGreater(sizes[0], sizes[1])
        self.assertNotIn("OVER", out)
        self.assertIn("0 section(s) over their limit", err)

    def test_a_section_past_the_knob_is_marked_over_never_refused(self):
        dev_config_fixture.use(
            self, {**dev_config_fixture.LINEAR, pd.SECTION_BOUND_KEY: 40}
        )
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, ENV, clear=True):
            with redirect_stdout(out), redirect_stderr(err):
                code = pd.run(["planning_doc.py", "--headings"])
        self.assertEqual(code, 0)
        over = [line for line in out.getvalue().splitlines() if "OVER 40" in line]
        self.assertEqual(
            [line.split(" | ")[0] for line in over],
            [
                "5:Metrics state",
                "11:Standing decisions",
                "15:  Program and timing",
            ],
        )
        self.assertIn("3 section(s) over their limit", err.getvalue())

    def test_a_bad_knob_falls_back_to_the_default_with_a_note(self):
        for raw in ("lots", 0, -5, 1.5, True):
            bound, note = pd.section_bound(raw)
            self.assertEqual(bound, pd.SECTION_BOUND_DEFAULT)
            self.assertIn(pd.SECTION_BOUND_KEY, note)
        # Unset in the fixture: the manifest default.
        self.assertEqual(pd.section_bound(), (pd.SECTION_BOUND_DEFAULT, None))

    def test_an_unreadable_config_falls_back_with_a_note(self):
        # A bool is no valid knob, so the whole file fails validation.
        dev_config_fixture.use(self, {pd.SECTION_BOUND_KEY: True})
        bound, note = pd.section_bound()
        self.assertEqual(bound, pd.SECTION_BOUND_DEFAULT)
        self.assertIn(pd.SECTION_BOUND_KEY, note)

    def test_the_whole_document_past_its_bound_is_marked_over_never_refused(self):
        dev_config_fixture.use(
            self, {**dev_config_fixture.LINEAR, pd.TOTAL_BOUND_KEY: 40}
        )
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, ENV, clear=True):
            with redirect_stdout(out), redirect_stderr(err):
                code = pd.run(["planning_doc.py", "--headings"])
        self.assertEqual(code, 0)
        self.assertRegex(err.getvalue(), r" B OVER 40;")

    def test_the_whole_document_under_its_bound_is_not_marked(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, ENV, clear=True):
            with redirect_stdout(out), redirect_stderr(err):
                pd.run(["planning_doc.py", "--headings"])
        self.assertNotIn(f"OVER {pd.TOTAL_BOUND_DEFAULT}", err.getvalue())

    def test_a_bad_total_knob_falls_back_to_the_default_with_a_note(self):
        for raw in ("lots", 0, -5, 1.5, True):
            bound, note = pd.total_bound(raw)
            self.assertEqual(bound, pd.TOTAL_BOUND_DEFAULT)
            self.assertIn(pd.TOTAL_BOUND_KEY, note)
        self.assertEqual(pd.total_bound(), (pd.TOTAL_BOUND_DEFAULT, None))

    def test_the_manifest_rows_carry_the_committed_defaults(self):
        manifest = Path(pd.__file__).resolve().parents[1] / ("config/dev.manifest.json")
        rows = json.loads(manifest.read_text(encoding="utf-8"))["rows"]
        row = next(r for r in rows if r["key"] == pd.TOTAL_BOUND_KEY)
        self.assertEqual(row["default"], pd.TOTAL_BOUND_DEFAULT)

    def test_the_manifest_row_carries_the_committed_default(self):
        manifest = Path(pd.__file__).resolve().parents[1] / ("config/dev.manifest.json")
        rows = json.loads(manifest.read_text(encoding="utf-8"))["rows"]
        row = next(r for r in rows if r["key"] == pd.SECTION_BOUND_KEY)
        self.assertEqual(row["default"], pd.SECTION_BOUND_DEFAULT)

    def test_a_section_returns_only_that_section(self):
        """The measured case: four short passages wanted out of a document
        covering the board schema, four tracks, feeds detail and more."""
        code, out, _ = self._run("--section", "Metrics state")
        self.assertEqual(code, 0)
        self.assertIn("| seam | 09-01 | 8 |", out)
        self.assertNotIn("read this first", out)
        self.assertNotIn("never hardcode", out)

    def test_a_section_carries_its_subsections(self):
        _, out, _ = self._run("--section", "Standing decisions")
        self.assertIn("Program and timing", out)
        self.assertIn("no-level-price-bound", out)

    def test_grep_returns_matching_lines_only(self):
        _, out, _ = self._run("--grep", "slot duration")
        self.assertIn("never hardcode slot duration", out)
        self.assertNotIn("Board schema", out)

    def test_sections_takes_every_match(self):
        _, out, _ = self._run("--sections", "^(Metrics state|Board schema)$")
        self.assertIn("read this first", out)
        self.assertIn("| seam | 09-01 | 8 |", out)
        self.assertNotIn("never hardcode", out)

    def test_within_scopes_grep_to_the_named_sections(self):
        """The plan agent bootstrap's bounded read, with `Standing decisions`
        standing in for the notes sections: matches inside the scoped
        sections only, never one elsewhere in the body."""
        code, out, err = self._run(
            "--grep", "seam|slot|rule", "--within", "^Standing decisions$"
        )
        self.assertEqual(code, 0)
        self.assertIn("never hardcode slot duration", out)
        # The nested subsection rides with its parent block.
        self.assertIn("no-level-price-bound rule", out)
        # A match outside the scoped sections stays out.
        self.assertNotIn("| seam |", out)
        self.assertIn("1 section(s)", err)

    def test_within_without_grep_is_refused(self):
        with mock.patch.dict(os.environ, ENV, clear=True):
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    pd.run(["planning_doc.py", "--headings", "--within", "Audit"])

    def test_window_and_full_line_without_grep_are_refused(self):
        for flags in (["--window", "50"], ["--full-line"]):
            with self.subTest(flags=flags):
                with mock.patch.dict(os.environ, ENV, clear=True):
                    with redirect_stderr(io.StringIO()):
                        with self.assertRaises(SystemExit):
                            pd.run(["planning_doc.py", "--headings", *flags])

    def test_an_unknown_section_is_a_clean_error_naming_the_map(self):
        with mock.patch.dict(os.environ, ENV, clear=True):
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(pd.read_result.ReadResultError) as ctx:
                    pd.run(["planning_doc.py", "--section", "Nope"])
        self.assertIn("--headings", str(ctx.exception))


# The measured shape: a notes section written as one kilobyte-long line per
# paragraph, where a grep for one issue number wants a sentence of it.
_FILLER = "the scheduler dispatched the wave and noted the rebase order. " * 20
LONG_DOC = "\n".join(
    [
        "# In-session notes",
        "",
        _FILLER + "ENG-2606 waits on the seam fix. " + _FILLER,
        "",
        "short line naming ENG-2606",
    ]
)


class GrepWindow(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(
            pd.linear_api,
            "post",
            return_value={"document": {"title": "Planning", "content": LONG_DOC}},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, ENV, clear=True):
            with redirect_stdout(out), redirect_stderr(err):
                pd.run(["planning_doc.py", *args])
        return out.getvalue(), err.getvalue()

    def test_a_long_line_is_clipped_around_its_match(self):
        out, err = self._run("--grep", "2606")
        long_line, separator, short_line = out.splitlines()
        self.assertEqual(separator, "--")
        self.assertIn("ENG-2606 waits on the seam fix.", long_line)
        self.assertTrue(long_line.startswith("3:…"))
        self.assertTrue(long_line.endswith("…"))
        # Around 300 characters, plus the line number and two ellipses.
        self.assertLess(len(long_line), pd.GREP_WINDOW + 20)
        # A line inside the window is printed whole.
        self.assertEqual(short_line, "5:short line naming ENG-2606")
        self.assertIn("1 long line(s) clipped", err)

    def test_window_resizes_the_clip(self):
        out, _ = self._run("--grep", "2606", "--window", "40")
        long_line = out.splitlines()[0]
        self.assertIn("ENG-2606", long_line)
        self.assertLess(len(long_line), 60)

    def test_full_line_prints_the_line_whole(self):
        out, err = self._run("--grep", "2606", "--full-line")
        self.assertIn(_FILLER + "ENG-2606", out)
        self.assertNotIn("…", out)
        self.assertNotIn("clipped", err)

    def test_within_is_clipped_too(self):
        out, _ = self._run("--grep", "2606", "--within", "^In-session notes$")
        self.assertLess(len(out.splitlines()[0]), pd.GREP_WINDOW + 20)

    def test_nearby_matches_merge_and_distant_ones_split(self):
        rx = pd.re.compile("X")
        merged = pd.clip_line("a" * 100 + "X" + "b" * 5 + "X" + "c" * 100, rx, 20)
        self.assertEqual(merged.count("X"), 2)
        self.assertNotIn(" … ", merged)
        split = pd.clip_line("a" * 100 + "X" + "b" * 100 + "X" + "c" * 100, rx, 20)
        self.assertIn(" … ", split)

    def test_a_zero_length_match_does_not_disable_the_clip(self):
        rx = pd.re.compile("2606|")
        out = pd.clip_line(_FILLER + "ENG-2606 here. " + _FILLER, rx, 40)
        self.assertIn("2606", out)
        self.assertLess(len(out), 60)

    def test_a_lookahead_only_pattern_still_anchors_the_window(self):
        rx = pd.re.compile("(?=ENG-2606)")
        out = pd.clip_line(_FILLER + "ENG-2606 here. " + _FILLER, rx, 40)
        self.assertIn("ENG-2606", out)
        self.assertLess(len(out), 60)

    def test_a_long_context_neighbor_keeps_its_head(self):
        out, _ = self._run("--grep", "short line", "--context", "2")
        neighbor = out.splitlines()[0]
        self.assertTrue(neighbor.startswith("3:the scheduler dispatched"))
        self.assertEqual(len(neighbor), len("3:") + pd.GREP_WINDOW + 1)

    def test_a_non_positive_window_is_refused(self):
        for window in ("0", "-5"):
            with self.subTest(window=window):
                with mock.patch.dict(os.environ, ENV, clear=True):
                    with redirect_stderr(io.StringIO()):
                        with self.assertRaises(SystemExit):
                            pd.run(
                                ["planning_doc.py", "--grep", "x", "--window", window]
                            )

    def test_window_and_full_line_are_exclusive(self):
        with mock.patch.dict(os.environ, ENV, clear=True):
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    pd.run(
                        [
                            "planning_doc.py",
                            "--grep",
                            "x",
                            "--window",
                            "9",
                            "--full-line",
                        ]
                    )


class Spill(_Stubbed):
    def test_out_writes_the_document_and_prints_only_a_map(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "planning.md")
            code, out, err = self._run("--out", path)
            self.assertEqual(code, 0)
            written = Path(path).read_text(encoding="utf-8")
            self.assertIn("never hardcode slot duration", written)
            # Zero echo: the content is in the file, not in the transcript.
            self.assertNotIn("never hardcode slot duration", out + err)
            self.assertIn("Metrics state", out)

    def test_the_spill_is_owner_only(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "planning.md")
            self._run("--out", path)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_a_re_spill_narrows_an_existing_permissive_file(self):
        """`O_CREAT`'s mode argument applies only when the file is CREATED, so
        this test's sibling above — which always writes into a fresh temp dir —
        could not fail for the reason it names, and the owner-only guarantee
        held only on first write.

        Re-running `--out <scratch>/planning.md` to the same path is exactly
        the shape this tool recommends, so the guarantee was absent in the case
        that actually recurs. `fchmod` after open makes it unconditional.
        """
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "planning.md")
            Path(path).write_text("stale\n", encoding="utf-8")
            os.chmod(path, 0o644)
            self._run("--out", path)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_an_empty_out_path_is_a_clean_error_not_a_traceback(self):
        """`--out ''` is falsy, so dispatching on truthiness fell through the
        chain to the terminal `grep` branch with `args.grep is None` — a
        traceback, where this tool's exception class promises one clean stderr
        line. Nuisance input, but the promise is the point.
        """
        with self.assertRaises((pd.PlanningDocError, OSError)):
            self._run("--out", "")


AUDIT_NEW = "# Metrics state\n\n| unit | last | findings |\n| seam | 11-21 | 3 |\n\n"


class ReplaceSections(unittest.TestCase):
    """The close-out's section patch must equal the wholesale rewrite."""

    def test_the_result_is_byte_identical_to_the_wholesale_rewrite(self):
        stored = DOC + "\n"
        start = stored.index("# Metrics state")
        end = stored.index("# Standing decisions")
        wholesale = stored[:start] + AUDIT_NEW + stored[end:]
        got, count = pd.replace_sections(stored, pd._file_blocks(AUDIT_NEW), [])
        self.assertEqual(got, wholesale)
        self.assertEqual(count, 1)

    def test_a_stored_subsection_left_out_is_refused_unless_dropped(self):
        # The live case: the notes section's machine-written `## Startup report`
        # child would vanish with a replacement that did not re-supply it.
        new = "# Standing decisions\n\nonly this now\n"
        with self.assertRaises(pd.PlanningDocError) as ctx:
            pd.replace_sections(DOC, pd._file_blocks(new), [])
        self.assertIn("'## Program and timing'", str(ctx.exception))
        got, count = pd.replace_sections(
            DOC, pd._file_blocks(new), ["## Program and timing"]
        )
        self.assertNotIn("Program and timing", got)
        self.assertTrue(got.endswith("only this now\n"))
        self.assertIn("| seam | 09-01 | 8 |", got)
        self.assertEqual(count, 1)  # the acknowledged child is inside the splice

    def test_keep_carries_the_live_subsection_not_a_stale_copy(self):
        # The race a pasted copy loses: the startup pass rewrote its report
        # after the caller read it. --keep takes the text from the fetch.
        live = DOC.replace("no-level-price-bound rule", "UPDATED by startup")
        new = "# Standing decisions\n\nnew\n"
        got, count = pd.replace_sections(
            live, pd._file_blocks(new), [], ["## Program and timing"]
        )
        self.assertTrue(
            got.endswith(
                "new\n\n## Program and timing\n\nthe UPDATED by startup is ratified"
            )
        )
        self.assertEqual(count, 1)

    def test_keep_is_byte_identical_to_re_supplying_the_same_text(self):
        stored = DOC + "\n"
        child = stored[stored.index("## Program and timing") :]
        new = "# Standing decisions\n\nnew\n"
        by_keep, _ = pd.replace_sections(
            stored, pd._file_blocks(new), [], ["## Program and timing"]
        )
        by_hand, _ = pd.replace_sections(
            stored, pd._file_blocks(new + "\n" + child), []
        )
        self.assertEqual(by_keep, by_hand)

    def test_keep_outside_a_replaced_section_is_refused(self):
        with self.assertRaises(pd.PlanningDocError):
            pd.replace_sections(
                DOC, pd._file_blocks(AUDIT_NEW), [], ["## Program and timing"]
            )

    def test_a_re_supplied_subsection_is_carried_in(self):
        new = "# Standing decisions\n\nnew\n\n## Program and timing\n\nkept\n"
        got, _ = pd.replace_sections(DOC, pd._file_blocks(new), [])
        self.assertTrue(got.endswith("## Program and timing\n\nkept\n"))

    def test_a_depth_two_section_can_be_dropped_alone(self):
        got, _ = pd.replace_sections(
            DOC, pd._file_blocks(AUDIT_NEW), ["## Program and timing"]
        )
        self.assertNotIn("no-level-price-bound", got)
        self.assertIn("never hardcode slot duration", got)

    def test_the_blank_separator_before_the_next_heading_survives(self):
        # A block ending without its blank line would butt against the next
        # stored heading — renders the same, but not the wholesale rewrite.
        tight = AUDIT_NEW.rstrip("\n") + "\n"
        stored = DOC + "\n"
        start = stored.index("# Metrics state")
        end = stored.index("# Standing decisions")
        got, _ = pd.replace_sections(stored, pd._file_blocks(tight), [])
        self.assertEqual(got, stored[:start] + AUDIT_NEW + stored[end:])

    def test_drop_deletes_a_section_and_keeps_the_rest(self):
        got, count = pd.replace_sections(
            DOC, pd._file_blocks(AUDIT_NEW), ["# Board schema"]
        )
        self.assertNotIn("read this first", got)
        self.assertTrue(got.startswith("# Metrics state"))
        self.assertEqual(count, 2)

    def test_a_heading_must_match_exactly_not_by_prefix(self):
        with self.assertRaises(pd.PlanningDocError) as ctx:
            pd.replace_sections(DOC, pd._file_blocks("# Metrics\n\nx\n"), [])
        self.assertIn("0 stored heading(s)", str(ctx.exception))

    def test_a_heading_matching_twice_is_refused(self):
        twice = DOC + "\n# Metrics state\n\nagain\n"
        with self.assertRaises(pd.PlanningDocError):
            pd.replace_sections(twice, pd._file_blocks(AUDIT_NEW), [])

    def test_depth_must_match_too(self):
        with self.assertRaises(pd.PlanningDocError):
            pd.replace_sections(DOC, pd._file_blocks("## Metrics state\n\nx\n"), [])

    def test_a_missing_final_newline_does_not_glue_the_next_heading(self):
        got, _ = pd.replace_sections(DOC, pd._file_blocks("# Metrics state\n\nx"), [])
        self.assertIn("x\n\n# Standing decisions", got)

    def test_the_file_is_validated(self):
        for bad in (
            "no heading",
            "## A\n# B\n",
            "# A\n# A\n",
        ):
            with self.subTest(bad=bad), self.assertRaises(pd.PlanningDocError):
                pd._file_blocks(bad)

    def test_a_leading_preamble_replaces_the_stored_one(self):
        stored = "Header v1, 11-25\n\n" + DOC + "\n"
        new = "Header v2, 11-28\n\n" + AUDIT_NEW
        got, count = pd.replace_sections(stored, pd._file_blocks(new), [])
        start = DOC.index("# Metrics state")
        end = DOC.index("# Standing decisions")
        wholesale = "Header v2, 11-28\n\n" + DOC[:start] + AUDIT_NEW + DOC[end:] + "\n"
        self.assertEqual(got, wholesale)
        self.assertEqual(count, 2)

    def test_a_preamble_is_inserted_when_none_is_stored(self):
        got, _ = pd.replace_sections(
            DOC, pd._file_blocks("New header\n# Board schema\n\nx\n"), []
        )
        self.assertTrue(got.startswith("New header\n\n# Board schema\n\nx\n\n"))
        self.assertIn("# Metrics state", got)

    def test_a_preamble_replaces_a_stored_doc_with_no_heading(self):
        # Nothing after it to keep a blank line for: the whole body goes.
        got, count = pd.replace_sections(
            "old free text\n", [(0, "", "new header\n")], []
        )
        self.assertEqual((got, count), ("new header\n", 1))

    def test_a_file_with_every_section_is_the_wholesale_rewrite(self):
        whole = "Header\n\n" + DOC.replace("read this first", "read me") + "\n"
        got, _ = pd.replace_sections(DOC + "\n", pd._file_blocks(whole), [])
        self.assertEqual(got, whole)

    def test_a_malformed_drop_is_refused(self):
        with self.assertRaises(pd.PlanningDocError):
            pd.replace_sections(DOC, pd._file_blocks(AUDIT_NEW), ["Board schema"])


def _no_sleep(case):
    """Stub the read-back backoff for one test case; returns the mock."""
    patcher = mock.patch.object(pd.time, "sleep")
    case.addCleanup(patcher.stop)
    return patcher.start()


class ReplaceRun(unittest.TestCase):
    def setUp(self):
        self.sleeps = _no_sleep(self)

    def _run(self, responses, *extra, file_text=AUDIT_NEW):
        calls = []

        def post(api_key, query, variables, error):
            calls.append((query, variables))
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "changed.md")
            Path(path).write_text(file_text, encoding="utf-8")
            err = io.StringIO()
            with mock.patch.object(pd.linear_api, "post", side_effect=post):
                with mock.patch.dict(os.environ, ENV, clear=True):
                    with redirect_stdout(io.StringIO()) as out, redirect_stderr(err):
                        code = pd.run(
                            [
                                "planning_doc.py",
                                "replace-sections",
                                "--file",
                                path,
                                *extra,
                            ]
                        )
        return code, out.getvalue(), err.getvalue(), calls

    @staticmethod
    def doc(content):
        return {"document": {"title": "Planning", "content": content}}

    OK = {"documentUpdate": {"success": True}}

    def test_writes_once_reads_back_and_echoes_nothing(self):
        composed, _ = pd.replace_sections(DOC, pd._file_blocks(AUDIT_NEW), [])
        code, out, err, calls = self._run(
            [self.doc(DOC), self.doc(DOC), self.OK, self.doc(composed)]
        )
        self.assertEqual(code, 0)
        # fetch, re-fetch just before the write, the write, the read-back.
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[2][1], {"id": "doc-1", "content": composed})
        self.assertIn("read-back identical", err)
        # Zero echo: neither the carried sections nor the new one reach output.
        self.assertNotIn("never hardcode", out + err)
        self.assertNotIn("11-21", out + err)

    def test_a_differing_read_back_exits_one_naming_the_line(self):
        other = DOC.replace("read this first", "someone else's text")
        reads = [self.doc(other) for _ in range(4)]
        code, _, err, calls = self._run([self.doc(DOC), self.doc(DOC), self.OK, *reads])
        self.assertEqual(code, 1)
        self.assertIn("read-back differs from line 3", err)
        # The read-back and one re-read per backoff step, then the report.
        self.assertEqual(len(calls), 3 + 1 + len(pd.READ_BACK_RETRY_DELAYS))

    def test_a_stale_read_back_settles_on_a_re_read(self):
        # Measured (12-01): the read-back two seconds after the write returned
        # the pre-write body, and a verify four seconds later matched.
        composed, _ = pd.replace_sections(DOC, pd._file_blocks(AUDIT_NEW), [])
        code, _, err, _ = self._run(
            [self.doc(DOC), self.doc(DOC), self.OK, self.doc(DOC), self.doc(composed)]
        )
        self.assertEqual(code, 0)
        self.assertIn("read-back identical after 1 re-read(s)", err)
        self.sleeps.assert_called_once_with(pd.READ_BACK_RETRY_DELAYS[0])

    def test_a_read_back_stale_throughout_names_the_pre_write_body(self):
        composed, _ = pd.replace_sections(DOC, pd._file_blocks(AUDIT_NEW), [])
        reads = [self.doc(DOC) for _ in range(4)]
        code, _, err, _ = self._run([self.doc(DOC), self.doc(DOC), self.OK, *reads])
        self.assertEqual(code, 1)
        self.assertIn("still return the pre-write body", err)
        self.assertIn(f"patch --verify {pd.content_hash(composed)}", err)

    def test_the_close_out_stamp_is_written_by_the_tool(self):
        stored = "Header line.\n\nBootstrap stamp: 2026-12-01\n\n" + DOC
        composed, _ = pd.replace_sections(stored, pd._file_blocks(AUDIT_NEW), [])
        today = pd.date.today().isoformat()
        stamped = pd.set_close_out_stamp(composed, today)
        code, _, err, calls = self._run(
            [self.doc(stored), self.doc(stored), self.OK, self.doc(stamped)],
            "--close-out-stamp",
        )
        self.assertEqual(code, 0)
        self.assertEqual(calls[2][1]["content"], stamped)
        self.assertIn(f"Close-out stamp: {today}\n", stamped)
        self.assertIn(f"Close-out stamp {today}", err)

    def test_without_the_flag_no_stamp_is_written(self):
        # A cycle's write: the same call, no stamp.
        composed, _ = pd.replace_sections(DOC, pd._file_blocks(AUDIT_NEW), [])
        _, _, _, calls = self._run(
            [self.doc(DOC), self.doc(DOC), self.OK, self.doc(composed)]
        )
        self.assertNotIn("Close-out stamp", calls[2][1]["content"])

    def test_a_hand_composed_stamp_is_refused_before_any_read(self):
        for line in ("Close-out stamp: 2026-12-01", "  Close-out stamp: 2026-12-01"):
            with self.subTest(line=line):
                with self.assertRaisesRegex(pd.PlanningDocError, "never the file"):
                    self._run([], file_text=f"{line}\n\n{AUDIT_NEW}")

    def test_a_dry_run_names_the_stamp_it_would_write(self):
        code, _, err, calls = self._run(
            [self.doc(DOC)], "--close-out-stamp", "--dry-run"
        )
        self.assertEqual((code, len(calls)), (0, 1))
        self.assertIn(f"Close-out stamp {pd.date.today().isoformat()}", err)

    def test_an_edit_landing_before_the_write_is_kept_not_overwritten(self):
        # Linear has no server-side anchored document patch, so the in-process
        # splice must not clobber an append that landed after the first fetch.
        appended = DOC + "\n\n# Late note\n\nfrom another session\n"
        composed, _ = pd.replace_sections(appended, pd._file_blocks(AUDIT_NEW), [])
        code, _, err, calls = self._run(
            [
                self.doc(DOC),
                self.doc(appended),
                self.doc(appended),
                self.OK,
                self.doc(composed),
            ]
        )
        self.assertEqual(code, 0)
        self.assertIn("from another session", calls[3][1]["content"])
        self.assertIn("re-spliced over a concurrent edit", err)

    def test_two_edits_in_a_row_refuse_rather_than_guess(self):
        with self.assertRaises(pd.PlanningDocError):
            self._run([self.doc(DOC), self.doc(DOC + "\nx\n"), self.doc(DOC + "\ny\n")])

    def test_dry_run_reads_and_writes_nothing(self):
        code, _, err, calls = self._run([self.doc(DOC)], "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertIn("WOULD REPLACE", err)

    def test_an_unchanged_set_is_refused(self):
        composed, _ = pd.replace_sections(DOC, pd._file_blocks(AUDIT_NEW), [])
        with self.assertRaises(pd.PlanningDocError):
            self._run([self.doc(composed)])

    def test_a_failed_update_raises(self):
        with self.assertRaises(pd.PlanningDocError):
            self._run(
                [self.doc(DOC), self.doc(DOC), {"documentUpdate": {"success": False}}]
            )


def _preamble(*lines):
    return "Header line.\n\n" + "".join(f"{ln}\n\n" for ln in lines) + DOC


class StampVerdicts(unittest.TestCase):
    def verdict(self, content):
        return pd.stamp_verdict(pd.stamps(content))

    def test_a_close_out_after_the_bootstrap_is_closed(self):
        doc = _preamble("Bootstrap stamp: 2026-12-02", "Close-out stamp: 2026-12-02")
        self.assertEqual(self.verdict(doc), "closed")
        found = pd.stamps(doc)
        self.assertEqual(found["bootstrap"], "2026-12-02")
        self.assertEqual(found["close-out"], "2026-12-02")

    def test_a_bootstrap_with_no_close_out_is_open(self):
        # A crashed close-out, a hand close, or a curator not live at the close.
        self.assertEqual(self.verdict(_preamble("Bootstrap stamp: 2026-12-02")), "open")

    def test_two_days_with_no_close_out_is_open(self):
        doc = _preamble("Bootstrap stamp: 2026-12-03", "Close-out stamp: 2026-12-01")
        self.assertEqual(self.verdict(doc), "open")

    def test_no_stamp_at_all_is_open(self):
        self.assertEqual(self.verdict(DOC), "open")
        self.assertEqual(pd.stamps(DOC)["bootstrap"], None)

    def test_a_stamp_line_below_the_first_heading_is_not_read(self):
        doc = (
            _preamble("Bootstrap stamp: 2026-12-02") + "\nClose-out stamp: 2026-12-02\n"
        )
        self.assertEqual(self.verdict(doc), "open")

    def test_set_close_out_stamp_replaces_a_stored_one(self):
        doc = _preamble("Bootstrap stamp: 2026-12-02", "Close-out stamp: 2026-12-01")
        stamped = pd.set_close_out_stamp(doc, "2026-12-02")
        self.assertEqual(stamped.count("Close-out stamp:"), 1)
        self.assertEqual(self.verdict(stamped), "closed")
        self.assertTrue(stamped.endswith(DOC))

    def test_an_indented_stored_stamp_is_replaced_not_kept_first(self):
        # The reader strips leading spaces; the setter must drop what it reads.
        doc = _preamble("Bootstrap stamp: 2026-12-02", "  Close-out stamp: 2026-11-01")
        stamped = pd.set_close_out_stamp(doc, "2026-12-02")
        self.assertEqual(stamped.count("Close-out stamp:"), 1)
        self.assertEqual(pd.stamps(stamped)["close-out"], "2026-12-02")

    def test_a_mid_preamble_stamp_leaves_no_double_blank(self):
        doc = _preamble("Close-out stamp: 2026-12-01", "Bootstrap stamp: 2026-12-02")
        stamped = pd.set_close_out_stamp(doc, "2026-12-02")
        head = stamped.split("# ", 1)[0]
        self.assertNotIn("\n\n\n", head)
        self.assertTrue(head.startswith("Header line.\n\nBootstrap stamp: 2026-12-02"))

    def test_set_close_out_stamp_on_a_doc_with_no_preamble(self):
        stamped = pd.set_close_out_stamp(DOC, "2026-12-02")
        self.assertTrue(stamped.startswith("Close-out stamp: 2026-12-02\n\n# "))


class StampsRun(_Stubbed):
    def test_prints_one_verdict_line_and_no_body(self):
        code, out, err = self._run("stamps")
        self.assertEqual(code, 0)
        self.assertEqual(out.count("\n"), 1)
        self.assertTrue(out.rstrip().endswith("| open"))
        self.assertNotIn("read this first", out + err)


OPS = [
    {
        "op": "insert_after",
        "anchor": "| seam | 09-01 | 8 |",
        "text": "\n| feeds | 11-22 | 3 |",
    }
]


class ReadBackMatch(unittest.TestCase):
    def test_identical_bodies(self):
        self.assertEqual(pd.read_back_match("a\n\nb", "a\n\nb\n"), "identical")

    def test_blank_lines_and_trailing_spaces_normalize(self):
        self.assertEqual(
            pd.read_back_match("- a\n- b\n", "- a  \n\n\n- b\n\n"),
            pd.WHITESPACE_NORMALIZATION,
        )

    def test_a_paragraph_split_is_content(self):
        self.assertIsNone(pd.read_back_match("one\ntwo", "one\n\ntwo"))

    def test_a_content_difference_is_none(self):
        self.assertIsNone(pd.read_back_match("- a\n- b", "- a\n- c"))

    def test_leading_indentation_is_content(self):
        self.assertIsNone(pd.read_back_match("- a\n  - b", "- a\n- b"))


class ChangedHeadings(unittest.TestCase):
    def test_only_the_touched_section_is_named(self):
        after = pd.linear_patch.apply_ops(DOC, OPS)
        self.assertEqual(pd.changed_headings(DOC, after), ["# Metrics state"])

    def test_a_subsection_edit_names_the_subsection_not_its_parent(self):
        after = DOC.replace("is ratified", "is ratified and binding")
        self.assertEqual(pd.changed_headings(DOC, after), ["## Program and timing"])

    def test_added_and_removed_headings_are_both_named(self):
        after = DOC.replace("# Board schema", "# Board map") + "\n\n# Late\n\nx\n"
        self.assertEqual(
            pd.changed_headings(DOC, after), ["# Board map", "# Late", "# Board schema"]
        )

    def test_the_hash_is_short_stable_and_content_keyed(self):
        self.assertEqual(pd.content_hash(DOC), pd.content_hash(DOC))
        self.assertEqual(len(pd.content_hash(DOC)), pd.HASH_LEN)
        self.assertNotEqual(pd.content_hash(DOC), pd.content_hash(DOC + "\n"))


class PatchRun(unittest.TestCase):
    OK = {"documentUpdate": {"success": True}}

    def setUp(self):
        _no_sleep(self)

    @staticmethod
    def doc(content):
        return {"document": {"title": "Planning", "content": content}}

    def _run(self, responses, *args, ops=OPS):
        calls = []

        def post(api_key, query, variables, error):
            calls.append((query, variables))
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ops.json")
            Path(path).write_text(json.dumps(ops), encoding="utf-8")
            argv = [a.replace("@OPS", path) for a in args]
            err = io.StringIO()
            with mock.patch.object(pd.linear_api, "post", side_effect=post):
                with mock.patch.dict(os.environ, ENV, clear=True):
                    with redirect_stdout(io.StringIO()) as out, redirect_stderr(err):
                        code = pd.run(["planning_doc.py", "patch", *argv])
        return code, out.getvalue(), err.getvalue(), calls

    def test_patch_writes_reads_back_and_prints_hash_and_headings_only(self):
        composed = pd.linear_patch.apply_ops(DOC, OPS)
        code, out, err, calls = self._run(
            [self.doc(DOC), self.doc(DOC), self.OK, self.doc(composed)],
            "--ops",
            "@OPS",
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[2][1], {"id": "doc-1", "content": composed})
        self.assertIn(f"hash {pd.content_hash(composed)}", err)
        self.assertIn("changed: # Metrics state", err)
        self.assertEqual(out, "")
        # Zero echo: neither the inserted row nor a carried section is printed.
        self.assertNotIn("feeds", err)
        self.assertNotIn("never hardcode", err)

    def test_two_concurrent_edits_in_a_row_refuse_before_any_write(self):
        with self.assertRaisesRegex(pd.PlanningDocError, "changing under this write"):
            self._run(
                [self.doc(DOC), self.doc(DOC + "\nx\n"), self.doc(DOC + "\ny\n")],
                "--ops",
                "@OPS",
            )

    def test_a_concurrent_edit_that_moved_the_anchor_says_so(self):
        moved = DOC.replace("| seam | 09-01 | 8 |", "| seam | 09-02 | 8 |")
        with self.assertRaisesRegex(pd.PlanningDocError, "concurrent edit landed"):
            self._run([self.doc(DOC), self.doc(moved)], "--ops", "@OPS")

    def test_a_concurrent_edit_that_already_made_the_change_writes_nothing(self):
        # A range rewrite whose target text the concurrent writer already
        # produced: it changes the first read, and is a no-op on the fresh one.
        region = "# Metrics state\n\nfresh table\n\n| seam | 09-01 | 8 |"
        ops = [
            {
                "op": "replace_range",
                "start": "# Metrics state",
                "end": "| seam | 09-01 | 8 |",
                # `end` is exclusive and survives, so the text stops short of it.
                "text": "# Metrics state\n\nfresh table\n\n",
            }
        ]
        fresh = DOC.replace(
            "# Metrics state\n\n| unit | last | findings |\n| ---- | ---- | -------- |\n"
            "| seam | 09-01 | 8 |",
            region,
        )
        self.assertNotEqual(fresh, DOC)
        with self.assertRaisesRegex(pd.PlanningDocError, "already made this change"):
            self._run([self.doc(DOC), self.doc(fresh)], "--ops", "@OPS", ops=ops)

    def test_ops_re_apply_over_a_concurrent_edit(self):
        appended = DOC + "\n\n# Late note\n\nfrom another session\n"
        composed = pd.linear_patch.apply_ops(appended, OPS)
        code, _, err, calls = self._run(
            [
                self.doc(DOC),
                self.doc(appended),
                self.doc(appended),
                self.OK,
                self.doc(composed),
            ],
            "--ops",
            "@OPS",
        )
        self.assertEqual(code, 0)
        self.assertIn("from another session", calls[3][1]["content"])
        self.assertIn("re-applied over a concurrent edit", err)

    def test_a_differing_read_back_exits_one(self):
        other = DOC.replace("read this first", "someone else's text")
        reads = [self.doc(other) for _ in range(4)]
        code, _, err, _ = self._run(
            [self.doc(DOC), self.doc(DOC), self.OK, *reads], "--ops", "@OPS"
        )
        self.assertEqual(code, 1)
        self.assertIn("read-back differs from line", err)

    def test_a_stale_read_back_settles_on_a_re_read(self):
        composed = pd.linear_patch.apply_ops(DOC, OPS)
        code, _, err, _ = self._run(
            [self.doc(DOC), self.doc(DOC), self.OK, self.doc(DOC), self.doc(composed)],
            "--ops",
            "@OPS",
        )
        self.assertEqual(code, 0)
        self.assertIn("read-back identical after 1 re-read(s)", err)

    def test_a_whitespace_only_read_back_succeeds_and_names_it(self):
        # Measured (2026-11-30): a curator write mismatched its read-back on
        # a blank line left between two bullets, though the write landed.
        composed = pd.linear_patch.apply_ops(DOC, OPS)
        drifted = composed.replace("\n", "  \n\n", 1) + "\n\n"
        code, _, err, _ = self._run(
            [self.doc(DOC), self.doc(DOC), self.OK, self.doc(drifted)],
            "--ops",
            "@OPS",
        )
        self.assertEqual(code, 0)
        self.assertIn(pd.WHITESPACE_NORMALIZATION, err)

    def test_dry_run_writes_nothing(self):
        code, _, err, calls = self._run([self.doc(DOC)], "--ops", "@OPS", "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertIn("WOULD PATCH", err)

    def test_an_unmatched_anchor_aborts_before_any_write(self):
        bad = [{"op": "replace", "anchor": "absent", "text": "x"}]
        with self.assertRaises(pd.linear_patch.LinearPatchError):
            self._run([self.doc(DOC)], "--ops", "@OPS", ops=bad)

    def test_a_no_op_patch_is_refused(self):
        same = [
            {"op": "replace", "anchor": "read this first", "text": "read this first"}
        ]
        with self.assertRaises(pd.PlanningDocError):
            self._run([self.doc(DOC)], "--ops", "@OPS", ops=same)

    def test_verify_matches_without_echo(self):
        code, out, err, calls = self._run(
            [self.doc(DOC)], "--verify", pd.content_hash(DOC)
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertIn("VERIFIED", err)
        self.assertEqual(out, "")
        self.assertNotIn("read this first", err)

    def _verify_file(self, stored, written):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "written.md")
            Path(path).write_text(written, encoding="utf-8")
            return self._run([self.doc(stored)], "--verify-file", path)

    def test_verify_file_matches_without_echo(self):
        code, out, err, _ = self._verify_file(DOC + "\n", DOC)
        self.assertEqual(code, 0)
        self.assertIn("VERIFIED", err)
        self.assertEqual(out, "")
        self.assertNotIn("read this first", err)

    def test_verify_file_tolerates_whitespace_only_drift(self):
        drifted = DOC.replace("\n\n", "\n\n\n").replace("\n", " \n", 2)
        code, _, err, _ = self._verify_file(drifted, DOC)
        self.assertEqual(code, 0)
        self.assertIn("VERIFIED", err)
        self.assertIn(pd.WHITESPACE_NORMALIZATION, err)

    def test_verify_file_names_the_first_differing_line(self):
        code, _, err, _ = self._verify_file(DOC.replace("seam", "SEAM"), DOC)
        self.assertEqual(code, 1)
        self.assertIn("at line 9", err)
        self.assertNotIn("SEAM", err)

    def test_verify_mismatch_exits_one(self):
        code, _, err, _ = self._run(
            [self.doc(DOC + "\nx")], "--verify", pd.content_hash(DOC)
        )
        self.assertEqual(code, 1)
        self.assertIn("MISMATCH", err)


NOTES_DOC = "\n".join(
    [
        "# State of play",
        "",
        "today",
        "",
        "## Notes for the next planning session",
        "",
        "- an earlier note",
        "",
        "### From the plan agent",
        "",
        "a nested note",
        "",
        "# Standing decisions",
        "",
        "never hardcode slot duration",
        "",
    ]
)


class AppendUnder(unittest.TestCase):
    def test_the_heading_resolves_by_text_at_any_depth(self):
        # No `##` given: the caller never guesses the stored level.
        out = pd.append_under(NOTES_DOC, "Notes for the next planning session", "x")
        self.assertIn("- an earlier note\n\nx\n\n### From the plan agent", out)

    def test_the_note_never_joins_a_subsection(self):
        # After the last subsection it would read as the plan agent's note.
        out = pd.append_under(NOTES_DOC, "## Notes for the next planning session", "x")
        self.assertLess(out.index("\nx\n"), out.index("### From the plan agent"))
        self.assertIn("a nested note\n\n# Standing decisions", out)
        self.assertTrue(out.endswith("never hardcode slot duration\n"))

    def test_a_bullet_after_a_bullet_stays_one_list(self):
        doc = "# Notes\n\n- one\n\n# Next\n"
        self.assertEqual(
            pd.append_under(doc, "Notes", "- two\n"),
            "# Notes\n\n- one\n- two\n\n# Next\n",
        )

    def test_an_empty_section_and_the_document_end(self):
        self.assertEqual(pd.append_under("# Notes", "Notes", "x"), "# Notes\n\nx\n")
        self.assertEqual(
            pd.append_under("# Notes\n# Next\n", "Notes", "x"),
            "# Notes\n\nx\n\n# Next\n",
        )

    def test_a_missing_or_repeated_heading_composes_nothing(self):
        with self.assertRaisesRegex(pd.PlanningDocError, "matches 0"):
            pd.append_under(NOTES_DOC, "Notes", "x")
        with self.assertRaisesRegex(pd.PlanningDocError, "matches 2"):
            pd.append_under("# A\n\n## A\n", "A", "x")

    def test_an_empty_note_is_refused(self):
        with self.assertRaisesRegex(pd.PlanningDocError, "empty"):
            pd.append_under(NOTES_DOC, "Notes for the next planning session", "\n\n")


class CompositionProblems(unittest.TestCase):
    def test_a_clean_note_passes(self):
        note = (
            "- **ENG-1** landed: the planning_doc tool now appends, see\n"
            "  .claude/tools/planning_doc.py, e.g. for a *handoff* note.\n"
        )
        self.assertEqual(pd.composition_problems(note), [])

    def test_each_rule_is_named_with_its_line(self):
        note = "use `make lint`\n**open bold\nstill open**\n- a *dangling\nsee foo.py\n"
        problems = pd.composition_problems(note)
        self.assertEqual(len(problems), 5)
        self.assertIn("line 1: an inline code span", problems[0])
        self.assertIn("line 2: a ** emphasis", problems[1])
        self.assertIn("line 3: a ** emphasis", problems[2])
        self.assertIn("line 4: a * emphasis", problems[3])
        self.assertIn("line 5: bare 'foo.py'", problems[4])

    def test_a_strikethrough_open_across_a_line_is_refused_not_an_underscore(self):
        problems = pd.composition_problems("~~old\ntext~~\nplanning_doc_tool\n")
        self.assertEqual(len(problems), 2)
        self.assertIn("line 1: a ~~ strikethrough", problems[0])
        self.assertIn("line 2: a ~~ strikethrough", problems[1])


class AppendUnderRun(unittest.TestCase):
    OK = {"documentUpdate": {"success": True}}

    def setUp(self):
        _no_sleep(self)

    @staticmethod
    def doc(content):
        return {"document": {"title": "Planning", "content": content}}

    def _run(self, responses, note, *args):
        calls = []

        def post(api_key, query, variables, error):
            calls.append((query, variables))
            return responses.pop(0)

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "note.md")
            Path(path).write_text(note, encoding="utf-8")
            err = io.StringIO()
            with mock.patch.object(pd.linear_api, "post", side_effect=post):
                with mock.patch.dict(os.environ, ENV, clear=True):
                    with redirect_stdout(io.StringIO()) as out, redirect_stderr(err):
                        code = pd.run(
                            ["planning_doc.py", "append-under", "--file", path, *args]
                        )
        return code, out.getvalue(), err.getvalue(), calls

    def test_a_malformed_entry_appended_under_the_rulings_is_refused(self):
        stored = _doc((pd.RULINGS, E_PLAN))
        with self.assertRaises(pd.PlanningDocError) as ctx:
            self._run([self.doc(stored)], "- not an entry\n", "--heading", pd.RULINGS)
        self.assertIn("nothing was written", str(ctx.exception))

    def test_a_valid_entry_appended_under_the_rulings_is_written(self):
        stored = _doc((pd.RULINGS, E_PLAN))
        composed = pd.append_under(stored, pd.RULINGS, E_ALL + "\n")
        code, _, _, calls = self._run(
            [self.doc(stored), self.doc(stored), self.OK, self.doc(composed)],
            E_ALL + "\n",
            "--heading",
            pd.RULINGS,
        )
        self.assertEqual(code, 0)
        self.assertEqual(calls[2][1]["content"], composed)

    def test_the_default_heading_writes_reads_back_with_zero_echo(self):
        note = "- a handoff pointer\n"
        composed = pd.append_under(
            NOTES_DOC, "Notes for the next planning session", note
        )
        code, out, err, calls = self._run(
            [self.doc(NOTES_DOC), self.doc(NOTES_DOC), self.OK, self.doc(composed)],
            note,
        )
        self.assertEqual(code, 0)
        self.assertEqual(calls[2][1], {"id": "doc-1", "content": composed})
        self.assertIn("APPENDED Planning | under 'Notes for the next", err)
        self.assertIn(f"hash {pd.content_hash(composed)}", err)
        self.assertEqual(out, "")
        self.assertNotIn("handoff pointer", err)

    def test_a_note_breaking_a_rule_is_refused_before_any_read(self):
        with self.assertRaisesRegex(pd.PlanningDocError, "inline code span"):
            self._run([], "run `make lint`\n")

    def test_dry_run_writes_nothing(self):
        code, _, err, calls = self._run([self.doc(NOTES_DOC)], "x\n", "--dry-run")
        self.assertEqual((code, len(calls)), (0, 1))
        self.assertIn("WOULD APPEND", err)

    def test_the_heading_flag_overrides_the_default(self):
        code, _, err, calls = self._run(
            [self.doc(NOTES_DOC)], "x\n", "--heading", "Standing decisions", "--dry-run"
        )
        self.assertEqual((code, len(calls)), (0, 1))
        self.assertIn("under 'Standing decisions'", err)
        with self.assertRaisesRegex(pd.PlanningDocError, "matches 0"):
            self._run([self.doc(NOTES_DOC)], "x\n", "--heading", "Nowhere")

    def test_a_concurrent_edit_is_re_applied_over(self):
        fresh = NOTES_DOC.replace("today", "today, later")
        composed = pd.append_under(fresh, "Notes for the next planning session", "x")
        code, _, err, calls = self._run(
            [
                self.doc(NOTES_DOC),
                self.doc(fresh),
                self.doc(fresh),
                self.OK,
                self.doc(composed),
            ],
            "x\n",
        )
        self.assertEqual(code, 0)
        self.assertEqual(calls[3][1]["content"], composed)
        self.assertIn("re-applied over a concurrent edit", err)


def _doc(*sections):
    """A stored document of ``(title, body)`` sections at depth one."""
    return "".join(f"# {title}\n\n{body}\n\n" for title, body in sections)


class SectionList(unittest.TestCase):
    STORED = _doc(
        (pd.DIRECTION, "posture"),
        ("Fleet state and chains", "in flight"),
        ("Notes for the next planning session", "handoffs"),
    )

    def _replace(self, stored, new):
        return pd.replace_sections(stored, pd._file_blocks(new), [])[0]

    def test_a_listed_section_the_document_lacks_is_added_at_its_place(self):
        got = self._replace(self.STORED, f"# {pd.RULINGS}\n\nnone yet\n")
        titles = [t for _, _, t in pd.read_result.iter_headings(got.splitlines())]
        self.assertEqual(
            titles,
            [
                pd.DIRECTION,
                pd.RULINGS,
                "Fleet state and chains",
                "Notes for the next planning session",
            ],
        )
        self.assertIn("none yet\n\n# Fleet state and chains", got)

    def test_two_sections_added_at_one_place_keep_the_file_order(self):
        new = f"# {pd.RULINGS}\n\na\n\n# Collision clusters\n\nb\n"
        got = self._replace(self.STORED, new)
        titles = [t for _, _, t in pd.read_result.iter_headings(got.splitlines())]
        self.assertEqual(
            titles[1:4], [pd.RULINGS, "Fleet state and chains", "Collision clusters"]
        )

    def test_a_section_added_with_none_stored_after_it_lands_last(self):
        stored = _doc((pd.DIRECTION, "posture")).rstrip("\n")  # no final newline
        got = self._replace(stored, "# In-session notes\n\nn\n")
        self.assertEqual(
            got, f"# {pd.DIRECTION}\n\nposture\n\n# In-session notes\n\nn\n"
        )

    def test_a_listed_heading_at_the_wrong_depth_is_not_added(self):
        with self.assertRaises(pd.PlanningDocError):
            self._replace(self.STORED, f"## {pd.RULINGS}\n\nx\n")

    def test_two_blocks_naming_one_section_are_refused(self):
        new = "# Notes for the next planning session\n\na\n\n"
        new += "# Notes for the next scheduler session\n\nb\n"
        with self.assertRaises(pd.PlanningDocError):
            self._replace(self.STORED, new)

    def test_sections_added_out_of_order_land_in_list_order(self):
        new = "# Collision clusters\n\nb\n\n" + f"# {pd.RULINGS}\n\na\n"
        got = self._replace(self.STORED, new)
        self.assertLess(got.index(pd.RULINGS), got.index("# Fleet state"))
        self.assertLess(got.index("# Fleet state"), got.index("# Collision"))

    def test_a_section_lands_before_the_later_one_stored(self):
        got = self._replace(self.STORED, "# In-session notes\n\nn\n")
        self.assertLess(got.index("# In-session notes"), got.index("handoffs"))

    def test_a_heading_the_list_does_not_name_is_still_refused(self):
        with self.assertRaises(pd.PlanningDocError):
            self._replace(self.STORED, "# Kick-off inputs\n\nx\n")

    def test_either_title_of_the_last_section_matches_the_stored_one(self):
        old = _doc(("Notes for the next planning session", "old"))
        new = _doc(("Notes for the next scheduler session", "old"))
        for stored in (old, new):
            for title in pd.SECTIONS[-1][0], pd.SECTIONS[-1].aliases[0]:
                got = self._replace(stored, f"# {title}\n\nfresh\n")
                self.assertIn("fresh", got)
                self.assertNotIn("old", got)
                self.assertEqual(got.count("# Notes for the next"), 1)
            appended = pd.append_under(stored, pd.SECTIONS[-1].title, "- more")
            self.assertIn("- more", appended)

    def test_the_heading_map_marks_each_section_against_its_own_limit(self):
        rows = pd.sized_headings(
            (
                f"# {pd.DIRECTION}\n"
                + "x" * 8100
                + "\n# Collision clusters\n"
                + "y" * 9000
            ).splitlines(),
            16000,
        )
        self.assertTrue(rows[0].endswith(f"B OVER {pd.HARD_LIMIT}"))
        self.assertNotIn("OVER", rows[1])
        total, cap, figures = pd.byte_figures(self.STORED)
        self.assertEqual(total, len(self.STORED.encode()))
        self.assertEqual(figures[0][0], pd.DIRECTION)
        self.assertEqual(figures[0][2], pd.HARD_LIMIT)
        self.assertEqual(figures[1][2], pd.section_bound()[0])


class HardLimits(unittest.TestCase):
    def _check(self, content, written, stored=""):
        return pd.limit_check(content, written, stored)

    def test_a_rulings_write_over_8000_is_refused_naming_size_and_limit(self):
        doc = _doc((pd.RULINGS, "r" * 8100))
        refusals, warnings = self._check(doc, [pd.RULINGS])
        self.assertEqual(warnings, [])
        self.assertIn("8,1", refusals[0])
        self.assertIn("8,000 B limit", refusals[0])

    def test_the_direction_is_warned_until_the_rulings_section_exists(self):
        doc = _doc((pd.DIRECTION, "d" * 8100))
        refusals, warnings = self._check(doc, [pd.DIRECTION])
        self.assertEqual(refusals, [])
        self.assertIn(pd.RULINGS, warnings[0])
        stored = _doc((pd.DIRECTION, "d"), (pd.RULINGS, "ok"))
        both = _doc((pd.DIRECTION, "d" * 8100), (pd.RULINGS, "ok"))
        refusals, warnings = self._check(both, [pd.DIRECTION], stored)
        self.assertEqual(len(refusals), 1)
        self.assertEqual(warnings, [])

    def test_a_section_the_write_did_not_touch_never_wedges_it(self):
        stored = _doc(
            (pd.DIRECTION, "d" * 8100), (pd.RULINGS, "ok"), ("In-session notes", "o")
        )
        doc = stored.replace("\no\n", "\nn\n")
        self.assertEqual(self._check(doc, ["In-session notes"], stored), ([], []))

    def test_a_subsection_write_cannot_push_a_hard_section_over(self):
        stored = _doc((pd.RULINGS, "ok"))
        doc = stored.rstrip("\n") + "\n\n## An entry\n\n" + "e" * 8100 + "\n"
        refusals, _ = self._check(doc, ["An entry"], stored)
        self.assertEqual(len([r for r in refusals if "limit" in r]), 1)

    def test_an_identical_rewrite_is_no_size_refusal(self):
        doc = _doc((pd.RULINGS, "r" * 8100))
        self.assertEqual(self._check(doc, [pd.RULINGS], doc), ([], []))

    def test_a_soft_section_over_its_knob_is_never_refused(self):
        doc = _doc(("Fleet state and chains", "f" * 20000))
        self.assertEqual(self._check(doc, ["Fleet state and chains"]), ([], []))

    def test_the_run_refuses_before_any_write(self):
        stored = _doc((pd.RULINGS, "ok"))
        new = f"# {pd.RULINGS}\n\n" + "r" * 8100 + "\n"
        calls = []

        def post(api_key, query, variables, error):
            calls.append(query)
            return {"document": {"title": "Planning", "content": stored}}

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "changed.md")
            Path(path).write_text(new, encoding="utf-8")
            with mock.patch.object(pd.linear_api, "post", side_effect=post):
                with mock.patch.dict(os.environ, ENV, clear=True):
                    with self.assertRaises(pd.PlanningDocError) as ctx:
                        pd.run(["planning_doc.py", "replace-sections", "--file", path])
        self.assertIn("nothing was written", str(ctx.exception))
        self.assertEqual(len(calls), 1, "only the fetch, never an update")


E_PLAN = "* For: plan. Since: 2026-12-15. Until merged: 3117. Print state in full."
E_TASK = "* For: task, chore. Since: 2026-12-10. Until merged: 3001, 3002. Be brief."
E_ALL = "* For: all. Since: 2026-12-16. Until merged: unfiled. A rule for all."
RULINGS_DOC = _doc(
    (pd.DIRECTION, "d"), (pd.RULINGS, "\n".join([E_PLAN, E_TASK, E_ALL]))
)


class RulingsRead(_Stubbed):
    def _read(self, content, *args):
        self._post.stop()
        self.addCleanup(self._post.start)
        with mock.patch.object(
            pd.linear_api,
            "post",
            return_value={"document": {"title": "P", "content": content}},
        ):
            return self._run("rulings", "--id", "x", *args)

    def test_for_a_role_prints_its_entries_and_the_all_ones(self):
        code, out, _ = self._read(RULINGS_DOC, "--for", "plan")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [E_PLAN, E_ALL, "shown 2 of 3"])

    def test_a_comma_listed_role_matches_either(self):
        _, out, _ = self._read(RULINGS_DOC, "--for", "chore")
        self.assertEqual(out.splitlines(), [E_TASK, E_ALL, "shown 2 of 3"])

    def test_since_keeps_entries_made_on_or_after_it(self):
        _, out, _ = self._read(RULINGS_DOC, "--since", "2026-12-15")
        self.assertEqual(out.splitlines(), [E_PLAN, E_ALL, "shown 2 of 3"])

    def test_neither_flag_prints_every_entry(self):
        _, out, _ = self._read(RULINGS_DOC)
        self.assertEqual(out.splitlines()[-1], "shown 3 of 3")
        self.assertEqual(len(out.splitlines()), 4)

    def test_no_section_prints_zero_of_zero_and_exits_clean(self):
        code, out, _ = self._read(_doc((pd.DIRECTION, "d")))
        self.assertEqual((code, out), (0, "shown 0 of 0\n"))

    def test_numbers_prints_one_line_of_the_waited_on_tasks(self):
        _, out, _ = self._read(RULINGS_DOC, "--numbers")
        self.assertEqual(out.splitlines(), ["3001, 3002, 3117", "shown 3 of 3"])

    def test_a_bad_line_is_reported_and_the_valid_entries_still_print(self):
        doc = _doc(
            (pd.RULINGS, f"{E_PLAN}\n* For: nobody. Since: 2026-12-15. x\n{E_ALL}")
        )
        code, out, err = self._read(doc, "--for", "plan")
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines(), [E_PLAN, E_ALL, "shown 2 of 2"])
        self.assertIn("not an entry", err)
        self.assertEqual(len(err.splitlines()), 1)


class RulingsFormat(unittest.TestCase):
    def _bad(self, *lines):
        return pd.parse_rulings(_doc((pd.RULINGS, "\n".join(lines))))[1]

    def test_a_valid_section_has_no_problems(self):
        self.assertEqual(self._bad(E_PLAN, "", E_TASK, E_ALL), [])

    def test_a_dash_bullet_is_an_entry_too(self):
        self.assertEqual(self._bad("- " + E_PLAN[2:]), [])

    def test_an_unknown_role_names_its_line(self):
        bad = self._bad(E_PLAN, E_PLAN.replace("plan", "ops"))
        self.assertEqual(len(bad), 1)
        self.assertIn("line 4", bad[0])

    def test_fields_out_of_order_and_a_prefixed_issue_id_are_refused(self):
        self.assertEqual(
            len(self._bad("* Since: 2026-12-15. For: all. Until merged: 1. x")), 1
        )
        self.assertEqual(len(self._bad(E_PLAN.replace("3117", "ENG-3117"))), 1)

    def test_prose_that_is_no_entry_is_refused(self):
        self.assertEqual(len(self._bad("none yet")), 1)

    def test_the_600_byte_bound_is_inclusive(self):
        pad = 600 - len(E_ALL.encode())
        self.assertEqual(self._bad(E_ALL + "x" * pad), [])
        over = self._bad(E_ALL + "x" * (pad + 1))
        self.assertEqual(len(over), 1)
        self.assertIn("600 B", over[0])

    def test_an_edit_above_a_malformed_section_is_never_wedged_by_it(self):
        stored = _doc((pd.DIRECTION, "d"), (pd.RULINGS, "not an entry"))
        doc = _doc((pd.DIRECTION, "d\n\nmore\n\nlines"), (pd.RULINGS, "not an entry"))
        self.assertEqual(pd.limit_check(doc, [pd.DIRECTION], stored), ([], []))

    def test_a_write_changing_the_section_is_refused_by_the_limit_check(self):
        stored = _doc((pd.RULINGS, E_PLAN))
        doc = _doc((pd.RULINGS, E_PLAN + "\nnot an entry"))
        refusals, _ = pd.limit_check(doc, [pd.RULINGS], stored)
        self.assertEqual(len(refusals), 1)
        self.assertIn("line 4", refusals[0])


class Failures(unittest.TestCase):
    def test_empty_content_is_an_error_not_a_silent_empty_read(self):
        with mock.patch.object(
            pd.linear_api, "post", return_value={"document": {"content": ""}}
        ):
            with mock.patch.dict(os.environ, ENV, clear=True):
                with self.assertRaises(pd.PlanningDocError) as ctx:
                    pd.run(["planning_doc.py", "--headings"])
        self.assertIn("linear.planning_doc_id", str(ctx.exception))

    def test_an_unset_document_id_names_the_config_key(self):
        dev_config_fixture.use(self)
        with mock.patch.dict(os.environ, ENV, clear=True):
            with self.assertRaises(pd.PlanningDocError) as ctx:
                pd.run(["planning_doc.py", "--headings"])
        self.assertIn("linear.planning_doc_id", str(ctx.exception))

    def test_a_mode_is_required(self):
        with mock.patch.dict(os.environ, ENV, clear=True):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                pd.run(["planning_doc.py"])

    def test_main_maps_a_failure_to_exit_two(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            err = io.StringIO()
            with redirect_stderr(err):
                with mock.patch.object(
                    pd.sys, "argv", ["planning_doc.py", "--headings"]
                ):
                    code = pd.main()
        self.assertEqual(code, 2)
        self.assertIn("planning-doc:", err.getvalue())


class PatchHelpShapeTests(unittest.TestCase):
    def test_patch_help_shows_the_ops_example(self):
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit):
            pd.run_patch(["--help"])
        self.assertIn(pd.linear_patch.OPS_EXAMPLE, out.getvalue())


if __name__ == "__main__":
    unittest.main()
