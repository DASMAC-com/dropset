"""Stdlib ``unittest`` tests for the shared-temp-root guard."""

import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import lens_preamble
import review_diff
from scratch_path import (
    SCRATCH_DIR,
    SESSION_ENV,
    default_out,
    run,
    scratch_dir,
    session_dir,
    session_key,
    shared_root_refusal,
)


class SharedRootRefusalTests(unittest.TestCase):
    def test_a_file_directly_under_a_shared_root_is_refused(self):
        for out in (
            "/tmp/lens-completeness.md",
            "/private/tmp/review-diff.txt",
            "/var/tmp/brief.md",
            str(Path(tempfile.gettempdir()) / "facts.md"),
        ):
            with self.subTest(out=out):
                reason = shared_root_refusal(out)
                self.assertIsNotNone(reason)
                self.assertIn("session-private", reason)
                # The tool that resolves it, never the bare base path
                # every base-checkout session would share.
                self.assertIn("scratch_path.py dir", reason)
                self.assertNotIn(".claude/scratch/", reason)

    def test_the_task_scratch_is_allowed_and_git_ignored(self):
        """The directory the refusal points at must itself pass the guard,
        and must never be committed."""
        self.assertIsNone(shared_root_refusal(".claude/scratch/review-diff.txt"))
        root = Path(__file__).resolve().parents[3]
        ignored = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".claude/scratch/", ignored)

    def test_a_session_keyed_subdirectory_is_allowed(self):
        for out in ("/tmp/eng-123/review-diff.txt", "/private/tmp/s/x/brief.md"):
            with self.subTest(out=out):
                self.assertIsNone(shared_root_refusal(out))

    def test_a_path_outside_any_temp_root_is_allowed(self):
        self.assertIsNone(shared_root_refusal("/Users/someone/scratch/brief.md"))


class ScratchDirTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_it_is_under_the_checkouts_top_level_from_any_subdirectory(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        sub = self.root / "a" / "b"
        sub.mkdir(parents=True)
        path = scratch_dir(sub)
        self.assertEqual(path, self.root / SCRATCH_DIR)
        self.assertTrue(path.is_dir())
        # Owner-only: a sibling user must not read a session's review files.
        self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_outside_a_git_tree_it_is_under_the_given_directory(self):
        self.assertEqual(
            default_out("spec.md", self.root), self.root / SCRATCH_DIR / "spec.md"
        )

    def git(self, *args, cwd):
        # Signing off, so a host's global `commit.gpgsign` never reaches a
        # locked signer from this throwaway repo.
        no_sign = ("-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false")
        subprocess.run(
            ["git", *no_sign, *args], cwd=cwd, check=True, capture_output=True
        )

    def base_and_worktree(self) -> tuple[Path, Path]:
        base = self.root / "base"
        self.git("init", "-q", str(base), cwd=self.root)
        self.git(
            "-c", "user.name=T", "-c", "user.email=t@example.com",
            # A developer's global signer would sign, or hang, this commit.
            "-c", "commit.gpgsign=false",
            "commit", "-q", "--allow-empty", "-m", "root",
            cwd=base,
        )  # fmt: skip
        self.git("worktree", "add", "-q", str(self.root / "wt"), cwd=base)
        return base, self.root / "wt"

    def test_a_base_checkout_with_no_key_gets_no_default_and_a_worktree_does(self):
        # Concurrent sessions share a base checkout, so one default file there
        # would be each other's to overwrite.
        base, wt = self.base_and_worktree()
        with mock.patch.dict(os.environ, {SESSION_ENV: ""}):
            with self.assertRaisesRegex(ValueError, "base checkout"):
                default_out("brief.md", base)
            self.assertEqual(default_out("brief.md", wt), wt / SCRATCH_DIR / "brief.md")

    def test_two_base_sessions_get_two_directories(self):
        # A stale shared `/tmp/review-diff.txt` once cost a review pass: the
        # key is per session, so neither reads the other's file.
        base, _wt = self.base_and_worktree()
        one = session_dir(base, environ={SESSION_ENV: "sid-one"})
        two = session_dir(base, environ={SESSION_ENV: "sid-two"})
        self.assertEqual(one, base / SCRATCH_DIR / "sid-one")
        self.assertEqual(two, base / SCRATCH_DIR / "sid-two")
        self.assertTrue(one.is_dir() and two.is_dir())
        self.assertEqual(one.stat().st_mode & 0o077, 0)

    def test_a_reopened_base_session_gets_its_directory_back(self):
        # A reopen resumes under the same id, so its files are still there.
        base, _wt = self.base_and_worktree()
        env = {SESSION_ENV: "sid-park"}
        (session_dir(base, environ=env) / "ops.json").write_text("[]")
        self.assertTrue((session_dir(base, environ=env) / "ops.json").is_file())

    def test_the_flag_overrides_the_environment(self):
        base, _wt = self.base_and_worktree()
        path = session_dir(base, "named", {SESSION_ENV: "sid-env"})
        self.assertEqual(path, base / SCRATCH_DIR / "named")

    def test_a_worktree_ignores_the_key(self):
        _base, wt = self.base_and_worktree()
        path = session_dir(wt, "named", {SESSION_ENV: "sid-env"})
        self.assertEqual(path, wt / SCRATCH_DIR)

    def test_a_file_or_link_of_the_keys_name_is_refused(self):
        # A link aims the session past the purge; a file makes mkdir raise.
        base, _wt = self.base_and_worktree()
        root = scratch_dir(base)
        (root / "brief.md").write_text("x")
        (root / "linked").symlink_to(self.root)
        for key in ("brief.md", "linked"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "not a dir"):
                session_dir(base, key, {})

    def test_a_key_that_is_not_one_segment_is_refused(self):
        for bad in ("../up", "a/b", "..", "."):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                session_key(bad)

    def test_the_cli_prints_the_directory_or_refuses(self):
        base, _wt = self.base_and_worktree()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out):
            rc = run(["dir", "--cwd", str(base)], {SESSION_ENV: "sid-cli"})
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), str(base / SCRATCH_DIR / "sid-cli"))
        with redirect_stderr(err):
            rc = run(["dir", "--cwd", str(base)], {SESSION_ENV: ""})
        self.assertEqual(rc, 2)
        self.assertIn("--session", err.getvalue())

    def test_the_default_is_never_refused_as_a_shared_root(self):
        self.assertIsNone(shared_root_refusal(default_out("brief.md", self.root)))

    def test_the_scratch_directory_is_git_ignored(self):
        repo = Path(__file__).resolve().parents[3]
        if not (repo / ".gitignore").is_file():  # pragma: no cover
            self.skipTest(".gitignore not present")
        done = subprocess.run(
            ["git", "check-ignore", "-q", str(SCRATCH_DIR / "review-diff.txt")],
            cwd=repo,
            check=False,
        )
        self.assertEqual(done.returncode, 0)


class ToolWiringTests(unittest.TestCase):
    """Both writers refuse before writing anything."""

    def test_lens_preamble_refuses_a_shared_root_out(self):
        with self.assertRaises(lens_preamble.LensPreambleError):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                lens_preamble.run(
                    ["lens_preamble.py", "--out", "/tmp/brief.md", "--no-facts"]
                )

    def test_review_diff_refuses_a_shared_root_out(self):
        with self.assertRaises(review_diff.ReviewDiffError):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                review_diff.run(
                    ["review_diff.py", "--out", "/tmp/review-diff.txt", "--no-fetch"]
                )


if __name__ == "__main__":
    unittest.main()
