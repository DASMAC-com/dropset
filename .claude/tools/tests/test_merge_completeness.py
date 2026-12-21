#!/usr/bin/env python3
"""Unit tests for merge_completeness.py.

The headline case is the measured one: a doc comment both parents rewrote
independently, which merges cleanly and is still wrong. Two tests pin it from
both sides — the detectable form, where the resolution keeps neither parent's
line and the check catches it, and the form where both parents wrote the
identical line, which passes. The second is the tool's honest bound, and it is
pinned deliberately: the value here is a failure forcing adjudication, never a
pass read as authorization.
"""

from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path


import merge_completeness as mc
from merge_completeness import audit, normalize, normalized_set, report, run


class NormalizeTests(unittest.TestCase):
    def test_surrounding_whitespace_is_irrelevant(self):
        self.assertEqual(normalize("  word  "), "word")

    def test_internal_runs_collapse(self):
        # Re-indentation is not a loss; treating it as one produced two measured
        # false losses, which is how a checker earns being ignored.
        self.assertEqual(normalize("a\t\tb   c"), "a b c")

    def test_a_blank_line_normalizes_to_empty(self):
        self.assertEqual(normalize("   \t "), "")

    def test_blank_lines_are_dropped_from_the_set(self):
        self.assertEqual(list(normalized_set("a\n\n \nb")), ["a", "b"])

    def test_the_first_raw_spelling_is_kept_for_reporting(self):
        self.assertEqual(normalized_set("  a  \na")["a"], "  a  ")


BASE = "alpha\nbravo\ncharlie\n"


class AuditTests(unittest.TestCase):
    def test_a_union_resolution_is_complete(self):
        ours = BASE + "ours-one\n"
        theirs = BASE + "theirs-one\n"
        resolution = BASE + "ours-one\ntheirs-one\n"
        v = audit(BASE, ours, theirs, resolution)
        self.assertTrue(v["complete"])
        self.assertEqual(v["ours"]["survived"], 1)
        self.assertEqual(v["theirs"]["survived"], 1)
        self.assertEqual(v["union_added"], 2)

    def test_dropping_one_side_is_caught_per_side(self):
        ours = BASE + "ours-one\n"
        theirs = BASE + "theirs-one\n"
        resolution = BASE + "ours-one\n"
        v = audit(BASE, ours, theirs, resolution)
        self.assertFalse(v["complete"])
        self.assertEqual(v["ours"]["missing"], [])
        self.assertEqual(v["theirs"]["missing"], ["theirs-one"])

    def test_identical_rewrites_by_both_sides_pass_the_honest_bound(self):
        # The four-kinds shape in its WORST form: both parents independently
        # rewrote one prose line to the same text, each counting a different new
        # variant, and the true post-merge answer was five. The line does
        # survive, so completeness passes and the bug goes through. Pinned here
        # because it is the tool's honest bound — a pass is not a green light,
        # and this test is the evidence for saying so.
        base = "// supports all three kinds\n"
        ours = "// supports all four kinds\n"
        theirs = "// supports all four kinds\n"
        resolution = "// supports all four kinds\n"
        v = audit(base, ours, theirs, resolution)
        self.assertTrue(v["complete"])

    def test_a_supersession_that_loses_both_lines_is_caught(self):
        # The detectable form of the same class: the resolution rewrote the line
        # into something neither parent wrote, so both contributions are gone.
        base = "// supports all three kinds\n"
        ours = "// supports all four kinds\n"
        theirs = "// supports all four sorts\n"
        resolution = "// supports all five kinds\n"
        v = audit(base, ours, theirs, resolution)
        self.assertFalse(v["complete"])
        self.assertEqual(v["ours"]["missing"], ["// supports all four kinds"])
        self.assertEqual(v["theirs"]["missing"], ["// supports all four sorts"])

    def test_an_indentation_change_is_not_a_loss(self):
        ours = BASE + "    indented\n"
        resolution = BASE + "\tindented\n"
        v = audit(BASE, ours, BASE, resolution)
        self.assertTrue(v["complete"])
        self.assertEqual(v["ours"]["survived"], 1)

    def test_an_acknowledged_loss_passes_but_is_itemized(self):
        ours = BASE + "ours-one\n"
        v = audit(BASE, ours, BASE, BASE, acknowledged=("ours-one",))
        self.assertTrue(v["complete"])
        self.assertEqual(v["ours"]["acknowledged"], ["ours-one"])
        self.assertEqual(v["ours"]["missing"], [])

    def test_an_acknowledgement_is_whitespace_insensitive(self):
        ours = BASE + "ours   one\n"
        v = audit(BASE, ours, BASE, BASE, acknowledged=("ours one",))
        self.assertTrue(v["complete"])

    def test_an_acknowledgement_matching_nothing_is_surfaced(self):
        # A misquoted acknowledgement silently fails to cover the loss it was
        # written for, so it has to be reported rather than ignored.
        ours = BASE + "ours-one\n"
        v = audit(BASE, ours, BASE, BASE, acknowledged=("typo-line",))
        self.assertFalse(v["complete"])
        self.assertEqual(v["unused_acknowledgements"], ["typo-line"])

    def test_a_line_present_in_base_is_not_a_contribution(self):
        # Only ADDED lines count. A base line both sides kept is not something
        # either parent contributed, and counting it inflates every total.
        v = audit(BASE, BASE, BASE, BASE)
        self.assertEqual(v["union_added"], 0)
        self.assertTrue(v["complete"])

    def test_deleting_a_base_line_is_not_reported_as_incomplete(self):
        # This tool checks ADDITIONS survive. A deliberate deletion of a base
        # line is a different question and must not be conflated with a loss.
        v = audit(BASE, BASE, BASE, "alpha\nbravo\n")
        self.assertTrue(v["complete"])

    def test_a_file_new_on_both_sides_has_no_base(self):
        v = audit("", "new-ours\n", "new-theirs\n", "new-ours\nnew-theirs\n")
        self.assertTrue(v["complete"])
        self.assertEqual(v["union_added"], 2)

    def test_a_line_both_sides_added_counts_for_both(self):
        ours = BASE + "shared\n"
        theirs = BASE + "shared\n"
        v = audit(BASE, ours, theirs, BASE + "shared\n")
        self.assertEqual(v["ours"]["added"], 1)
        self.assertEqual(v["theirs"]["added"], 1)
        # ...but the union counts it once, which is what "union" has to mean.
        self.assertEqual(v["union_added"], 1)


