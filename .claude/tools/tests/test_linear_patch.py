#!/usr/bin/env python3
"""Unit tests for linear_patch.py.

Two properties carry the tool and are tested hardest:

* **zero echo** — no stored body may appear in anything printed. That is the
  entire reason this exists beside the MCP write path, whose per-call echo
  compounds on an accumulator issue (ten saves, ~41.1k, to add ~2k).
* **atomicity** — an ops sequence either applies whole or not at all. A
  half-applied patch on an issue body is worse than a refused one, and the
  caller cannot see the body to repair it.

Nothing here touches the network.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import linear_patch as lp  # noqa: E402
from linear_patch import LinearPatchError  # noqa: E402

BODY = "# Title\n\nAlpha line\n\nBeta line\n\nGamma line\n"


class McpOpVocabularyTests(unittest.TestCase):
    """The MCP's argument names are accepted as aliases.

    Two committed producers disagreed on the shape of a `replace` — the assembler
    emitted the MCP's `old_string`/`new_string`, this tool wanted `anchor`/`text` —
    and the disagreement only surfaced when an assembled ops file was rejected on
    its first op, after the fold had already been composed.
    """

    def test_a_replace_in_the_mcp_shape_applies(self):
        out = lp.apply_ops(
            BODY, [{"op": "replace", "old_string": "Beta line", "new_string": "Bee"}]
        )
        self.assertIn("Bee", out)
        self.assertNotIn("Beta line", out)

    def test_an_append_in_the_mcp_shape_applies(self):
        self.assertEqual(
            lp.apply_ops("mid", [{"op": "append", "new_string": "-end"}]), "mid-end"
        )

    def test_a_replace_range_in_the_mcp_shape_applies(self):
        out = lp.apply_ops(
            BODY,
            [
                {
                    "op": "replace_range",
                    "from": "Alpha",
                    "to": "Gamma",
                    "new_string": "Z",
                }
            ],
        )
        self.assertIn("Z", out)

    def test_this_tools_own_vocabulary_is_untouched(self):
        op = {"op": "append", "text": "x"}
        self.assertIs(lp._normalize_op_keys(op), op)

    def test_an_explicit_key_wins_over_its_alias(self):
        # A mixed op must not have its explicit key silently overridden.
        got = lp._normalize_op_keys(
            {"op": "append", "text": "explicit", "new_string": "alias"}
        )
        self.assertEqual(got["text"], "explicit")


class ApplyOpsTests(unittest.TestCase):
    def test_append_and_prepend(self):
        self.assertEqual(
            lp.apply_ops("mid", [{"op": "append", "text": "-end"}]), "mid-end"
        )
        self.assertEqual(
            lp.apply_ops("mid", [{"op": "prepend", "text": "start-"}]), "start-mid"
        )

    def test_insert_before_and_after(self):
        out = lp.apply_ops(
            BODY, [{"op": "insert_before", "anchor": "Beta", "text": "X"}]
        )
        self.assertIn("XBeta", out)
        out = lp.apply_ops(
            BODY, [{"op": "insert_after", "anchor": "Beta", "text": "X"}]
        )
        self.assertIn("BetaX", out)

    def test_replace_and_replace_range(self):
        out = lp.apply_ops(
            BODY, [{"op": "replace", "anchor": "Beta line", "text": "Bee"}]
        )
        self.assertIn("Bee", out)
        self.assertNotIn("Beta line", out)

        out = lp.apply_ops(
            BODY,
            [
                {
                    "op": "replace_range",
                    "start": "Alpha",
                    "end": "Gamma line",
                    "text": "ONLY",
                }
            ],
        )
        self.assertIn("ONLY", out)
        self.assertNotIn("Beta", out)

    def test_replace_range_leaves_its_end_anchor_in_place(self):
        # The MCP's `replace_range` is end-exclusive, and an ops file assembled
        # for it must apply here unchanged. Consuming the end was observed twice:
        # a later op anchored on it aborted, and a re-scope deleted the label it
        # was meant to stop at.
        body = "intro\n# Part 1\nold text\n**Fingerprint**: x\n"
        ops = [
            {
                "op": "replace_range",
                "from": "# Part 1",
                "to": "**Fingerprint**",
                "new_string": "# Part 1\nnew text\n",
            },
            {"op": "insert_after", "anchor": "**Fingerprint**", "text": " (kept)"},
        ]
        self.assertEqual(
            lp.apply_ops(body, ops),
            "intro\n# Part 1\nnew text\n**Fingerprint** (kept): x\n",
        )

    def test_a_refusal_numbers_ops_from_one(self):
        # The ops file reads from one; a zero-based count named the op before
        # the one that failed.
        with self.assertRaises(LinearPatchError) as caught:
            lp.apply_ops(
                BODY,
                [
                    {"op": "append", "text": "fine"},
                    {"op": "replace", "anchor": "nope", "text": "x"},
                ],
            )
        self.assertTrue(str(caught.exception).startswith("op 2:"))

    def test_ops_apply_in_order(self):
        out = lp.apply_ops(
            "base",
            [{"op": "append", "text": "-one"}, {"op": "append", "text": "-two"}],
        )
        self.assertEqual(out, "base-one-two")

    def test_a_later_op_can_anchor_on_an_earlier_ops_output(self):
        out = lp.apply_ops(
            "base",
            [
                {"op": "append", "text": "\nMARKER"},
                {"op": "insert_after", "anchor": "MARKER", "text": "!"},
            ],
        )
        self.assertEqual(out, "base\nMARKER!")

    def test_a_missing_anchor_raises_before_anything_is_written(self):
        with self.assertRaises(LinearPatchError) as caught:
            lp.apply_ops(BODY, [{"op": "replace", "anchor": "nope", "text": "x"}])
        self.assertIn("not found", str(caught.exception))

    def test_an_ambiguous_anchor_is_refused_rather_than_resolved(self):
        # Picking the first match would silently edit a different part of the
        # issue than the caller meant, and they cannot see the body from here.
        with self.assertRaises(LinearPatchError) as caught:
            lp.apply_ops(
                "dup\ndup\n", [{"op": "replace", "anchor": "dup", "text": "x"}]
            )
        self.assertIn("exactly once", str(caught.exception))

    def test_an_anchor_naming_an_issue_is_refused_with_the_reason(self):
        with self.assertRaises(LinearPatchError) as caught:
            lp.apply_ops(
                BODY, [{"op": "replace", "anchor": "see ENG-942", "text": "x"}]
            )
        self.assertIn("mention", str(caught.exception))

    def test_a_failing_op_aborts_the_whole_sequence(self):
        # The first op would have succeeded; nothing may be returned.
        with self.assertRaises(LinearPatchError):
            lp.apply_ops(
                BODY,
                [
                    {"op": "append", "text": "fine"},
                    {"op": "replace", "anchor": "nope", "text": "x"},
                ],
            )

    def test_an_end_overlapping_the_start_anchor_is_refused(self):
        # `end` beginning inside `start` would splice away part of the text the
        # caller anchored on — incoherent, so refused rather than resolved.
        with self.assertRaises(LinearPatchError) as caught:
            lp.apply_ops(
                BODY,
                [
                    {
                        "op": "replace_range",
                        "start": "Alpha line",
                        "end": "pha line",
                        "text": "x",
                    }
                ],
            )
        self.assertIn("overlaps", str(caught.exception))

    def test_end_before_start_is_refused(self):
        with self.assertRaises(LinearPatchError) as caught:
            lp.apply_ops(
                BODY,
                [
                    {
                        "op": "replace_range",
                        "start": "Gamma",
                        "end": "Alpha",
                        "text": "x",
                    }
                ],
            )
        self.assertIn("before", str(caught.exception))

    def test_unknown_op_empty_list_and_over_cap_are_all_refused(self):
        with self.assertRaises(LinearPatchError):
            lp.apply_ops(BODY, [{"op": "obliterate", "text": "x"}])
        with self.assertRaises(LinearPatchError):
            lp.apply_ops(BODY, [])
        with self.assertRaises(LinearPatchError) as caught:
            lp.apply_ops(BODY, [{"op": "append", "text": "x"}] * (lp.MAX_OPS + 1))
        self.assertIn("cap", str(caught.exception))

    def test_a_non_string_text_is_refused(self):
        with self.assertRaises(LinearPatchError):
            lp.apply_ops(BODY, [{"op": "append", "text": 7}])

    def test_a_non_array_ops_file_is_refused(self):
        with self.assertRaises(LinearPatchError):
            lp.apply_ops(BODY, {"op": "append", "text": "x"})


class ResolveStateTests(unittest.TestCase):
    NODES = [{"id": "u1", "name": "Todo"}, {"id": "u2", "name": "In Review"}]

    def test_a_name_resolves_to_a_uuid_case_insensitively(self):
        self.assertEqual(lp.resolve_state(self.NODES, "in review"), "u2")

    def test_an_unknown_name_names_the_available_states(self):
        with self.assertRaises(LinearPatchError) as caught:
            lp.resolve_state(self.NODES, "Shipped")
        self.assertIn("In Review", str(caught.exception))


class ZeroEchoTests(unittest.TestCase):
    """Nothing printed may contain the stored body."""

    SECRET = "UNIQUE-BODY-SENTINEL"

    def _issue(self, description: str) -> dict:
        return {
            "id": "uuid-1",
            "identifier": "ENG-942",
            "url": "https://linear.app/x/ENG-942",
            "description": description,
            "team": {"id": "team-1"},
            "state": {"name": "Todo"},
        }

    def _run(self, argv: list[str], posts: list) -> str:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}),
            mock.patch.object(lp, "_post", side_effect=posts),
        ):
            with redirect_stdout(out), redirect_stderr(err):
                lp.run(argv)
        return out.getvalue() + err.getvalue()

    def test_patch_prints_a_size_delta_not_the_body(self):
        with tempfile.TemporaryDirectory() as d:
            ops = os.path.join(d, "ops.json")
            with open(ops, "w", encoding="utf-8") as handle:
                json.dump([{"op": "append", "text": "\nnew"}], handle)
            printed = self._run(
                ["patch", "ENG-942", "--ops", ops],
                [
                    {"issue": self._issue(self.SECRET)},
                    {
                        "issueUpdate": {
                            "success": True,
                            "issue": {"identifier": "ENG-942", "url": "u"},
                        }
                    },
                ],
            )
        self.assertNotIn(self.SECRET, printed)
        self.assertIn("PATCHED", printed)
        self.assertIn("chars", printed)

    def test_body_replaces_wholesale_and_prints_one_line(self):
        with tempfile.TemporaryDirectory() as d:
            new = os.path.join(d, "new.md")
            with open(new, "w", encoding="utf-8") as handle:
                handle.write("NEW-BODY-SENTINEL")
            printed = self._run(
                ["body", "ENG-942", "--file", new],
                [
                    {"issue": self._issue(self.SECRET)},
                    {
                        "issueUpdate": {
                            "success": True,
                            "issue": {"identifier": "ENG-942", "url": "u"},
                        }
                    },
                ],
            )
        self.assertIn("REPLACED", printed)
        self.assertNotIn(self.SECRET, printed)
        self.assertNotIn("NEW-BODY-SENTINEL", printed)

    def test_body_dry_run_writes_nothing_and_blank_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            new = os.path.join(d, "new.md")
            with open(new, "w", encoding="utf-8") as handle:
                handle.write("x")
            printed = self._run(
                ["body", "ENG-942", "--file", new, "--dry-run"],
                [{"issue": self._issue(self.SECRET)}],
            )
            self.assertIn("WOULD REPLACE", printed)
            with open(new, "w", encoding="utf-8") as handle:
                handle.write("  \n")
            with (
                mock.patch.object(lp, "_post") as posted,
                self.assertRaises(LinearPatchError),
            ):
                lp.cmd_body("k", "ENG-942", new, False)
            posted.assert_not_called()

    def test_read_writes_the_body_to_a_file_and_prints_only_its_size(self):
        with tempfile.TemporaryDirectory() as d:
            out_path = os.path.join(d, "body.md")
            printed = self._run(
                ["read", "ENG-942", "--out", out_path],
                [{"issue": self._issue(self.SECRET)}],
            )
            with open(out_path, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), self.SECRET)
        self.assertNotIn(self.SECRET, printed)
        self.assertIn(str(len(self.SECRET)), printed)

    def test_read_creates_a_missing_out_directory(self):
        # The init-pr bootstrap's `--spec-out` names a fresh scratchpad.
        with tempfile.TemporaryDirectory() as d:
            out_path = os.path.join(d, "fresh", "scratch", "spec.md")
            self._run(
                ["read", "ENG-942", "--out", out_path],
                [{"issue": self._issue(self.SECRET)}],
            )
            with open(out_path, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), self.SECRET)
            self.assertEqual(os.stat(out_path).st_mode & 0o777, 0o600)

    def test_a_state_transition_reads_no_body_into_its_output(self):
        printed = self._run(
            ["state", "ENG-942", "--state", "In Review"],
            [
                {"issue": self._issue(self.SECRET)},
                {"team": {"states": {"nodes": [{"id": "u2", "name": "In Review"}]}}},
                {
                    "issueUpdate": {
                        "success": True,
                        "issue": {
                            "identifier": "ENG-942",
                            "url": "u",
                            "state": {"name": "In Review"},
                        },
                    }
                },
            ],
        )
        self.assertNotIn(self.SECRET, printed)
        self.assertIn("SET", printed)

    def test_a_no_op_state_write_is_skipped_entirely(self):
        printed = self._run(
            ["state", "ENG-942", "--state", "todo"],
            [{"issue": self._issue(self.SECRET)}],
        )
        self.assertIn("ALREADY", printed)

    def test_comment_prints_a_url_and_a_size_not_the_text(self):
        with tempfile.TemporaryDirectory() as d:
            body_path = os.path.join(d, "note.md")
            with open(body_path, "w", encoding="utf-8") as handle:
                handle.write("NARRATIVE-SENTINEL")
            printed = self._run(
                ["comment", "ENG-942", "--body", body_path],
                [
                    {"issue": self._issue(self.SECRET)},
                    {"commentCreate": {"success": True, "comment": {"url": "c"}}},
                ],
            )
        self.assertNotIn(self.SECRET, printed)
        self.assertNotIn("NARRATIVE-SENTINEL", printed)
        self.assertIn("COMMENTED", printed)

    def test_reply_to_posts_in_the_thread_and_prints_the_reply_id(self):
        posts = [
            {"issue": self._issue(self.SECRET)},
            {
                "commentCreate": {
                    "success": True,
                    "comment": {"id": "reply-9", "url": "c"},
                }
            },
        ]
        with tempfile.TemporaryDirectory() as d:
            body_path = os.path.join(d, "note.md")
            with open(body_path, "w", encoding="utf-8") as handle:
                handle.write("Folded into Part 2.")
            with mock.patch.object(lp, "_post", side_effect=posts) as posted:
                out = io.StringIO()
                with (
                    mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}),
                    redirect_stdout(out),
                ):
                    lp.run(
                        [
                            "comment",
                            "ENG-942",
                            "--body",
                            body_path,
                            "--reply-to",
                            "thread-1",
                        ]
                    )
        sent = posted.call_args_list[1].args[2]
        self.assertEqual(sent["parentId"], "thread-1")
        self.assertIn("REPLIED", out.getvalue())
        self.assertIn("reply-9", out.getvalue())
        self.assertIn("thread-1", out.getvalue())

    def test_a_top_level_comment_sends_no_parent(self):
        posts = [
            {"issue": self._issue(self.SECRET)},
            {"commentCreate": {"success": True, "comment": {"url": "c"}}},
        ]
        with tempfile.TemporaryDirectory() as d:
            body_path = os.path.join(d, "note.md")
            with open(body_path, "w", encoding="utf-8") as handle:
                handle.write("text")
            with mock.patch.object(lp, "_post", side_effect=posts) as posted:
                lp.cmd_comment("k", "ENG-942", body_path, dry_run=False)
        self.assertNotIn("parentId", posted.call_args_list[1].args[2])

    def test_a_failed_reply_raises_so_the_resolve_is_never_reached(self):
        posts = [
            {"issue": self._issue(self.SECRET)},
            {"commentCreate": {"success": False}},
        ]
        with tempfile.TemporaryDirectory() as d:
            body_path = os.path.join(d, "note.md")
            with open(body_path, "w", encoding="utf-8") as handle:
                handle.write("text")
            with mock.patch.object(lp, "_post", side_effect=posts):
                with self.assertRaises(LinearPatchError):
                    lp.cmd_comment(
                        "k", "ENG-942", body_path, dry_run=False, reply_to="t-1"
                    )

    def test_an_empty_reply_to_or_a_missing_reply_id_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            body_path = os.path.join(d, "note.md")
            with open(body_path, "w", encoding="utf-8") as handle:
                handle.write("text")
            with mock.patch.object(lp, "_post") as posted:
                with self.assertRaisesRegex(LinearPatchError, "empty comment id"):
                    lp.cmd_comment("k", "ENG-942", body_path, False, reply_to=" ")
            posted.assert_not_called()
            posts = [
                {"issue": self._issue(self.SECRET)},
                {"commentCreate": {"success": True, "comment": None}},
            ]
            with mock.patch.object(lp, "_post", side_effect=posts):
                with self.assertRaisesRegex(LinearPatchError, "no reply id"):
                    lp.cmd_comment("k", "ENG-942", body_path, False, reply_to="t-1")

    def test_a_patch_that_changes_nothing_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            ops = os.path.join(d, "ops.json")
            with open(ops, "w", encoding="utf-8") as handle:
                json.dump([{"op": "append", "text": ""}], handle)
            printed = self._run(
                ["patch", "ENG-942", "--ops", ops],
                [{"issue": self._issue(self.SECRET)}],
            )
        self.assertIn("changes nothing", printed)

    def test_a_dry_run_writes_nothing_and_still_reports_the_delta(self):
        with tempfile.TemporaryDirectory() as d:
            ops = os.path.join(d, "ops.json")
            with open(ops, "w", encoding="utf-8") as handle:
                json.dump([{"op": "append", "text": "\nnew"}], handle)
            # Exactly one _post: the body read. A second would be a write.
            printed = self._run(
                ["patch", "ENG-942", "--ops", ops, "--dry-run"],
                [{"issue": self._issue(self.SECRET)}],
            )
        self.assertIn("WOULD PATCH", printed)
        self.assertNotIn(self.SECRET, printed)

    def test_a_failing_op_makes_NO_write_at_all(self):
        # Atomicity where it actually matters. `apply_ops` is a pure string
        # function and so is atomic by construction — asserting there cannot
        # fail on a broken implementation of the property that counts, which is
        # that no issueUpdate is posted when an op fails. One _post in the
        # side_effect list means a second call raises StopIteration.
        with tempfile.TemporaryDirectory() as d:
            ops = os.path.join(d, "ops.json")
            with open(ops, "w", encoding="utf-8") as handle:
                json.dump(
                    [
                        {"op": "append", "text": "\nfine"},
                        {"op": "replace", "anchor": "nope", "text": "x"},
                    ],
                    handle,
                )
            printed = self._run(
                ["patch", "ENG-942", "--ops", ops],
                [{"issue": self._issue(self.SECRET)}],
            )
        self.assertIn("not found", printed)
        self.assertNotIn("PATCHED", printed)

    def test_an_unresolved_issue_is_an_error_not_a_silent_no_op(self):
        printed = self._run(["state", "ENG-942", "--state", "Done"], [{"issue": None}])
        self.assertIn("did not resolve", printed)


class OpsShapeExampleTests(unittest.TestCase):
    """The ops-file example is valid, in ``--help``, and in every shape
    refusal."""

    def test_the_example_applies(self):
        body = "## Notes\nold words here\n"
        result = lp.apply_ops(body, json.loads(lp.OPS_EXAMPLE))
        self.assertEqual(result, "## Notes\n- a line\nnew words here\n")

    def test_help_shows_the_example(self):
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit):
            lp.build_parser().parse_args(["patch", "--help"])
        self.assertIn(lp.OPS_EXAMPLE, out.getvalue())

    def test_shape_refusals_name_the_vocabulary(self):
        for ops, wanted in (
            ({"op": "append"}, lp.OPS_EXAMPLE),
            (["append"], lp.OPS_EXAMPLE),
            ([{"op": "append"}], lp.OPS_VOCABULARY),
            ([{"op": "splice", "text": "x"}], lp.OPS_VOCABULARY),
            ([{"op": "replace", "text": "x"}], lp.OPS_VOCABULARY),
        ):
            with self.subTest(ops=ops):
                with self.assertRaises(LinearPatchError) as caught:
                    lp.apply_ops("body", ops)
                self.assertIn(wanted, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
