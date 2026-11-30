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

    def test_main_exits_2_on_a_missing_message(self):
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = cp.main(["--message", str(self.msg), "a.txt"])
        self.assertEqual(code, 2)
        self.assertTrue(err.getvalue().startswith(cp.PREFIX))


if __name__ == "__main__":
    unittest.main()
