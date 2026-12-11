#!/usr/bin/env python3
"""Unit tests for read_result.py.

Everything here works on temporary files: the tool's whole job is to read a
payload in its own process, so the tests give it real files and assert on what
reaches stdout — which is the thing that would otherwise reach a transcript.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import read_result as rr  # noqa: E402
from read_result import (  # noqa: E402
    ReadResultError,
    extract_field,
    headings,
    run,
    section,
    sections,
    unwrap,
)

BODY = "\n".join(
    [
        "Intro prose.",
        "",
        "# Part 1 — first",
        "",
        "**Fingerprint**: a:one",
        "body of one",
        "",
        "## Part 1 detail",
        "",
        "nested under one",
        "",
        "# Part 2 — second",
        "",
        "body of two",
    ]
)


def _persisted(payload):
    """A file in the harness's spilled-tool-result shape."""
    d = tempfile.mkdtemp()
    path = Path(d) / "result.json"
    path.write_text(
        json.dumps([{"type": "text", "text": json.dumps(payload)}]), encoding="utf-8"
    )
    return str(path)


def _plain(text):
    d = tempfile.mkdtemp()
    path = Path(d) / "plain.txt"
    path.write_text(text, encoding="utf-8")
    return str(path)


def _invoke(*argv):
    """Run the CLI, returning ``(rc, stdout, stderr)``."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = run(["read_result.py", *argv])
    return rc, out.getvalue(), err.getvalue()


def _invoke_usage_error(*argv):
    """Run the CLI expecting an argparse usage error, returning ``(code, stderr)``.

    `parser.error` raises SystemExit rather than returning, so a usage-error test
    cannot go through `_invoke`.
    """
    out, err = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            run(["read_result.py", *argv])
    except SystemExit as exc:
        return exc.code, err.getvalue()
    raise AssertionError("expected a usage error, but the call returned")


class UnwrapTests(unittest.TestCase):
    def test_the_block_array_envelope_is_unwrapped(self):
        raw = json.dumps([{"type": "text", "text": "hello"}])
        self.assertEqual(unwrap(raw), "hello")

    def test_several_blocks_are_joined(self):
        raw = json.dumps([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}])
        self.assertEqual(unwrap(raw), "a\nb")

    def test_a_bare_json_string_is_unwrapped(self):
        self.assertEqual(unwrap(json.dumps("hello")), "hello")

    def test_plain_text_passes_through(self):
        self.assertEqual(unwrap("not json at all"), "not json at all")

    def test_a_truncated_spill_is_still_returned_for_grepping(self):
        # The point: a half-written file must remain searchable rather than
        # raising, because a truncated payload is exactly when you need to look.
        self.assertEqual(unwrap('[{"type": "text", "te'), '[{"type": "text", "te')

    def test_a_block_array_without_text_keys_falls_back_to_raw(self):
        raw = json.dumps([{"type": "image"}])
        self.assertEqual(unwrap(raw), raw)


class ExtractFieldTests(unittest.TestCase):
    def test_a_top_level_field(self):
        self.assertEqual(
            extract_field(json.dumps({"description": "hi"}), "description"), "hi"
        )

    def test_a_dotted_path_and_a_list_index(self):
        text = json.dumps({"attachments": [{"url": "u0"}, {"url": "u1"}]})
        self.assertEqual(extract_field(text, "attachments.1.url"), "u1")

    def test_a_non_string_value_is_serialized_readably(self):
        got = extract_field(json.dumps({"labels": ["a", "b"]}), "labels")
        self.assertEqual(json.loads(got), ["a", "b"])

    def test_a_missing_key_names_the_alternatives(self):
        text = json.dumps({"title": "t", "description": "d"})
        with self.assertRaises(ReadResultError) as caught:
            extract_field(text, "body")
        message = str(caught.exception)
        self.assertIn("no key 'body'", message)
        self.assertIn("description", message)

    def test_a_bad_list_index_is_a_clean_error(self):
        text = json.dumps({"a": [1]})
        with self.assertRaises(ReadResultError):
            extract_field(text, "a.7")

    def test_descending_into_a_scalar_is_a_clean_error(self):
        with self.assertRaises(ReadResultError):
            extract_field(json.dumps({"a": 1}), "a.b")

    def test_a_non_json_payload_says_so(self):
        with self.assertRaises(ReadResultError) as caught:
            extract_field("plain text", "description")
        self.assertIn("not JSON", str(caught.exception))

    def test_trailing_text_after_the_json_is_ignored_with_a_note(self):
        # A strict `json.loads` refused this payload as "Extra data" even though
        # the field was right there at its head.
        text = '  {"status": "Todo"}\n\nAdvisory: something appended.\n'
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(extract_field(text, "status"), "Todo")
        self.assertIn("trailing text", err.getvalue())

    def test_prose_opening_with_a_json_scalar_is_still_not_json(self):
        with self.assertRaises(ReadResultError) as caught:
            extract_field("1. First item\n2. Second item\n", "status")
        self.assertIn("not JSON", str(caught.exception))
        self.assertIn("--grep", str(caught.exception))

    def test_leading_text_before_the_json_is_skipped_with_a_note(self):
        # Mixed text plus JSON: a status line, then the payload. A parse that
        # demanded the JSON at the head refused the field outright.
        text = 'linear-issue | 1 issue\n{"status": "Todo", "id": 7}\n'
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(extract_field(text, "status"), "Todo")
        self.assertIn("leading text", err.getvalue())

    def test_a_bracket_in_the_leading_prose_is_passed_over(self):
        text = '[exited with code 0] {placeholder}\n{"pr": {"number": 9}}\n'
        with redirect_stderr(io.StringIO()):
            self.assertEqual(extract_field(text, "pr.number"), "9")

    def test_leading_prose_with_a_scalar_head_finds_the_object(self):
        text = '1 result:\n["a", "b"]\n'
        with redirect_stderr(io.StringIO()):
            self.assertEqual(extract_field(text, "1"), "b")

    def test_truncated_json_raises_rather_than_reading_an_inner_record(self):
        # Walking on past a broken payload's own `{"issues": [` prefix found
        # the first complete inner record and returned its `id` as the answer.
        broken = '{"issues": [{"id": 1, "title": "first"}, {"id": 2, "ti'
        for text in (broken, "fetched 2 rows\n" + broken):
            with self.subTest(text=text[:16]):
                with self.assertRaises(ReadResultError) as caught:
                    extract_field(text, "id")
                self.assertIn("truncated or malformed", str(caught.exception))

    def test_a_timestamped_or_counted_status_line_is_skipped(self):
        # Each bracket fails past its first character, like broken JSON, but
        # the payload starts the next line.
        for head in ("[2026-12-10 10:00:01] fetched", "[1/3] fetching"):
            with self.subTest(head=head):
                with redirect_stderr(io.StringIO()):
                    text = head + '\n{"ok": true}\n'
                    self.assertEqual(extract_field(text, "ok"), "true")

    def test_a_record_inside_a_broken_line_is_not_taken(self):
        # A missing comma fails mid-text, not at its end. After it only a
        # candidate starting a line counts, so the complete `{"id": 3}` later on
        # the broken line is passed over.
        text = 'log line\n{"a": 1 "b": [{"id": 3}]}\n'
        with self.assertRaises(ReadResultError) as caught:
            extract_field(text, "id")
        self.assertIn("truncated or malformed", str(caught.exception))

    def test_a_spaced_prose_brace_is_still_passed_over(self):
        text = '{ placeholder } then [ note ]\n{"ok": true}\n'
        with redirect_stderr(io.StringIO()):
            self.assertEqual(extract_field(text, "ok"), "true")

    def test_the_cli_field_tolerates_leading_text(self):
        path = _plain('fetched 1 row\n{"status": "In Review"}\n')
        rc, out, err = _invoke(path, "--field", "status")
        self.assertEqual((rc, out), (0, "In Review\n"))
        self.assertIn("leading text", err)

    def test_the_cli_field_tolerates_trailing_text(self):
        path = _plain('{"status": "In Review"}\ntrailing prose')
        rc, out, _ = _invoke(path, "--field", "status")
        self.assertEqual((rc, out), (0, "In Review\n"))

    def test_a_backgrounded_verdict_with_the_exit_trailer_selects(self):
        # The shape a backgrounded `wait_for_checks.py --queue` leaves: an
        # indented verdict, then the harness's exit line. It was refused as
        # "Extra data" on every dequeue verdict before the leading-value parse.
        verdict = '{\n  "conclusion": "dequeued",\n  "pr": 285\n}\n'
        path = _plain(verdict + "\n[exited with code 1]\n")
        rc, out, _ = _invoke(path, "--field", "conclusion")
        self.assertEqual((rc, out), (0, "dequeued\n"))


class TailTests(unittest.TestCase):
    def test_the_last_n_lines_come_back_numbered(self):
        path = _plain("one\ntwo\nthree\nfour\n")
        rc, out, err = _invoke(path, "--tail", "2")
        self.assertEqual((rc, out), (0, "3:three\n4:four\n"))
        self.assertIn("last 2 of 4", err)

    def test_a_tail_longer_than_the_payload_returns_all_of_it(self):
        path = _plain("only\nlines\n")
        _, out, _ = _invoke(path, "--tail", "50")
        self.assertEqual(out, "1:only\n2:lines\n")

    def test_a_non_positive_tail_is_a_usage_error(self):
        code, err = _invoke_usage_error(_plain("x\n"), "--tail", "0")
        self.assertEqual(code, 2)
        self.assertIn("--tail", err)


class HeadTests(unittest.TestCase):
    def test_the_first_n_lines_come_back_numbered(self):
        path = _plain("one\ntwo\nthree\nfour\n")
        rc, out, err = _invoke(path, "--head", "2")
        self.assertEqual((rc, out), (0, "1:one\n2:two\n"))
        self.assertIn("first 2 of 4", err)

    def test_a_head_longer_than_the_payload_returns_all_of_it(self):
        path = _plain("only\nlines\n")
        _, out, _ = _invoke(path, "--head", "50")
        self.assertEqual(out, "1:only\n2:lines\n")

    def test_a_non_positive_head_is_a_usage_error(self):
        code, err = _invoke_usage_error(_plain("x\n"), "--head", "0")
        self.assertEqual(code, 2)
        self.assertIn("--head", err)

    def test_head_and_tail_are_exclusive(self):
        code, _ = _invoke_usage_error(_plain("x\n"), "--head", "1", "--tail", "1")
        self.assertEqual(code, 2)


class HeadingsTests(unittest.TestCase):
    def test_headings_carry_line_numbers_and_depth_indent(self):
        got = headings(BODY.splitlines())
        self.assertEqual(
            got,
            ["3:Part 1 — first", "8:  Part 1 detail", "12:Part 2 — second"],
        )

    def test_a_hash_inside_prose_is_not_a_heading(self):
        self.assertEqual(headings(["a # b", "#nospace"]), [])


#: A pool-survey shape: two levers, each with its own internal headings below its
#: identifier. This is what the retired trim-lever listing emitted, and the case
#: `--max-depth` exists for — the identifier lines are the answer, the per-lever
#: internals are consumed later and selectively through `--sections`.
POOL_DUMP = """# Trim levers

