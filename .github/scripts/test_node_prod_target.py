"""Stdlib `unittest` tests for `node_prod_target.py`, with git and Docker Hub
stubbed: the rollback's two checks (reachable from main, an image already
published) and the merge path's build decision. Run via `make tools-tests`.
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import node_prod_target
from move_branch import Refused
from node_prod_target import target

SHA = "c" * 40
TIP = "a" * 40
DEPLOY = "parameters:\n  ImageTag: '0.1.2'\n"
DIGEST = "sha256:" + "d" * 64


def stub_git(*, reachable=True, deploy=DEPLOY, tip=TIP):
    calls = []

    def git(*args):
        calls.append(args)
        code, out = {
            "rev-parse": (0, SHA),
            "merge-base": (0 if reachable else 1, ""),
            "show": (0, deploy) if deploy is not None else (128, ""),
            "ls-remote": (0, f"{tip}\trefs/heads/prod" if tip else ""),
        }[args[0]]
        return subprocess.CompletedProcess(args, code, out, "")

    git.calls = calls
    return git


def stub_hub(code, body=""):
    urls = []

    def fetch(url):
        urls.append(url)
        return code, body

    fetch.urls = urls
    return fetch


PUBLISHED = stub_hub(200, f'{{"digest": "{DIGEST}"}}')


class RollbackTests(unittest.TestCase):
    def test_a_commit_main_cannot_reach_is_refused_before_docker_hub(self):
        fetch = stub_hub(200)
        main = "refs/remotes/origin/main"
        with self.assertRaisesRegex(Refused, f"not reachable from `{main}`"):
            target(stub_git(reachable=False), fetch, "x", rollback=True)
        self.assertEqual(fetch.urls, [])

    def test_a_tag_with_no_image_is_refused(self):
        with self.assertRaisesRegex(Refused, "0.1.2, named at .* has no image"):
            target(stub_git(), stub_hub(404), "x", rollback=True)

    def test_a_reachable_commit_with_an_image_is_the_target(self):
        git = stub_git()
        found = target(git, PUBLISHED, "x", rollback=True)
        self.assertEqual((found.commit, found.tag), (SHA, "0.1.2"))
        self.assertFalse(found.build)
        self.assertTrue(found.point)
        self.assertEqual((found.digest, found.prod_tip), (DIGEST, TIP))
        self.assertIn(
            ("merge-base", "--is-ancestor", SHA, "refs/remotes/origin/main"),
            git.calls,
        )
        self.assertIn(("show", f"{SHA}:infra/aws/deploy/node-prod.yml"), git.calls)


class MergeTests(unittest.TestCase):
    def test_an_absent_image_is_a_release_built_then_pointed(self):
        found = target(stub_git(), stub_hub(404), "x", rollback=False)
        self.assertTrue(found.build)
        self.assertTrue(found.point)
        self.assertEqual(found.digest, "")

    def test_a_published_image_is_nothing_to_release(self):
        found = target(stub_git(), PUBLISHED, "x", rollback=False)
        self.assertFalse(found.build)
        self.assertFalse(found.point)
        self.assertEqual(found.digest, DIGEST)

    def test_a_merge_skips_the_ancestry_check(self):
        git = stub_git(reachable=False)
        target(git, PUBLISHED, "x", rollback=False)
        self.assertNotIn("merge-base", [call[0] for call in git.calls])

    def test_an_absent_prod_reads_empty(self):
        found = target(stub_git(tip=None), PUBLISHED, "x", rollback=False)
        self.assertEqual(found.prod_tip, "")


class TagAndHubTests(unittest.TestCase):
    def test_any_other_reply_fails_closed(self):
        with self.assertRaisesRegex(Refused, "HTTP 429"):
            target(stub_git(), stub_hub(429), "x", rollback=False)

    def test_a_present_tag_without_a_digest_is_refused(self):
        with self.assertRaisesRegex(Refused, "digest could not be read"):
            target(stub_git(), stub_hub(200, "{}"), "x", rollback=False)

    def test_a_digest_that_could_inject_an_output_line_is_refused(self):
        body = '{"digest": "sha256:x\\ncommit=evil"}'
        with self.assertRaisesRegex(Refused, "digest could not be read"):
            target(stub_git(), stub_hub(200, body), "x", rollback=False)

    def test_a_tag_off_the_release_shape_is_refused(self):
        git = stub_git(deploy="parameters:\n  ImageTag: 'latest'\n")
        with self.assertRaisesRegex(Refused, "not MAJOR.MINOR.PATCH"):
            target(git, PUBLISHED, "x", rollback=False)

    def test_a_missing_deployment_file_is_refused(self):
        with self.assertRaisesRegex(Refused, "is absent at"):
            target(stub_git(deploy=None), PUBLISHED, "x", rollback=False)

    def test_the_lookup_names_the_tag(self):
        fetch = stub_hub(404)
        target(stub_git(), fetch, "x", rollback=False)
        self.assertEqual(
            fetch.urls,
            ["https://hub.docker.com/v2/repositories/dasmac/dropset-node/tags/0.1.2"],
        )


class MainTests(unittest.TestCase):
    def run_main(self, argv, git, fetch):
        with tempfile.TemporaryDirectory() as tmp:
            out, summary = Path(tmp) / "out", Path(tmp) / "summary.md"
            out.write_text("")
            with mock.patch("builtins.print"):
                status = node_prod_target.main(
                    [*argv, "--output", str(out), "--summary", str(summary)],
                    git=git,
                    fetch=fetch,
                )
            return status, out.read_text(), summary.read_text()

    def test_a_release_writes_every_output(self):
        status, out, text = self.run_main(["--commit", "x"], stub_git(), stub_hub(404))
        self.assertEqual(status, 0)
        self.assertEqual(
            out.splitlines(),
            [
                "build=true",
                f"commit={SHA}",
                "digest=",
                "point=true",
                f"prod_tip={TIP}",
                "tag=0.1.2",
            ],
        )
        self.assertIn("## `prod` target (merge)", text)

    def test_nothing_to_release_is_green_with_a_one_line_summary(self):
        status, out, text = self.run_main(["--commit", "x"], stub_git(), PUBLISHED)
        self.assertEqual(status, 0)
        self.assertIn("point=false", out.splitlines())
        self.assertIn("build=false", out.splitlines())
        self.assertEqual(len(text.strip().splitlines()), 1)
        self.assertIn("Nothing to release", text)

    def test_a_rollback_points_without_building(self):
        argv = ["--commit", "x", "--rollback", "true"]
        status, out, text = self.run_main(argv, stub_git(), PUBLISHED)
        self.assertEqual(status, 0)
        self.assertIn("point=true", out.splitlines())
        self.assertIn("build=false", out.splitlines())
        self.assertIn("## `prod` target (rollback)", text)

    def test_a_refusal_exits_1_and_writes_no_output(self):
        status, out, text = self.run_main(
            ["--commit", "x", "--rollback", "true", "--dry-run"],
            stub_git(reachable=False),
            PUBLISHED,
        )
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertIn("## `prod` target (rollback, dry run)", text)
        self.assertIn("| Refused |", text)


if __name__ == "__main__":
    unittest.main()
