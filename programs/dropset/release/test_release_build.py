"""Tests for release_build: the release file's shape, the pull, the hash check.

Docker never runs; ``container_build.build`` is stood in for.
"""

import argparse
import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Bare imports: `make tools-tests` discovers from this directory, which
# puts it on sys.path, as running a script from it does.
import container_build as cb
import release_build as rb

ELF = b"\x7fELF built bytes"
IMAGE = "dasmac/dropset-program-build@sha256:" + "a" * 64
GOOD = {
    "version": "1.1.0",
    "commit": "c" * 40,
    "image": IMAGE,
    "sha256": hashlib.sha256(ELF).hexdigest(),
}


def toml(values: dict[str, str]) -> str:
    return "".join(f'{key} = "{value}"\n' for key, value in values.items())


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.release = self.root / "release.toml"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, values: dict[str, str]) -> Path:
        self.release.write_text(toml(values))
        return self.release


class ReadRelease(Tmp):
    def test_reads_the_four_keys(self):
        self.assertEqual(rb.read_release(self.write(GOOD)), GOOD)

    def test_the_committed_file_parses_when_present(self):
        if rb.RELEASE_FILE.exists():
            rb.read_release(rb.RELEASE_FILE)

    def test_refuses_a_missing_file(self):
        with self.assertRaisesRegex(cb.BuildError, "no release file"):
            rb.read_release(self.release)

    def test_refuses_a_missing_and_an_unknown_key(self):
        values = {k: v for k, v in GOOD.items() if k != "sha256"} | {"tag": "x"}
        with self.assertRaisesRegex(cb.BuildError, "missing: sha256; unknown: tag"):
            rb.read_release(self.write(values))

    def test_refuses_an_image_not_pinned_by_digest_in_the_release_repo(self):
        for image in (
            "dasmac/dropset-program-build:latest",
            "dasmac/dropset-program-build:v1@sha256:" + "a" * 64,
            "dasmac/dropset-program-build@sha256:" + "a" * 63,
            "ghcr.io/someone/dropset-program-build@sha256:" + "a" * 64,
        ):
            with self.subTest(image=image):
                with self.assertRaisesRegex(cb.BuildError, "image"):
                    rb.read_release(self.write(GOOD | {"image": image}))

    def test_refuses_a_short_commit_and_an_uppercase_hash(self):
        for key, value in (("commit", "c" * 12), ("sha256", "A" * 64)):
            with self.subTest(key=key):
                with self.assertRaisesRegex(cb.BuildError, key):
                    rb.read_release(self.write(GOOD | {key: value}))

    def test_refuses_a_value_that_is_not_a_string(self):
        self.release.write_text(toml(GOOD).replace('"1.1.0"', "1"))
        with self.assertRaisesRegex(cb.BuildError, "version = 1 is not"):
            rb.read_release(self.release)

    def test_refuses_invalid_toml(self):
        self.release.write_text("version = \n")
        with self.assertRaisesRegex(cb.BuildError, "not valid TOML"):
            rb.read_release(self.release)


class Build(Tmp):
    def args(self) -> argparse.Namespace:
        return rb.parse_args(
            [
                "--release",
                str(self.release),
                "build",
                "--out",
                str(self.root / "out"),
                "--main-ref",
                "main",
            ]
        )

    def run_build(self, values: dict[str, str]):
        """Build with Docker and the container build stood in for."""
        self.write(values)
        docker, built = [], []

        def run(cmd, **_kw):
            docker.append(cmd)
            return subprocess.CompletedProcess(cmd, 0)

        def container(ns, _run):
            built.append(ns)
            ns.out.mkdir(parents=True, exist_ok=True)
            (ns.out / cb.ARTIFACT).write_bytes(ELF)

        with mock.patch.object(cb, "build", side_effect=container):
            result = rb.build(self.args(), run)
        return result, docker, built

    def test_pulls_by_digest_then_builds_the_named_commit_in_it(self):
        got, docker, built = self.run_build(GOOD)
        self.assertEqual(got, GOOD["sha256"])
        self.assertEqual(docker, [["docker", "pull", "--platform", cb.PLATFORM, IMAGE]])
        self.assertEqual((built[0].commit, built[0].image), (GOOD["commit"], IMAGE))

    def test_refuses_a_hash_that_differs_and_keeps_the_artifact(self):
        wrong = GOOD | {"sha256": "0" * 64}
        with self.assertRaisesRegex(cb.BuildError, "is not the release file's 0{64}"):
            self.run_build(wrong)
        self.assertEqual((self.root / "out" / cb.ARTIFACT).read_bytes(), ELF)

    def test_a_failed_pull_refuses_before_any_build(self):
        self.write(GOOD)

        def run(cmd, **_kw):
            return subprocess.CompletedProcess(cmd, 1)

        with mock.patch.object(cb, "build") as container:
            with self.assertRaisesRegex(cb.BuildError, "cannot pull"):
                rb.build(self.args(), run)
        container.assert_not_called()

    def test_refuses_without_docker(self):
        def run(*_a, **_k):
            raise FileNotFoundError("docker")

        with self.assertRaisesRegex(cb.BuildError, "Docker is not installed"):
            rb.pull(IMAGE, run)


class Main(Tmp):
    def test_field_prints_one_checked_value(self):
        self.write(GOOD)
        with mock.patch("builtins.print") as out:
            status = rb.main(["--release", str(self.release), "field", "version"])
        self.assertEqual(status, 0)
        out.assert_called_once_with("1.1.0")

    def test_a_refusal_exits_1_and_prints_nothing_to_stdout(self):
        # The exit status fails `make program-mainnet` and the artifact
        # target's `field version` substitution, so no tag is built.
        for command in (["field", "version"], ["build"]):
            with self.subTest(command=command):
                with mock.patch("builtins.print") as out:
                    status = rb.main(["--release", str(self.release), *command])
                self.assertEqual(status, 1)
                self.assertNotIn(mock.call("1.1.0"), out.call_args_list)
                (message,), kwargs = out.call_args
                self.assertIn("no release file", message)
                self.assertIs(kwargs["file"], sys.stderr)


if __name__ == "__main__":
    unittest.main()
