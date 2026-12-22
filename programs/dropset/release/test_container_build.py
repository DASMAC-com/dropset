"""Tests for container_build: the commit refusal, the export, the env scrub.

Git runs for real in a scratch repository; Docker never runs.
"""

import argparse
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import container_build as cb  # noqa: E402

# docker_argv's arguments: image, export dir, sha, owner, container name.
ARGV = ("sha256:feed", Path("/x/export"), "abc", "1:1", "dropset-mainnet-build-1")

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [*GIT, *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


class Repo(unittest.TestCase):
    """A repository whose `main` holds one commit and `side` one more."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "Cargo.lock").write_text("committed\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "on main")
        self.main = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-q", "-b", "side")
        (self.repo / "side.txt").write_text("side\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "off main")
        self.side = git(self.repo, "rev-parse", "HEAD")

    def tearDown(self):
        self.tmp.cleanup()


class ResolveCommit(Repo):
    def test_a_commit_on_main_resolves_to_its_sha(self):
        self.assertEqual(cb.resolve_commit(self.repo, self.main[:8], "main"), self.main)

    def test_refuses_a_commit_off_main(self):
        with self.assertRaisesRegex(cb.BuildError, "not on main's history"):
            cb.resolve_commit(self.repo, self.side, "main")

    def test_refuses_a_commit_not_in_the_repository(self):
        with self.assertRaisesRegex(cb.BuildError, "not in the local repository"):
            cb.resolve_commit(self.repo, "0" * 40, "main")

    def test_refuses_no_commit(self):
        with self.assertRaisesRegex(cb.BuildError, "no commit named"):
            cb.resolve_commit(self.repo, "", "main")

    def test_refuses_an_option_for_a_commit(self):
        with self.assertRaisesRegex(cb.BuildError, "is an option"):
            cb.resolve_commit(self.repo, "--all", "main")

    def test_refuses_when_main_ref_cannot_be_read(self):
        with self.assertRaisesRegex(cb.BuildError, "cannot check"):
            cb.resolve_commit(self.repo, self.main, "origin/no-such-ref")


class Export(Repo):
    def test_exports_the_commit_not_the_working_tree(self):
        # A dirty tree: a tracked edit, an untracked file, another branch out.
        (self.repo / "Cargo.lock").write_text("edited\n")
        (self.repo / "untracked.rs").write_text("x\n")
        dest = self.root / "export"
        cb.claim(dest)
        cb.export(self.repo, self.main, dest)
        self.assertEqual((dest / "Cargo.lock").read_text(), "committed\n")
        self.assertFalse((dest / "untracked.rs").exists())
        self.assertFalse((dest / "side.txt").exists())
        self.assertFalse((dest / ".git").exists())

    def test_refuses_an_occupied_path_and_leaves_it(self):
        dest = self.root / "export"
        dest.mkdir()
        (dest / "keep").write_text("someone else's\n")
        with self.assertRaisesRegex(cb.BuildError, str(dest)):
            cb.claim(dest)
        self.assertEqual((dest / "keep").read_text(), "someone else's\n")

    def test_refuses_a_dangling_symlink_and_leaves_it(self):
        dest = self.root / "export"
        dest.symlink_to(self.root / "elsewhere")
        with self.assertRaisesRegex(cb.BuildError, "already exists"):
            cb.claim(dest)
        self.assertTrue(dest.is_symlink())
        self.assertFalse((self.root / "elsewhere").exists())

    def test_a_failed_archive_is_a_refusal(self):
        dest = self.root / "export"
        cb.claim(dest)
        with self.assertRaisesRegex(cb.BuildError, "git archive"):
            cb.export(self.repo, "0" * 40, dest)

    def args(self, dest: Path) -> argparse.Namespace:
        return cb.parse_args(
            [
                "--commit",
                self.main,
                "--image",
                "img",
                "--repo",
                str(self.repo),
                "--main-ref",
                "main",
                "--export-dir",
                str(dest),
                "--out",
                str(self.root / "out"),
            ]
        )

    def test_build_never_deletes_an_occupied_export_path(self):
        dest = self.root / "export"
        dest.mkdir()
        with mock.patch.object(cb, "image_id", return_value="sha256:feed"):
            with self.assertRaises(cb.BuildError):
                cb.build(self.args(dest))
        self.assertTrue(dest.is_dir())

    def test_build_deletes_its_own_export_after_a_failed_run(self):
        dest = self.root / "export"
        real_run = subprocess.run

        def run(cmd, **kw):
            if cmd[0] == "docker":
                return subprocess.CompletedProcess(cmd, 7)
            return real_run(cmd, **kw)

        with mock.patch.object(cb, "image_id", return_value="sha256:feed"):
            with self.assertRaisesRegex(cb.BuildError, "exit 7"):
                cb.build(self.args(dest), run)
        self.assertFalse(dest.exists())

    def test_build_copies_the_outputs_and_cleans_up(self):
        dest = self.root / "export"
        real_run = subprocess.run
        docker = []

        def run(cmd, **kw):
            if cmd[0] != "docker":
                return real_run(cmd, **kw)
            docker.append(cmd)
            if cmd[1] == "run":
                # Stand in for the in-container build: the export holds the
                # committed tree, and the build leaves its three outputs.
                self.assertTrue((dest / "Cargo.lock").is_file())
                deploy = dest / "target" / "deploy"
                deploy.mkdir(parents=True)
                for name in cb.OUTPUTS:
                    (deploy / name).write_text(name)
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch.object(cb, "image_id", return_value="sha256:feed"):
            cb.build(self.args(dest), run)
        out = self.root / "out"
        for name in cb.OUTPUTS:
            self.assertEqual((out / name).read_text(), name)
        self.assertFalse(dest.exists())
        # The run's container is force-removed by name afterwards.
        name = docker[0][docker[0].index("--name") + 1]
        self.assertEqual(docker[-1], ["docker", "rm", "--force", name])


class EnvScrub(unittest.TestCase):
    # The cargo pool's per-checkout key: set, it changes the program's bytes.
    POOLED = "RUSTC_WORKSPACE_WRAPPER"

    def test_no_shell_variable_reaches_the_build(self):
        with mock.patch.dict(os.environ, {self.POOLED: "/pool/wrapper"}):
            argv = cb.docker_argv(*ARGV)
        image_at = argv.index("sha256:feed")
        # No docker flag forwards an environment into the container.
        for flag in ("-e", "--env", "--env-file"):
            self.assertNotIn(flag, argv[:image_at])
        # Inside, `env -i` clears everything, then sets exactly CONTAINER_ENV.
        self.assertEqual(argv[image_at + 1 : image_at + 3], ["env", "-i"])
        rest = argv[image_at + 3 :]
        assignments = rest[: rest.index("sh")]
        build_env = dict(a.split("=", 1) for a in assignments)
        self.assertEqual(build_env, cb.CONTAINER_ENV)
        self.assertNotIn(self.POOLED, build_env)
        self.assertFalse(any("/pool/wrapper" in a for a in argv))

    def test_runs_as_x86_64_with_the_export_at_the_fixed_path(self):
        argv = cb.docker_argv(*ARGV)
        self.assertEqual(argv[argv.index("--platform") + 1], "linux/amd64")
        self.assertIn(f"/x/export:{cb.MOUNT}", argv)

    def test_hands_commit_image_and_owner_to_the_script_in_order(self):
        argv = cb.docker_argv(*ARGV)
        script_at = argv.index("-c") + 1
        self.assertEqual(argv[script_at], cb.IN_CONTAINER)
        # `sh -c SCRIPT sh A B C` binds $0=sh, $1=A, $2=B, $3=C.
        self.assertEqual(argv[script_at + 1 :], ["sh", "abc", "sha256:feed", "1:1"])
        self.assertIn('COMMIT="$1" IMAGE="$2"', cb.IN_CONTAINER)
        self.assertIn('chown -R "$3"', cb.IN_CONTAINER)


class ImageId(unittest.TestCase):
    def test_refuses_without_docker(self):
        def run(*_a, **_k):
            raise FileNotFoundError("docker")

        with self.assertRaisesRegex(cb.BuildError, "Docker is not installed"):
            cb.image_id("img", run)

    def test_refuses_a_missing_image_and_names_the_target(self):
        def run(cmd, **_k):
            return subprocess.CompletedProcess(cmd, 1, "", "No such image: img")

        with self.assertRaisesRegex(cb.BuildError, "make program-image"):
            cb.image_id("img", run)


class CopyOut(unittest.TestCase):
    def test_refuses_a_build_that_left_no_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            deploy = Path(tmp) / "export" / "target" / "deploy"
            deploy.mkdir(parents=True)
            (deploy / cb.ARTIFACT).write_bytes(b"elf")
            with self.assertRaisesRegex(cb.BuildError, "provenance"):
                cb.copy_out(Path(tmp) / "export", Path(tmp) / "out")

    def test_refuses_a_symlinked_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            host_file = Path(tmp) / "host-secret"
            host_file.write_text("secret\n")
            deploy = Path(tmp) / "export" / "target" / "deploy"
            deploy.mkdir(parents=True)
            for name in cb.OUTPUTS[:2]:
                (deploy / name).write_text(name)
            (deploy / cb.OUTPUTS[2]).symlink_to(host_file)
            with self.assertRaisesRegex(cb.BuildError, "symlink"):
                cb.copy_out(Path(tmp) / "export", Path(tmp) / "out")
            self.assertFalse((Path(tmp) / "out").exists())


if __name__ == "__main__":
    unittest.main()
