"""Tests for ``commit_push.py`` — the one-call commit checkpoint.

Each case runs against a real repository with a bare ``origin``. The signer is
``gpg.program = false``, so a signed attempt always fails the way a locked
1Password app does and the unsigned fallback is exercised for real.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import commit_push as cp

#: The attribution trailer, assembled so this file never carries it whole.
TRAILER = "Co-Authored-By: " + "Claude <noreply@" + "anthropic.com>"

#: The color codes cspell wraps its findings in.
GREEN, RED, RESET = "\x1b[32m", "\x1b[31m", "\x1b[0m"


class CheckpointTests(unittest.TestCase):
    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", *args],
            cwd=cwd or self.repo,
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.remote = root / "origin.git"
        self.repo = root / "work"
        self.git("init", "-q", "--bare", str(self.remote), cwd=root)
        self.git("init", "-q", "-b", "eng-1", str(self.repo), cwd=root)
        for key, value in (
            ("user.name", "T"),
            ("user.email", "t@example.com"),
            ("gpg.format", "openpgp"),
            ("gpg.program", "false"),
            ("commit.gpgsign", "false"),
        ):
            self.git("config", key, value)
        self.git("remote", "add", "origin", str(self.remote))
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        self.msg = root / "msg.txt"
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        self.cancels = []

    def clone_other(self):
        """A second clone of ``origin`` that commits unsigned, like ``repo``."""
        other = self.repo.parent / "other"
        self.git("clone", "-q", "-b", "eng-1", str(self.remote), str(other))
        for key, value in (
            ("user.name", "O"),
            ("user.email", "o@example.com"),
            ("commit.gpgsign", "false"),
        ):
            self.git("config", key, value, cwd=other)
        return other

    def cancel(self, branch, head):
        self.cancels.append((branch, head))
        return "cancelled 0 of 0 active run(s)"

    def run_checkpoint(
        self,
        *paths,
        text="feat: Add a\n",
        sign=True,
        fix=None,
        fresh=None,
        spell=None,
        overlap=None,
        trailer=True,
        recapture=None,
    ):
        self.msg.write_text(text, encoding="utf-8")
        return cp.checkpoint(
            self.msg,
            list(paths),
            sign=sign,
            cancel=self.cancel,
            count=lambda base: (0, "resign-branch | 1 unsigned of 1"),
            fix=fix,
            fresh=fresh,
            spell=spell,
            overlap=overlap,
            trailer=trailer,
            recapture=recapture,
        )

    def test_recapture_ends_the_line_with_the_recapture_after_the_push(self):
        line = self.run_checkpoint(
            "a.txt", recapture=lambda base: f"recapture: ready {base}"
        )
        self.assertTrue(line.endswith(" | recapture: ready main"), line)

    def test_a_failed_recapture_never_fails_the_checkpoint(self):
        def boom(base):
            raise RuntimeError("no diff")

        line = self.run_checkpoint("a.txt", recapture=boom)
        self.assertTrue(line.endswith(" | recapture: unread, no diff"), line)

    def test_recapture_segment_reports_the_verdict(self):
        shown = '{"ready": false, "diff_lines": 12, "fingerprint": "ab", "blockers": ["stale"]}'

        def fake(argv):
            print(shown)
            return 1

        with mock.patch("review_diff.run", fake):
            segment = cp.recapture_segment("main")
        self.assertEqual(
            segment, "recapture: NOT ready 12 lines, fingerprint ab, stale (exit 1)"
        )

    def test_recapture_segment_names_the_cause_when_no_verdict_prints(self):
        def fake(argv):
            print("review_diff: boom", file=sys.stderr)
            return 2

        with mock.patch("review_diff.run", fake):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                cp.recapture_segment("main")

    def test_an_unknown_word_refuses_the_commit_naming_every_word(self):
        handed = []

        def spell(files):
            handed.extend(files)
            return ["alpha (a.txt:1)", "beta (a.txt:2)"], None

        with self.assertRaises(cp.Stop) as ctx:
            self.run_checkpoint("a.txt", spell=spell)
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn(
            "2 unknown word(s): alpha (a.txt:1), beta (a.txt:2)", str(ctx.exception)
        )
        self.assertIn("nothing committed", str(ctx.exception))
        self.assertEqual(handed, ["a.txt"])
        rev = subprocess.run(
            ["git", "rev-parse", "-q", "--verify", "HEAD"], capture_output=True
        )
        self.assertNotEqual(rev.returncode, 0)

    def test_a_long_word_list_is_capped_with_a_count(self):
        words = [f"w{i} (a.txt:{i})" for i in range(cp.SPELL_LIST_MAX + 3)]
        with self.assertRaises(cp.Stop) as ctx:
            self.run_checkpoint("a.txt", spell=lambda files: (words, None))
        self.assertIn(", and 3 more —", str(ctx.exception))

    def test_clean_spelling_says_so_and_commits(self):
        line = self.run_checkpoint("a.txt", spell=lambda files: ([], None))
        self.assertIn(" | spelling clean | ", line)

    def test_a_spell_check_that_cannot_run_still_commits(self):
        line = self.run_checkpoint("a.txt")
        self.assertIn(f" | spelling skipped (no {cp.LINT_CONFIG}) | ", line)

    def test_a_partly_staged_file_is_never_spell_checked(self):
        handed = []
        (self.repo / "b.txt").write_text("b\n", encoding="utf-8")
        self.git("add", "b.txt")
        (self.repo / "b.txt").write_text("b\nunstaged\n", encoding="utf-8")

        def spell(files):
            handed.extend(files)
            return [], None

        line = self.run_checkpoint("a.txt", spell=spell)
        self.assertEqual(handed, ["a.txt"])
        self.assertIn("spelling clean, 1 partly staged file(s) left to lint", line)

    def test_nothing_wholly_staged_hands_the_spell_check_nothing(self):
        self.run_checkpoint("a.txt")
        (self.repo / "a.txt").write_text("a\nb\n", encoding="utf-8")
        self.git("add", "a.txt")
        (self.repo / "a.txt").write_text("a\nb\nc\n", encoding="utf-8")

        def spell(files):
            raise AssertionError(f"handed {files}")

        line = self.run_checkpoint(text="fix: B\n", sign=False, spell=spell)
        self.assertIn(
            " | spelling: nothing wholly staged, 1 partly staged file(s) left "
            "to lint | ",
            line,
        )

    def test_no_spell_skips_the_check(self):
        def spell(files):
            raise AssertionError("spell-checked under --no-spell")

        self.msg.write_text("feat: Add a\n", encoding="utf-8")
        line = cp.checkpoint(
            self.msg,
            ["a.txt"],
            sign=False,
            cancel=self.cancel,
            count=lambda base: (0, "resign-branch | 0 unsigned of 1"),
            spell=spell,
            spell_first=False,
        )
        self.assertIn(" | spelling off | ", line)
        with mock.patch.object(cp, "checkpoint", return_value="x") as run:
            with redirect_stdout(io.StringIO()):
                cp.main(["--message", str(self.msg), "--no-spell", "a.txt"])
        self.assertFalse(run.call_args.kwargs["spell_first"])

    def write_spell_config(self):
        cfg = self.repo / "cfg"
        cfg.mkdir()
        (cfg / "pre-commit-lint.yml").write_text(
            "- hooks:\n  - id: 'cspell'\n  - id: 'mdformat'\n  repo: 'r'\n",
            encoding="utf-8",
        )

    def test_the_spell_run_skips_every_other_hook(self):
        self.write_spell_config()
        out = (
            # The color codes as cspell prints them, built from parts so the
            # escape never glues onto a word this file's own spell check sees.
            f"{GREEN}a.md{RESET}:3:7 - Unknown word ({RED}alpha{RESET})\n"
            "a.md:9:1 - Unknown word (alpha)\n"
            "b.py:2:5 - Unknown word (beta)\n"
            "docs/my notes.md:4:1 - Unknown word (gamma)\n"
            "b.py:7:2 - Unknown word (alpha)\n"
        )
        found = subprocess.CompletedProcess([], 1, out, "")
        with (
            mock.patch.object(cp.shutil, "which", return_value="/bin/pre-commit"),
            mock.patch.object(cp, "_run", return_value=found) as run,
            mock.patch.dict(os.environ, {"SKIP": ""}),
        ):
            words, why_not = cp.run_spelling(["a.md", "b.py", "docs/my notes.md"])
        # Every place a word occurs, so a two-file word reads as one.
        self.assertEqual(
            words,
            [
                "alpha (a.md:3, a.md:9, b.py:7)",
                "beta (b.py:2)",
                "gamma (docs/my notes.md:4)",
            ],
        )
        self.assertIsNone(why_not)
        self.assertEqual(run.call_args.args[2]["SKIP"], "mdformat")

    def test_a_spell_hook_that_would_not_run_is_never_read_as_clean(self):
        self.write_spell_config()
        with (
            mock.patch.object(cp.shutil, "which", return_value="/bin/pre-commit"),
            mock.patch.object(cp, "_run") as run,
            mock.patch.dict(os.environ, {"SKIP": "cspell"}),
        ):
            words, why_not = cp.run_spelling(["a.md"])
        run.assert_not_called()
        self.assertEqual(words, [])
        self.assertIn("would run", why_not)
        mute = subprocess.CompletedProcess([], 1, "", "config error")
        with (
            mock.patch.object(cp.shutil, "which", return_value="/bin/pre-commit"),
            mock.patch.object(cp, "_run", return_value=mute),
        ):
            words, why_not = cp.run_spelling(["a.md"])
        self.assertEqual(words, [])
        self.assertIn("failed naming no word", why_not)

    def test_fresh_ends_the_line_with_the_recheck_after_the_push(self):
        bases = []

        def fresh(base):
            # Runs after the push: the remote already holds the commit.
            bases.append((base, self.git("rev-parse", "origin/eng-1")))
            return "fresh: base fresh, fingerprint ff"

        line = self.run_checkpoint("a.txt", fresh=fresh)
        self.assertTrue(line.endswith(" | fresh: base fresh, fingerprint ff"), line)
        self.assertEqual(bases, [("main", self.git("rev-parse", "HEAD"))])

    def test_a_failed_fresh_read_never_fails_the_checkpoint(self):
        def boom(base):
            raise RuntimeError("no review_diff")

        line = self.run_checkpoint("a.txt", fresh=boom)
        self.assertTrue(line.endswith(" | fresh: unread, no review_diff"), line)

    def test_the_first_checkpoint_appends_the_overlap_read(self):
        with mock.patch.object(cp, "first_checkpoint", return_value=True):
            clean = self.run_checkpoint("a.txt", overlap=lambda base: "overlap: none")
        self.assertTrue(clean.endswith(" | overlap: none"), clean)

    def test_each_overlapping_pr_gets_a_line(self):
        found = "overlap: PR 7 shares x.py\noverlap: PR 8 shares y.py"
        with mock.patch.object(cp, "first_checkpoint", return_value=True):
            line = self.run_checkpoint("a.txt", overlap=lambda base: found)
        self.assertTrue(line.endswith("\n" + found), line)

    def test_a_later_checkpoint_runs_no_probe(self):
        probe = mock.Mock(return_value="overlap: none")
        with mock.patch.object(cp, "first_checkpoint", return_value=False):
            line = self.run_checkpoint("a.txt", overlap=probe)
        probe.assert_not_called()
        self.assertNotIn("overlap:", line)

    def test_a_failed_probe_never_fails_the_checkpoint(self):
        def boom(base):
            raise RuntimeError("no gh")

        with mock.patch.object(cp, "first_checkpoint", return_value=True):
            line = self.run_checkpoint("a.txt", overlap=boom)
        self.assertTrue(line.endswith(" | overlap: unread, no gh"), line)

    def test_first_checkpoint_counts_the_bootstrap_and_this_commit(self):
        for count, first in (("1", True), ("2", True), ("3", False)):
            done = subprocess.CompletedProcess([], 0, stdout=count + "\n")
            with mock.patch.object(cp, "_git", return_value=done):
                self.assertEqual(cp.first_checkpoint("main"), first)

    def test_overlap_segment_names_the_pr_files_and_queue_state(self):
        import review_diff

        diff = subprocess.CompletedProcess([], 0, stdout="a.py\nb.py\n")
        hit = {
            "number": 7,
            "shared_files": ["a.py", "b.py", "c.py", "d.py"],
            "queued": True,
        }
        probe = {"checked": True, "error": None, "prs": [hit]}
        with (
            mock.patch.object(cp, "_git", return_value=diff),
            mock.patch.object(review_diff, "overlapping_prs", return_value=probe),
        ):
            line = cp.overlap_segment("main")
        self.assertEqual(
            line,
            "overlap: PR 7 shares a.py, b.py, c.py +1 "
            "(enqueued or set to auto-merge: may land first)",
        )
        quiet = {"checked": True, "error": None, "prs": []}
        unread = {"checked": False, "error": "no gh", "prs": []}
        for result, said in ((quiet, "overlap: none"), (unread, "unchecked (no gh)")):
            with (
                mock.patch.object(cp, "_git", return_value=diff),
                mock.patch.object(review_diff, "overlapping_prs", return_value=result),
            ):
                self.assertIn(said, cp.overlap_segment("main"))

    def test_no_fresh_flag_adds_no_segment(self):
        self.assertNotIn("fresh:", self.run_checkpoint("a.txt"))

    def test_base_freshness_passes_no_reviewed_fingerprint(self):
        import ci_runs

        with mock.patch.object(ci_runs, "freshness", return_value="fresh: x") as f:
            self.assertEqual(cp.base_freshness("main"), "fresh: x")
        f.assert_called_once_with("main", None)

    def upcase(self, files):
        """A stand-in fixer: rewrites each file it is handed to upper case."""
        self.fixed = list(files)
        for name in files:
            path = self.repo / name
            path.write_text(path.read_text(encoding="utf-8").upper(), "utf-8")
        return None

    def test_the_fixers_rewrite_lands_in_the_same_commit(self):
        line = self.run_checkpoint("a.txt", fix=self.upcase)
        self.assertIn("| fixers rewrote 1 file(s) |", line)
        self.assertEqual(self.git("show", "HEAD:a.txt"), "A\n")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_a_partly_staged_file_is_never_handed_to_the_fixers(self):
        (self.repo / "b.txt").write_text("b\n", encoding="utf-8")
        self.git("add", "b.txt")
        (self.repo / "b.txt").write_text("b\nmore\n", encoding="utf-8")
        line = self.run_checkpoint("a.txt", fix=self.upcase)
        self.assertEqual(self.fixed, ["a.txt"])
        self.assertIn("1 partly staged file(s) left to lint", line)
        self.assertEqual(self.git("show", "HEAD:b.txt"), "b\n")

    def test_a_fixer_that_cannot_run_still_commits(self):
        line = self.run_checkpoint("a.txt", fix=lambda files: "pre-commit not on PATH")
        self.assertIn("| fixers skipped (pre-commit not on PATH) |", line)
        self.assertEqual(self.git("show", "HEAD:a.txt"), "a\n")

    def test_a_fixer_run_that_stopped_still_restages_its_rewrite(self):
        def stopped(files):
            self.upcase(files)
            return "timed out after 300s"

        line = self.run_checkpoint("a.txt", fix=stopped)
        self.assertIn("fixers rewrote 1 file(s), then stopped (timed out", line)
        self.assertEqual(self.git("show", "HEAD:a.txt"), "A\n")

    def test_a_glob_shaped_staged_name_never_sweeps_in_a_partly_staged_file(self):
        (self.repo / "b.txt").write_text("b\n", encoding="utf-8")
        self.git("add", "b.txt")
        (self.repo / "b.txt").write_text("b\nmore\n", encoding="utf-8")
        (self.repo / "*.txt").write_text("star\n", encoding="utf-8")
        self.git("--literal-pathspecs", "add", "*.txt")
        self.run_checkpoint(fix=lambda files: None)
        self.assertEqual(self.git("show", "HEAD:b.txt"), "b\n")

    def test_no_lint_config_skips_the_fixers(self):
        line = self.run_checkpoint("a.txt")
        self.assertIn(f"fixers skipped (no {cp.LINT_CONFIG})", line)

    def test_the_fixer_run_skips_every_non_fixer_hook(self):
        cfg = self.repo / "cfg"
        cfg.mkdir()
        (cfg / "pre-commit-lint.yml").write_text(
            "- hooks:\n  - id: 'cspell'\n  - id: 'mdformat'\n    name: 'x'\n"
            "  repo: 'r'\n- hooks:\n  - args:\n    - '-w'\n    id: 'shfmt'\n",
            encoding="utf-8",
        )
        done = subprocess.CompletedProcess([], 1, "", "")
        with (
            mock.patch.object(cp.shutil, "which", return_value="/bin/pre-commit"),
            mock.patch.object(cp, "_run", return_value=done) as run,
            mock.patch.dict(os.environ, {"SKIP": "tsc"}),
        ):
            self.assertIsNone(cp.run_fixers(["a.md"]))
        argv, _, env = run.call_args.args
        self.assertEqual(argv[-2:], ["--files", "a.md"])
        self.assertEqual(env["SKIP"], "tsc,cspell")
        broken = subprocess.CompletedProcess([], 3, "", "An unexpected error")
        with (
            mock.patch.object(cp.shutil, "which", return_value="/bin/pre-commit"),
            mock.patch.object(cp, "_run", return_value=broken),
        ):
            self.assertIn("pre-commit failed", cp.run_fixers(["a.md"]))

    def test_a_locked_signer_commits_unsigned_with_the_trailer_and_pushes(self):
        line = self.run_checkpoint("a.txt")
        self.assertIn("feat: Add a | unsigned (signed attempt:", line)
        self.assertIn("pushed origin/eng-1 (upstream set)", line)
        self.assertTrue(line.endswith("| 1 unsigned of 1"), line)
        body = self.git("log", "-1", "--format=%B", "origin/eng-1")
        self.assertTrue(body.startswith("feat: Add a\n\n\nskip-checks: true"), body)
        head = self.git("rev-parse", "HEAD").strip()
        self.assertEqual(self.cancels, [("eng-1", head)])

    def test_no_skip_trailer_commits_without_the_trailer(self):
        self.run_checkpoint(
            "a.txt", text="feat: Add a\n\nskip-checks: true\n", trailer=False
        )
        body = self.git("log", "-1", "--format=%B", "origin/eng-1")
        self.assertNotIn("skip-checks", body)
        self.assertTrue(body.startswith("feat: Add a"), body)

    def test_the_default_commit_carries_the_trailer(self):
        self.run_checkpoint("a.txt")
        body = self.git("log", "-1", "--format=%B", "origin/eng-1")
        self.assertIn("\n\n\nskip-checks: true", body)

    def test_a_second_checkpoint_pushes_to_the_existing_upstream(self):
        self.run_checkpoint("a.txt")
        (self.repo / "a.txt").write_text("b\n", encoding="utf-8")
        line = self.run_checkpoint("a.txt", text="fix: Change a\n", sign=False)
        self.assertIn("fix: Change a | unsigned |", line)
        self.assertIn("| pushed origin/eng-1 |", line)
        self.assertEqual(
            self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/eng-1")
        )

    def test_nothing_staged_is_refused_before_any_commit(self):
        with self.assertRaises(cp.Stop) as caught:
            self.run_checkpoint()
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("nothing staged", str(caught.exception))

    def test_an_attribution_refuses_the_commit_and_leaves_the_file(self):
        text = f"feat: Add a\n\n{TRAILER}\n"
        with self.assertRaises(cp.Stop) as caught:
            self.run_checkpoint("a.txt", text=text)
        self.assertEqual(caught.exception.code, 2)
        self.assertEqual(self.msg.read_text(encoding="utf-8"), text)
        self.assertEqual(self.git("rev-list", "--all").strip(), "")

    def test_a_failed_push_exits_1_naming_the_unpushed_commit(self):
        self.git("remote", "set-url", "origin", str(self.repo.parent / "gone.git"))
        with self.assertRaises(cp.Stop) as caught:
            self.run_checkpoint("a.txt")
        self.assertEqual(caught.exception.code, 1)
        self.assertIn("UNPUSHED; re-run `git push`", str(caught.exception))
        head = self.git("rev-parse", "HEAD").strip()
        self.assertIn(head[:12], str(caught.exception))
        # Nothing landed, so nothing it superseded is cancelled.
        self.assertEqual(self.cancels, [])

    SKILL = ".claude/skills/x/SKILL.md"
    SOURCE = ".claude/shared/blk.md"

    def write_skill(self, body, source="Shared line."):
        """A shared ``blk`` source and a skill rendering it with ``body``."""
        shared = self.repo / ".claude" / "shared"
        shared.mkdir(parents=True, exist_ok=True)
        (shared / "blk.md").write_text(f"{source}\n", encoding="utf-8")
        skill = self.repo / self.SKILL
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text(
            f"# x\n\n<!-- render:begin blk -->\n\n{body}\n\n<!-- render:end blk -->\n",
            encoding="utf-8",
        )
        return self.SKILL

    def refused(self, *paths):
        with self.assertRaises(cp.Stop) as caught:
            self.run_checkpoint(*paths, sign=False)
        self.assertEqual(caught.exception.code, 2)
        return str(caught.exception)

    def test_a_skill_in_sync_with_its_source_commits(self):
        path = self.write_skill("Shared line.")
        line = self.run_checkpoint(path, self.SOURCE, sign=False)
        self.assertIn("| pushed origin/eng-1", line)

    def test_a_hand_edit_in_a_rendered_region_is_refused_naming_the_source(self):
        path = self.write_skill("Hand-edited line.")
        message = self.refused(path, self.SOURCE)
        self.assertIn(f"{path} is out of sync with {self.SOURCE}", message)
        self.assertIn("make render-skills", message)
        self.assertEqual(self.git("rev-list", "--all").strip(), "")

    def test_the_staged_blob_is_judged_not_the_working_tree(self):
        path = self.write_skill("Hand-edited line.")
        self.git("add", path, self.SOURCE)
        # Fixed on disk but not re-staged: the commit would still carry drift.
        self.write_skill("Shared line.")
        self.assertIn("out of sync", self.refused())

    def test_a_staged_source_edit_with_no_re_render_is_refused(self):
        self.run_checkpoint(self.write_skill("Shared line."), self.SOURCE, sign=False)
        # Only the source is staged; the skill still holds the old text.
        (self.repo / self.SOURCE).write_text("Changed line.\n", encoding="utf-8")
        self.assertIn(f"{self.SKILL} is out of sync", self.refused(self.SOURCE))

    def test_the_index_sources_are_judged_not_the_working_tree(self):
        self.run_checkpoint(self.write_skill("Shared line."), self.SOURCE, sign=False)
        # Re-rendered against an UNSTAGED source edit: the commit pairs the
        # new skill text with the old indexed source.
        self.write_skill("Changed line.", source="Changed line.")
        self.assertIn("out of sync", self.refused(self.SKILL))
        # Staged consistently, then edited further on disk: no false refusal.
        self.git("add", self.SOURCE)
        (self.repo / self.SOURCE).write_text("Third line.\n", encoding="utf-8")
        line = self.run_checkpoint(self.SKILL, sign=False, text="fix: Sync x\n")
        self.assertIn("| pushed origin/eng-1", line)

    def test_a_skill_that_does_not_render_is_refused(self):
        path = self.write_skill("Shared line.")
        # The source was never staged, so the commit names a missing block.
        self.assertIn(f"{path} does not render", self.refused(path))

    def test_a_deleted_skill_is_skipped(self):
        self.run_checkpoint(self.write_skill("Shared line."), self.SOURCE, sign=False)
        self.git("rm", "-q", self.SKILL)
        line = self.run_checkpoint(sign=False, text="chore: Drop x\n")
        self.assertIn("| pushed origin/eng-1", line)

    def test_a_marker_outside_a_skill_file_is_not_rendered(self):
        (self.repo / "notes.md").write_text(
            "<!-- render:begin nowhere -->\n<!-- render:end nowhere -->\n",
            encoding="utf-8",
        )
        line = self.run_checkpoint("notes.md", sign=False)
        self.assertIn("| pushed origin/eng-1", line)

    def fake_push(self, *failures):
        """Patch ``_git`` so the first pushes fail with ``failures`` in turn."""
        real = cp._git
        queue = list(failures)
        pushes = []

        def git(*args, timeout=120):
            if args[0] == "push":
                pushes.append(args)
                if queue:
                    return subprocess.CompletedProcess(args, 1, "", queue.pop(0))
            return real(*args, timeout=timeout)

        return git, pushes

    RULES = "remote: error: GH013: Repository rule violations: commit_refs_rules"

    def test_a_transient_rules_rejection_is_retried_once_and_said(self):
        git, pushes = self.fake_push(self.RULES)
        sleeps = []
        with (
            mock.patch.object(cp, "_git", git),
            mock.patch.object(cp, "_sleep", sleeps.append),
        ):
            line = self.run_checkpoint("a.txt")
        self.assertIn("(retried once after commit_refs_rules)", line)
        self.assertEqual(len(pushes), 2)
        self.assertEqual(sleeps, [cp.PUSH_RETRY_PAUSE_S])
        self.assertEqual(
            self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/eng-1")
        )

    def test_a_second_rules_rejection_stops_unpushed(self):
        git, pushes = self.fake_push(self.RULES, self.RULES)
        with (
            mock.patch.object(cp, "_git", git),
            mock.patch.object(cp, "_sleep", lambda s: None),
        ):
            with self.assertRaises(cp.Stop) as caught:
                self.run_checkpoint("a.txt")
        self.assertEqual(caught.exception.code, 1)
        self.assertIn("push failed (retried once", str(caught.exception))
        self.assertEqual(len(pushes), 2)

    def test_another_push_failure_is_never_retried(self):
        git, pushes = self.fake_push("! [rejected] (non-fast-forward)")
        sleeps = []
        with (
            mock.patch.object(cp, "_git", git),
            mock.patch.object(cp, "_sleep", sleeps.append),
        ):
            with self.assertRaises(cp.Stop):
                self.run_checkpoint("a.txt")
        self.assertEqual((len(pushes), sleeps), (1, []))

    def test_a_hung_signer_times_out_and_the_unsigned_retry_commits(self):
        # The signer blocks on its prompt; the overdue git is a failed call,
        # never a traceback, so the unsigned retry runs and commits.
        signer = self.repo.parent / "hang.sh"
        signer.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
        signer.chmod(0o755)
        self.git("config", "gpg.program", str(signer))
        self.msg.write_text("feat: Add a\n", encoding="utf-8")
        self.git("add", "a.txt")
        real = cp._git
        with mock.patch.object(
            cp,
            "_git",
            lambda *a, timeout=120: real(*a, timeout=2 if "-S" in a else timeout),
        ):
            signed = cp.commit(self.msg, sign=True)
        self.assertIn("unsigned (signed attempt: timed out after 2s)", signed)
        self.assertEqual(len(self.git("rev-list", "HEAD").split()), 1)

    def test_a_detached_head_is_refused_before_any_commit(self):
        self.run_checkpoint("a.txt")
        self.git("checkout", "-q", "--detach")
        (self.repo / "a.txt").write_text("b\n", encoding="utf-8")
        with self.assertRaises(cp.Stop) as caught:
            self.run_checkpoint("a.txt", text="fix: B\n")
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("detached", str(caught.exception))
        self.assertEqual(len(self.git("rev-list", "HEAD").split()), 1)

    def test_an_upstream_that_is_not_the_namesake_gets_its_own_branch(self):
        # A worktree branch cut from origin/main with auto-tracking.
        self.git("checkout", "-q", "-b", "main")
        self.run_checkpoint("a.txt")
        self.git("checkout", "-q", "-b", "eng-2", "--track", "origin/main")
        (self.repo / "a.txt").write_text("c\n", encoding="utf-8")
        line = self.run_checkpoint("a.txt", text="fix: C\n", sign=False)
        self.assertIn("pushed origin/eng-2 (upstream set)", line)
        self.assertNotEqual(
            self.git("rev-parse", "origin/main"), self.git("rev-parse", "origin/eng-2")
        )

    def rebased(self):
        """Push one commit, then rewrite it locally as a rebase would."""
        self.run_checkpoint("a.txt")
        old = self.git("rev-parse", "HEAD").strip()
        (self.repo / "a.txt").write_text("rebased\n", encoding="utf-8")
        self.git("commit", "-q", "--amend", "-a", "-m", "feat: Add a, rebased")
        (self.repo / "b.txt").write_text("b\n", encoding="utf-8")
        return old

    def test_a_rebased_branch_pushes_with_a_lease_over_the_tracked_sha(self):
        old = self.rebased()
        line = self.run_checkpoint("b.txt", text="feat: Add b\n", sign=False)
        self.assertIn(f"| pushed origin/eng-1 (with lease over {old[:12]}) |", line)
        self.assertEqual(
            self.git("rev-parse", "HEAD"), self.git("rev-parse", "origin/eng-1")
        )

    def test_a_lease_refuses_a_remote_that_moved_since_the_fetch(self):
        self.rebased()
        # Another clone pushes; this checkout's tracking ref is now stale.
        other = self.clone_other()
        (other / "c.txt").write_text("c\n", encoding="utf-8")
        self.git("add", "c.txt", cwd=other)
        self.git("commit", "-q", "-m", "feat: Add c", cwd=other)
        self.git("push", "-q", cwd=other)
        theirs = self.git("rev-parse", "HEAD", cwd=other)
        with self.assertRaises(cp.Stop) as caught:
            self.run_checkpoint("b.txt", text="feat: Add b\n", sign=False)
        self.assertEqual(caught.exception.code, 1)
        self.assertIn("UNPUSHED", str(caught.exception))
        self.assertIn("reconcile by hand, never force", str(caught.exception))
        self.assertEqual(self.git("rev-parse", "eng-1", cwd=self.remote), theirs)

    def test_a_fetched_foreign_commit_is_never_leased_over(self):
        self.run_checkpoint("a.txt")
        other = self.clone_other()
        (other / "c.txt").write_text("c\n", encoding="utf-8")
        self.git("add", "c.txt", cwd=other)
        self.git("commit", "-q", "-m", "feat: Add c", cwd=other)
        self.git("push", "-q", cwd=other)
        theirs = self.git("rev-parse", "HEAD", cwd=other)
        self.git("fetch", "-q", "origin")  # the tracking ref now holds theirs
        self.assertIsNone(cp.lease("eng-1"))
        (self.repo / "b.txt").write_text("b\n", encoding="utf-8")
        with self.assertRaises(cp.Stop) as caught:
            self.run_checkpoint("b.txt", text="feat: Add b\n", sign=False)
        self.assertEqual(caught.exception.code, 1)
        self.assertIn("reconcile by hand, never force", str(caught.exception))
        self.assertEqual(self.git("rev-parse", "eng-1", cwd=self.remote), theirs)

    def test_a_fast_forward_takes_no_lease(self):
        self.run_checkpoint("a.txt")
        self.assertIsNone(cp.lease("eng-1"))
        self.assertIsNone(cp.lease("eng-9"))

    def test_main_exits_2_on_a_missing_message(self):
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = cp.main(["--message", str(self.msg), "a.txt"])
        self.assertEqual(code, 2)
        self.assertTrue(err.getvalue().startswith(cp.PREFIX))


class FixerHooksTests(unittest.TestCase):
    def test_every_fixer_is_a_hook_of_the_real_lint_config(self):
        # A renamed fixer would otherwise fall into SKIP and stop running.
        root = Path(__file__).resolve().parents[3]
        text = (root / cp.LINT_CONFIG).read_text(encoding="utf-8")
        self.assertLessEqual(cp.FIXER_HOOKS, set(cp._HOOK_ID.findall(text)))


if __name__ == "__main__":
    unittest.main()
