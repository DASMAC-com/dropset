"""Tests for ``commit_push.py`` — the one-call commit checkpoint.

Each case runs against a real repository with a bare ``origin``. The signer is
``gpg.program = false``, so a signed attempt always fails the way a locked
1Password app does and the unsigned fallback is exercised for real.
"""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import commit_push as cp

#: The attribution trailer, assembled so this file never carries it whole.
TRAILER = "Co-Authored-By: " + "Claude <noreply@" + "anthropic.com>"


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

    def cancel(self, branch, head):
        self.cancels.append((branch, head))
        return "cancelled 0 of 0 active run(s)"

    def run_checkpoint(self, *paths, text="feat: Add a\n", sign=True):
        self.msg.write_text(text, encoding="utf-8")
        return cp.checkpoint(
            self.msg,
            list(paths),
            sign=sign,
            cancel=self.cancel,
            count=lambda base: (0, "resign-branch | 1 unsigned of 1"),
        )

    def test_a_locked_signer_commits_unsigned_with_the_trailer_and_pushes(self):
        line = self.run_checkpoint("a.txt")
        self.assertIn("feat: Add a | unsigned (signed attempt:", line)
        self.assertIn("pushed origin/eng-1 (upstream set)", line)
        self.assertTrue(line.endswith("| 1 unsigned of 1"), line)
        body = self.git("log", "-1", "--format=%B", "origin/eng-1")
        self.assertTrue(body.startswith("feat: Add a\n\n\nskip-checks: true"), body)
        head = self.git("rev-parse", "HEAD").strip()
        self.assertEqual(self.cancels, [("eng-1", head)])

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
        self.assertIn("UNPUSHED", str(caught.exception))
        head = self.git("rev-parse", "HEAD").strip()
        self.assertIn(head[:12], str(caught.exception))
        # Nothing landed, so nothing it superseded is cancelled.
        self.assertEqual(self.cancels, [])

    def write_skill(self, body):
        """A shared ``blk`` source and a skill rendering it with ``body``."""
        shared = self.repo / ".claude" / "shared"
        shared.mkdir(parents=True)
        (shared / "blk.md").write_text("Shared line.\n", encoding="utf-8")
        skill = self.repo / ".claude" / "skills" / "x" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(
            "# x\n\n<!-- render:begin blk -->\n\n"
            f"{body}\n\n<!-- render:end blk -->\n",
            encoding="utf-8",
        )
        return ".claude/skills/x/SKILL.md"

    def test_a_skill_in_sync_with_its_source_commits(self):
        path = self.write_skill("Shared line.")
        line = self.run_checkpoint(path, sign=False)
        self.assertIn("| pushed origin/eng-1", line)

    def test_a_hand_edit_in_a_rendered_region_is_refused_naming_the_source(self):
        path = self.write_skill("Hand-edited line.")
        with self.assertRaises(cp.Stop) as caught:
            self.run_checkpoint(path, sign=False)
        self.assertEqual(caught.exception.code, 2)
        message = str(caught.exception)
        self.assertIn(f"{path} hand-edits a region rendered from", message)
        self.assertIn(".claude/shared/blk.md", message)
        self.assertIn("make render-skills", message)
        self.assertEqual(self.git("rev-list", "--all").strip(), "")

    def test_the_staged_blob_is_judged_not_the_working_tree(self):
        path = self.write_skill("Hand-edited line.")
        self.git("add", path)
        # Fixed on disk but not re-staged: the commit would still carry drift.
        (self.repo / path).write_text(
            "# x\n\n<!-- render:begin blk -->\n\nShared line.\n\n"
            "<!-- render:end blk -->\n",
            encoding="utf-8",
        )
        with self.assertRaises(cp.Stop) as caught:
            self.run_checkpoint(sign=False)
        self.assertIn("hand-edits", str(caught.exception))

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

    def test_main_exits_2_on_a_missing_message(self):
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = cp.main(["--message", str(self.msg), "a.txt"])
        self.assertEqual(code, 2)
        self.assertTrue(err.getvalue().startswith(cp.PREFIX))


if __name__ == "__main__":
    unittest.main()
