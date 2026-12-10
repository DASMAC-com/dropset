#!/usr/bin/env python3
"""Tests for node_release_bump.py: the release PR's three-file bump.

Every case runs on an embedded fixture tree written to a temporary root, so
nothing reads or writes this checkout's node files.
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import node_release_bump  # noqa: E402

MANIFEST = """\
[[bin]]
name = "dropset-node"
path = "src/main.rs"

[dependencies]
serde = { version = "1.0.200", features = ["derive"] }

[dependencies.tokio]
version = "9.9.9"

[package]
name = "dropset-node"
publish = false
version = "{v}"
edition.workspace = true
"""

LOCK = """\
[[package]]
name = "dropset-math"
version = "{v}"

[[package]]
name = "dropset-node"
version = "{v}"
dependencies = [
 "dropset-math",
]
"""

DEPLOY = """\
---
parameters:
  DesiredCount: '1'
  ImageTag: '{v}'
template-file-path: 'infra/aws/node-service.yml'
...
"""

FILES = {
    node_release_bump.MANIFEST: MANIFEST,
    node_release_bump.LOCKFILE: LOCK,
    node_release_bump.PROD_DEPLOY: DEPLOY,
}


class NodeReleaseBumpTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def write(self, versions=None):
        versions = versions or {}
        for rel, text in FILES.items():
            path = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(path) or self.root, exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text.replace("{v}", versions.get(rel, "0.2.0")))

    def read(self, rel):
        with open(os.path.join(self.root, rel), encoding="utf-8") as handle:
            return handle.read()

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = node_release_bump.main([*argv, "--root", self.root])
        return code, out.getvalue(), err.getvalue()

    def test_bump_writes_exactly_the_three_lines(self):
        self.write()
        code, out, _ = self.run_main("0.3.0")
        self.assertEqual(code, 0)
        self.assertIn("0.2.0 -> 0.3.0", out)
        manifest = self.read(node_release_bump.MANIFEST)
        self.assertIn('version = "0.3.0"\nedition', manifest)
        # The dependency's inline version and the bin table are untouched.
        self.assertIn('serde = { version = "1.0.200"', manifest)
        # A bare version line in another table is not the package's.
        self.assertIn('[dependencies.tokio]\nversion = "9.9.9"', manifest)
        lock = self.read(node_release_bump.LOCKFILE)
        self.assertIn('name = "dropset-node"\nversion = "0.3.0"', lock)
        # A sibling crate at the same version keeps it.
        self.assertIn('name = "dropset-math"\nversion = "0.2.0"', lock)
        self.assertEqual(
            self.read(node_release_bump.PROD_DEPLOY),
            DEPLOY.replace("{v}", "0.3.0"),
        )

    def test_numeric_not_lexical_order(self):
        self.write({rel: "0.9.0" for rel in FILES})
        self.assertEqual(self.run_main("0.10.0")[0], 0)

    def test_refuses_versions_that_are_not_plain(self):
        self.write()
        for bad in ("0.3.0-rc.1", "0.3.0+build", "v0.3.0", "0.3", "01.0.0", ""):
            with self.subTest(bad=bad):
                code, _, err = self.run_main(bad)
                self.assertEqual(code, 1)
                self.assertIn("not a plain", err)
        self.assertEqual(
            self.read(node_release_bump.MANIFEST), MANIFEST.replace("{v}", "0.2.0")
        )

    def test_refuses_equal_or_lower(self):
        self.write()
        for bad in ("0.2.0", "0.1.9"):
            with self.subTest(bad=bad):
                code, _, err = self.run_main(bad)
                self.assertEqual(code, 1)
                self.assertIn("not greater", err)

    def test_refuses_when_files_disagree_and_writes_nothing(self):
        self.write({node_release_bump.PROD_DEPLOY: "0.1.0"})
        code, _, err = self.run_main("0.3.0")
        self.assertEqual(code, 1)
        self.assertIn("disagree", err)
        self.assertIn('version = "0.2.0"', self.read(node_release_bump.MANIFEST))
        self.assertIn('version = "0.2.0"', self.read(node_release_bump.LOCKFILE))

    def _append(self, rel, text):
        with open(os.path.join(self.root, rel), "a", encoding="utf-8") as handle:
            handle.write(text)

    def test_duplicate_lock_entry_fails_and_writes_nothing(self):
        self.write()
        self._append(
            node_release_bump.LOCKFILE,
            '\n[[package]]\nname = "dropset-node"\nversion = "0.2.0"\nsource = "git+x"\n',
        )
        code, _, err = self.run_main("0.3.0")
        self.assertEqual(code, 2)
        self.assertIn("2 entries named dropset-node", err)
        self.assertIn(
            'version = "0.2.0"\nedition', self.read(node_release_bump.MANIFEST)
        )

    def test_duplicate_image_tag_fails(self):
        self.write()
        self._append(node_release_bump.PROD_DEPLOY, "  ImageTag: '0.2.0'\n")
        code, _, err = self.run_main("0.3.0")
        self.assertEqual(code, 2)
        self.assertIn("2 ImageTag lines", err)

    def test_missing_file_fails(self):
        self.write()
        os.remove(os.path.join(self.root, node_release_bump.LOCKFILE))
        code, _, err = self.run_main("0.3.0")
        self.assertEqual(code, 2)
        self.assertIn("Cargo.lock", err)

    def test_manifest_without_package_version_fails(self):
        self.write()
        path = os.path.join(self.root, node_release_bump.MANIFEST)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write('[package]\nname = "dropset-node"\nversion.workspace = true\n')
        code, _, err = self.run_main("0.3.0")
        self.assertEqual(code, 2)
        self.assertIn("[package]", err)


if __name__ == "__main__":
    unittest.main()