class RewordedLineTests(unittest.TestCase):
    """The three shapes a deliberate edit takes that a verbatim compare misread
    as a loss: a line joined into a longer one, a paragraph rewrapped, and a
    line reworded in the resolution."""

    BASE = "head\n"

    def test_a_line_joined_into_a_longer_match_arm_survives(self):
        theirs = self.BASE + "Kind::A =>\n"
        resolution = self.BASE + "Kind::A => handle(a),\n"
        v = audit(self.BASE, self.BASE, theirs, resolution)
        self.assertTrue(v["complete"])
        self.assertEqual(v["theirs"]["survived"], 1)

    def test_a_rewrapped_paragraph_survives(self):
        theirs = self.BASE + "the quick brown fox jumps over\nthe lazy dog today\n"
        resolution = self.BASE + "the quick brown fox jumps\nover the lazy dog\ntoday\n"
        v = audit(self.BASE, self.BASE, theirs, resolution)
        self.assertTrue(v["complete"])
        self.assertEqual(v["theirs"]["missing"], [])

    def test_the_other_parents_wording_taken_is_the_residue_not_a_loss(self):
        # The resolution kept the base's phrasing of the same sentence, so the
        # branch's own line reads as missing while its meaning was taken.
        ours = self.BASE + "the cache keeps all four kinds of fee\n"
        theirs = self.BASE + "the cache holds all four kinds of fee\n"
        resolution = self.BASE + "the cache holds all four kinds of fee\n"
        v = audit(self.BASE, ours, theirs, resolution)
        self.assertTrue(v["complete"])
        self.assertEqual(
            v["ours"]["reworded"], ["the cache keeps all four kinds of fee"]
        )
        self.assertTrue(any("reworded?" in line for line in report(v, "a", "b")))

    def test_two_sibling_arms_differing_in_two_tokens_are_not_a_reword(self):
        ours = self.BASE + "Kind::A => self.handle(a, b, c),\n"
        theirs = self.BASE + "Kind::B => self.handle(a, b, d),\n"
        resolution = self.BASE + "Kind::B => self.handle(a, b, d),\n"
        v = audit(self.BASE, ours, theirs, resolution)
        self.assertFalse(v["complete"])
        self.assertEqual(v["ours"]["reworded"], [])

    def test_a_third_wording_neither_parent_wrote_is_still_lost(self):
        ours = self.BASE + "the cache keeps all four kinds of fee\n"
        theirs = self.BASE + "the cache holds all four kinds of fee\n"
        resolution = self.BASE + "the cache keeps all five kinds of fee\n"
        v = audit(self.BASE, ours, theirs, resolution)
        self.assertFalse(v["complete"])
        self.assertEqual(v["ours"]["reworded"], [])

    def test_an_absent_line_is_still_lost(self):
        theirs = self.BASE + "use crate::alpha::beta::gamma;\n"
        resolution = self.BASE + "fn unrelated() {}\n"
        v = audit(self.BASE, self.BASE, theirs, resolution)
        self.assertFalse(v["complete"])
        self.assertEqual(v["theirs"]["reworded"], [])

    def test_a_one_token_line_matches_only_verbatim(self):
        theirs = self.BASE + "}\n"
        resolution = self.BASE + "fn f() { x }\n"
        v = audit(self.BASE, self.BASE, theirs, resolution)
        self.assertFalse(v["complete"])

    def test_a_short_line_does_not_embed_in_a_different_line(self):
        theirs = self.BASE + "} else {\n"
        resolution = self.BASE + "} else if ready {\n"
        v = audit(self.BASE, self.BASE, theirs, resolution)
        self.assertFalse(v["complete"])

    def test_a_commented_out_copy_is_not_a_survivor(self):
        theirs = self.BASE + "let x = foo(a);\n"
        resolution = self.BASE + "// let x = foo(a);\n"
        v = audit(self.BASE, self.BASE, theirs, resolution)
        self.assertFalse(v["complete"])

    def test_a_short_line_does_not_match_across_a_line_break(self):
        theirs = self.BASE + "alpha beta\n"
        resolution = self.BASE + "x alpha\nbeta y\n"
        v = audit(self.BASE, self.BASE, theirs, resolution)
        self.assertFalse(v["complete"])

    def test_generic_tokens_shared_with_the_other_parent_are_not_a_reword(self):
        ours = self.BASE + "pub fn foo_x(a: u8, c: u8)\n"
        theirs = self.BASE + "pub fn foo_y(b: u8)\nlet z = 1;\n"
        resolution = self.BASE + "pub fn foo_y(b: u8)\nlet z = 1;\n"
        v = audit(self.BASE, ours, theirs, resolution)
        self.assertFalse(v["complete"])
        self.assertEqual(v["ours"]["reworded"], [])

    def test_tokens_in_order_inside_one_line_survive(self):
        theirs = self.BASE + "let x = foo(a);\n"
        resolution = self.BASE + "let mut x = foo(a);\n"
        v = audit(self.BASE, self.BASE, theirs, resolution)
        self.assertTrue(v["complete"])
        self.assertEqual(v["theirs"]["survived"], 1)


