"""Stdlib ``unittest`` tests for ``ci_reach.py``: path claims, branch reach,
and that every tracked file resolves. Run via ``make tools-tests``."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from unittest import mock

import ci_mirror
import ci_reach

ROOT = Path(__file__).resolve().parents[3]


class ClaimsTest(unittest.TestCase):
    def test_each_class_claims_its_paths(self):
        for path, want in (
            ("docs/ci.md", {"always"}),
            ("README.md", {"always"}),
            ("cfg/dictionary.txt", {"always"}),
            (".claude/tools/upkeep.py", {"tools", "always"}),
            (".claude/skills/init-pr/SKILL.md", {"tools", "always"}),
            (".claude/shell/init.zsh", {"tools", "always"}),
            ("frontend/src/app.tsx", {"frontend", "always"}),
            ("sdk/ts/src/index.ts", {"frontend", "always"}),
            ("decks/pages/a.tsx", {"frontend", "always"}),
            ("sdk/rs/src/lib.rs", {"rust", "program", "always"}),
            ("db-schema/migrations/0001_x.sql", {"rust", "program", "always"}),
            ("Makefile", {"rust", "program", "tools", "always"}),
            (".dockerignore", {"program", "always"}),
        ):
            with self.subTest(path=path):
                self.assertEqual(ci_reach.claims(path), want)

    def test_an_unclaimed_path_claims_nothing(self):
        for path in ("cfg/pre-commit-lint.yml", ".github/workflows/lint.yml"):
            with self.subTest(path=path):
                self.assertEqual(ci_reach.claims(path), frozenset())

    def test_the_gates_own_inputs_claim_every_class(self):
        for path in ci_reach.EVERY_CLASS_PATHS:
            with self.subTest(path=path):
                self.assertEqual(ci_reach.claims(path), ci_reach.ALL)


class ReachedTest(unittest.TestCase):
    def test_docs_only_reaches_always(self):
        self.assertEqual(ci_reach.reached(["docs/ci.md"]), {"always"})

    def test_an_unclaimed_path_or_no_file_list_reaches_everything(self):
        for files in (None, [], ["docs/a.md", "cfg/pre-commit-lint.yml"]):
            with self.subTest(files=files):
                self.assertEqual(ci_reach.reached(files), ci_reach.ALL)

    def test_a_fixture_some_rust_file_reads_reaches_rust(self):
        with mock.patch.object(
            ci_reach.cargo_scope, "test_seeds", return_value=["reader"]
        ) as seeds:
            got = ci_reach.reached(["docs/fixture.md"], root="/r")
        seeds.assert_called_once_with(["docs/fixture.md"], "/r")
        self.assertEqual(got, {"always", "rust"})

    def test_a_failed_tree_read_reaches_rust(self):
        with mock.patch.object(
            ci_reach.cargo_scope, "test_seeds", side_effect=OSError("gone")
        ):
            self.assertIn("rust", ci_reach.reached(["docs/a.md"], root="/r"))

    def test_unreached_targets_and_hooks(self):
        rows = ci_mirror.load()
        docs = ci_reach.reached(["docs/a.md"])
        self.assertNotIn("lint", ci_reach.unreached_targets(rows, docs))
        self.assertIn("tools-tests", ci_reach.unreached_targets(rows, docs))
        self.assertEqual(
            ci_reach.skipped_hooks({"clippy": "rust", "tsc": "frontend"}, docs),
            ["clippy", "tsc"],
        )


class EveryTrackedFileTest(unittest.TestCase):
    def test_every_tracked_file_resolves_to_a_class_or_to_all(self):
        out = subprocess.run(
            ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.splitlines()
        self.assertTrue(out)
        known = set(ci_mirror.CLASSES)
        for path in out:
            got = ci_reach.reached([path])
            # An unclaimed path resolves to every class; a claimed one to
            # `always` plus what claims it. Never to nothing, never to junk.
            self.assertIn("always", got, path)
            self.assertLessEqual(got, known, path)


if __name__ == "__main__":
    unittest.main()
