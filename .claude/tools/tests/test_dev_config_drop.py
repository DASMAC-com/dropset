#!/usr/bin/env python3
"""Unit tests for ``dev_config_drop.py`` (stdlib ``unittest``; no pytest).

Each case writes a small dev config in a temp directory and drops keys from it
against a fixture manifest, so nothing depends on the real file.
"""

from __future__ import annotations

import io
import json
import stat
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import dev_config_check as dcc
import dev_config_drop as drop

ROWS = [
    {"key": "gate.slots", "kind": "knob", "default": 4, "required": False},
    {"key": "fleet.total", "kind": "knob", "default": None, "required": True},
    {
        "key": "old.thing",
        "kind": "knob",
        "default": None,
        "required": False,
        "retired": True,
    },
]
for _row in ROWS:
    _row["desc"] = f"The {_row['key']} row"

FILE = """\
# Hand-kept; the operator's own header.

[fleet]
total = 6

[gate]
# Slots the gate holds.
# Keep it small.
slots = 9
stale = 1 # no longer read
# A note about the list, with a blank line between it and the key.

names = [
  "a",
  # inside the list
  "b",
]
last = 2

[old]
thing = 3

[extra]
# the only key
one = 1

[extra.deep]
two = 2

[tail]
only = "secret-value-xyz"
"""


class DropTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.file = self.root / "dev.toml"
        self.worktrees = self.root / "worktrees"
        manifest = self.root / "manifest.json"
        manifest.write_text(
            json.dumps({"rows": ROWS, "environment": [], "retired": []}),
            encoding="utf-8",
        )
        self.manifest = dcc.load(manifest)
        self.file.write_text(FILE, encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def drop(self, *keys: str, force: bool = False) -> list[str]:
        return drop.drop(list(keys), self.file, self.manifest, self.worktrees, force)

    def text(self) -> str:
        return self.file.read_text(encoding="utf-8")

    def worktree(self, name: str, keys: list[str]) -> None:
        path = self.worktrees / name / dcc.MANIFEST
        path.parent.mkdir(parents=True)
        rows = [{"key": k, "kind": "knob"} for k in keys]
        path.write_text(json.dumps({"rows": rows}), encoding="utf-8")

    def test_a_scalar_takes_the_comment_run_above_it(self) -> None:
        self.drop("extra.one")
        text = self.text()
        self.assertNotIn("the only key", text)
        self.assertNotIn("one = 1", text)
        # The parent header stays: a child table still follows it.
        self.assertIn("[extra]\n\n[extra.deep]", text)

    def test_a_key_with_no_comment_run_takes_no_neighboring_comment(self) -> None:
        self.file.write_text(
            FILE.replace("stale = 1 # no longer read\n", "").replace(
                "slots = 9", "slots = 9\nwide = 1"
            )
        )
        # slots is a live row, so drop the tracked-nowhere key beside it.
        self.drop("gate.wide")
        text = self.text()
        self.assertIn("# Slots the gate holds.", text)
        self.assertNotIn("wide", text)

    def test_the_run_above_goes_with_the_key_a_blank_line_stops_it(self) -> None:
        self.drop("gate.names")
        text = self.text()
        self.assertIn("# A note about the list, with a blank line", text)
        self.assertNotIn("inside the list", text)
        self.assertNotIn("names", text)
        tomllib.loads(text)

    def test_a_comment_on_the_keys_own_line_goes_with_it(self) -> None:
        self.drop("gate.stale")
        text = self.text()
        self.assertNotIn("no longer read", text)
        self.assertIn("slots = 9\n", text)

    def test_a_multi_line_list_is_cut_whole(self) -> None:
        self.drop("gate.names")
        data = tomllib.loads(self.text())
        self.assertEqual(data["gate"], {"slots": 9, "stale": 1, "last": 2})

    def test_a_sub_table_is_cut_with_its_keys_and_header(self) -> None:
        self.drop("extra.deep")
        text = self.text()
        self.assertNotIn("deep", text)
        self.assertNotIn("two = 2", text)
        self.assertEqual(tomllib.loads(text)["extra"], {"one": 1})

    def test_an_emptied_header_takes_the_comment_run_above_it(self) -> None:
        self.file.write_text("[fleet]\ntotal = 6\n\n# about extra\n[extra]\none = 1\n")
        self.drop("extra.one")
        self.assertEqual(self.text(), "[fleet]\ntotal = 6\n")

    def test_a_parent_and_child_both_emptied_both_go(self) -> None:
        self.file.write_text("[a]\nx = 1\n[a.b]\ny = 2\n[keep]\nk = 1\n")
        self.drop("a.x", "a.b.y")
        self.assertEqual(self.text(), "[keep]\nk = 1\n")

    def test_a_keyless_parent_of_an_emptied_child_goes_too(self) -> None:
        self.file.write_text("[a]\n[a.b]\ny = 2\n[keep]\nk = 1\n")
        self.drop("a.b.y")
        self.assertEqual(self.text(), "[keep]\nk = 1\n")

    def test_a_keyless_header_nothing_touched_stays(self) -> None:
        self.file.write_text("[a]\n[keep]\nk = 1\nz = 2\n")
        self.drop("keep.z")
        self.assertEqual(self.text(), "[a]\n[keep]\nk = 1\n")

    def test_a_file_that_is_not_utf8_is_one_error(self) -> None:
        self.file.write_bytes(b"[a]\nx = '\xff'\n")
        with self.assertRaises(drop.DropError):
            self.drop("a.x")

    def test_a_key_named_with_its_own_table_is_dropped_once(self) -> None:
        self.assertEqual(self.drop("extra", "extra.one"), ["extra", "extra.one"])
        self.assertNotIn("extra", tomllib.loads(self.text()))

    def test_crlf_line_endings_are_kept(self) -> None:
        self.file.write_bytes(b"[fleet]\r\ntotal = 6\r\n\r\n[tail]\r\nonly = 1\r\n")
        self.drop("tail.only")
        self.assertEqual(self.file.read_bytes(), b"[fleet]\r\ntotal = 6\r\n")

    def test_a_comment_holding_a_unicode_line_separator_is_no_refusal(self) -> None:
        self.file.write_text("[tail]\n# a b\nonly = 1\n[fleet]\ntotal = 6\n")
        self.drop("tail.only")
        self.assertEqual(self.text(), "[fleet]\ntotal = 6\n")

    def test_a_whole_table_key_drops_its_children(self) -> None:
        self.drop("extra")
        data = tomllib.loads(self.text())
        self.assertNotIn("extra", data)
        self.assertNotIn("the only key", self.text())

    def test_the_last_key_of_a_section_takes_the_header_and_a_blank(self) -> None:
        self.drop("tail.only")
        text = self.text()
        self.assertNotIn("[tail]", text)
        self.assertTrue(text.endswith("two = 2\n"))

    def test_a_blank_line_the_removal_doubles_is_cut_to_one(self) -> None:
        self.drop("extra")
        self.assertNotIn("\n\n\n", self.text())

    def test_a_retired_row_is_deleted(self) -> None:
        self.assertEqual(self.drop("old.thing"), ["old.thing"])
        self.assertNotIn("[old]", self.text())

    def test_a_live_row_is_refused_and_nothing_is_written(self) -> None:
        with self.assertRaises(drop.DropError) as cm:
            self.drop("gate.slots", "tail.only")
        self.assertIn("live manifest row", str(cm.exception))
        self.assertEqual(self.text(), FILE)

    def test_a_table_holding_a_live_row_is_refused(self) -> None:
        with self.assertRaises(drop.DropError):
            self.drop("gate")
        self.assertEqual(self.text(), FILE)

    def test_a_key_a_worktree_still_reads_is_refused(self) -> None:
        self.worktree("eng-9", ["tail.only"])
        with self.assertRaises(drop.DropError) as cm:
            self.drop("tail.only")
        self.assertIn("still read by eng-9", str(cm.exception))
        self.assertEqual(self.text(), FILE)

    def test_force_drops_a_key_a_worktree_reads(self) -> None:
        self.worktree("eng-9", ["tail.only"])
        self.drop("tail.only", force=True)
        self.assertNotIn("tail", self.text())

    def test_a_key_not_in_the_file_is_refused(self) -> None:
        with self.assertRaises(drop.DropError) as cm:
            self.drop("nope.nothing")
        self.assertIn("not set", str(cm.exception))

    def test_an_edit_whose_reparse_differs_writes_nothing(self) -> None:
        with mock.patch.object(drop, "edit_text", return_value="[tail]\nonly = 1\n"):
            with self.assertRaises(drop.DropError) as cm:
                self.drop("extra.one")
        self.assertIn("nothing written", str(cm.exception))
        self.assertEqual(self.text(), FILE)

    def test_a_malformed_edit_writes_nothing(self) -> None:
        with mock.patch.object(drop, "edit_text", return_value="[tail\n"):
            with self.assertRaises(drop.DropError):
                self.drop("extra.one")
        self.assertEqual(self.text(), FILE)

    def test_a_quoted_key_in_a_dotted_table_is_cut_cleanly(self) -> None:
        self.file.write_text('[extra]\n"quoted" = "v"\nkeep = 1\n')
        self.drop("extra.quoted")
        self.assertEqual(self.text(), "[extra]\nkeep = 1\n")

    def test_a_multi_line_string_value_is_cut_whole(self) -> None:
        self.file.write_text(
            '[extra]\nnote = """\n[not a table]\nx = 1\n"""\nkeep = 1\n'
        )
        self.drop("extra.note")
        self.assertEqual(self.text(), "[extra]\nkeep = 1\n")

    def test_the_file_is_mode_600_and_no_backup_remains(self) -> None:
        self.file.chmod(0o644)
        self.drop("tail.only")
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual(
            [p.name for p in self.root.iterdir() if p != self.file and p.is_file()],
            ["manifest.json"],
        )

    def test_no_output_carries_a_value(self) -> None:
        args = drop.argparse.Namespace(
            keys=["tail.only"],
            file=self.file,
            worktrees=self.worktrees,
            force=False,
            manifest=self.root / "manifest.json",
        )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(drop.run(args), 0)
            self.file.write_text("[tail]\nonly = [1\n")
            self.assertEqual(drop.run(args), 1)
        self.assertIn("dropped tail.only", out.getvalue())
        self.assertNotIn("secret-value-xyz", out.getvalue() + err.getvalue())

    def test_a_refusal_prints_no_value(self) -> None:
        args = drop.argparse.Namespace(
            keys=["gate.slots"],
            file=self.file,
            worktrees=self.worktrees,
            force=False,
            manifest=self.root / "manifest.json",
        )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(drop.run(args), 1)
        self.assertIn("gate.slots", err.getvalue())
        self.assertNotIn("9", err.getvalue().replace("gate.slots", ""))


if __name__ == "__main__":
    unittest.main()