class ReportTests(unittest.TestCase):
    def test_the_headline_names_both_sides_and_the_union(self):
        v = audit(BASE, BASE + "a\n", BASE + "b\n", BASE + "a\nb\n")
        lines = report(v, "main", "branch")
        self.assertIn("main contributed 1", lines[0])
        self.assertIn("branch contributed 1", lines[0])
        self.assertIn("union 2", lines[0])
        self.assertEqual(lines[-1], "COMPLETE")

    def test_every_miss_is_itemized_individually(self):
        ours = BASE + "lost-one\nlost-two\n"
        v = audit(BASE, ours, BASE, BASE)
        lines = report(v, "main", "branch")
        self.assertIn("    - lost-one", lines)
        self.assertIn("    - lost-two", lines)
        self.assertEqual(lines[-1], "INCOMPLETE")


class ConflictHunkTests(unittest.TestCase):
    def test_sides_are_counted_and_a_diff3_base_belongs_to_neither(self):
        text = (
            "keep\n<<<<<<< HEAD\na\nb\n||||||| base\nold\n=======\n>>>>>>> x\n"
            "<<<<<<< HEAD\n=======\nc\n>>>>>>> x\n"
        )
        self.assertEqual(
            mc.conflict_hunks(text),
            [{"line": 2, "ours": 2, "theirs": 0}, {"line": 9, "ours": 0, "theirs": 1}],
        )

    def test_a_divider_outside_a_hunk_is_content(self):
        self.assertEqual(mc.conflict_hunks("Title\n=======\n"), [])


