# cspell:word mktree
# cspell:word NOSYSTEM
"""Stdlib `unittest` tests for `move_branch.py`, against real git repos.

Each test builds a bare `origin` and a working clone in a temp dir, so the
pushes, the fast-forward check and the force-with-lease are git's own and not
a stub's. The user's and the system's git config are masked, so a signing or
hook setting on the host cannot leak in. Run via `make tools-tests`.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import move_branch
from move_branch import Git, Refused, move

BRANCH = "prod"
ALLOWED = {BRANCH}
MAIN = "refs/remotes/origin/main"


class Repo:
    """A bare origin plus a clone of it, with helpers to commit and read."""

    def __init__(self, root: Path):
        self.origin = root / "origin.git"
        self.work = root / "work"
        subprocess.run(
            ["git", "init", "--quiet", "--bare", "-b", "main", str(self.origin)],
            check=True,
        )
        subprocess.run(
            ["git", "clone", "--quiet", str(self.origin), str(self.work)],
            check=True,
            capture_output=True,
        )
        self.git = Git(self.work)

    def run(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=self.work,
            input="",
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    def commit(self, message: str, parent: str | None = None) -> str:
        """A commit on `parent` (a root commit if none), moving no branch.

        Every commit shares the empty tree; the messages keep them distinct.
        """
        tree = self.run("mktree")
        args = ["commit-tree", tree, "-m", message]
        if parent is not None:
            args += ["-p", parent]
        return self.run(*args)

    def push(self, sha: str, branch: str) -> None:
        self.run("push", "--quiet", "--force", "origin", f"{sha}:refs/heads/{branch}")

    def tip(self, branch: str) -> str | None:
        out = self.run("ls-remote", "--heads", "origin", f"refs/heads/{branch}")
        return out.split("\t")[0] if out else None


class MoveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        empty = root / "empty.gitconfig"
        empty.write_text("")
        env = mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": str(empty),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "probe",
                "GIT_AUTHOR_EMAIL": "probe@example.invalid",
                "GIT_COMMITTER_NAME": "probe",
                "GIT_COMMITTER_EMAIL": "probe@example.invalid",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.repo = Repo(root)
        self.base = self.repo.commit("base")
        self.repo.push(self.base, "main")
        self.repo.run("fetch", "--quiet", "origin")

    def test_a_missing_branch_is_created(self):
        result = move(self.repo.git, BRANCH, self.base, allowed=ALLOWED)
        self.assertEqual(result.outcome, "created")
        self.assertIsNone(result.old)
        self.assertEqual(self.repo.tip(BRANCH), self.base)

    def test_a_fast_forward_move(self):
        self.repo.push(self.base, BRANCH)
        child = self.repo.commit("child", parent=self.base)
        result = move(self.repo.git, BRANCH, child, allowed=ALLOWED)
        self.assertEqual((result.old, result.new), (self.base, child))
        self.assertFalse(result.forced)
        self.assertEqual(result.outcome, "fast-forwarded")
        self.assertEqual(self.repo.tip(BRANCH), child)

    def test_a_revision_name_resolves_to_its_commit(self):
        result = move(self.repo.git, BRANCH, "origin/main", allowed=ALLOWED)
        self.assertEqual(result.new, self.base)

    def test_a_move_to_the_current_tip_is_refused(self):
        self.repo.push(self.base, BRANCH)
        with self.assertRaisesRegex(Refused, "is already at"):
            move(self.repo.git, BRANCH, self.base, allowed=ALLOWED)

    def test_a_move_to_a_commit_the_branch_is_past_is_refused(self):
        child = self.repo.commit("child", parent=self.base)
        self.repo.push(child, BRANCH)
        with self.assertRaisesRegex(Refused, "is already past"):
            move(self.repo.git, BRANCH, self.base, allowed=ALLOWED)
        self.assertEqual(self.repo.tip(BRANCH), child)

    def test_a_commit_main_cannot_reach_is_refused(self):
        side = self.repo.commit("side", parent=self.base)
        with self.assertRaisesRegex(Refused, f"not reachable from `{MAIN}`"):
            move(self.repo.git, BRANCH, side, allowed=ALLOWED, reachable_from=MAIN)
        self.assertIsNone(self.repo.tip(BRANCH))

    def test_a_tag_named_like_main_does_not_widen_the_check(self):
        # A tag `origin/main` would shadow the short name, not the full ref.
        side = self.repo.commit("side", parent=self.base)
        self.repo.run("tag", "origin/main", side)
        with self.assertRaisesRegex(Refused, "not reachable"):
            move(self.repo.git, BRANCH, side, allowed=ALLOWED, reachable_from=MAIN)

    def test_a_commit_main_reaches_moves(self):
        result = move(
            self.repo.git, BRANCH, self.base, allowed=ALLOWED, reachable_from=MAIN
        )
        self.assertEqual(result.outcome, "created")

    def test_a_merge_approved_after_a_rollback_is_refused(self):
        # The merge run read `child` before its wait; a rollback then moved
        # `prod` back to `base`. Fast-forwarding to `child` would undo it.
        child = self.repo.commit("child", parent=self.base)
        self.repo.push(self.base, BRANCH)
        with self.assertRaisesRegex(Refused, "moved since the run read it"):
            move(self.repo.git, BRANCH, child, allowed=ALLOWED, lease=child)
        self.assertEqual(self.repo.tip(BRANCH), self.base)

    def test_a_newer_merge_approved_after_an_older_one_fast_forwards(self):
        # Two merge runs both read `base`; the older one moved `prod` first.
        older = self.repo.commit("older", parent=self.base)
        newer = self.repo.commit("newer", parent=older)
        self.repo.push(older, BRANCH)
        result = move(self.repo.git, BRANCH, newer, allowed=ALLOWED, lease=self.base)
        self.assertEqual(result.outcome, "fast-forwarded")
        self.assertEqual(self.repo.tip(BRANCH), newer)

    def test_an_older_merge_approved_after_a_newer_one_is_refused(self):
        older = self.repo.commit("older", parent=self.base)
        newer = self.repo.commit("newer", parent=older)
        self.repo.push(newer, BRANCH)
        with self.assertRaisesRegex(Refused, "is already past"):
            move(self.repo.git, BRANCH, older, allowed=ALLOWED, lease=self.base)
        self.assertEqual(self.repo.tip(BRANCH), newer)

    def test_a_forced_move_refuses_a_branch_that_moved_forward(self):
        child = self.repo.commit("child", parent=self.base)
        self.repo.push(child, BRANCH)
        with self.assertRaisesRegex(Refused, "moved since the run read it"):
            move(
                self.repo.git,
                BRANCH,
                self.base,
                allowed=ALLOWED,
                force=True,
                lease=self.base,
            )

    def test_an_empty_lease_creates_an_absent_branch(self):
        result = move(self.repo.git, BRANCH, self.base, allowed=ALLOWED, lease="")
        self.assertEqual(result.outcome, "created")
        self.assertEqual(self.repo.tip(BRANCH), self.base)

    def test_a_forced_move_with_a_stale_lease_is_refused(self):
        # The run read `side` before its approval wait; `prod` moved since.
        side = self.repo.commit("side", parent=self.base)
        later = self.repo.commit("later", parent=side)
        self.repo.push(later, BRANCH)
        with self.assertRaisesRegex(Refused, "moved since the run read it"):
            move(
                self.repo.git,
                BRANCH,
                self.base,
                allowed=ALLOWED,
                force=True,
                lease=side,
            )
        self.assertEqual(self.repo.tip(BRANCH), later)

    def test_a_forced_move_with_a_current_lease_moves(self):
        child = self.repo.commit("child", parent=self.base)
        self.repo.push(child, BRANCH)
        result = move(
            self.repo.git, BRANCH, self.base, allowed=ALLOWED, force=True, lease=child
        )
        self.assertEqual((result.outcome, result.old), ("force-moved", child))
        self.assertEqual(self.repo.tip(BRANCH), self.base)

    def test_an_empty_lease_refuses_a_branch_that_appeared(self):
        self.repo.push(self.base, BRANCH)
        child = self.repo.commit("child", parent=self.base)
        with self.assertRaisesRegex(Refused, "it was absent"):
            move(self.repo.git, BRANCH, child, allowed=ALLOWED, force=True, lease="")

    def test_a_non_fast_forward_without_force_is_refused(self):
        side = self.repo.commit("side", parent=self.base)
        self.repo.push(side, BRANCH)
        other = self.repo.commit("other", parent=self.base)
        with self.assertRaisesRegex(Refused, "needs the force input") as ctx:
            move(self.repo.git, BRANCH, other, allowed=ALLOWED)
        self.assertEqual(ctx.exception.state, {"new": other, "old": side})
        self.assertEqual(self.repo.tip(BRANCH), side)

    def test_a_forced_move_at_the_lease_is_made(self):
        side = self.repo.commit("side", parent=self.base)
        self.repo.push(side, BRANCH)
        result = move(
            self.repo.git, BRANCH, self.base, allowed=ALLOWED, force=True, lease=side
        )
        self.assertEqual(result.outcome, "force-moved")
        self.assertEqual(self.repo.tip(BRANCH), self.base)

    def test_a_forced_move_off_the_lease_is_refused(self):
        side = self.repo.commit("side", parent=self.base)
        self.repo.push(side, BRANCH)
        moved = self.repo.commit("moved", parent=side)
        self.repo.push(moved, BRANCH)
        with self.assertRaisesRegex(Refused, "moved since the run read it"):
            move(
                self.repo.git,
                BRANCH,
                self.base,
                allowed=ALLOWED,
                force=True,
                lease=side,
            )
        self.assertEqual(self.repo.tip(BRANCH), moved)

    def test_a_lease_on_an_absent_branch_is_refused(self):
        with self.assertRaisesRegex(Refused, "moved since"):
            move(self.repo.git, BRANCH, self.base, allowed=ALLOWED, lease=self.base)
        self.assertIsNone(self.repo.tip(BRANCH))

    def test_an_empty_lease_creates_an_absent_branch(self):
        result = move(self.repo.git, BRANCH, self.base, allowed=ALLOWED, lease="")
        self.assertEqual(result.outcome, "created")

    def test_a_forced_move(self):
        side = self.repo.commit("side", parent=self.base)
        self.repo.push(side, BRANCH)
        other = self.repo.commit("other", parent=self.base)
        result = move(self.repo.git, BRANCH, other, allowed=ALLOWED, force=True)
        self.assertTrue(result.forced)
        self.assertEqual((result.old, result.outcome), (side, "force-moved"))
        self.assertEqual(self.repo.tip(BRANCH), other)

    def test_a_forced_move_is_refused_when_the_branch_moved(self):
        side = self.repo.commit("side", parent=self.base)
        self.repo.push(side, BRANCH)
        other = self.repo.commit("other", parent=self.base)
        interloper = self.repo.commit("interloper", parent=self.base)
        real = self.repo.git

        def racing_git(*args):
            # Another writer moves the branch between the read and the push.
            if args[0] == "push":
                self.repo.push(interloper, BRANCH)
            return real(*args)

        with self.assertRaisesRegex(Refused, "push .* was rejected"):
            move(racing_git, BRANCH, other, allowed=ALLOWED, force=True)
        self.assertEqual(self.repo.tip(BRANCH), interloper)

    def test_creating_is_refused_when_the_branch_appeared(self):
        real = self.repo.git

        def racing_git(*args):
            if args[0] == "push":
                self.repo.push(self.base, BRANCH)
            return real(*args)

        child = self.repo.commit("child", parent=self.base)
        with self.assertRaises(Refused):
            move(racing_git, BRANCH, child, allowed=ALLOWED)
        self.assertEqual(self.repo.tip(BRANCH), self.base)

    def test_the_summary_of_a_creation_names_no_old_tip(self):
        argv = ["--branch", BRANCH, "--commit", self.base, "--allowed", BRANCH]
        status, text = run_main(argv, git=self.repo.git)
        self.assertEqual(status, 0)
        self.assertIn("| Old tip | (none: the branch did not exist) |", text)
        self.assertIn(f"| New tip | `{self.base}` |", text)
        self.assertIn("| Outcome | created |", text)

    def test_the_summary_of_a_refused_forced_move_shows_the_request(self):
        side = self.repo.commit("side", parent=self.base)
        self.repo.push(side, BRANCH)
        other = self.repo.commit("other", parent=self.base)
        interloper = self.repo.commit("interloper", parent=self.base)
        real = self.repo.git

        def racing_git(*args):
            if args[0] == "push":
                self.repo.push(interloper, BRANCH)
            return real(*args)

        argv = ["--branch", BRANCH, "--commit", other, "--allowed", BRANCH]
        status, text = run_main([*argv, "--force", "true"], git=racing_git)
        self.assertEqual(status, 1)
        self.assertIn(f"| Old tip | `{side}` |", text)
        self.assertIn("| New tip | (unchanged) |", text)
        self.assertIn("| Forced | requested; no move was made |", text)
        self.assertIn("was rejected", text)

    def test_an_unknown_commit_is_refused(self):
        with self.assertRaisesRegex(Refused, "does not name a commit"):
            move(self.repo.git, BRANCH, "no-such-rev", allowed=ALLOWED)
        self.assertIsNone(self.repo.tip(BRANCH))


class BranchNameTests(unittest.TestCase):
    def no_git(self, *args):
        self.fail(f"git ran for a refused branch: {args}")

    def test_main_is_refused_even_when_listed(self):
        with self.assertRaisesRegex(Refused, "never moved"):
            move(self.no_git, "main", "HEAD", allowed={"main", BRANCH})

    def test_a_branch_off_the_allow_list_is_refused(self):
        with self.assertRaisesRegex(Refused, "not on the allow-list"):
            move(self.no_git, "staging", "HEAD", allowed=ALLOWED)

    def test_the_allow_list_parses_spaces_and_commas(self):
        self.assertEqual(move_branch.parse_allowed(" a, b  c,"), {"a", "b", "c"})


def run_main(argv, git):
    """Run `main` with a summary file; return the exit status and the summary."""
    with tempfile.TemporaryDirectory() as tmp:
        summary = Path(tmp) / "summary.md"
        with mock.patch("builtins.print"):
            status = move_branch.main([*argv, "--summary", str(summary)], git=git)
        return status, summary.read_text()


class MainTests(unittest.TestCase):
    run_main = staticmethod(run_main)

    def test_a_refusal_exits_1_and_reports_why(self):
        status, text = self.run_main(
            ["--branch", "main", "--commit", "HEAD", "--allowed", BRANCH],
            git=lambda *a: self.fail("git ran"),
        )
        self.assertEqual(status, 1)
        self.assertIn("| Outcome | refused: `main` is never moved here |", text)
        self.assertIn("| Old tip | (not read) |", text)

    def test_a_move_reports_both_tips_and_the_force_flag(self):
        replies = {
            "rev-parse": (0, "b" * 40),
            "ls-remote": (0, f"{'a' * 40}\trefs/heads/{BRANCH}"),
            "cat-file": (0, ""),
            "merge-base": (1, ""),
            "push": (0, ""),
        }

        def git(*args):
            code, out = replies[args[0]]
            return subprocess.CompletedProcess(args, code, out, "")

        status, text = self.run_main(
            [
                "--branch",
                BRANCH,
                "--commit",
                "x",
                "--allowed",
                BRANCH,
                "--force",
                "true",
            ],
            git=git,
        )
        self.assertEqual(status, 0)
        self.assertIn(f"| Old tip | `{'a' * 40}` |", text)
        self.assertIn(f"| New tip | `{'b' * 40}` |", text)
        self.assertIn("| Forced | yes |", text)
        self.assertIn("| Outcome | force-moved |", text)


if __name__ == "__main__":
    unittest.main()
