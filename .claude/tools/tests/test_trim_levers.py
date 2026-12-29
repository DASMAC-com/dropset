#!/usr/bin/env python3
# cspell:word noseparator
"""Unit tests for trim_levers.py.

Every network call goes through ``_post``, so the probe tests patch that one
seam. ``compose`` touches no API and is tested on embedded parts files.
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
from unittest import mock


import estimate_field
import grows_field
import trim_levers as tl
from trim_levers import TrimLeversError, run, validate_fingerprint

ENV = {"DROPSET_LINEAR_API_KEY": "key"}


def _node(
    identifier="ENG-1",
    title="A batch",
    state="Backlog",
    milestone=None,
    fingerprint="a:b",
    state_type="backlog",
    description=None,
):
    if description is None:
        description = f"Prose.\n\n**Fingerprint**: {fingerprint}\n"
    return {
        "identifier": identifier,
        "url": f"https://linear.app/dasmac/issue/{identifier}",
        "title": title,
        "description": description,
        "state": {"name": state, "type": state_type},
        "projectMilestone": {"name": milestone} if milestone else None,
    }


def _page(nodes, has_next=False, cursor=None):
    return {
        "issues": {
            "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
            "nodes": nodes,
        }
    }


def _run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = run(["trim_levers.py", *argv])
        except TrimLeversError as exc:
            print(f"error: {exc}", file=sys.stderr)
            code = 2
    return code, out.getvalue(), err.getvalue()


class FingerprintTests(unittest.TestCase):
    """The dedup key. If it is wrong, refiling protection is gone."""

    def test_a_well_formed_key_passes(self):
        self.assertEqual(
            validate_fingerprint(" session-metrics:search-scope-axis "),
            "session-metrics:search-scope-axis",
        )

    def test_a_dotted_domain_token_is_refused(self):
        with self.assertRaises(TrimLeversError) as caught:
            validate_fingerprint("http.rs:timeout")
        self.assertIn("linkifies", str(caught.exception))
        self.assertIn("feeds-http", str(caught.exception))

    def test_a_dot_in_the_slug_half_is_allowed(self):
        self.assertEqual(
            validate_fingerprint("claude-tools:review_diff.py-drift"),
            "claude-tools:review_diff.py-drift",
        )

    def test_a_wait_fingerprint_with_a_colon_separated_slug_passes(self):
        self.assertEqual(
            validate_fingerprint("wait:operator:review-pr-merge-queue"),
            "wait:operator:review-pr-merge-queue",
        )

    def test_malformed_keys_are_refused(self):
        for key in (
            "noseparator",
            "   ",
            "Session-Metrics:Foo",
            "wait::cause",
            "wait:op::cause",
            "wait:operator:",
            "wait:Operator:x",
        ):
            with self.subTest(key=key), self.assertRaises(TrimLeversError):
                validate_fingerprint(key)


class ProbeTests(unittest.TestCase):
    def test_the_filter_searches_the_project_bodies_for_the_fingerprint(self):
        seen = []

        def fake(api_key, query, variables):
            seen.append(variables)
            return _page([_node()])

        with mock.patch.object(tl, "_post", side_effect=fake):
            tl.probe("k", "proj", "a:b")
        # The project constraint rides inside every branch, so the read stays
        # project-scoped however Linear combines a sibling `or`.
        self.assertEqual(
            seen[0]["filter"],
            {
                "or": [
                    {
                        "project": {"id": {"eq": "proj"}},
                        "description": {"contains": "a:b"},
                    }
                ]
            },
        )

    def test_many_keys_share_one_read_and_split_their_matches(self):
        nodes = [
            _node("ENG-1", fingerprint="a:b"),
            _node("ENG-2", description="**Fingerprint**: a:c\n**Fingerprint**: a:b\n"),
        ]
        seen = []

        def fake(api_key, query, variables):
            seen.append(variables["filter"])
            return _page(nodes)

        with mock.patch.object(tl, "_post", side_effect=fake):
            got = tl.probe_many("k", "proj", ["a:b", "a:c", "a:d", "a:b"])
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(seen[0]["or"]), 3)
        self.assertEqual(
            {k: [n["identifier"] for n in v] for k, v in got.items()},
            {"a:b": ["ENG-1", "ENG-2"], "a:c": ["ENG-2"], "a:d": []},
        )

    def test_keys_past_one_chunk_take_another_read(self):
        keys = [f"a:k{i}" for i in range(tl.PROBE_CHUNK + 1)]
        seen = []

        def fake(api_key, query, variables):
            seen.append(len(variables["filter"]["or"]))
            # The same issue in both chunks' reads is counted once.
            return _page([_node("ENG-5", fingerprint="a:k0")])

        with mock.patch.object(tl, "_post", side_effect=fake):
            got = tl.probe_many("k", "proj", keys)
        self.assertEqual(seen, [tl.PROBE_CHUNK, 1])
        self.assertEqual([n["identifier"] for n in got["a:k0"]], ["ENG-5"])

    def test_resolved_and_archived_issues_are_searched_too(self):
        # A rejection is a canceled issue, and it must stay permanent.
        self.assertIn("includeArchived: true", tl._PROBE_QUERY)

    def test_the_probe_follows_the_cursor(self):
        pages = [_page([_node("ENG-1")], True, "c1"), _page([_node("ENG-2")])]
        calls = []

        def fake(api_key, query, variables):
            calls.append(variables.get("after"))
            return pages[len(calls) - 1]

        with mock.patch.object(tl, "_post", side_effect=fake):
            got = tl.probe("k", "proj", "a:b")
        self.assertEqual([n["identifier"] for n in got], ["ENG-1", "ENG-2"])
        self.assertEqual(calls, [None, "c1"])

    def test_a_nested_slug_is_not_a_match(self):
        longer = _node("ENG-9", fingerprint="a:search-scope-axis")
        with mock.patch.object(tl, "_post", return_value=_page([longer])):
            self.assertEqual(tl.probe("k", "proj", "a:search-scope"), [])

    def test_a_fingerprint_only_mentioned_in_prose_is_not_a_match(self):
        prose = _node("ENG-9", description="See **Fingerprint**: a:b inline.\n")
        with mock.patch.object(tl, "_post", return_value=_page([prose])):
            self.assertEqual(tl.probe("k", "proj", "a:b"), [])

    def test_a_full_page_with_no_pageinfo_is_refused(self):
        nodes = [_node(f"ENG-{k}") for k in range(tl.PAGE_SIZE)]
        with mock.patch.object(tl, "_post", return_value={"issues": {"nodes": nodes}}):
            with self.assertRaises(TrimLeversError) as caught:
                tl.probe("k", "proj", "a:b")
        self.assertIn("no pageInfo", str(caught.exception))


class ProbeCliTests(unittest.TestCase):
    def test_none_exits_one(self):
        with (
            mock.patch.dict(os.environ, ENV),
            mock.patch.object(tl, "_post", return_value=_page([])),
        ):
            code, out, _ = _run(["probe", "--fingerprint", "a:b"])
        self.assertEqual((code, out.strip()), (1, "NONE a:b"))

    def test_a_rejection_prints_its_state_and_never_the_body(self):
        node = _node(
            "ENG-7",
            state="Canceled",
            state_type="canceled",
            description="SECRET BODY\n\n**Fingerprint**: a:b\n",
        )
        with (
            mock.patch.dict(os.environ, ENV),
            mock.patch.object(tl, "_post", return_value=_page([node])),
        ):
            code, out, _ = _run(["probe", "--fingerprint", "a:b"])
        self.assertEqual(code, 0)
        self.assertIn("MATCH a:b ENG-7 [Canceled:canceled] [-]", out)
        self.assertNotIn("SECRET BODY", out)

    def test_a_keys_file_prints_one_verdict_per_key_and_exits_one_on_any_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            keys = os.path.join(tmp, "keys.txt")
            with open(keys, "w", encoding="utf-8") as fh:
                fh.write("a:b\n\n a:c \n")
            with (
                mock.patch.dict(os.environ, ENV),
                mock.patch.object(tl, "_post", return_value=_page([_node()])),
            ):
                code, out, _ = _run(
                    ["probe", "--fingerprints-file", keys, "--fingerprint", "a:b"]
                )
        lines = out.strip().splitlines()
        self.assertEqual(code, 1)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("MATCH a:b ENG-1 "))
        self.assertEqual(lines[1], "NONE a:c")

    def test_one_bad_key_refuses_the_whole_set_before_any_request(self):
        with mock.patch.dict(os.environ, ENV), mock.patch.object(tl, "_post") as post:
            code, _, _ = _run(
                ["probe", "--fingerprint", "a:b", "--fingerprint", "http.rs:x"]
            )
        self.assertEqual(code, 2)
        post.assert_not_called()

    def test_an_empty_keys_file_is_refused_not_read_as_all_matched(self):
        with tempfile.TemporaryDirectory() as tmp:
            keys = os.path.join(tmp, "keys.txt")
            with open(keys, "w", encoding="utf-8") as fh:
                fh.write("\n  \n")
            with (
                mock.patch.dict(os.environ, ENV),
                mock.patch.object(tl, "_post") as post,
            ):
                code, out, err = _run(["probe", "--fingerprints-file", keys])
        self.assertEqual((code, out), (2, ""))
        self.assertIn("empty", err)
        post.assert_not_called()

    def test_probe_with_no_key_is_refused(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            tl._parse_args(["trim_levers.py", "probe"])

    def test_a_dotted_domain_is_refused_before_any_request(self):
        with mock.patch.dict(os.environ, ENV), mock.patch.object(tl, "_post") as post:
            code, _, err = _run(["probe", "--fingerprint", "http.rs:x"])
        self.assertEqual(code, 2)
        self.assertIn("linkifies", err)
        post.assert_not_called()

    def test_the_retired_subcommands_are_gone(self):
        for cmd in ("file", "append-evidence", "list"):
            with self.subTest(cmd=cmd), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    tl._parse_args(["trim_levers.py", cmd])


SIZE = "**Part estimate**: \\~40 changed lines, \\~10 in tests\n"

PARTS = (
    "## a:first | First part\n"
    "\n"
    "# Lever\n"
    "\n"
    "Do the thing.\n"
    "\n"
    "```md\n"
    "# not a heading\n"
    "**Fingerprint**: x:quoted-example\n"
    "```\n"
    "\n" + SIZE + "\n"
    "## a:second | Second part\n"
    "\n"
    "Do the other thing.\n"
    "\n" + SIZE + "\n"
    "**Fingerprint**: a:second\n"
    "\n"
    "## b:third | Third part\n"
    "\n"
    "Do a third thing.\n"
    "\n" + SIZE
)

GROUPS = [
    {"title": "Claude: context economy", "parts": ["a:first", "a:second"]},
    {"title": "Claude: filing conventions", "parts": ["b:third"]},
]


class MatchLineTests(unittest.TestCase):
    def issue(self, state_type: str) -> dict:
        return {
            "identifier": "ENG-9",
            "url": "https://x/ENG-9",
            "title": "t",
            "state": {"name": "Canceled", "type": state_type},
            "projectMilestone": None,
            "canceledAt": "2026-12-01T08:00:00.000Z",
        }

    def test_canceled_ask_reports_its_cancel_date(self):
        line = tl.match_line("ask:suppression:noqa-e402", self.issue("canceled"))
        self.assertTrue(line.startswith("CANCELED-ASK ask:suppression:noqa-e402 "))
        self.assertIn("canceled=2026-12-01", line)

    def test_canceled_non_ask_stays_a_standing_match(self):
        line = tl.match_line("wait:ci:slow", self.issue("canceled"))
        self.assertTrue(line.startswith("MATCH "))
        self.assertNotIn("canceled=", line)

    def test_open_ask_is_a_plain_match(self):
        line = tl.match_line("ask:suppression:noqa-e402", self.issue("started"))
        self.assertTrue(line.startswith("MATCH "))


class SkillSizeTests(unittest.TestCase):
    def test_a_subject_key_becomes_a_dotless_lowercase_fingerprint(self):
        cases = {
            ".claude/skills/ratify-staged/SKILL.md": "skill-size:ratify-staged",
            ".claude/skills/curate/SKILL.md#description": (
                "skill-size:curate-description"
            ),
            "CLAUDE.md": "skill-size:claude-md",
            ".claude/skills/Odd_Name/SKILL.md": "skill-size:odd-name",
            "docs/conventions/aws-infra.md": "skill-size:doc-aws-infra",
            ".claude/shared/task-scratch.md": "skill-size:shared-task-scratch",
            "docs/demo.md": "skill-size:product-demo",
            "docs/node/Pid_File.md": "skill-size:product-node-pid-file",
            ".claude/skills/review-pr/lenses/completeness.md": (
                "skill-size:review-pr-lenses-completeness"
            ),
        }
        for key, want in cases.items():
            with self.subTest(key=key):
                self.assertEqual(tl.skill_size_fingerprint(key), want)

    def _tree(self, tmp, sizes):
        root = Path(tmp)
        for name, size in sizes.items():
            skill = root / ".claude" / "skills" / name
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                "---\ndescription: short\n---\n" + "x" * size
            )
        return root

    def test_only_subjects_past_the_watch_percent_are_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._tree(tmp, {"big": 31_900, "small": 1_000})
            got = tl.skill_size_candidates(root)
        self.assertEqual([fp for fp, _ in got], ["skill-size:big"])
        self.assertIn(".claude/skills/big/SKILL.md", got[0][1])
        self.assertFalse(got[0][1].startswith("!"))

    def test_a_near_cap_convention_doc_is_a_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._tree(tmp, {"small": 1_000})
            docs = root / "docs" / "conventions"
            docs.mkdir(parents=True)
            (docs / "near.md").write_text("x" * 31_900)
            got = tl.skill_size_candidates(root)
        self.assertEqual([fp for fp, _ in got], ["skill-size:doc-near"])

    def test_the_cli_appends_each_key_to_the_probe_keys_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._tree(tmp, {"big": 31_900})
            keys = os.path.join(tmp, "keys.txt")
            with open(keys, "w", encoding="utf-8") as fh:
                fh.write("a:first\n")
            out = io.StringIO()
            with redirect_stdout(out):
                rc = run(
                    ["prog", "skill-size", "--root", str(root), "--append-to", keys]
                )
            with open(keys, encoding="utf-8") as fh:
                written = fh.read()
        self.assertEqual(rc, 0)
        self.assertEqual(written, "a:first\nskill-size:big\n")
        self.assertIn("1 cap-flagged subject(s)", out.getvalue())


class SplitPartsTests(unittest.TestCase):
    def test_the_section_key_is_the_fingerprint(self):
        parts = tl.split_parts(PARTS)
        self.assertEqual([k for k, _, _ in parts], ["a:first", "a:second", "b:third"])
        self.assertEqual(parts[0][1], "First part")

    def test_a_fenced_example_key_is_not_foreign(self):
        # The quoted `**Fingerprint**:` in part 1 sits inside a fence.
        tl.split_parts(PARTS)

    def test_a_body_key_that_disagrees_with_the_section_is_refused(self):
        text = "## a:one | One\n\nProse.\n\n**Fingerprint**: a:other\n"
        with self.assertRaises(TrimLeversError) as caught:
            tl.split_parts(text)
        self.assertIn("a:one", str(caught.exception))

    def test_a_repeated_key_is_refused(self):
        with self.assertRaises(TrimLeversError) as caught:
            tl.split_parts("## a:one | One\n\nx\n\n## a:one | Again\n\ny\n")
        self.assertIn("more than one part", str(caught.exception))

    def test_a_dotted_section_key_is_refused(self):
        with self.assertRaises(TrimLeversError):
            tl.split_parts("## http.rs:x | One\n\nx\n")

    def test_a_wait_section_key_is_accepted(self):
        text = (
            "## wait:operator:review-pr-merge-queue | Wait\n\nx\n\n"
            "**Fingerprint**: wait:operator:review-pr-merge-queue\n"
        )
        parts = tl.split_parts(text)
        self.assertEqual(parts[0][0], "wait:operator:review-pr-merge-queue")

    def test_no_sections_is_refused(self):
        with self.assertRaises(TrimLeversError):
            tl.split_parts("just prose\n")

    def test_a_fenced_section_heading_stays_inside_its_part(self):
        text = "## a:one | One\n\n```md\n## b:two | quoted\n```\n\nProse.\n"
        parts = tl.split_parts(text)
        self.assertEqual([k for k, _, _ in parts], ["a:one"])
        self.assertIn("## b:two | quoted", parts[0][2])

    def test_a_malformed_section_heading_is_refused(self):
        with self.assertRaises(TrimLeversError) as caught:
            tl.split_parts("## a:one | One\n\nx\n\n## a:two - bad heading\n\ny\n")
        self.assertIn("a:two - bad heading", str(caught.exception))

    def test_text_before_the_first_section_is_refused(self):
        with self.assertRaises(TrimLeversError):
            tl.split_parts("stray\n\n## a:one | One\n\nx\n")

    def test_an_unclosed_fence_is_refused(self):
        text = "## a:one | One\n\n```\nunclosed\n\n## a:two | Two\n\ny\n"
        with self.assertRaises(TrimLeversError) as caught:
            tl.split_parts(text)
        self.assertIn("unclosed fence", str(caught.exception))

    def test_an_empty_part_body_is_refused(self):
        with self.assertRaises(TrimLeversError):
            tl.split_parts("## a:one | One\n\n## a:two | Two\n\ny\n")

    def test_a_duplicated_identical_field_line_is_refused(self):
        text = "## a:one | One\n\n**Fingerprint**: a:one\n\n**Fingerprint**: a:one\n"
        with self.assertRaises(TrimLeversError):
            tl.split_parts(text)

    def test_a_fenced_same_key_still_gets_the_real_field(self):
        body, _ = tl.compose_one("## a:one | One\n\n~~~\n**Fingerprint**: a:one\n~~~\n")
        self.assertEqual(tl.field_values(body, "Fingerprint"), ["a:one"])


class ComposeOneTests(unittest.TestCase):
    def test_every_part_carries_its_fingerprint_exactly_once(self):
        body, summary = tl.compose_one(PARTS)
        for key in ("a:first", "a:second", "b:third"):
            self.assertEqual(body.count(f"**Fingerprint**: {key}\n"), 1, key)
        self.assertEqual(summary["folded"], ["a:first", "a:second", "b:third"])

    def test_headings_demote_but_fenced_lines_do_not(self):
        body, _ = tl.compose_one(PARTS)
        self.assertIn("\n## Lever\n", body)
        self.assertIn("\n# not a heading\n", body)

    def test_start_continues_an_existing_batch(self):
        body, summary = tl.compose_one(PARTS, start=4)
        self.assertIn("# Part 4 — First part", body)
        self.assertIn("# Part 6 — Third part", body)
        self.assertEqual(summary["next_part"], 7)

    def test_start_below_one_is_refused(self):
        with self.assertRaises(TrimLeversError):
            tl.compose_one(PARTS, start=0)

    GROWING = (
        "## a:one | One\n\nx\n\n**Grows**: .claude/skills/a/SKILL.md +~100\n\n"
        + SIZE
        + "\n## a:two | Two\n\ny\n\n**Grows**: .claude/skills/a/SKILL.md +~50, "
        "./CLAUDE.md +~20\n\n" + SIZE + "\n## a:three | Three\n\nz\n\n" + SIZE
    )

    def test_part_grows_lines_become_one_summed_line_at_the_end(self):
        body, _ = tl.compose_one(self.GROWING)
        self.assertEqual(body.count("**Grows**:"), 1)
        self.assertIn(
            "\n\n**Grows**: .claude/skills/a/SKILL.md +~150, ./CLAUDE.md +~20\n\n",
            body,
        )

    def test_the_batch_ends_in_one_summed_estimate_line(self):
        body, _ = tl.compose_one(self.GROWING)
        self.assertEqual(body.count("**Estimate**:"), 1)
        self.assertTrue(body.endswith("\n\n**Estimate**: \\~120 changed lines\n"))

    def test_a_part_with_two_size_lines_is_refused(self):
        with self.assertRaisesRegex(TrimLeversError, "a:one"):
            tl.compose_one("## a:one | One\n\nx\n\n" + SIZE + "\n" + SIZE)

    def test_a_lone_estimate_line_is_summed_in_place_of_the_default(self):
        text = "## a:one | One\n\nx\n\n**Estimate**: \\~75 changed lines\n"
        body, _ = tl.compose_one(text)
        self.assertEqual(body.count("**Estimate**:"), 1)
        self.assertIn("**Estimate**: \\~75 changed lines", body)

    def test_part_estimate_lines_are_summed_and_kept(self):
        text = (
            "## a:one | One\n\nx\n\n**Part estimate**: ~60 changed lines, ~30 in tests\n"
            "\n## a:two | Two\n\ny\n\n"
            "**Part estimate**: \\~50 changed lines, \\~25 in tests\n"
        )
        body, _ = tl.compose_one(text)
        self.assertEqual(body.count("**Part estimate**:"), 2)
        self.assertIn("**Estimate**: \\~110 changed lines", body)
        self.assertIsNone(estimate_field.check_parts(body))

    def test_an_unsized_part_of_a_multi_part_batch_is_refused(self):
        text = "## a:one | One\n\nx\n\n" + SIZE + "\n## a:two | Two\n\ny\n"
        with self.assertRaisesRegex(TrimLeversError, "a:two"):
            tl.compose_one(text)
        with self.assertRaisesRegex(TrimLeversError, "a:one"):
            tl.compose_one("## a:one | One\n\nx\n", start=2)

    def test_a_malformed_part_grows_line_refuses_naming_the_part(self):
        with self.assertRaisesRegex(TrimLeversError, "part a:one"):
            tl.compose_one("## a:one | One\n\nx\n\n**Grows**: SKILL.md +~1\n")

    def test_a_fold_continuing_a_batch_sums_beside_the_batch_line(self):
        fold, _ = tl.compose_one(self.GROWING, start=4)
        self.assertIn("# Part 4 — One", fold)
        self.assertEqual(fold.count("**Grows**:"), 1)
        existing = "# Part 1 — X\n\nx\n\n**Grows**: ./CLAUDE.md +~5\n"
        _, totals, raw = grows_field.extract(f"{existing}\n\n{fold}")
        self.assertEqual(len(raw), 2)
        self.assertEqual(totals, {"./CLAUDE.md": 25, ".claude/skills/a/SKILL.md": 150})

    def test_no_part_grows_means_no_line(self):
        body, _ = tl.compose_one(PARTS)
        self.assertNotIn("**Grows**:", body)


class ComposeGroupsTests(unittest.TestCase):
    def _compose(self, groups):
        return tl.compose_groups(PARTS, tl.parse_groups_spec(json.dumps(groups)))

    def test_one_pass_emits_one_body_per_group_numbered_from_one(self):
        tasks, summary = self._compose(GROUPS)
        self.assertEqual(summary["tasks"], 2)
        self.assertEqual(tasks[0]["folded"], ["a:first", "a:second"])
        self.assertIn("# Part 2 — Second part", tasks[0]["body"])
        self.assertIn("# Part 1 — Third part", tasks[1]["body"])
        self.assertIn("**Fingerprint**: b:third", tasks[1]["body"])

    def test_each_batch_sums_only_its_own_parts_grows(self):
        groups = [
            {"title": "A", "parts": ["a:one", "a:two"]},
            {"title": "B", "parts": ["a:three"]},
        ]
        tasks, _ = tl.compose_groups(
            ComposeOneTests.GROWING, tl.parse_groups_spec(json.dumps(groups))
        )
        self.assertIn(
            "**Grows**: .claude/skills/a/SKILL.md +~150, ./CLAUDE.md +~20",
            tasks[0]["body"],
        )
        self.assertNotIn("**Grows**:", tasks[1]["body"])

    def test_a_part_in_no_group_is_refused(self):
        with self.assertRaises(TrimLeversError) as caught:
            self._compose([{"title": "Some", "parts": ["a:first"]}])
        self.assertIn("in no group", str(caught.exception))
        self.assertIn("b:third", str(caught.exception))

    def test_a_part_in_two_groups_is_refused(self):
        groups = [
            {"title": "One", "parts": ["a:first", "a:second"]},
            {"title": "Two", "parts": ["a:second", "b:third"]},
        ]
        with self.assertRaises(TrimLeversError) as caught:
            self._compose(groups)
        self.assertIn("more than one group", str(caught.exception))

    def test_a_part_twice_in_one_group_is_named_as_such(self):
        groups = [
            {"title": "One", "parts": ["a:first", "a:first", "a:second", "b:third"]}
        ]
        with self.assertRaises(TrimLeversError) as caught:
            self._compose(groups)
        self.assertIn("twice in group 1", str(caught.exception))

    def test_an_unknown_grouped_part_is_refused(self):
        groups = [{"title": "All", "parts": ["a:first", "a:second", "b:third", "z:x"]}]
        with self.assertRaises(TrimLeversError) as caught:
            self._compose(groups)
        self.assertIn("z:x", str(caught.exception))

    def test_an_oversized_group_is_advisory(self):
        text = "".join(f"## a:p{i} | P{i}\n\nx\n\n{SIZE}\n" for i in range(6))
        groups = [{"title": "Big", "parts": [f"a:p{i}" for i in range(6)]}]
        _, summary = tl.compose_groups(text, tl.parse_groups_spec(json.dumps(groups)))
        self.assertEqual(summary["oversized"], [("Big", 6)])

    def test_a_title_that_forges_a_summary_line_is_refused(self):
        for title in ("a | b", "a\nb"):
            with self.subTest(title=title), self.assertRaises(TrimLeversError):
                tl.parse_groups_spec(json.dumps([{"title": title, "parts": ["a:x"]}]))

    def test_the_retired_levers_key_is_refused(self):
        with self.assertRaises(TrimLeversError):
            tl.parse_groups_spec(json.dumps([{"title": "T", "levers": ["a:x"]}]))


class ComposeCliTests(unittest.TestCase):
    def test_batch_mode_writes_private_files_and_names_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            parts = os.path.join(tmp, "parts.md")
            groups = os.path.join(tmp, "groups.json")
            out_dir = os.path.join(tmp, "tasks")
            with open(parts, "w", encoding="utf-8") as fh:
                fh.write(PARTS)
            with open(groups, "w", encoding="utf-8") as fh:
                json.dump(GROUPS, fh)
            os.makedirs(out_dir)
            with open(os.path.join(out_dir, "09-stale.md"), "w") as fh:
                fh.write("old")
            # compose needs no credentials at all.
            with mock.patch.dict(os.environ, {}, clear=True):
                code, out, _ = _run(
                    [
                        "compose",
                        "--parts-file",
                        parts,
                        "--groups-file",
                        groups,
                        "--out-dir",
                        out_dir,
                    ]
                )
            self.assertEqual(code, 0)
            first = os.path.join(out_dir, "01-claude-context-economy.md")
            self.assertIn(f"{first} | 2 part(s) | a:first, a:second |", out)
            self.assertEqual(os.stat(first).st_mode & 0o777, 0o600)
            self.assertIn("ADVISORY", out)
            self.assertIn("09-stale.md", out)
            # The body is the payload; it stays on disk.
            self.assertNotIn("Do the thing", out)

    def test_single_mode_prints_the_part_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            parts = os.path.join(tmp, "parts.md")
            dest = os.path.join(tmp, "fold.md")
            with open(parts, "w", encoding="utf-8") as fh:
                fh.write(PARTS)
            code, out, _ = _run(
                ["compose", "--parts-file", parts, "--out", dest, "--start", "3"]
            )
            self.assertEqual(code, 0)
            self.assertIn("parts 3..5", out)
            with open(dest, encoding="utf-8") as fh:
                self.assertIn("# Part 3 — First part", fh.read())

    def test_single_mode_creates_a_missing_out_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            parts = os.path.join(tmp, "parts.md")
            dest = os.path.join(tmp, "fresh", "fold.md")
            with open(parts, "w", encoding="utf-8") as fh:
                fh.write(PARTS)
            code, _, _ = _run(["compose", "--parts-file", parts, "--out", dest])
            self.assertEqual(code, 0)
            self.assertEqual(os.stat(dest).st_mode & 0o777, 0o600)

    def test_mixed_modes_are_refused(self):
        for argv in (
            ["compose", "--parts-file", "p"],
            ["compose", "--parts-file", "p", "--out", "o", "--groups-file", "g"],
            ["compose", "--parts-file", "p", "--groups-file", "g"],
            ["compose", "--parts-file", "p", "--out", "o", "--out-dir", "d"],
            [
                "compose",
                "--parts-file",
                "p",
                "--groups-file",
                "g",
                "--out-dir",
                "d",
                "--start",
                "2",
            ],
        ):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    tl._parse_args(["trim_levers.py", *argv])


if __name__ == "__main__":
    unittest.main()
