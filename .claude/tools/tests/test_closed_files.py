#!/usr/bin/env python3
"""Unit tests for ``closed_files.py`` (stdlib ``unittest``; no pytest).

The load-bearing property is that a closed file may shrink but never grow:
a grown file fails, a shrunk or unchanged file passes, a deleted file passes,
and ``--write`` only ever lowers a ceiling. Each case builds an embedded
fixture tree in a temp directory, so nothing depends on the real file's size.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import closed_files as cf

CLOSED = "docs/closed.md"


class Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.baseline = self.root / "cfg" / "closed-files.json"
        self.baseline.parent.mkdir()
        self.put("x" * 100)
        self.set_baseline({CLOSED: {"ceiling": 100, "issue": "ENG-1"}})

    def tearDown(self):
        self._tmp.cleanup()

    def put(self, text: str) -> None:
        path = self.root / CLOSED
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def set_baseline(self, files: dict) -> None:
        self.baseline.write_text(json.dumps({"files": files}), encoding="utf-8")

    def run_tool(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cf.main([*args, "--root", str(self.root)])
        return code, out.getvalue(), err.getvalue()

    def ceiling(self) -> int | None:
        files = json.loads(self.baseline.read_text(encoding="utf-8"))["files"]
        return files.get(CLOSED, {}).get("ceiling")


class CheckTest(Fixture):
    def test_unchanged_file_passes(self):
        code, out, err = self.run_tool("--check")
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "")

    def test_grown_file_fails_and_says_where_the_rule_goes(self):
        self.put("x" * 101)
        code, _, err = self.run_tool("--check")
        self.assertEqual(code, 1)
        self.assertIn("closed to additions", err)
        self.assertIn("skill or doc it governs", err)
        self.assertIn("ENG-1", err)

    def test_shrunk_file_passes_with_a_lower_note(self):
        self.put("x" * 40)
        code, out, err = self.run_tool("--check")
        self.assertEqual(code, 0, err)
        self.assertIn("run --write to lower it", out)

    def test_deleted_file_passes(self):
        (self.root / CLOSED).unlink()
        code, out, err = self.run_tool("--check")
        self.assertEqual(code, 0, err)
        self.assertIn("deleted", out)

    def test_malformed_entry_fails(self):
        self.set_baseline({CLOSED: {"ceiling": "100", "issue": "ENG-1"}})
        code, _, err = self.run_tool("--check")
        self.assertEqual(code, 1)
        self.assertIn("non-negative integer", err)

    def test_entry_without_issue_fails(self):
        for issue in ("", "ENG-1\n"):
            with self.subTest(issue=issue):
                self.set_baseline({CLOSED: {"ceiling": 100, "issue": issue}})
                code, _, err = self.run_tool("--check")
                self.assertEqual(code, 1)
                self.assertIn("ENG-###", err)


class WriteTest(Fixture):
    def test_write_lowers_to_the_current_size(self):
        self.put("x" * 40)
        self.assertEqual(self.run_tool("--write")[0], 0)
        self.assertEqual(self.ceiling(), 40)
        # The slack is gone: regrowing past the new ceiling now fails.
        self.put("x" * 41)
        self.assertEqual(self.run_tool("--check")[0], 1)

    def test_write_never_raises_a_ceiling(self):
        self.put("x" * 500)
        self.assertEqual(self.run_tool("--write")[0], 0)
        self.assertEqual(self.ceiling(), 100)
        self.assertEqual(self.run_tool("--check")[0], 1)

    def test_write_drops_a_deleted_file(self):
        (self.root / CLOSED).unlink()
        self.assertEqual(self.run_tool("--write")[0], 0)
        self.assertIsNone(self.ceiling())


class RealBaselineTest(unittest.TestCase):
    """The committed baseline parses and the repository passes it."""

    def test_repository_passes(self):
        root = Path(__file__).resolve().parents[3]
        entries, errors = cf.load_baseline(root / cf.DEFAULT_BASELINE)
        self.assertEqual(errors, [])
        failures, _ = cf.check(root, entries)
        self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()