## ENG-1001 | Slice the dispatcher

### The lever

Body.

#### Deeper still

More.

## ENG-1002 | Anchor the sweep

### The lever

Body.

### Cost label

context
"""


class HeadingsMaxDepthTests(unittest.TestCase):
    def test_depth_two_returns_the_identifier_lines_only(self):
        # The measured case: 116 headings where 32 were wanted.
        got = headings(POOL_DUMP.splitlines(), 2)
        self.assertEqual(
            got,
            [
                "1:Trim levers",
                "3:  ENG-1001 | Slice the dispatcher",
                "13:  ENG-1002 | Anchor the sweep",
            ],
        )

    def test_depth_one_returns_only_the_top_heading(self):
        self.assertEqual(headings(POOL_DUMP.splitlines(), 1), ["1:Trim levers"])

    def test_no_depth_returns_everything_as_before(self):
        # The filter is opt-in; the default must not change.
        self.assertEqual(
            len(headings(POOL_DUMP.splitlines())),
            len(headings(POOL_DUMP.splitlines(), 4)),
        )
        self.assertEqual(len(headings(POOL_DUMP.splitlines())), 7)

    def test_a_depth_deeper_than_the_document_keeps_every_heading(self):
        self.assertEqual(
            headings(POOL_DUMP.splitlines(), 9), headings(POOL_DUMP.splitlines())
        )

    def test_the_indent_still_reflects_true_depth_not_the_filter(self):
        # A depth-2 heading stays indented one level even when depth 1 is the
        # shallowest thing shown, so the map cannot imply a flatter document
        # than the file has.
        got = headings(POOL_DUMP.splitlines(), 2)
        self.assertTrue(got[1].startswith("3:  ENG-1001"))


class SectionTests(unittest.TestCase):
    def test_a_section_runs_to_the_next_heading_of_the_same_depth(self):
        block, start = section(BODY.splitlines(), "Part 1 —")
        self.assertEqual(start, 3)
        # Its own nested subsection comes with it; the next part does not.
        self.assertIn("## Part 1 detail", block)
        self.assertIn("nested under one", block)
        self.assertNotIn("# Part 2 — second", block)

    def test_an_ambiguous_pattern_is_refused_rather_than_guessed(self):
        # "Part 1" matches both the part and its subsection. Silently taking the
        # first would return the wrong block for `--section 'Part 2'` on a body
        # that also has a `Part 24`.
        with self.assertRaises(ReadResultError) as caught:
            section(BODY.splitlines(), "Part 1")
        message = str(caught.exception)
        self.assertIn("2 headings match", message)
        self.assertIn("narrow the pattern", message)

    def test_the_last_section_runs_to_the_end(self):
        block, _ = section(BODY.splitlines(), "Part 2")
        self.assertEqual(block[-1], "body of two")

    def test_matching_is_case_insensitive(self):
        block, _ = section(BODY.splitlines(), "part 2")
        self.assertIn("body of two", block)

    def test_no_match_points_at_the_navigation_mode(self):
        with self.assertRaises(ReadResultError) as caught:
            section(BODY.splitlines(), "Part 40")
        self.assertIn("--headings", str(caught.exception))

    def test_a_bad_regex_is_a_clean_error(self):
        with self.assertRaises(ReadResultError):
            section(BODY.splitlines(), "Part (")


class SectionsTests(unittest.TestCase):
    """`--sections` is the deliberate multi-match form. `--section`'s
    ambiguity refusal is right for a single read and stops applying at the
    scale where slicing matters most: a fold needs the same two headings out
    of every lever in a dump, which is N matches by construction — so the
    refusal fires and the compliant-looking move becomes reading the whole
    file. One pass spent ~8.5k across 7 slice calls for exactly this."""

    def test_a_nested_match_is_not_emitted_twice(self):
        """A parent block already contains its children, so a child heading
        that also matches was emitted a second time — duplicating every line
        between the two. Payload inflation in the tool whose whole purpose is
        shrinking a payload.
        """
        lines = [
            "## Levers",
            "parent prose",
            "### Levers detail",
            "child prose",
            "## After",
            "tail",
        ]
        out, count = rr.sections(lines, "Levers")
        self.assertEqual(count, 1)
        self.assertEqual(out, lines[0:4])
        self.assertEqual(out.count("child prose"), 1)

    def test_two_disjoint_matches_are_both_emitted(self):
        """The complement, so the de-duplication cannot swallow a real second
        block: siblings at the same depth are not nested and both belong.
        """
        lines = [
            "## Lever one",
            "a",
            "## Unrelated",
            "b",
            "## Lever two",
            "c",
        ]
        out, count = rr.sections(lines, "Lever")
        self.assertEqual(count, 2)
        self.assertEqual(out, ["## Lever one", "a", "## Lever two", "c"])

    def test_every_matching_block_is_returned_in_file_order(self):
        block, count = sections(BODY.splitlines(), "Part 1")
        # The part and its nested subsection — the pair `--section` refuses to
        # choose between — arrive as ONE block, because the parent's block
        # already runs past the child. This asserted `count == 2` and two
        # `assertIn`s, which stayed green while the child's lines were emitted
        # a second time: `assertIn` cannot see a duplicate.
        self.assertEqual(count, 1)
        self.assertIn("# Part 1 — first", block)
        self.assertIn("## Part 1 detail", block)
        self.assertEqual(block.count("## Part 1 detail"), 1)

    def test_it_does_not_refuse_an_ambiguous_pattern(self):
        """The whole point: what `--section` calls ambiguous is what this mode
        is for. `--section` still refuses; `--sections` answers — with the
        nested pair folded into the single block that contains both."""
        with self.assertRaises(ReadResultError):
            section(BODY.splitlines(), "Part 1")
        block, count = sections(BODY.splitlines(), "Part 1")
        self.assertEqual(count, 1)
        self.assertTrue(block)

    def test_a_single_match_still_works(self):
        block, count = sections(BODY.splitlines(), "Part 2")
        self.assertEqual(count, 1)
        self.assertIn("body of two", block)

    def test_each_block_is_bounded_the_way_section_bounds_it(self):
        """A matched block runs to the next heading of the same or shallower
        depth — so a matched part does not swallow the part after it."""
        block, _ = sections(BODY.splitlines(), "Part 1 —")
        self.assertNotIn("# Part 2 — second", block)

    def test_no_match_points_at_the_navigation_mode(self):
        with self.assertRaises(ReadResultError) as caught:
            sections(BODY.splitlines(), "Part 40")
        self.assertIn("--headings", str(caught.exception))

    def test_a_bad_regex_is_a_clean_error(self):
        with self.assertRaises(ReadResultError) as caught:
            sections(BODY.splitlines(), "Part (")
        self.assertIn("--sections", str(caught.exception))


FENCED_BODY = "\n".join(
    [
        "# Part 1 — first",
        "",
        "```sh",
        "# this is a shell comment, not a heading",
        "make lint",
        "```",
        "",
        "still inside part 1",
        "",
        "# Part 2 — second",
        "",
        "body of two",
    ]
)


class FencedCodeTests(unittest.TestCase):
    """A `#` inside a code fence is not a heading.

    These payloads are Linear issue bodies full of ```sh / ```json blocks whose
    lines routinely begin with `#`. Read as depth-1 headings, they ended a section
    early — so `--section` returned a silently truncated block and `--headings`
    listed phantom entries. Caught in review.
    """

    def test_a_hash_inside_a_fence_is_not_listed_as_a_heading(self):
        got = headings(FENCED_BODY.splitlines())
        self.assertEqual(got, ["1:Part 1 — first", "10:Part 2 — second"])

    def test_a_section_is_not_truncated_by_a_fenced_comment(self):
        block, _ = section(FENCED_BODY.splitlines(), "Part 1")
        self.assertIn("make lint", block)
        # The line AFTER the fence is the proof: a phantom heading would have
        # ended the section inside the code block and dropped this.
        self.assertIn("still inside part 1", block)
        self.assertNotIn("body of two", block)

    def test_a_tilde_fence_is_tracked_too(self):
        body = ["# H", "~~~", "# not a heading", "~~~", "after"]
        self.assertEqual(headings(body), ["1:H"])

    def test_an_unclosed_fence_warns_rather_than_going_silent(self):
        # An unclosed fence swallows every later heading, so `--headings` returns
        # a short list that reads as complete. A truncated spill is a documented
        # input to this tool, so this is reachable — say so.
        body = ["# H1", "```sh", "# not a heading", "make lint"]
        err = io.StringIO()
        with redirect_stderr(err):
            got = headings(body)
        self.assertEqual(got, ["1:H1"])
        self.assertIn("unclosed code fence", err.getvalue())

    def test_a_balanced_fence_warns_about_nothing(self):
        err = io.StringIO()
        with redirect_stderr(err):
            headings(FENCED_BODY.splitlines())
        self.assertNotIn("unclosed", err.getvalue())

    def test_grep_still_sees_inside_a_fence(self):
        # Fence tracking scopes HEADING detection only — grep is a text search
        # and must not start hiding lines.
        got = rr.grep(FENCED_BODY.splitlines(), "shell comment", 0)
        self.assertEqual(len(got), 1)


class GrepTests(unittest.TestCase):
    def test_zero_context_is_the_default(self):
        got = rr.grep(BODY.splitlines(), "Fingerprint", 0)
        self.assertEqual(got, ["5:**Fingerprint**: a:one"])

    def test_context_widens_the_window(self):
        got = rr.grep(BODY.splitlines(), "Fingerprint", 1)
        self.assertEqual(len(got), 3)

    def test_separated_runs_are_marked(self):
        got = rr.grep(BODY.splitlines(), "^# Part", 0)
        self.assertEqual(got, ["3:# Part 1 — first", "--", "12:# Part 2 — second"])

    def test_no_match_returns_nothing(self):
        self.assertEqual(rr.grep(BODY.splitlines(), "absent", 2), [])


class SliceTests(unittest.TestCase):
    def test_a_range_is_inclusive_and_one_indexed(self):
        self.assertEqual(rr.parse_slice("3:5", 20), (3, 5))

    def test_open_sides_default_to_the_ends(self):
        self.assertEqual(rr.parse_slice(":4", 20), (1, 4))
        self.assertEqual(rr.parse_slice("18:", 20), (18, 20))

    def test_a_range_past_the_end_is_clamped_not_refused(self):
        self.assertEqual(rr.parse_slice("19:900", 20), (19, 20))

    def test_a_malformed_range_is_a_clean_error(self):
        for spec in ("5", "a:b", "19:2"):
            with self.assertRaises(ReadResultError):
                rr.parse_slice(spec, 20)

    def test_a_negative_bound_says_what_is_wrong(self):
        # `1:-1` is a Python habit meaning "all but the last"; clamping it
        # reported "start is past end", which misstates the mistake.
        with self.assertRaises(ReadResultError) as caught:
            rr.parse_slice("1:-1", 20)
        self.assertIn("negative bound", str(caught.exception))

    def test_a_dropped_envelope_block_is_announced(self):
        raw = json.dumps([{"type": "text", "text": "kept"}, {"type": "image"}])
        err = io.StringIO()
        with redirect_stderr(err):
            got = unwrap(raw)
        self.assertEqual(got, "kept")
        self.assertIn("non-text block(s)", err.getvalue())


class CliTests(unittest.TestCase):
    def test_headings_over_a_persisted_linear_body(self):
        path = _persisted({"description": BODY})
        rc, out, err = _invoke(path, "--field", "description", "--headings")
        self.assertEqual(rc, 0)
        self.assertIn("Part 2 — second", out)
        self.assertNotIn("body of two", out)
        self.assertIn("3 heading(s)", err)

    def test_max_depth_narrows_the_map_and_says_what_it_hid(self):
        path = _persisted({"description": POOL_DUMP})
        rc, out, err = _invoke(
            path, "--field", "description", "--headings", "--max-depth", "2"
        )
        self.assertEqual(rc, 0)
        self.assertIn("ENG-1001 | Slice the dispatcher", out)
        self.assertNotIn("Cost label", out)
        # The count of hidden headings is the part that keeps a filtered map from
        # reading as a complete one.
        self.assertIn("depth <= 2", err)
        self.assertIn("4 deeper hidden", err)

    def test_max_depth_without_headings_is_refused_not_ignored(self):
        path = _persisted({"description": POOL_DUMP})
        code, err = _invoke_usage_error(
            path, "--field", "description", "--slice", "1:3", "--max-depth", "2"
        )
        self.assertEqual(code, 2)
        self.assertIn("--max-depth applies to --headings", err)

    def test_a_zero_max_depth_is_refused(self):
        # No heading has zero hashes, so this would silently return nothing —
        # indistinguishable from a document with no headings at all.
        path = _persisted({"description": POOL_DUMP})
        code, err = _invoke_usage_error(
            path, "--field", "description", "--headings", "--max-depth", "0"
        )
        self.assertEqual(code, 2)
        self.assertIn("at least 1", err)

    def test_section_emits_one_part_only(self):
        path = _persisted({"description": BODY})
        rc, out, _ = _invoke(path, "--field", "description", "--section", "Part 2")
        self.assertEqual(rc, 0)
        self.assertIn("body of two", out)
        self.assertNotIn("body of one", out)

    def test_count_reports_size_without_emitting_the_payload(self):
        path = _persisted({"description": BODY})
        rc, out, _ = _invoke(path, "--field", "description", "--count")
        self.assertEqual(rc, 0)
        self.assertIn("heading(s)", out)
        self.assertNotIn("body of one", out)

    def test_diff_reports_only_what_changed(self):
        old = _persisted({"description": BODY})
        new = _persisted({"description": BODY + "\n\nan appended addendum"})
        rc, out, err = _invoke(new, "--field", "description", "--diff", old)
        self.assertEqual(rc, 0)
        self.assertIn("+an appended addendum", out)
        # The unchanged bulk stays out of the output — the whole reason the mode
        # exists is that re-reading an amended body costs as much as the first read.
        self.assertNotIn("Intro prose.", out)
        self.assertIn("diff line(s)", err)

    def test_diff_of_identical_payloads_says_so(self):
        a = _persisted({"description": BODY})
        b = _persisted({"description": BODY})
        rc, out, err = _invoke(b, "--field", "description", "--diff", a)
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")
        self.assertIn("identical", err)

    def test_it_works_on_a_plain_file_with_no_envelope(self):
        rc, out, _ = _invoke(_plain(BODY), "--grep", "Fingerprint")
        self.assertEqual(rc, 0)
        self.assertIn("a:one", out)

    def test_no_mode_and_no_field_is_refused_with_the_list_of_modes(self):
        with self.assertRaises(ReadResultError) as caught:
            _invoke(_plain(BODY))
        self.assertIn("--headings", str(caught.exception))
        # The refusal names the --field-alone shortcut, so a reader who wanted
        # one scalar doesn't have to guess a mode for it.
        self.assertIn("--field", str(caught.exception))

    def test_field_alone_prints_a_short_field(self):
        # The commonest real use: one scalar back out of a spilled MCP echo,
        # e.g. an issue's status after a state-only write.
        rc, out, err = _invoke(_persisted({"status": "In Review"}), "--field", "status")
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "In Review")
        self.assertIn("field status", err)

    def test_field_alone_prints_the_head_of_a_long_field(self):
        # Deliberately a head-plus-notice rather than a refusal: `--field` on a
        # long field is a whole-read wearing a slicing tool's clothes, and it
        # does not look like one at the call site. One session's three largest
        # results were the same issue body read three times through this flag.
        long_field = "\n".join(f"line {i}" for i in range(50))
        rc, out, _ = _invoke(
            _persisted({"description": long_field}), "--field", "description"
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(out.splitlines()), rr.FIELD_PRINT_MAX_LINES)
        self.assertIn("line 0", out)
        self.assertNotIn("line 49", out)

    def test_the_long_field_summary_names_the_withheld_count_and_the_flags(self):
        long_field = "\n".join(f"line {i}" for i in range(50))
        _, _, err = _invoke(
            _persisted({"description": long_field}), "--field", "description"
        )
        self.assertIn(str(50 - rr.FIELD_PRINT_MAX_LINES), err)
        self.assertIn("withheld", err)
        self.assertIn("NOT a slice", err)
        self.assertIn("--headings", err)

    def test_field_alone_prints_a_field_exactly_at_the_cap(self):
        # The boundary is inclusive: refusing at exactly the cap would make the
        # documented limit off by one.
        at_cap = "\n".join(f"line {i}" for i in range(rr.FIELD_PRINT_MAX_LINES))
        rc, out, _ = _invoke(_persisted({"body": at_cap}), "--field", "body")
        self.assertEqual(rc, 0)
        self.assertEqual(len(out.splitlines()), rr.FIELD_PRINT_MAX_LINES)

    def test_an_explicit_mode_still_wins_over_field_alone(self):
        # --field is checked last, so it never shadows a mode the caller asked
        # for on the same command line.
        rc, out, err = _invoke(
            _persisted({"status": "In Review"}), "--field", "status", "--count"
        )
        self.assertEqual(rc, 0)
        self.assertIn("character(s)", out)
        self.assertIn("count", err)

    def test_a_missing_file_is_a_clean_error(self):
        with self.assertRaises(ReadResultError) as caught:
            _invoke("/nonexistent/nope.json", "--count")
        self.assertIn("cannot read", str(caught.exception))

    def test_main_turns_an_error_into_exit_two(self):
        argv = ["read_result.py", "/nonexistent/nope.json", "--count"]
        with mock_argv(argv):
            with redirect_stderr(io.StringIO()) as err:
                rc = rr.main()
        self.assertEqual(rc, 2)
        self.assertIn("error:", err.getvalue())


class SpillTests(unittest.TestCase):
    def setUp(self):
        self.dest = Path(tempfile.mkdtemp()) / "spec.md"

    def test_the_payload_lands_on_disk_verbatim(self):
        src = _persisted({"description": BODY})
        _invoke(src, "--field", "description", "--spill", str(self.dest))
        self.assertEqual(self.dest.read_text(encoding="utf-8"), BODY)

    def test_stdout_carries_the_heading_map_and_NOT_the_body(self):
        # The whole point of the flag: the body goes to disk, only the map is
        # echoed. A spill that printed the payload would cost what it saves.
        src = _persisted({"description": BODY})
        _, out, _ = _invoke(src, "--field", "description", "--spill", str(self.dest))
        self.assertIn("Part 1", out)
        self.assertIn("Part 2", out)
        self.assertNotIn("body of one", out)
        self.assertNotIn("nested under one", out)

    def test_the_summary_names_the_destination_and_the_follow_up_form(self):
        src = _persisted({"description": BODY})
        _, _, err = _invoke(src, "--field", "description", "--spill", str(self.dest))
        self.assertIn(str(self.dest), err)
        self.assertIn("--section", err)
        # The failure this flag exists to fix is re-reading one body through
        # --field, so the summary has to say not to.
        self.assertIn("do NOT re-run --field", err)

    def test_a_second_spill_of_identical_content_reports_unchanged(self):
        src = _persisted({"description": BODY})
        _invoke(src, "--field", "description", "--spill", str(self.dest))
        _, _, err = _invoke(src, "--field", "description", "--spill", str(self.dest))
        self.assertIn("unchanged", err)

    def test_a_changed_payload_overwrites_and_says_written(self):
        _invoke(_plain("old text"), "--spill", str(self.dest))
        _, _, err = _invoke(_plain("new text"), "--spill", str(self.dest))
        self.assertIn("written", err)
        self.assertEqual(self.dest.read_text(encoding="utf-8"), "new text")

    def test_a_missing_parent_directory_is_created(self):
        nested = self.dest.parent / "a" / "b" / "spec.md"
        _invoke(_plain("payload"), "--spill", str(nested))
        self.assertEqual(nested.read_text(encoding="utf-8"), "payload")

    def test_a_payload_with_no_headings_points_at_grep_instead(self):
        _, out, err = _invoke(
            _plain("just prose\nmore prose"), "--spill", str(self.dest)
        )
        self.assertEqual(out, "")
        self.assertIn("No headings", err)
        self.assertIn("--grep", err)

    def test_the_heading_map_is_bounded(self):
        many = "\n".join(f"# Heading {i}" for i in range(rr.SPILL_HEADING_MAX + 15))
        _, out, err = _invoke(_plain(many), "--spill", str(self.dest))
        self.assertEqual(len(out.splitlines()), rr.SPILL_HEADING_MAX)
        self.assertIn("15 not listed", err)

    def test_an_unwritable_destination_is_a_clean_error(self):
        with self.assertRaises(ReadResultError) as caught:
            _invoke(_plain("payload"), "--spill", "/nonexistent-root/x/spec.md")
        self.assertIn("cannot write", str(caught.exception))

    def test_spill_is_exclusive_with_another_mode(self):
        with self.assertRaises(SystemExit):
            _invoke(_plain("x"), "--spill", str(self.dest), "--count")


class mock_argv:  # noqa: N801 — a tiny context manager, not a class API
    def __init__(self, argv):
        self.argv = argv

    def __enter__(self):
        self.saved = sys.argv
        sys.argv = self.argv

    def __exit__(self, *exc):
        sys.argv = self.saved
        return False


if __name__ == "__main__":
    unittest.main()
