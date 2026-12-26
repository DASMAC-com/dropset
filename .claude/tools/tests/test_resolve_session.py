#!/usr/bin/env python3
"""Unit tests for resolve_session.py, over a real throwaway project tree.

The fixture reproduces the measured failure: a `-w`-launched session whose
transcript sits under the BASE repo's slug while its `cwd` stamps point into the
worktree, and no worktree project directory exists at all.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock


import resolve_session as rs
from resolve_session import (
    ResolveSessionError,
    normalize_tag,
    resolve,
    run,
    slugify,
    stamps_into,
)


def _record(cwd):
    return json.dumps({"type": "user", "cwd": cwd})


class Fixture:
    """A throwaway `~/.claude/projects` tree plus a repo with one worktree.

    Takes the TestCase so the `CLAUDE_CONFIG_DIR` override is registered for
    cleanup. Mutating `os.environ` unguarded leaked the temp path into every
    module loaded after this one in the single `make tools-tests` process —
    and `resolve_session` itself names another reader of that variable
    (`prune_conversations.py`), so a green suite was only green by
    alphabetical load order rather than by isolation.
    """

    def __init__(self, case: unittest.TestCase):
        root = Path(tempfile.mkdtemp())
        self.home = root / "home"
        self.repo = root / "repos" / "dropset"
        self.projects = self.home / ".claude" / "projects"
        self.projects.mkdir(parents=True)
        self.repo.mkdir(parents=True)
        patch = mock.patch.dict(
            os.environ, {"CLAUDE_CONFIG_DIR": str(self.home / ".claude")}
        )
        patch.start()
        case.addCleanup(patch.stop)

    def worktree(self, tag):
        wt = self.repo / ".claude" / "worktrees" / tag
        wt.mkdir(parents=True, exist_ok=True)
        return wt

    def transcript(self, slug_path, session_id, cwd_list):
        slug = self.projects / slugify(slug_path)
        slug.mkdir(parents=True, exist_ok=True)
        path = slug / f"{session_id}.jsonl"
        path.write_text(
            "\n".join(_record(c) for c in cwd_list) + "\n", encoding="utf-8"
        )
        return path


class SlugAndTagTests(unittest.TestCase):
    def test_slugify_replaces_slashes_and_dots(self):
        self.assertEqual(slugify(Path("/a/b.c/d")), "-a-b-c-d")

    def test_a_bare_number_is_the_tag(self):
        self.assertEqual(normalize_tag("1051"), "1051")

    def test_every_prefixed_spelling_is_the_bare_number(self):
        for raw in ("eng-1051", "ENG-1051", "ceo-1051", "exp-1051", "01051"):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_tag(raw), "1051")

    def test_a_free_form_name_passes_through(self):
        self.assertEqual(normalize_tag("exp-pricing"), "exp-pricing")

    def test_candidates_put_the_bare_directory_first(self):
        self.assertEqual(
            rs.worktree_candidates("eng-7"), ["7", "eng-7", "ceo-7", "exp-7"]
        )
        self.assertEqual(rs.worktree_candidates("exp-pricing"), ["exp-pricing"])

    def test_an_empty_tag_is_refused(self):
        with self.assertRaises(ResolveSessionError):
            normalize_tag("   ")


class StampsIntoTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture(self)
        self.wt = self.fx.worktree("eng-1")

    def test_a_matching_cwd_is_detected(self):
        t = self.fx.transcript(self.fx.repo, "s1", [str(self.wt)])
        self.assertTrue(stamps_into(t, self.wt))

    def test_a_nested_cwd_counts(self):
        t = self.fx.transcript(self.fx.repo, "s2", [str(self.wt / "program")])
        self.assertTrue(stamps_into(t, self.wt))

    def test_a_sibling_worktree_does_not_match(self):
        other = self.fx.worktree("eng-2")
        t = self.fx.transcript(self.fx.repo, "s3", [str(other)])
        self.assertFalse(stamps_into(t, self.wt))

    def test_a_prefix_collision_does_not_match(self):
        # `eng-1` must not match `eng-10` — a plain startswith without the
        # separator would, and would resume the wrong session.
        ten = self.fx.worktree("eng-10")
        t = self.fx.transcript(self.fx.repo, "s4", [str(ten)])
        self.assertFalse(stamps_into(t, self.wt))

    def test_a_malformed_line_is_skipped_not_fatal(self):
        slug = self.fx.projects / slugify(self.fx.repo)
        slug.mkdir(parents=True, exist_ok=True)
        path = slug / "s5.jsonl"
        path.write_text(
            "not json at all\n" + _record(str(self.wt)) + "\n", encoding="utf-8"
        )
        self.assertTrue(stamps_into(path, self.wt))

    def test_a_truncated_final_record_is_tolerated(self):
        slug = self.fx.projects / slugify(self.fx.repo)
        slug.mkdir(parents=True, exist_ok=True)
        path = slug / "s6.jsonl"
        path.write_text(
            _record(str(self.wt)) + '\n{"type": "user", "cw', encoding="utf-8"
        )
        self.assertTrue(stamps_into(path, self.wt))

    def test_the_scan_is_bounded(self):
        # A stamp past the cap is deliberately NOT found: the head is where a
        # `-w` launch writes it, and unbounded scanning is what this avoids.
        filler = [str(self.fx.repo)] * (rs.CWD_SCAN_LINES + 5)
        t = self.fx.transcript(self.fx.repo, "s7", filler + [str(self.wt)])
        self.assertFalse(stamps_into(t, self.wt))

    def test_an_unreadable_file_is_false_not_an_exception(self):
        self.assertFalse(stamps_into(Path("/nonexistent/x.jsonl"), self.wt))


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture(self)

    def test_a_worktree_with_its_own_transcript_uses_continue(self):
        wt = self.fx.worktree("eng-1024")
        self.fx.transcript(wt, "own", [str(wt)])
        v = resolve("eng-1024", self.fx.repo)
        self.assertEqual(v["mode"], "continue")
        self.assertEqual(v["run_from"], str(wt))
        # Named too, so the launcher's exit estimate can price it.
        self.assertEqual(v["session_id"], "own")

    def test_the_measured_bug_resolves_to_resume_by_id(self):
        # The ENG-1051 shape: worktree present, no worktree project dir, the
        # transcript filed under the base slug with worktree cwd stamps.
        wt = self.fx.worktree("eng-1051")
        self.fx.transcript(self.fx.repo, "afce0c54", [str(wt)])
        v = resolve("eng-1051", self.fx.repo)
        self.assertEqual(v["mode"], "resume")
        self.assertEqual(v["session_id"], "afce0c54")
        # The worktree, never the base checkout: a live worktree is where the
        # session's relative paths and the edit-path guard point (ENG-2468).
        self.assertEqual(v["run_from"], str(wt))
        self.assertEqual(
            v["adopt_from"],
            str(self.fx.projects / slugify(self.fx.repo) / "afce0c54.jsonl"),
        )

    def test_a_worktree_slug_only_session_needs_no_adoption(self):
        wt = self.fx.worktree("2468")
        self.fx.transcript(wt, "own", [str(wt)])
        v = resolve("2468", self.fx.repo)
        self.assertEqual((v["mode"], v["run_from"]), ("continue", str(wt)))
        self.assertNotIn("adopt_from", v)

    def test_a_session_under_both_slugs_continues_in_the_worktree(self):
        wt = self.fx.worktree("2469")
        self.fx.transcript(self.fx.repo, "both", [str(wt)])
        self.fx.transcript(wt, "both", [str(wt)])
        v = resolve("2469", self.fx.repo)
        self.assertEqual((v["mode"], v["run_from"]), ("continue", str(wt)))
        self.assertNotIn("adopt_from", v)

    def test_a_pruned_worktree_keeps_the_base_fallback(self):
        wt = self.fx.repo / ".claude" / "worktrees" / "2470"
        self.fx.transcript(self.fx.repo, "gone", [str(wt)])
        v = resolve("2470", self.fx.repo)
        self.assertEqual((v["mode"], v["run_from"]), ("picker", str(self.fx.repo)))
        self.assertNotIn("adopt_from", v)

    def test_a_pre_rename_architect_worktree_is_reached_by_number(self):
        # The live miss: `task resume 1572` (typed by `fleet`) looked only for
        # `eng-1572` while the architect thread lived in `ceo-1572`, under the
        # worktree's own slug.
        wt = self.fx.worktree("ceo-1572")
        self.fx.transcript(wt, "thread", [str(wt)])
        v = resolve("1572", self.fx.repo)
        self.assertEqual(v["mode"], "continue")
        self.assertEqual(v["run_from"], str(wt))

    def test_the_bare_worktree_wins_over_a_legacy_one(self):
        bare = self.fx.worktree("31")
        self.fx.worktree("eng-31")
        self.fx.transcript(bare, "own", [str(bare)])
        self.assertEqual(resolve("eng-31", self.fx.repo)["worktree"], str(bare))

    def test_a_worktree_transcript_wins_over_a_base_one(self):
        wt = self.fx.worktree("eng-7")
        self.fx.transcript(self.fx.repo, "base", [str(wt)])
        self.fx.transcript(wt, "own", [str(wt)])
        self.assertEqual(resolve("eng-7", self.fx.repo)["mode"], "continue")

    def test_a_base_transcript_for_another_worktree_is_not_offered(self):
        self.fx.worktree("eng-8")
        other = self.fx.worktree("eng-9")
        self.fx.transcript(self.fx.repo, "wrong", [str(other)])
        v = resolve("eng-8", self.fx.repo)
        self.assertEqual(v["mode"], "picker")
        self.assertIsNone(v["session_id"])

    def test_a_transcript_under_an_unrelated_slug_is_still_found(self):
        wt = self.fx.worktree("eng-11")
        self.fx.transcript(Path("/somewhere/else"), "stray", [str(wt)])
        v = resolve("eng-11", self.fx.repo)
        self.assertEqual(v["mode"], "resume")
        self.assertEqual(v["session_id"], "stray")

    def test_a_missing_worktree_falls_back_to_the_picker(self):
        v = resolve("eng-999", self.fx.repo)
        self.assertFalse(v["worktree_exists"])
        self.assertEqual(v["mode"], "picker")
        self.assertIn("pruned", v["reason"])

    def test_a_worktree_with_no_session_anywhere_says_so(self):
        self.fx.worktree("eng-12")
        v = resolve("eng-12", self.fx.repo)
        self.assertEqual(v["mode"], "picker")
        self.assertIn("never have started", v["reason"])

    def test_a_nested_sub_agent_transcript_is_not_offered(self):
        # `transcripts_in` globs TOP-LEVEL *.jsonl only, and its docstring
        # states that as a safety property — a sub-agent transcript is not a
        # session a human can resume, so offering one is a wrong answer rather
        # than a missing one. Nothing pinned it: switching `glob` to `rglob`
        # kept every test green while the task reopen began offering sub-agent ids.
        wt = self.fx.worktree("eng-14")
        slug = self.fx.projects / slugify(wt)
        nested = slug / "subagents"
        nested.mkdir(parents=True)
        (nested / "sub.jsonl").write_text(_record(str(wt)) + "\n", encoding="utf-8")
        v = resolve("eng-14", self.fx.repo)
        self.assertNotEqual(v["session_id"], "sub")
        self.assertEqual(v["mode"], "picker")

    def test_the_newest_matching_transcript_wins(self):
        wt = self.fx.worktree("eng-13")
        old = self.fx.transcript(self.fx.repo, "older", [str(wt)])
        new = self.fx.transcript(self.fx.repo, "newer", [str(wt)])
        os.utime(old, (1, 1))
        os.utime(new, (10**9, 10**9))
        self.assertEqual(resolve("eng-13", self.fx.repo)["session_id"], "newer")


class CliTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture(self)

    def _invoke(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = run(["resolve_session.py", *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_a_resolvable_session_exits_zero_with_json(self):
        wt = self.fx.worktree("eng-20")
        self.fx.transcript(self.fx.repo, "sid20", [str(wt)])
        rc, out, _ = self._invoke("--tag", "20", "--repo", str(self.fx.repo))
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["session_id"], "sid20")

    def test_a_symlinked_repo_path_is_not_resolved_away(self):
        # macOS `/var` and `/tmp` are symlinks, and the slug is derived from the
        # cwd STRING — so resolving the path yields a slug for a directory that
        # does not exist, and every lookup misses while looking correct.
        wt = self.fx.worktree("eng-21")
        self.fx.transcript(self.fx.repo, "sid21", [str(wt)])
        symlinked = str(self.fx.repo).replace("/private/var", "/var", 1)
        rc, out, _ = self._invoke("--tag", "21", "--repo", symlinked)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["session_id"], "sid21")

    def test_the_lines_format_prints_three_fields_in_order(self):
        # `--format lines` is the format the shipping caller (a task reopen) reads
        # positionally, and it had no coverage at all: swapping the print
        # order, or dropping the `or ""`, left every test green while a task reopen
        # resumed from the wrong directory or with a literal "None".
        wt = self.fx.worktree("eng-22")
        self.fx.transcript(self.fx.repo, "sid22", [str(wt)])
        rc, out, _ = self._invoke(
            "--tag", "22", "--repo", str(self.fx.repo), "--format", "lines"
        )
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines(), ["resume", "sid22", str(wt)])

    def test_adopt_links_a_base_filed_transcript_into_the_worktree_slug(self):
        wt = self.fx.worktree("eng-24")
        base = self.fx.transcript(self.fx.repo, "sid24", [str(wt)])
        rc, out, err = self._invoke(
            "--tag",
            "24",
            "--repo",
            str(self.fx.repo),
            "--format",
            "lines",
            "--adopt",
        )
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out.splitlines(), ["resume", "sid24", str(wt)])
        linked = self.fx.projects / slugify(wt) / "sid24.jsonl"
        # A hard link: one inode, so the resumed session's appends land in both.
        self.assertTrue(os.path.samefile(linked, base))
        # And the next resume takes the worktree-slug fast path.
        self.assertEqual(resolve("24", self.fx.repo)["mode"], "continue")

    def test_adopt_symlinks_the_sub_agent_sidecar_beside_the_link(self):
        # A cost reader resolving the worktree-slug name reads sub-agents from
        # `<slug>/<id>/subagents`; without the sidecar it under-prices.
        wt = self.fx.worktree("eng-28")
        base = self.fx.transcript(self.fx.repo, "sid28", [str(wt)])
        (base.parent / "sid28" / "subagents").mkdir(parents=True)
        self.assertEqual(rs.adopt_session("sid28", wt, base)[0], "linked")
        sidecar = self.fx.projects / slugify(wt) / "sid28"
        self.assertTrue(sidecar.is_symlink())
        self.assertTrue((sidecar / "subagents").is_dir())

    def test_adopt_links_the_transcript_the_verdict_matched(self):
        # A same-id copy under a third slug is newer, but the verdict matched
        # the base copy by its stamps; the link must name that one.
        wt = self.fx.worktree("eng-29")
        base = self.fx.transcript(self.fx.repo, "sid29", [str(wt)])
        other = self.fx.transcript(Path("/elsewhere"), "sid29", ["/elsewhere"])
        os.utime(base, (1, 1))
        os.utime(other, (10**9, 10**9))
        self._invoke("--tag", "29", "--repo", str(self.fx.repo), "--adopt")
        linked = self.fx.projects / slugify(wt) / "sid29.jsonl"
        self.assertTrue(os.path.samefile(linked, base))

    def test_a_failed_link_refuses_rather_than_reopening_in_base(self):
        wt = self.fx.worktree("eng-25")
        self.fx.transcript(self.fx.repo, "sid25", [str(wt)])
        with mock.patch.object(rs.os, "link", side_effect=OSError("cross-device link")):
            rc, out, err = self._invoke(
                "--tag",
                "25",
                "--repo",
                str(self.fx.repo),
                "--format",
                "lines",
                "--adopt",
            )
        self.assertEqual(rc, 1)
        self.assertEqual(out.splitlines(), ["refuse", "sid25", str(self.fx.repo)])
        self.assertIn("claude --resume sid25", err)
        self.assertIn(f"EnterWorktree with path={wt}", err)

    def test_adopt_session_reports_each_outcome(self):
        wt = self.fx.worktree("eng-26")
        self.assertEqual(rs.adopt_session("sid26", wt)[0], "absent")
        self.fx.transcript(self.fx.repo, "sid26", [str(wt)])
        rc, out, _ = self._invoke("--adopt-session", "sid26", "--worktree", str(wt))
        self.assertEqual((rc, out), (0, "linked\n"))
        rc, out, _ = self._invoke("--adopt-session", "sid26", "--worktree", str(wt))
        self.assertEqual((rc, out), (0, "present\n"))
        gone = self.fx.repo / ".claude" / "worktrees" / "eng-27"
        rc, out, err = self._invoke("--adopt-session", "sid26", "--worktree", str(gone))
        self.assertEqual((rc, out), (1, "refused\n"))
        self.assertIn("no worktree", err)

    def test_the_lines_format_keeps_three_lines_when_there_is_no_id(self):
        # The line count must be CONSTANT, or a caller doing three reads has
        # its third read consume a missing second.
        self.fx.worktree("eng-23")
        rc, out, _ = self._invoke(
            "--tag", "23", "--repo", str(self.fx.repo), "--format", "lines"
        )
        self.assertEqual(rc, 1)
        self.assertEqual(out.splitlines(), ["picker", "", str(self.fx.repo)])

    def test_a_tag_with_a_path_separator_is_refused(self):
        with self.assertRaises(ResolveSessionError):
            normalize_tag("../../etc")

    def test_an_unresolvable_tag_exits_one(self):
        rc, out, _ = self._invoke("--tag", "404", "--repo", str(self.fx.repo))
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out)["mode"], "picker")

    def test_an_empty_tag_exits_two_through_main(self):
        argv = ["resolve_session.py", "--tag", " ", "--repo", str(self.fx.repo)]
        real = sys.argv
        try:
            sys.argv = argv
            with redirect_stderr(io.StringIO()) as err:
                rc = rs.main()
        finally:
            sys.argv = real
        self.assertEqual(rc, 2)
        self.assertIn("error:", err.getvalue())


class LastSessionTests(unittest.TestCase):
    """`--last-session`: the exit epilogue's id, the worktree present or not."""

    def setUp(self):
        self.fx = Fixture(self)

    def _invoke(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = run(["resolve_session.py", *argv])
        return rc, out.getvalue(), err.getvalue()

    def _pruned_transcript(self, name, sid, mtime):
        # The session closed its own worktree: the directory is gone, but the
        # transcript Claude Code filed under the worktree's slug is not.
        wt = self.fx.repo / ".claude" / "worktrees" / name
        path = self.fx.transcript(wt, sid, [str(wt)])
        os.utime(path, (mtime, mtime))
        return path

    def test_a_pruned_worktree_still_names_its_newest_session(self):
        self._pruned_transcript("30", "old", 1_000)
        self._pruned_transcript("30", "new", 2_000)
        # `resolve` gives up on a pruned worktree, which was the bug.
        self.assertIsNone(resolve("30", self.fx.repo)["session_id"])
        rc, out, _ = self._invoke(
            "--tag", "30", "--repo", str(self.fx.repo), "--last-session"
        )
        self.assertEqual((rc, out), (0, "new\n"))

    def test_a_live_worktree_and_a_legacy_name_are_both_searched(self):
        self.fx.worktree("31")
        self.fx.transcript(self.fx.repo / ".claude/worktrees/31", "bare", ["x"])
        os.utime(
            self.fx.projects
            / slugify(self.fx.repo / ".claude/worktrees/31")
            / "bare.jsonl",
            (1_000, 1_000),
        )
        self._pruned_transcript("eng-31", "legacy", 2_000)
        self.assertEqual(rs.last_session("31", self.fx.repo), "legacy")

    def test_since_drops_a_transcript_this_launch_did_not_write(self):
        self._pruned_transcript("32", "stale", 1_000)
        rc, out, _ = self._invoke(
            "--tag",
            "32",
            "--repo",
            str(self.fx.repo),
            "--last-session",
            "--since",
            "1500",
        )
        self.assertEqual((rc, out), (1, ""))
        self.assertEqual(rs.last_session("32", self.fx.repo, 1_000), "stale")

    def test_no_transcript_prints_nothing_and_exits_one(self):
        rc, out, _ = self._invoke(
            "--tag", "33", "--repo", str(self.fx.repo), "--last-session"
        )
        self.assertEqual((rc, out), (1, ""))

    def test_since_without_last_session_is_refused(self):
        with self.assertRaises(ResolveSessionError):
            run(["resolve_session.py", "--tag", "34", "--since", "1"])


class DailySessionIdTests(unittest.TestCase):
    """The daily id is computed, never searched.

    A scheduler session that lists the Claude projects directory to find its own
    transcript pays ≈6.0k for one call. The id is an md5 of the launcher's own
    seed, so it is a one-line computation.
    """

    #: Pinned against `md5 -qs 'dropset-schedule-20260910'`, run directly. This is the
    #: parity that matters: `_dropset_daily_sid` in `.claude/shell/init.zsh` is what
    #: actually names the session at launch, so a drift here means the tool
    #: confidently reports an id no session ever had.
    def test_the_seed_matches_the_shell_launcher_byte_for_byte(self):
        self.assertEqual(
            rs.daily_session_id("schedule", "20260910"),
            "2cab6a08-2de5-27d5-6b1b-bcf86cb2f473",
        )

    def test_the_shape_is_a_uuid(self):
        got = rs.daily_session_id("schedule", "20260101")
        self.assertRegex(got, r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")

    def test_the_date_changes_the_id(self):
        # The full date keeps `schedule-18` in August from colliding with September's.
        base = rs.daily_session_id("schedule", "20260910")
        self.assertNotEqual(base, rs.daily_session_id("schedule", "20260911"))

    def test_the_cli_prints_just_the_id(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = rs.run(
                ["resolve_session.py", "--daily-id", "schedule", "--date", "20260910"]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "2cab6a08-2de5-27d5-6b1b-bcf86cb2f473")

    def test_daily_id_needs_no_tag(self):
        # The two modes are independent; requiring --tag here would defeat it.
        out = io.StringIO()
        with redirect_stdout(out):
            rc = rs.run(["resolve_session.py", "--daily-id", "schedule"])
        self.assertEqual(rc, 0)
        self.assertTrue(out.getvalue().strip())

    def test_the_resolution_path_still_requires_a_tag(self):
        with self.assertRaises(rs.ResolveSessionError):
            rs.run(["resolve_session.py"])

    def test_an_unknown_KIND_is_refused_rather_than_hashed(self):
        """A wrong kind is undetectable downstream, so it has to be caught here.

        Every string hashes to a well-formed UUID, so the wrong one prints
        something indistinguishable from an answer and names a session that never
        existed — which the caller then reads as a lost transcript. `architect` is
        included because it is the plausible wrong guess: it *is* a daily-role verb, but
        it is seeded by topic rather than by day; `housekeeping` because it was a
        daily kind until its verb retired.
        """
        kinds = ("Plan", "PLAN", "plan-18", "architect", "explore", "housekeeping", "")
        for kind in kinds:
            with self.assertRaises(rs.ResolveSessionError, msg=kind):
                rs.daily_session_id(kind, "20260910")

    def test_a_malformed_DATE_is_refused(self):
        for date in ("2026-09-10", "20260910 ", "260910", "2026/09/10", "today", ""):
            with self.assertRaises(rs.ResolveSessionError, msg=date):
                rs.daily_session_id("schedule", date)

    def test_every_launcher_kind_is_accepted(self):
        # The other half: the guard must not reject what the launcher really seeds.
        for kind in rs.DAILY_KINDS:
            self.assertRegex(
                rs.daily_session_id(kind, "20260910"),
                r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$",
            )

    def test_the_pre_rename_kind_still_resolves_to_its_own_id(self):
        # REMOVE-ALIAS(ENG-2989): a tab opened before the rename seeded its id
        # with the old word, so that id must stay computable and distinct.
        for kind in rs.LEGACY_DAILY_KINDS:
            old = rs.daily_session_id(kind, "20260910")
            self.assertRegex(old, r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
            self.assertNotEqual(old, rs.daily_session_id("audit", "20260910"))

    def test_DAILY_KINDS_matches_the_launcher(self):
        # Pinned against the `_dropset_daily_sid` callers in
        # `.claude/shell/init.zsh`. If a second daily verb is added there, this
        # fails and points at the list that needs it.
        self.assertEqual(rs.DAILY_KINDS, ("schedule", "curate", "audit"))


def _shell(fn_call: str) -> str:
    """What `.claude/shell/init.zsh` itself computes for ``fn_call``."""
    init = Path(__file__).resolve().parents[2] / "shell" / "init.zsh"
    got = subprocess.run(
        ["zsh", "-fc", f'source "$1" >/dev/null 2>&1; {fn_call}', "zsh", str(init)],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin:/sbin:/usr/local/bin:/opt/homebrew/bin"},
        check=False,
    )
    return got.stdout.strip()


class LaunchAndChoreIdTests(unittest.TestCase):
    """The auditor and a chore printed no estimate at close (measured
    2026-10-29) because neither id had a computed path. Both are pinned to the
    shell's own functions, run live, so the two can never drift."""

    def test_audit_matches_the_shell_and_ignores_any_counter(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / rs.STATE_DIR
            state.mkdir(parents=True)
            # `audit` seeds cycle 0 always, so a stray counter must not move it.
            (state / "audit-cycle-20261029").write_text("3\n")
            out = io.StringIO()
            with redirect_stdout(out):
                rs.run(
                    [
                        "resolve_session.py",
                        "--daily-id",
                        "audit",
                        "--date",
                        "20261029",
                        "--repo",
                        d,
                    ]
                )
        self.assertEqual(
            out.getvalue().strip(), _shell("_dropset_daily_sid audit 0 20261029")
        )

    def test_a_chore_matches_the_shell_by_bare_number_or_eng_tag(self):
        want = _shell("_dropset_topic_sid chore 2348")
        self.assertRegex(want, r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
        for tag in ("2348", "eng-2348", "ENG-2348"):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = rs.run(["resolve_session.py", "--daily-id", "chore", "--tag", tag])
            self.assertEqual((rc, out.getvalue().strip()), (0, want), tag)

    def test_a_chore_needs_a_numeric_tag(self):
        with self.assertRaises(rs.ResolveSessionError):
            rs.run(["resolve_session.py", "--daily-id", "chore"])
        with self.assertRaises(rs.ResolveSessionError):
            rs.run(["resolve_session.py", "--daily-id", "chore", "--tag", "exp-x"])

    def test_inputs_the_seed_never_uses_are_refused_not_ignored(self):
        for argv in (
            ["--daily-id", "chore", "--tag", "2348", "--date", "20261029"],
            ["--daily-id", "chore", "--tag", "2348", "--cycle", "0"],
            ["--daily-id", "audit", "--cycle", "2"],
        ):
            with self.assertRaises(rs.ResolveSessionError, msg=argv):
                rs.run(["resolve_session.py", *argv])


class CycleIdTests(unittest.TestCase):
    """A cycled scheduler session gets a fresh id under the same display name."""

    #: Pinned against `md5 -qs 'dropset-schedule-20260910-c1'`, the seed
    #: `_dropset_daily_sid schedule 1` builds in `.claude/shell/init.zsh`.
    def test_cycle_one_matches_the_shell_seed(self):
        self.assertEqual(
            rs.daily_session_id("schedule", "20260910", 1),
            "25c8a9fb-430a-ed63-6f0a-65c4f3e44806",
        )

    def test_cycle_zero_is_the_pre_cycling_id(self):
        self.assertEqual(
            rs.daily_session_id("schedule", "20260910", 0),
            "2cab6a08-2de5-27d5-6b1b-bcf86cb2f473",
        )

    def test_the_cli_reads_the_launchers_counter(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            counter = rs.cycle_counter_path(repo, "20260910", "schedule")
            counter.parent.mkdir(parents=True)
            counter.write_text("1\n")
            out = io.StringIO()
            with redirect_stdout(out):
                rc = rs.run(
                    [
                        "resolve_session.py",
                        "--daily-id",
                        "schedule",
                        "--date",
                        "20260910",
                        "--repo",
                        tmp,
                    ]
                )
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "25c8a9fb-430a-ed63-6f0a-65c4f3e44806")

    #: Pinned against `md5 -qs 'dropset-curate-20260910-c1'`, the seed
    #: `_dropset_daily_sid curate 1` builds.
    def test_the_curator_reads_its_own_counter(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            counter = rs.cycle_counter_path(repo, "20260910", "curate")
            self.assertEqual(counter.name, "curate-cycle-20260910")
            counter.parent.mkdir(parents=True)
            counter.write_text("1\n")
            # The scheduler's counter is untouched by the curator's.
            self.assertEqual(rs.read_cycle(repo, "20260910"), 0)
            out = io.StringIO()
            with redirect_stdout(out):
                rc = rs.run(
                    [
                        "resolve_session.py",
                        "--daily-id",
                        "curate",
                        "--date",
                        "20260910",
                        "--repo",
                        tmp,
                    ]
                )
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "361cefcc-6fcd-ba55-9a40-d14afc9bc2d8")

    def test_the_counter_reads_like_the_shell_does(self):
        # The launcher keeps digits only after `$(<counter)` (trailing newlines
        # stripped) and normalizes `01` to 1; anything else is 0 on both sides.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self.assertEqual(rs.read_cycle(repo, "20260910"), 0)
            counter = rs.cycle_counter_path(repo, "20260910")
            counter.parent.mkdir(parents=True)
            for text, want in (("two", 0), (" 1", 0), ("01\n", 1), ("3\n\n", 3)):
                counter.write_text(text)
                self.assertEqual(rs.read_cycle(repo, "20260910"), want, msg=text)

    def test_plan_defaults_to_the_launch_date(self):
        with mock.patch.dict(os.environ, {"DROPSET_DAILY_DATE": "20260910"}):
            self.assertEqual(rs.launch_date(), "20260910")
        with mock.patch.dict(os.environ, {"DROPSET_DAILY_DATE": "2026-09-10"}):
            # A malformed value falls back to TODAY, not to the bad value; the
            # old name is popped so an inherited one cannot answer first.
            os.environ.pop("DROPSET_PLAN_DATE", None)
            self.assertEqual(rs.launch_date(), rs.datetime.now().strftime("%Y%m%d"))

    def test_a_client_launched_before_the_rename_keeps_its_launch_date(self):
        # The old name is read when the new one is absent, so a scheduler or
        # curator started before the rename keeps the id it was launched under.
        with mock.patch.dict(os.environ, {"DROPSET_PLAN_DATE": "20260910"}):
            os.environ.pop("DROPSET_DAILY_DATE", None)
            self.assertEqual(rs.launch_date(), "20260910")
        # The new name wins when both are set.
        both = {"DROPSET_PLAN_DATE": "20260910", "DROPSET_DAILY_DATE": "20260911"}
        with mock.patch.dict(os.environ, both):
            self.assertEqual(rs.launch_date(), "20260911")

    def test_the_cli_names_the_plan_session_by_its_launch_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"DROPSET_DAILY_DATE": "20260910"}):
                with redirect_stdout(out):
                    rs.run(
                        ["resolve_session.py", "--daily-id", "schedule", "--repo", tmp]
                    )
        self.assertEqual(out.getvalue().strip(), "2cab6a08-2de5-27d5-6b1b-bcf86cb2f473")

    def test_a_negative_cycle_is_refused(self):
        with self.assertRaises(rs.ResolveSessionError):
            rs.run(
                [
                    "resolve_session.py",
                    "--daily-id",
                    "schedule",
                    "--cycle",
                    "-1",
                    "--date",
                    "20260910",
                ]
            )


if __name__ == "__main__":
    unittest.main()
