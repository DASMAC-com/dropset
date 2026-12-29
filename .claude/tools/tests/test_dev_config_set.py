"""Tests for ``dev_config_set``: the one writer of a value into the dev config."""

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

import dev_config as dc
import dev_config_check as dcc
import dev_config_set as setter

ROWS = [
    {"key": "gate.slots", "kind": "knob", "default": 4, "required": False},
    {"key": "gate.fast", "kind": "toggle", "default": False, "required": False},
    {"key": "fleet.total", "kind": "knob", "default": None, "required": True},
    {"key": "models.advisor", "kind": "model-id", "default": None, "required": True},
    {"key": "models.rates", "kind": "rate-table", "default": None, "required": False},
    {
        "key": "mainnet_key_guard.deny",
        "kind": "deny-list",
        "default": None,
        "required": False,
    },
    {
        "key": "new.slots",
        "kind": "knob",
        "default": 2,
        "required": False,
        "aliases": ["gate.old_slots"],
    },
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
slots = 9 # trailing
fast = true

[models]
advisor = "a-model"

[models.rates."a-model"]
input = 1.0
output = 2.0
cache_read = 0.1
cache_write_1h = 1.25
"""

RATE = (
    '{ "b-model" = { input = 3.0, output = 4.0, cache_read = 0.3,'
    " cache_write_1h = 2.5 } }"
)


class SetTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.file = self.root / "dev.toml"
        self.manifest_path = self.root / "manifest.json"
        self.manifest_path.write_text(
            json.dumps({"rows": ROWS, "environment": [], "retired": []}),
            encoding="utf-8",
        )
        self.manifest = dcc.load(self.manifest_path)
        self.file.write_text(FILE, encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def set(self, key: str, raw: str, dry_run: bool = False) -> str:
        return setter.set_key(
            key, raw, self.file, self.manifest, self.manifest_path, dry_run
        )

    def text(self) -> str:
        return self.file.read_text(encoding="utf-8")

    def data(self) -> dict:
        return tomllib.loads(self.text())

    def test_a_set_key_is_replaced_where_it_stands(self) -> None:
        line = self.set("gate.slots", "12")
        self.assertEqual(line, "set gate.slots: 9 -> 12")
        self.assertEqual(
            self.text(), FILE.replace("slots = 9 # trailing", "slots = 12")
        )

    def test_comments_and_order_are_kept(self) -> None:
        self.set("fleet.total", "8")
        after = self.text()
        self.assertIn("# Hand-kept; the operator's own header.", after)
        self.assertIn("# Slots the gate holds.", after)
        self.assertEqual(after, FILE.replace("total = 6", "total = 8"))

    def test_an_unset_key_is_added_under_its_existing_table(self) -> None:
        manifest = self.root / "m2.json"
        rows = [r for r in ROWS if r["key"] != "gate.fast"] + [
            {
                "key": "gate.extra",
                "kind": "toggle",
                "default": False,
                "required": False,
                "desc": "x",
            }
        ]
        manifest.write_text(json.dumps({"rows": rows}), encoding="utf-8")
        self.file.write_text(FILE.replace("fast = true\n", ""), encoding="utf-8")
        line = setter.set_key(
            "gate.extra", "true", self.file, dcc.load(manifest), manifest
        )
        self.assertEqual(line, "set gate.extra: default false -> true")
        self.assertEqual(
            self.text(),
            FILE.replace("fast = true\n", "extra = true\n"),
        )

    def test_an_unset_key_makes_a_new_table_at_the_end(self) -> None:
        line = self.set("new.slots", "5")
        self.assertEqual(line, "set new.slots: default 2 -> 5")
        self.assertTrue(
            self.text().endswith("cache_write_1h = 1.25\n\n[new]\nslots = 5\n")
        )
        self.assertEqual(self.data()["new"], {"slots": 5})

    def test_a_list_value_is_written(self) -> None:
        self.set("mainnet_key_guard.deny", '["a", "b"]')
        self.assertEqual(self.data()["mainnet_key_guard"], {"deny": ["a", "b"]})

    def test_a_table_value_replaces_a_header_form_table(self) -> None:
        self.set("models.rates", RATE)
        data = self.data()
        self.assertEqual(list(data["models"]["rates"]), ["b-model"])
        self.assertEqual(data["models"]["advisor"], "a-model")

    def test_a_table_value_replaces_an_explicit_header_and_keeps_what_follows(
        self,
    ) -> None:
        self.file.write_text(
            FILE.replace(
                '[models.rates."a-model"]', '[models.rates]\n[models.rates."a-model"]'
            )
            + "\n# Tail note.\n[tail]\nkeep = 1\n",
            encoding="utf-8",
        )
        self.set("models.rates", RATE)
        data = self.data()
        self.assertEqual(list(data["models"]["rates"]), ["b-model"])
        self.assertEqual(data["tail"], {"keep": 1})
        self.assertIn("# Tail note.\n[tail]", self.text())
        self.assertNotIn('a-model"]', self.text())

    def test_a_table_value_is_added_as_its_own_table(self) -> None:
        self.file.write_text(FILE[: FILE.index("[models.rates")], encoding="utf-8")
        self.set("models.rates", RATE)
        self.assertEqual(list(self.data()["models"]["rates"]), ["b-model"])

    ENTRY = "{ input = 3.0, output = 4.0, cache_read = 0.3, cache_write_1h = 2.5 }"

    def test_one_rate_entry_is_added_and_the_others_stay(self) -> None:
        line = self.set("models.rates.b-5.1", self.ENTRY)
        self.assertTrue(line.startswith("set models.rates.b-5.1: default none -> "))
        rates = self.data()["models"]["rates"]
        self.assertEqual(sorted(rates), ["a-model", "b-5.1"])
        self.assertEqual(rates["b-5.1"]["output"], 4.0)

    def test_a_rate_entry_is_one_line_under_an_existing_table(self) -> None:
        self.file.write_text("[models.rates]\n", encoding="utf-8")
        self.set("models.rates.b-model", self.ENTRY)
        self.assertEqual(self.text(), f"[models.rates]\nb-model = {self.ENTRY}\n")

    def test_a_rate_entry_replaces_its_header_form(self) -> None:
        self.set("models.rates.a-model", self.ENTRY)
        self.assertEqual(self.data()["models"]["rates"]["a-model"]["input"], 3.0)

    def test_a_partial_or_non_numeric_rate_entry_is_refused(self) -> None:
        for raw in (
            "{ input = 1.0 }",
            self.ENTRY.replace("3.0", '"3"'),
            self.ENTRY.replace("3.0", "-1"),
            "3",
        ):
            with self.assertRaisesRegex(setter.SetError, "table of numbers", msg=raw):
                self.set("models.rates.b-model", raw)
        self.assertEqual(self.text(), FILE)

    def test_a_value_of_the_wrong_type_is_refused(self) -> None:
        for key, raw in (
            ("gate.fast", "5"),
            ("fleet.total", "[1]"),
            ("mainnet_key_guard.deny", "3"),
            ("models.rates", "{ x = 1 }"),
        ):
            with self.assertRaises(setter.SetError, msg=key):
                self.set(key, raw)
        self.assertEqual(self.text(), FILE)

    def test_a_value_that_is_not_toml_is_refused(self) -> None:
        for raw in ("bare word", "1\nother = 2", ""):
            with self.assertRaises(setter.SetError, msg=raw):
                self.set("gate.slots", raw)
        self.assertEqual(self.text(), FILE)

    def test_an_unlisted_key_is_refused(self) -> None:
        with self.assertRaisesRegex(setter.SetError, "not a key the manifest"):
            self.set("gate.nothing", "1")
        self.assertEqual(self.text(), FILE)

    def test_a_retired_key_is_refused(self) -> None:
        with self.assertRaisesRegex(setter.SetError, "retired"):
            self.set("old.thing", "1")
        self.assertEqual(self.text(), FILE)

    def test_an_alias_is_refused_naming_the_current_key(self) -> None:
        with self.assertRaisesRegex(setter.SetError, "set new.slots"):
            self.set("gate.old_slots", "1")
        self.assertEqual(self.text(), FILE)

    def test_a_hand_edit_between_read_and_rename_is_refused(self) -> None:
        real = tempfile.mkstemp

        def edit_then_make(*args, **kwargs):
            self.file.write_text(FILE + "# a hand edit\n", encoding="utf-8")
            return real(*args, **kwargs)

        with mock.patch.object(setter.tempfile, "mkstemp", edit_then_make):
            with self.assertRaisesRegex(setter.SetError, "run it again"):
                self.set("gate.slots", "12")
        self.assertEqual(self.text(), FILE + "# a hand edit\n")
        self.assertEqual(
            [p.name for p in self.root.iterdir() if p.name.startswith(".")], []
        )

    def test_the_dry_run_writes_nothing(self) -> None:
        line = self.set("gate.slots", "12", dry_run=True)
        self.assertEqual(line, "would set gate.slots: 9 -> 12")
        self.assertEqual(self.text(), FILE)
        self.assertEqual(
            sorted(p.name for p in self.root.iterdir()), ["dev.toml", "manifest.json"]
        )

    def test_an_edit_whose_reparse_differs_writes_nothing(self) -> None:
        with mock.patch.object(setter, "edit_text", return_value="[gate]\nslots = 1\n"):
            with self.assertRaisesRegex(setter.SetError, "more than the key"):
                self.set("gate.slots", "12")
        self.assertEqual(self.text(), FILE)

    def test_the_file_is_mode_600_and_no_temp_file_remains(self) -> None:
        self.set("gate.slots", "12")
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual(
            sorted(p.name for p in self.root.iterdir()), ["dev.toml", "manifest.json"]
        )

    def test_the_cli_prints_the_one_line_and_a_refusal_to_stderr(self) -> None:
        argv = ["--manifest", str(self.manifest_path), "set", "--file", str(self.file)]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = dc.main([*argv, "gate.slots", "12"])
        self.assertEqual((code, out.getvalue()), (0, "set gate.slots: 9 -> 12\n"))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = dc.main([*argv, "old.thing", "1"])
        self.assertEqual((code, out.getvalue()), (1, ""))
        self.assertIn("dev-config-set:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