class GitTests(unittest.TestCase):
    """Against a real throwaway repo, since the git plumbing is half the tool."""

    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self._git("init", "--quiet")
        self._git("config", "user.email", "t@t.t")
        self._git("config", "user.name", "t")
        (self.repo / "list.txt").write_text(BASE, encoding="utf-8")
        self._git("add", "-A")
        self._git("commit", "--quiet", "-m", "base")
        self._git("branch", "-M", "main")
        self.base_sha = self._out("rev-parse", "HEAD")

        self._git("checkout", "--quiet", "-b", "side")
        (self.repo / "list.txt").write_text(BASE + "from-side\n", encoding="utf-8")
        self._git("commit", "--quiet", "-am", "side")

        self._git("checkout", "--quiet", "main")
        (self.repo / "list.txt").write_text(BASE + "from-main\n", encoding="utf-8")
        self._git("commit", "--quiet", "-am", "main")

    def _git(self, *args):
        # `-c commit.gpgsign=false` isolates these fixtures from the user's
        # global git config. This repo's branch protection requires signed
        # commits, so every developer here has `commit.gpgsign = true` set
        # globally — which these throwaway repos inherit, sending each fixture
        # commit to a signer that has no business being in a unit test. When
        # the signing backend is locked or absent the whole class fails with
        # `exit status 128` and takes minutes to do it, which reads as a broken
        # test rather than a locked app. CI never saw it: the runners have no
        # signing configured, so the tests pass there and fail only locally,
        # for exactly the people the repo requires to configure signing.
        subprocess.run(
            ["git", "-C", str(self.repo), "-c", "commit.gpgsign=false", *args],
            check=True,
            capture_output=True,
        )

    def _out(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def _invoke(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = run(["merge_completeness.py", *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_a_complete_resolution_exits_zero(self):
        (self.repo / "list.txt").write_text(
            BASE + "from-main\nfrom-side\n", encoding="utf-8"
        )
        rc, out, _ = self._invoke(
            "--repo",
            str(self.repo),
            "--path",
            "list.txt",
            "--base",
            self.base_sha,
            "--ours",
            "main",
            "--theirs",
            "side",
        )
        self.assertEqual(rc, 0)
        self.assertIn("COMPLETE", out)

    def test_a_dropped_side_exits_one_and_names_the_line(self):
        (self.repo / "list.txt").write_text(BASE + "from-main\n", encoding="utf-8")
        rc, out, _ = self._invoke(
            "--repo",
            str(self.repo),
            "--path",
            "list.txt",
            "--base",
            self.base_sha,
            "--ours",
            "main",
            "--theirs",
            "side",
        )
        self.assertEqual(rc, 1)
        self.assertIn("from-side", out)
        self.assertIn("INCOMPLETE", out)

    def test_the_base_is_computed_when_not_given(self):
        (self.repo / "list.txt").write_text(
            BASE + "from-main\nfrom-side\n", encoding="utf-8"
        )
        rc, _, _ = self._invoke(
            "--repo",
            str(self.repo),
            "--path",
            "list.txt",
            "--ours",
            "main",
            "--theirs",
            "side",
        )
        self.assertEqual(rc, 0)

    def test_acknowledging_the_dropped_line_exits_zero(self):
        (self.repo / "list.txt").write_text(BASE + "from-main\n", encoding="utf-8")
        rc, out, _ = self._invoke(
            "--repo",
            str(self.repo),
            "--path",
            "list.txt",
            "--base",
            self.base_sha,
            "--ours",
            "main",
            "--theirs",
            "side",
            "--acknowledge",
            "from-side",
        )
        self.assertEqual(rc, 0)
        self.assertIn("acknowledged as superseded", out)

    def test_a_missing_blob_is_treated_as_empty_not_an_error(self):
        # A file added on only one side has no base content; that is a valid
        # shape and must not abort the check.
        self.assertEqual(mc.git_show(self.base_sha, "nope.txt", self.repo), "")

    def test_resolve_theirs_finds_MERGE_HEAD_during_a_conflicted_merge(self):
        # The SUCCESS branch of resolve_theirs had no coverage, so the tool's
        # own documented default invocation (`--path X` with no revisions) was
        # never exercised. A real conflicted merge is what creates MERGE_HEAD.
        merge = subprocess.run(
            ["git", "-C", str(self.repo), "merge", "side"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(merge.returncode, 0, "expected a conflicted merge")
        self.assertEqual(mc.resolve_theirs(self.repo), "MERGE_HEAD")

    def test_a_resolution_still_holding_conflict_markers_is_refused(self):
        # An unresolved file contains BOTH sides by construction, so it would
        # score COMPLETE and exit 0 — the strongest possible green at the
        # exact moment nothing has been resolved.
        subprocess.run(
            ["git", "-C", str(self.repo), "merge", "side"],
            capture_output=True,
            check=False,
        )
        with self.assertRaises(mc.MergeCompletenessError) as caught:
            self._invoke(
                "--repo",
                str(self.repo),
                "--path",
                "list.txt",
                "--base",
                self.base_sha,
                "--ours",
                "main",
                "--theirs",
                "side",
            )
        self.assertIn("conflict markers", str(caught.exception))

    def test_a_path_in_no_revision_is_refused_rather_than_vacuously_complete(self):
        (self.repo / "other.txt").write_text("x\n", encoding="utf-8")
        with self.assertRaises(mc.MergeCompletenessError) as caught:
            self._invoke(
                "--repo",
                str(self.repo),
                "--path",
                "nope.txt",
                "--base",
                self.base_sha,
                "--ours",
                "main",
                "--theirs",
                "side",
                "--resolution",
                str(self.repo / "other.txt"),
            )
        self.assertIn("check the revisions and the path", str(caught.exception))

    def test_no_merge_in_progress_is_a_clean_error(self):
        with self.assertRaises(mc.MergeCompletenessError) as caught:
            mc.resolve_theirs(self.repo)
        self.assertIn("no merge in progress", str(caught.exception))

    def test_an_unreadable_resolution_is_a_clean_error(self):
        with self.assertRaises(mc.MergeCompletenessError) as caught:
            self._invoke(
                "--repo",
                str(self.repo),
                "--path",
                "list.txt",
                "--base",
                self.base_sha,
                "--ours",
                "main",
                "--theirs",
                "side",
                "--resolution",
                "/nonexistent/x.txt",
            )
        self.assertIn("cannot read", str(caught.exception))

    def test_main_maps_an_error_to_exit_two(self):
        argv = ["merge_completeness.py", "--path", "x", "--repo", str(self.repo)]
        real = sys.argv
        try:
            sys.argv = argv
            with redirect_stderr(io.StringIO()) as err:
                rc = mc.main()
        finally:
            sys.argv = real
        self.assertEqual(rc, 2)
        self.assertIn("error:", err.getvalue())


class InspectTests(unittest.TestCase):
    """The measured shape: this branch deleted a long block that the base
    edited two lines inside, then rebased onto it."""

    BLOCK = [f"step {n}\n" for n in range(1, 41)]

    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self._git("init", "--quiet")
        self._git("config", "user.email", "t@t.t")
        self._git("config", "user.name", "t")
        self._write(["head\n", *self.BLOCK, "tail\n"])
        self._git("add", "-A")
        self._git("commit", "--quiet", "-m", "base")
        self._git("branch", "-M", "main")
        self._git("checkout", "--quiet", "-b", "side")
        # A branch commit to the same file before the deletion, so a
        # fork-point base would leak it into the "upstream" diff.
        self._write(["head\n", *self.BLOCK, "tail, edited on the branch\n"])
        self._git("commit", "--quiet", "-am", "earlier branch edit")
        self._write(["head\n", "tail, edited on the branch\n"])
        self._git("commit", "--quiet", "-am", "delete the block")
        self._git("checkout", "--quiet", "main")
        edited = list(self.BLOCK)
        edited[19] = "step 20, amended upstream\n"
        self._write(["head\n", *edited, "tail\n"])
        self._git("commit", "--quiet", "-am", "amend step 20")
        self._git("checkout", "--quiet", "side")
        rebase = subprocess.run(
            ["git", "-C", str(self.repo), "-c", "commit.gpgsign=false"]
            + ["rebase", "main"],
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(rebase.returncode, 0, "expected a conflicted rebase")

    def _write(self, lines):
        (self.repo / "list.txt").write_text("".join(lines), encoding="utf-8")

    def _git(self, *args):
        subprocess.run(
            ["git", "-C", str(self.repo), "-c", "commit.gpgsign=false", *args],
            check=True,
            capture_output=True,
        )

    def test_a_deleted_side_prints_only_upstreams_change(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = run(
                ["merge_completeness.py", "--repo", str(self.repo)]
                + ["--path", "list.txt", "--inspect"]
            )
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("base REBASE_HEAD^", text)
        self.assertIn("REBASE_HEAD deleted it; read HEAD's diff below", text)
        self.assertIn("+step 20, amended upstream", text)
        self.assertIn("-step 20", text)
        # Only the edit and its context, never the 40-line block.
        self.assertNotIn("step 5\n", text)
        self.assertNotIn("edited on the branch", text)


if __name__ == "__main__":
    unittest.main()
