"""Stdlib `unittest` tests for `release_tag.py`, with git stubbed: the tag is
created when absent, left alone at the same commit, and refused at another.
Run via `make tools-tests`.
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import release_tag
from move_branch import Refused
from release_tag import write_tag

SHA = "c" * 40
OTHER = "b" * 40
TAG_OBJECT = "e" * 40
REF = "refs/tags/dropset-node-v0.3.0"


def stub_git(*, listed="", push_code=0, ls_code=0, relisted=None):
    """`relisted` is what `ls-remote` answers after the push (a racing run)."""
    calls = []

    def git(*args):
        calls.append(args)
        pushed = any(call[0] == "push" for call in calls)
        shown = relisted if pushed and relisted is not None else listed
        code, out, err = {
            "rev-parse": (0, SHA, ""),
            "ls-remote": (ls_code, shown, "boom" if ls_code else ""),
            "push": (push_code, "", "! [rejected]" if push_code else ""),
        }[args[0]]
        return subprocess.CompletedProcess(args, code, out, err)

    git.calls = calls
    return git


def pushes(git):
    return [call for call in git.calls if call[0] == "push"]


class ReleaseTagTests(unittest.TestCase):
    def test_an_absent_tag_is_created_at_the_commit_under_an_absent_lease(self):
        git = stub_git()
        found = write_tag(git, "x", "0.3.0")
        self.assertEqual(
            (found.tag, found.commit, found.outcome),
            ("dropset-node-v0.3.0", SHA, "created"),
        )
        self.assertEqual(
            pushes(git),
            [
                (
                    "push",
                    "--porcelain",
                    f"--force-with-lease={REF}:",
                    "origin",
                    f"{SHA}:{REF}",
                )
            ],
        )

    def test_a_tag_already_at_the_commit_pushes_nothing(self):
        git = stub_git(listed=f"{SHA}\t{REF}\n")
        self.assertEqual(write_tag(git, "x", "0.3.0").outcome, "already in place")
        self.assertEqual(pushes(git), [])

    def test_a_tag_at_another_commit_is_refused(self):
        git = stub_git(listed=f"{OTHER}\t{REF}\n")
        with self.assertRaisesRegex(Refused, f"already names {OTHER}, not {SHA}"):
            write_tag(git, "x", "0.3.0")
        self.assertEqual(pushes(git), [])

    def test_an_annotated_tag_is_read_through_its_peeled_line(self):
        listed = f"{TAG_OBJECT}\t{REF}\n{SHA}\t{REF}^{{}}\n"
        git = stub_git(listed=listed)
        self.assertEqual(write_tag(git, "x", "0.3.0").outcome, "already in place")

    def test_a_candidate_version_is_refused_before_git(self):
        git = stub_git()
        with self.assertRaisesRegex(Refused, "not MAJOR.MINOR.PATCH"):
            write_tag(git, "x", "0.3.0-rc.1")
        self.assertEqual(git.calls, [])

    def test_an_unreadable_remote_is_refused(self):
        with self.assertRaisesRegex(Refused, "cannot read"):
            write_tag(stub_git(ls_code=128), "x", "0.3.0")

    def test_a_rejected_push_is_refused(self):
        with self.assertRaisesRegex(Refused, "was rejected"):
            write_tag(stub_git(push_code=1), "x", "0.3.0")

    def test_a_race_lost_to_a_run_at_the_same_commit_is_in_place(self):
        git = stub_git(push_code=1, relisted=f"{SHA}\t{REF}\n")
        self.assertEqual(write_tag(git, "x", "0.3.0").outcome, "already in place")

    def test_a_race_lost_to_a_run_at_another_commit_is_refused(self):
        git = stub_git(push_code=1, relisted=f"{OTHER}\t{REF}\n")
        with self.assertRaisesRegex(Refused, f"already names {OTHER}"):
            write_tag(git, "x", "0.3.0")


class MainTests(unittest.TestCase):
    def run_main(self, git):
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary.md"
            argv = ["--commit", "x", "--version", "0.3.0", "--summary", str(summary)]
            with mock.patch("builtins.print"):
                status = release_tag.main(argv, git=git)
            return status, summary.read_text()

    def test_a_created_tag_exits_0_and_reports_it(self):
        status, text = self.run_main(stub_git())
        self.assertEqual(status, 0)
        self.assertIn("| Tag | `dropset-node-v0.3.0` |", text)
        self.assertIn("| Outcome | created |", text)

    def test_a_refusal_exits_1(self):
        status, text = self.run_main(stub_git(listed=f"{OTHER}\t{REF}\n"))
        self.assertEqual(status, 1)
        self.assertIn("| Refused |", text)


if __name__ == "__main__":
    unittest.main()
