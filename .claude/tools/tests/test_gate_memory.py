#!/usr/bin/env python3
"""Unit tests for gate_memory.py: input sets, the record, and the keys of a
real throwaway git repo under the committed CI-mirror manifest."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ci_mirror
import gate_memory as gm

ROWS = [
    ci_mirror.Row(
        "Lint", "lint.yml", (), ("lint",), (("lint", frozenset({"always"})),)
    ),
    ci_mirror.Row(
        "Tests", "test.yml", (), ("test",), (("test", frozenset({"program"})),)
    ),
    ci_mirror.Row(
        "Decks", "lint.yml", (), ("decks",), (("decks", frozenset({"frontend"})),)
    ),
]


class InputSetsTest(unittest.TestCase):
    def sets(self, paths, fixtures=frozenset()):
        return gm.input_sets(ROWS, ["lint", "test", "decks"], paths, fixtures)

    def test_an_always_target_takes_every_path(self):
        paths = ["docs/a.md", "frontend/x.ts", "sdk/rs/src/lib.rs"]
        self.assertEqual(self.sets(paths)["lint"], paths)

    def test_a_docs_path_is_no_cargo_or_frontend_input(self):
        got = self.sets(["docs/a.md"])
        self.assertEqual((got["test"], got["decks"]), ([], []))

    def test_an_unclaimed_path_belongs_to_every_target(self):
        with mock.patch.object(gm.ci_reach, "claims", return_value=frozenset()):
            got = self.sets(["x"])
        self.assertTrue(all(v == ["x"] for v in got.values()))

    def test_the_makefile_belongs_to_every_target(self):
        got = self.sets(["Makefile"])
        self.assertTrue(all(v == ["Makefile"] for v in got.values()))

    def test_a_rust_fixture_belongs_to_a_cargo_target_only(self):
        got = self.sets(["docs/roster/a.md"], frozenset({"docs/roster"}))
        self.assertEqual(got["test"], ["docs/roster/a.md"])
        self.assertEqual(got["decks"], [])


class RecordTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / gm.RECORD_NAME

    def test_a_missing_or_corrupt_record_is_empty(self):
        self.assertEqual(gm.load(self.path, "e").passes, {})
        self.path.write_text("{not json")
        self.assertEqual(gm.load(self.path, "e").passes, {})

    def test_a_pass_round_trips_and_matches_only_its_key(self):
        memory = gm.load(self.path, "e")
        gm.update(memory, {"t": "k"}, {"t": "k"}, {"t": True}, "sha1")
        gm.save(memory)
        again = gm.load(self.path, "e")
        self.assertEqual(gm.remembered(again, {"t": "k"}), {"t": "sha1"})
        self.assertEqual(gm.remembered(again, {"t": "other"}), {})

    def test_another_epoch_drops_the_record_whole(self):
        self.path.write_text(
            json.dumps({"epoch": "old", "passes": {"t": {"key": "k"}}})
        )
        memory = gm.load(self.path, "new")
        self.assertEqual((memory.passes, memory.forgot), ({}, True))

    def test_a_key_that_moved_during_the_race_is_not_recorded(self):
        memory = gm.load(self.path, "e")
        got = gm.update(memory, {"t": "k"}, {"t": "rewritten"}, {"t": True}, "s")
        self.assertEqual((got, memory.passes), ([], {}))

    def test_a_local_red_forgets_the_target(self):
        memory = gm.load(self.path, "e")
        memory.passes["t"] = {"key": "k", "sha": "s"}
        gm.update(memory, {"t": "k"}, {"t": "k"}, {"t": False}, "s2")
        self.assertEqual(memory.passes, {})

    def test_the_key_carries_the_command(self):
        self.assertNotEqual(
            gm.target_key("d", ["make", "lint"]),
            gm.target_key("d", ["env", "SKIP=clippy", "make", "lint"]),
        )


class TreeKeysTest(unittest.TestCase):
    """The acceptance cases, on a real repo under the committed manifest."""

    FILES = {
        "docs/guide.md": "guide\n",
        "programs/dropset/src/lib.rs": 'const R: &str = include_str!("../roster.txt");\n',
        "programs/dropset/roster.txt": "usdc 6\n",
        "programs/dropset/Cargo.toml": '[package]\nname = "dropset"\n',
        "cfg/ci-mirror.json": "{}\n",
        "Cargo.lock": "# lock\n",
    }

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        for args in (["init", "-q"], ["config", "commit.gpgsign", "false"]):
            subprocess.run(["git", *args], check=True, capture_output=True)
        for rel, text in self.FILES.items():
            self.write(rel, text)
        subprocess.run(["git", "add", "."], check=True, capture_output=True)
        self.rows = ci_mirror.load()
        self.stages = tuple(
            (t, ["make", t]) for t in ci_mirror.local_targets(self.rows)
        )

    def write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def keys(self):
        return gm.tree_keys(self.rows, self.stages, str(self.repo))

    def test_an_unchanged_tree_keeps_every_key(self):
        self.assertEqual(self.keys(), self.keys())

    def test_a_docs_edit_moves_no_cargo_target(self):
        epoch, before = self.keys()
        self.write("docs/guide.md", "guide, edited\n")
        again, after = self.keys()
        self.assertEqual(epoch, again)
        for target in ("test", "test-no-teardown", "test-parity", "sdk-test"):
            self.assertEqual(before[target], after[target], target)
        self.assertNotEqual(before["lint"], after["lint"])

    def test_a_rust_edit_moves_the_rust_targets(self):
        _, before = self.keys()
        self.write("programs/dropset/src/lib.rs", "// edited\n")
        _, after = self.keys()
        for target in ("test", "sdk-test"):
            self.assertNotEqual(before[target], after[target], target)

    def test_a_fixture_edit_moves_the_cargo_targets(self):
        _, before = self.keys()
        self.write("programs/dropset/roster.txt", "usdc 9\n")
        _, after = self.keys()
        self.assertNotEqual(before["test"], after["test"])

    def test_a_decks_fixture_of_an_untracked_rust_test_is_a_cargo_input(self):
        # Written after `git add`: the reader is untracked, and the fixture is
        # a path only `frontend` claims, so the scan alone puts it in the
        # cargo set and the tools tests never see it.
        self.write(
            "programs/dropset/tests/new.rs",
            'const F: &str = include_str!("../../../decks/fixture.txt");\n',
        )
        self.write("decks/fixture.txt", "v1\n")
        _, before = self.keys()
        self.write("decks/fixture.txt", "v2\n")
        _, after = self.keys()
        self.assertNotEqual(before["test"], after["test"])
        self.assertEqual(before["tools-tests"], after["tools-tests"])

    def test_a_manifest_tool_pin_or_lock_file_edit_moves_the_epoch(self):
        seen = [self.keys()[0]]
        for rel in (
            "cfg/ci-mirror.json",
            ".claude/tools/verify_head.py",
            "rust-toolchain.toml",
            "Cargo.lock",
            "pnpm-lock.yaml",
        ):
            self.write(rel, f"# {rel}, edited\n")
            seen.append(self.keys()[0])
            self.assertNotEqual(seen[-2], seen[-1], rel)
        self.write("docs/guide.md", "guide, edited\n")
        self.assertEqual(seen[-1], self.keys()[0])


if __name__ == "__main__":
    unittest.main()
