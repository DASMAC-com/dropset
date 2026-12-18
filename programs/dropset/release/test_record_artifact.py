"""Tests for record_artifact's ELF check and provenance writer.

The fixtures are synthetic ELF64 headers, never a built program.
"""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import record_artifact  # noqa: E402

PROVENANCE = {"commit": "abc123", "image": "sha256:feed"}


def elf(e_flags: int, body: bytes = b"\0" * 64) -> bytes:
    """A 64-byte ELF64 LE header carrying ``e_flags``, then ``body``."""
    header = bytearray(64)
    header[:4] = record_artifact.ELF_MAGIC
    header[4] = record_artifact.ELFCLASS64
    header[5] = record_artifact.ELFDATA2LSB
    off = record_artifact.E_FLAGS_OFF
    header[off : off + 4] = e_flags.to_bytes(4, "little")
    return bytes(header) + body


class ReadEFlags(unittest.TestCase):
    def test_reads_v3(self):
        self.assertEqual(record_artifact.read_e_flags(elf(0x3)), 0x3)

    def test_reads_v0(self):
        self.assertEqual(record_artifact.read_e_flags(elf(0x0)), 0x0)

    def test_rejects_bad_magic(self):
        with self.assertRaisesRegex(record_artifact.ArtifactError, "magic"):
            record_artifact.read_e_flags(b"\0" * 64)

    def test_rejects_short_file(self):
        with self.assertRaisesRegex(record_artifact.ArtifactError, "shorter"):
            record_artifact.read_e_flags(record_artifact.ELF_MAGIC)

    def test_rejects_32_bit(self):
        header = bytearray(elf(0x3))
        header[4] = 1
        with self.assertRaisesRegex(record_artifact.ArtifactError, "64-bit"):
            record_artifact.read_e_flags(bytes(header))


class Record(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_writes_hash_and_provenance(self):
        data = elf(0x3, b"program bytes")
        so = self.dir / "dropset_mainnet.so"
        so.write_bytes(data)
        manifest = record_artifact.record(so, PROVENANCE)
        digest = hashlib.sha256(data).hexdigest()
        self.assertEqual(manifest["sha256"], digest)
        self.assertEqual(manifest["e_flags"], "0x3")
        self.assertEqual(manifest["bytes"], len(data))
        self.assertEqual(
            (self.dir / "dropset_mainnet.so.sha256").read_text(),
            f"{digest}  dropset_mainnet.so\n",
        )
        prov = json.loads((self.dir / "dropset_mainnet.so.provenance.json").read_text())
        self.assertEqual(prov, manifest)
        self.assertEqual(prov["commit"], "abc123")
        self.assertEqual(prov["image"], "sha256:feed")
        self.assertNotIn("dirty", prov)

    def test_refuses_v0_and_clears_stale_records(self):
        so = self.dir / "dropset_mainnet.so"
        sha = self.dir / "dropset_mainnet.so.sha256"
        prov = self.dir / "dropset_mainnet.so.provenance.json"
        # A previous good build's records, then a wrong-arch rebuild.
        so.write_bytes(elf(0x3))
        record_artifact.record(so, PROVENANCE)
        self.assertTrue(sha.exists() and prov.exists())
        so.write_bytes(elf(0x0))
        with self.assertRaisesRegex(record_artifact.ArtifactError, "0x0"):
            record_artifact.record(so, PROVENANCE)
        self.assertFalse(sha.exists())
        self.assertFalse(prov.exists())

    def test_main_records_every_field(self):
        so = self.dir / "dropset_mainnet.so"
        so.write_bytes(elf(0x3))
        lock = self.dir / "Cargo.lock"
        lock.write_text("# lock\n")
        tools = {"anchor_cli": "anchor-cli 1.2.2"}
        argv = [
            str(so),
            "--commit",
            "abc123",
            "--image",
            "sha256:feed",
            "--lockfile",
            str(lock),
        ]
        with mock.patch.object(record_artifact, "toolchain", return_value=tools):
            self.assertEqual(record_artifact.main(argv), 0)
        prov = json.loads((self.dir / "dropset_mainnet.so.provenance.json").read_text())
        self.assertEqual(
            {k: prov[k] for k in ("commit", "image", "lockfile_sha256", "tools")},
            {
                "commit": "abc123",
                "image": "sha256:feed",
                "lockfile_sha256": hashlib.sha256(b"# lock\n").hexdigest(),
                "tools": tools,
            },
        )

    def test_main_exits_nonzero_on_wrong_arch(self):
        so = self.dir / "dropset_mainnet.so"
        so.write_bytes(elf(0x0))
        lock = self.dir / "Cargo.lock"
        lock.write_text("")
        argv = [str(so), "--commit", "c", "--image", "i", "--lockfile", str(lock)]
        with mock.patch.object(record_artifact, "toolchain", return_value={}):
            self.assertEqual(record_artifact.main(argv), 1)

    def test_main_refuses_an_empty_commit(self):
        argv = ["x.so", "--commit", "", "--image", "i", "--lockfile", "Cargo.lock"]
        with mock.patch("sys.stderr"):
            self.assertEqual(record_artifact.main(argv), 2)


class Toolchain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def install(self, version: str) -> Path:
        tools = self.cache / version / "platform-tools"
        tools.mkdir(parents=True)
        return tools

    def test_reports_each_tool(self):
        tools = self.install("v1.57")
        calls = []

        def version(cmd):
            calls.append(cmd)
            return f"{Path(cmd[0]).name} x"

        got = record_artifact.toolchain(self.cache, version)
        self.assertEqual(
            got,
            {
                "anchor_cli": "anchor x",
                "cargo_build_sbf": "cargo-build-sbf x",
                "platform_tools": "v1.57",
                "rustc": "rustc x",
                "sbf_rustc": "rustc x",
            },
        )
        self.assertIn([str(tools / "rust" / "bin" / "rustc"), "--version"], calls)

    def test_refuses_two_platform_tools_releases(self):
        self.install("v1.57")
        self.install("v1.58")
        with self.assertRaisesRegex(record_artifact.ArtifactError, "v1.57, v1.58"):
            record_artifact.platform_tools_dir(self.cache)

    def test_refuses_no_platform_tools(self):
        with self.assertRaisesRegex(record_artifact.ArtifactError, "none"):
            record_artifact.platform_tools_dir(self.cache)

    def test_run_version_refuses_a_tool_it_cannot_run(self):
        with self.assertRaisesRegex(record_artifact.ArtifactError, "cannot run"):
            record_artifact.run_version([str(self.cache / "no-such-tool"), "--version"])

    def test_run_version_refuses_a_silent_tool(self):
        with mock.patch("subprocess.run", return_value=mock.Mock(stdout="\n")):
            with self.assertRaisesRegex(record_artifact.ArtifactError, "no version"):
                record_artifact.run_version(["x"])

    def test_run_version_takes_the_first_line(self):
        out = "cargo-build-sbf 4.6.0\nDefault platform-tools: v1.58\n"
        done = mock.Mock(stdout=out)
        with mock.patch("subprocess.run", return_value=done):
            self.assertEqual(
                record_artifact.run_version(["x"]), "cargo-build-sbf 4.6.0"
            )


if __name__ == "__main__":
    unittest.main()
