#!/usr/bin/env python3
"""Unit tests for ``runtime_config_check.py`` (stdlib ``unittest``; no pytest).

The load-bearing properties: static mode fails BOTH ways (an undocumented read
and a stale row), and on a knob default that disagrees with the code; live
mode never prints an opaque value and leads its line with a missing required
row. Each case builds a small embedded fixture tree in a temp directory, so
nothing depends on the real manifest; one case runs the real tree, the check
CI makes.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import runtime_config_check as rc

SHELL = """\
# DS_COMMENT_ONLY is named in a comment, which is not a read.
_ds_pool() {
  lanes="${DS_LANES-}"
  region="${DS_REGION:-us-west-2}"
  [[ -n "$DS_MODEL" ]] || return 1
  op read "$DS_REF"
  [[ "${DS_POOL:-1}" == 0 ]]
}
"""

TOOL = """\
import os
TARGET_RE = r"CARGO_NOT_A_READ=(\\S+)"  # a longer literal is not a name
wait = knob("DS_WAIT", 120, float)
key = os.environ.get("LINEAR_KEY")
"""

ROWS = [
    {
        "name": "DS_LANES",
        "kind": "knob",
        "required": True,
        "default": None,
        "required_unless": {"DS_POOL": "0"},
    },
    {"name": "DS_REGION", "kind": "knob", "required": False, "default": "us-west-2"},
    {"name": "DS_MODEL", "kind": "model-id", "required": True, "default": None},
    {"name": "DS_REF", "kind": "secret-ref", "required": False, "default": None},
    {"name": "DS_POOL", "kind": "toggle", "required": False, "default": "1"},
    {"name": "DS_WAIT", "kind": "knob", "required": False, "default": "120"},
    {"name": "LINEAR_KEY", "kind": "launcher-set", "required": False, "default": None},
]

EXAMPLE = (
    "DS_LANES=2\nDS_MODEL='<model-id>'\nDS_REF='op://<vault>/<item>/<field>'\n"
    "# DS_REGION=x\n# export DS_WAIT=120\n# DS_POOL=0\n"
)


class Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.put(".claude/shell/init.zsh", SHELL)
        self.put(".claude/tools/pool.py", TOOL)
        # Tests are never scanned: a fixture name there reads nothing.
        self.put(".claude/tools/tests/test_pool.py", 'env = {"DS_TEST_ONLY": "1"}\n')
        self.put(".claude/shell/runtime-config.example.zsh", EXAMPLE)
        self.write_manifest(ROWS)

    def tearDown(self):
        self._tmp.cleanup()

    def put(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def write_manifest(self, rows, external=None) -> None:
        data = {"external": external or {}, "variables": rows}
        self.put(str(rc.MANIFEST), json.dumps(data))

    def call(self, *argv, env=None):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = rc.main(list(argv), env=env, root=self.root)
        return code, out.getvalue()


class StaticTests(Fixture):
    def test_a_manifest_matching_the_code_is_in_sync(self):
        code, out = self.call("--static")
        self.assertEqual(code, 0, out)
        self.assertIn("7 rows, in sync", out)

    def test_the_scan_reads_code_lines_and_quoted_names_only(self):
        reads = rc.scan(self.root)
        self.assertEqual(
            set(reads.sites),
            {r["name"] for r in ROWS},
        )
        self.assertEqual(reads.defaults["DS_REGION"], {"us-west-2"})
        self.assertEqual(reads.defaults["DS_WAIT"], {"120"})

    def test_an_undocumented_read_fails(self):
        self.write_manifest([r for r in ROWS if r["name"] != "DS_WAIT"])
        code, out = self.call("--static")
        self.assertEqual(code, 1)
        self.assertIn("undocumented read: DS_WAIT (.claude/tools/pool.py:3)", out)

    def test_a_quoted_name_in_a_hook_is_a_read(self):
        self.put(".claude/hooks/guard.py", 'VAULT_ENV = "DS_VAULT"\n')
        code, out = self.call("--static")
        self.assertEqual(code, 1)
        self.assertIn("undocumented read: DS_VAULT (.claude/hooks/guard.py:1)", out)

    def test_a_stale_row_fails(self):
        self.write_manifest(ROWS + [dict(ROWS[0], name="DS_GONE")])
        code, out = self.call("--static")
        self.assertEqual(code, 1)
        self.assertIn("stale row: DS_GONE is read nowhere", out)

    def test_a_row_the_dev_config_takes_over_is_not_stale_here(self):
        # A getter read is invisible to this scan; dev_config_check judges it.
        self.write_manifest(
            ROWS + [dict(ROWS[0], name="DS_GONE"), dict(ROWS[0], name="DS_LOST")]
        )
        self.put(
            str(rc.DEV_MANIFEST),
            json.dumps({"rows": [{"key": "pool.gone", "env": "DS_GONE"}]}),
        )
        out = self.call("--static")[1]
        self.assertNotIn("stale row: DS_GONE", out)
        self.assertIn("stale row: DS_LOST is read nowhere", out)

    def test_no_dev_manifest_takes_over_nothing(self):
        self.assertEqual(rc.moved_to_dev_config(self.root), set())

    def test_an_external_name_is_documented_but_must_still_be_read(self):
        self.put(".claude/tools/cargo.py", 'home = env.get("CARGO_HOME")\n')
        self.write_manifest(ROWS, external={"CARGO_HOME": "cargo's own"})
        self.assertEqual(self.call("--static")[0], 0)
        self.write_manifest(ROWS, external={"CARGO_HOME": "x", "CARGO_OLD": "y"})
        self.assertIn("stale row: CARGO_OLD", self.call("--static")[1])

    def test_a_knob_default_disagreeing_with_the_code_fails(self):
        rows = [dict(r, default="60") if r["name"] == "DS_WAIT" else r for r in ROWS]
        self.write_manifest(rows)
        code, out = self.call("--static")
        self.assertEqual(code, 1)
        self.assertIn("default drift: DS_WAIT manifest '60', code ['120']", out)

    def test_a_code_default_the_manifest_omits_fails(self):
        rows = [dict(r, default=None) if r["name"] == "DS_REGION" else r for r in ROWS]
        self.write_manifest(rows)
        self.assertIn("default drift: DS_REGION has none", self.call("--static")[1])

    def test_a_config_row_missing_from_the_example_fails(self):
        self.put(".claude/shell/runtime-config.example.zsh", "DS_LANES=2\n")
        out = self.call("--static")[1]
        self.assertIn("example gap: DS_MODEL", out)
        # A launcher-set row is never the config's to set.
        self.assertNotIn("LINEAR_KEY", out)

    def test_a_tool_read_row_the_example_assigns_plainly_fails(self):
        # DS_WAIT is read by a tool, so only an export reaches it; DS_REGION is
        # read by the shell alone, so a plain assignment is fine; a per-command
        # prefix is no profile line.
        self.put(
            ".claude/shell/runtime-config.example.zsh",
            EXAMPLE.replace("# export DS_WAIT=120", "DS_WAIT=120")
            + "# DS_WAIT=1 plan\n# DS_WAIT='a b'\n",
        )
        code, out = self.call("--static")
        self.assertEqual(code, 1)
        # The plain line and the quoted one with a space; never the prefix.
        self.assertEqual(out.count("export gap:"), 2, out)
        self.assertIn("export gap: DS_WAIT", out)

    def test_a_malformed_manifest_exits_2(self):
        for rows in (
            [dict(ROWS[0], kind="secret")],
            [dict(ROWS[0], default="2")],  # required with a default
            [ROWS[0], ROWS[0]],
            # An opaque default would print beside a pinned value.
            [dict(ROWS[3], default="op://v/i/f")],
            # `required_unless` only qualifies a required row, holds strings
            # (the environment's type) and names a row.
            [dict(ROWS[1], required_unless={"DS_REGION": "0"})],
            [dict(ROWS[0], required_unless={"DS_REGION": 0}), ROWS[1]],
            [dict(ROWS[0], required_unless={"DS_NOWHERE": "0"})],
        ):
            with self.subTest(rows=rows):
                self.write_manifest(rows)
                self.assertEqual(self.call("--static")[0], 2)

    def test_a_maps_to_row_matching_shell_and_script_is_in_sync(self):
        self.map_wait('  export ITERM_WAIT="${DS_WAIT:-120}"\n', "${ITERM_WAIT:-120}")
        code, out = self.call("--static")
        self.assertEqual(code, 0, out)

    def test_a_maps_to_script_default_disagreeing_fails(self):
        self.map_wait('  export ITERM_WAIT="${DS_WAIT:-120}"\n', "${ITERM_WAIT:-30}")
        code, out = self.call("--static")
        self.assertEqual(code, 1)
        self.assertIn(
            "mapping drift: DS_WAIT manifest '120', "
            ".claude/scripts/wait.sh ITERM_WAIT ['30']",
            out,
        )

    def test_a_maps_to_the_shell_never_hands_over_fails(self):
        # Named only in a comment, which hands nothing over.
        self.map_wait("  # ITERM_WAIT=${DS_WAIT}\n", "${ITERM_WAIT:-120}")
        out = self.call("--static")[1]
        self.assertIn(
            "mapping gap: no shell init line hands DS_WAIT to ITERM_WAIT", out
        )

    def test_a_line_naming_both_without_assigning_is_no_hand_over(self):
        # Mentions both names, and a longer DS name, but assigns neither.
        self.map_wait(
            '  echo "$ITERM_WAIT ${DS_WAITER:-1} ${DS_WAIT}"\n', "${ITERM_WAIT:-120}"
        )
        out = self.call("--static")[1]
        self.assertIn(
            "mapping gap: no shell init line hands DS_WAIT to ITERM_WAIT", out
        )

    def test_a_maps_to_file_that_does_not_exist_fails(self):
        self.map_wait('  export ITERM_WAIT="${DS_WAIT:-120}"\n', "${ITERM_WAIT:-120}")
        (self.root / ".claude/scripts/wait.sh").unlink()
        out = self.call("--static")[1]
        self.assertIn(
            "mapping gap: DS_WAIT maps to .claude/scripts/wait.sh, which does not exist",
            out,
        )

    def test_a_maps_to_script_without_a_default_fails(self):
        self.map_wait('  export ITERM_WAIT="${DS_WAIT:-120}"\n', "$ITERM_WAIT")
        out = self.call("--static")[1]
        self.assertIn("mapping gap: .claude/scripts/wait.sh applies no default", out)

    def test_a_malformed_maps_to_exits_2(self):
        for row in (
            dict(ROWS[5], maps_to={"name": "ITERM_WAIT"}),  # no file
            dict(ROWS[5], maps_to="ITERM_WAIT"),
            dict(ROWS[2], maps_to={"file": "x.sh", "name": "Y"}),  # not a knob
            dict(ROWS[5], maps_to={"file": "", "name": "ITERM_WAIT"}),  # empty
            dict(ROWS[5], maps_to={"file": "x.sh", "name": "Y", "z": "1"}),  # extra key
            # A toggle with no default could never pass the check.
            dict(ROWS[4], default=None, maps_to={"file": "x.sh", "name": "Y"}),
        ):
            with self.subTest(row=row):
                self.write_manifest(
                    [row if r["name"] == row["name"] else r for r in ROWS]
                )
                self.assertEqual(self.call("--static")[0], 2)

    def map_wait(self, shell_line: str, script_default: str) -> None:
        """Map DS_WAIT onto a script's ITERM_WAIT, via one init.zsh line."""
        self.put(
            ".claude/shell/init.zsh", SHELL + "_ds_hand() {\n" + shell_line + "}\n"
        )
        self.put(".claude/scripts/wait.sh", f'WAIT="{script_default}"\n')
        maps_to = {"file": ".claude/scripts/wait.sh", "name": "ITERM_WAIT"}
        self.write_manifest(
            [dict(r, maps_to=maps_to) if r["name"] == "DS_WAIT" else r for r in ROWS]
        )

    def test_the_real_tree_is_in_sync(self):
        # The check CI makes, so a drifting edit fails here too.
        out = io.StringIO()
        with redirect_stdout(out):
            code = rc.main(["--static"])
        self.assertEqual(code, 0, out.getvalue())


class LiveTests(Fixture):
    ENV = {
        "DS_LANES": "2",
        "DS_MODEL": "claude-secret-model-1",
        "DS_REF": "op://secret-vault/item/field",
        "DS_WAIT": "300",
        "LINEAR_KEY": "lin_api_secret",
        "DS_STRAY": "1",
        # Cargo's own configuration is never an unknown row.
        "CARGO_INCREMENTAL": "0",
        "HOME": "/Users/me",
    }

    def test_a_rate_table_value_is_never_printed(self):
        manifest = {
            "external": {},
            "variables": [
                {
                    "name": "DROPSET_MODEL_RATES",
                    "kind": "rate-table",
                    "required": False,
                    "default": None,
                }
            ],
        }
        table = "claude-secret-model-1 9.99 1 2 3"
        _, lines, _ = rc.live_rows(manifest, {"DROPSET_MODEL_RATES": table})
        self.assertIn("DROPSET_MODEL_RATES set", lines)
        self.assertFalse(any("9.99" in ln or "claude-secret" in ln for ln in lines))

    def test_rows_report_set_default_and_pinned(self):
        code, out = self.call("--live", env=self.ENV)
        self.assertEqual(code, 0, out)
        self.assertIn("  DS_LANES=2", out)
        self.assertIn("  DS_MODEL set", out)
        self.assertIn("  DS_REGION at default (us-west-2)", out)
        self.assertIn("  pinned: DS_WAIT=300 (default 120)", out)
        self.assertIn("  DS_REF set", out)
        self.assertIn("  unknown: DS_STRAY", out)
        self.assertNotIn("CARGO_INCREMENTAL", out)

    def test_an_opaque_value_is_never_printed(self):
        for argv in (["--live"], ["--live", "--json"]):
            with self.subTest(argv=argv):
                _, out = self.call(*argv, env=self.ENV)
                self.assertNotIn("claude-secret-model-1", out)
                self.assertNotIn("secret-vault", out)

    def test_the_summary_counts_an_unset_optional_row_as_neither(self):
        env = {"DS_LANES": "2", "DS_MODEL": "m"}
        line = json.loads(self.call("--live", "--json", env=env)[1])["line"]
        # DS_LANES, DS_MODEL set; DS_REGION, DS_POOL, DS_WAIT defaulted;
        # DS_REF unset.
        self.assertEqual(line, "config: 5 of 6 rows set or defaulted")

    def test_required_unless_lifts_the_requirement(self):
        env = {k: v for k, v in self.ENV.items() if k != "DS_LANES"}
        code, out = self.call("--live", env={**env, "DS_POOL": "0"})
        self.assertEqual(code, 0, out)
        self.assertIn("  DS_LANES unset", out)

    def test_a_missing_required_row_leads_the_line_and_exits_1(self):
        env = {k: v for k, v in self.ENV.items() if k != "DS_LANES"}
        code, out = self.call("--live", "--json", env=env)
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data["missing"], ["DS_LANES"])
        self.assertTrue(
            data["line"].startswith("config: 1 required missing (DS_LANES)")
        )
        self.assertIn("MISSING DS_LANES", data["rows"])

    def test_an_unexported_tool_read_row_counts_as_missing(self):
        # DS_WAIT is optional but a tool reads it; DS_LANES is required but
        # only the shell reads it, so its plain assignment is fine.
        env = {**self.ENV, rc.UNEXPORTED_ENV: "DS_WAIT DS_LANES"}
        code, out = self.call("--live", "--json", env=env)
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data["missing"], ["DS_WAIT"])
        self.assertIn("UNEXPORTED DS_WAIT", data["rows"])
        self.assertIn("DS_LANES=2", data["rows"])
        self.assertTrue(
            data["line"].startswith("config: 1 assigned but not exported (DS_WAIT)"),
            data["line"],
        )

    def test_a_missing_and_an_unexported_row_are_reported_apart(self):
        env = {k: v for k, v in self.ENV.items() if k != "DS_LANES"}
        env[rc.UNEXPORTED_ENV] = "DS_WAIT"
        data = json.loads(self.call("--live", "--json", env=env)[1])
        self.assertEqual(sorted(data["missing"]), ["DS_LANES", "DS_WAIT"])
        self.assertTrue(
            data["line"].startswith(
                "config: 1 required missing (DS_LANES); "
                "1 assigned but not exported (DS_WAIT)"
            ),
            data["line"],
        )

    def test_names_lists_the_rows_the_config_sets(self):
        code, out = self.call("--names")
        self.assertEqual(code, 0)
        self.assertEqual(
            out.split(),
            ["DS_LANES", "DS_REGION", "DS_MODEL", "DS_REF", "DS_POOL", "DS_WAIT"],
        )


#: The fixture rows mid-rename: every `DS_` row carries its successor, and a
#: launcher-set row carries one the report must leave out.
RENAME_ROWS = [
    dict(r, successor="DROPSET_" + r["name"][3:]) if r["name"].startswith("DS_") else r
    for r in ROWS
] + [
    {
        "name": "DS_KIND",
        "kind": "launcher-set",
        "required": False,
        "default": None,
        "successor": "DROPSET_KIND",
    }
]
RENAME_EXAMPLE = (
    "DROPSET_LANES=2\nDS_LANES=2\nDROPSET_MODEL='<model-id>'\n"
    "DS_MODEL='<model-id>'\nDROPSET_REF='op://<vault>/<item>/<field>'\n"
    "DS_REF='op://<vault>/<item>/<field>'\n# DROPSET_REGION=x\n# DS_REGION=x\n"
    "# export DROPSET_WAIT=120\n# export DS_WAIT=120\n# DROPSET_POOL=0\n"
    "# DS_POOL=0\n"
)


class RenameTests(Fixture):
    OLD = {"DS_LANES": "2", "DS_MODEL": "claude-secret-model-1", "DS_WAIT": "300"}
    NEW = {"DROPSET_" + k[3:]: v for k, v in OLD.items()}

    def setUp(self):
        super().setUp()
        self.write_manifest(RENAME_ROWS)
        self.put(".claude/shell/runtime-config.example.zsh", RENAME_EXAMPLE)
        # The launcher-set row is read, so the static mode has it in sync.
        self.put(".claude/tools/kind.py", 'kind = env.get("DS_KIND")\n')

    def live(self, env):
        code, out = self.call("--live", "--json", env=env)
        return code, json.loads(out)

    def test_old_only_lists_every_new_name_lacking_and_changes_nothing_else(self):
        code, data = self.live(self.OLD)
        self.assertEqual(code, 0)
        self.assertEqual(
            data["rename"]["lacking"],
            ["DROPSET_LANES", "DROPSET_MODEL", "DROPSET_WAIT"],
        )
        self.assertEqual(data["rename"]["line"], "rename: 3 new names lacking")
        # The config report is what it was before the rename existed.
        self.write_manifest(ROWS)
        _, before = self.live(self.OLD)
        for key in ("line", "missing", "rows", "unknown"):
            self.assertEqual(data[key], before[key], key)

    def test_both_equal_prints_the_one_summary_line(self):
        code, out = self.call("--live", env={**self.OLD, **self.NEW})
        self.assertEqual(code, 0, out)
        tail = out.split("rename: ", 1)[1].splitlines()
        self.assertEqual(tail, ["every set name has its DROPSET_ pair, values agree"])

    def test_both_different_names_the_pair_never_its_values(self):
        env = {**self.OLD, **self.NEW, "DROPSET_MODEL": "claude-other-model-2"}
        for argv in (["--live"], ["--live", "--json"]):
            with self.subTest(argv=argv):
                code, out = self.call(*argv, env=env)
                self.assertEqual(code, 0, out)
                self.assertIn("DS_MODEL / DROPSET_MODEL", out)
                self.assertNotIn("claude-secret-model-1", out)
                self.assertNotIn("claude-other-model-2", out)

    def test_new_only_is_still_missing_since_nothing_reads_it(self):
        code, data = self.live(self.NEW)
        self.assertEqual(code, 1)
        self.assertIn("DS_LANES", data["missing"])
        self.assertIn("MISSING DS_MODEL", data["rows"])
        self.assertEqual(data["rename"]["lacking"], [])
        self.assertEqual(
            data["rename"]["ahead"],
            ["DROPSET_LANES", "DROPSET_MODEL", "DROPSET_WAIT"],
        )
        # A successor is known, never an unknown name.
        self.assertEqual(data["unknown"], [])

    def test_a_mixed_profile_prints_each_list_under_its_summary(self):
        env = {
            "DS_LANES": "2",
            "DS_MODEL": "a",
            "DROPSET_MODEL": "b",
            "DROPSET_WAIT": "300",
        }
        code, out = self.call("--live", env=env)
        self.assertEqual(code, 0, out)
        tail = out[out.index("rename: ") :].splitlines()
        self.assertEqual(
            tail,
            [
                "rename: 1 new name lacking; 1 pair differs; "
                "1 new name set ahead of its read",
                "  lacking: DROPSET_LANES",
                "  differs: DS_MODEL / DROPSET_MODEL",
                "  ahead of its read: DROPSET_WAIT",
            ],
        )

    def test_a_per_command_successor_line_needs_no_export(self):
        # `DS_WAIT` is a tool read, yet a `NAME=v cmd` line is no profile line.
        text = RENAME_EXAMPLE + "# DROPSET_WAIT=1 schedule\n# DS_WAIT=1 schedule\n"
        self.put(".claude/shell/runtime-config.example.zsh", text)
        code, out = self.call("--static")
        self.assertEqual(code, 0, out)

    def test_a_launcher_set_pair_is_left_out(self):
        _, data = self.live({**self.OLD, **self.NEW, "DS_KIND": "fresh"})
        self.assertEqual(
            data["rename"]["line"],
            "rename: every set name has its DROPSET_ pair, values agree",
        )

    def test_names_passes_each_successor_after_its_row(self):
        out = self.call("--names")[1].split()
        self.assertEqual(out[:2], ["DS_LANES", "DROPSET_LANES"])
        self.assertNotIn("DROPSET_KIND", out)

    def test_the_static_mode_is_in_sync(self):
        code, out = self.call("--static")
        self.assertEqual(code, 0, out)

    def test_a_successor_read_early_fails(self):
        self.put(".claude/tools/early.py", 'm = env.get("DROPSET_MODEL")\n')
        self.put(
            ".claude/shell/init.zsh",
            SHELL + '# $DROPSET_WAIT in a comment is no read\necho "$DROPSET_LANES"\n',
        )
        code, out = self.call("--static")
        self.assertEqual(code, 1)
        self.assertIn(
            "early read: DROPSET_MODEL (.claude/tools/early.py:1) before its rename",
            out,
        )
        self.assertIn("early read: DROPSET_LANES (.claude/shell/init.zsh:", out)
        self.assertNotIn("DROPSET_WAIT", out)

    def test_a_product_dropset_name_is_no_early_read(self):
        self.put(".claude/tools/db.py", 'url = env.get("DROPSET_DB_URL")\n')
        self.assertEqual(self.call("--static")[0], 0)

    def test_the_example_shows_each_successor_first_and_exported_alike(self):
        cases = {
            "DS_LANES=2\n": "example gap: DROPSET_LANES (for DS_LANES)",
            "DS_LANES=2\nDROPSET_LANES=2\n": "example order: DROPSET_LANES",
            "# DROPSET_WAIT=120\n": "export gap: DROPSET_WAIT",
        }
        for drop_in, want in cases.items():
            with self.subTest(want=want):
                text = RENAME_EXAMPLE.replace("DROPSET_LANES=2\nDS_LANES=2\n", "")
                if want.startswith("export"):
                    text = RENAME_EXAMPLE.replace("# export DROPSET_WAIT=120\n", "")
                text = drop_in + text
                self.put(".claude/shell/runtime-config.example.zsh", text)
                code, out = self.call("--static")
                self.assertEqual(code, 1)
                self.assertIn(want, out)

    def test_a_live_ds_row_without_a_successor_fails_mid_migration(self):
        rows = [
            {k: v for k, v in r.items() if k != "successor"}
            if r["name"] == "DS_REGION"
            else r
            for r in RENAME_ROWS
        ]
        self.write_manifest(rows)
        code, out = self.call("--static")
        self.assertEqual(code, 1)
        self.assertIn("successor gap: DS_REGION names no DROPSET_ successor", out)
        # --live still runs on it: the gap is a static problem only.
        self.assertEqual(self.call("--live", env=self.OLD)[0], 0)

    def test_a_successor_must_keep_the_suffix(self):
        for row in (
            dict(ROWS[1], successor="DROPSET_ZONE"),
            dict(ROWS[1], kind="retired", successor="DROPSET_REGION"),
            dict(ROWS[-1], successor="DROPSET_KEY"),
        ):
            with self.subTest(row=row["name"], kind=row["kind"]):
                self.write_manifest([row])
                code, _ = self.call("--names")
                self.assertEqual(code, 2)


class NativeTests(Fixture):
    """A row named in the new prefix from the start, with no old name."""

    ROW = {"name": "DROPSET_CAP", "kind": "knob", "required": False, "default": None}

    def setUp(self):
        super().setUp()
        self.write_manifest(ROWS + [self.ROW])
        self.put(".claude/tools/cap.py", 'cap = env.get("DROPSET_CAP")\n')
        self.put(
            ".claude/shell/runtime-config.example.zsh",
            EXAMPLE + "# export DROPSET_CAP=4\n",
        )

    def test_a_native_row_read_and_shown_exported_is_in_sync(self):
        code, out = self.call("--static")
        self.assertEqual(code, 0, out)

    def test_a_native_row_read_nowhere_is_stale(self):
        self.put(".claude/tools/cap.py", "cap = None\n")
        self.assertIn(
            "stale row: DROPSET_CAP is read nowhere", self.call("--static")[1]
        )

    def test_a_native_row_missing_from_the_example_fails(self):
        self.put(".claude/shell/runtime-config.example.zsh", EXAMPLE)
        self.assertIn("example gap: DROPSET_CAP", self.call("--static")[1])

    def test_a_native_row_a_tool_reads_must_be_shown_exported(self):
        self.put(
            ".claude/shell/runtime-config.example.zsh", EXAMPLE + "# DROPSET_CAP=4\n"
        )
        self.assertIn("export gap: DROPSET_CAP", self.call("--static")[1])

    def test_an_unlisted_dropset_name_is_still_no_read(self):
        # Only a manifest row is matched by name; product names stay out.
        self.put(".claude/tools/db.py", 'url = env.get("DROPSET_DB_URL")\n')
        manifest = json.loads((self.root / rc.MANIFEST).read_text())
        reads = rc.scan(self.root, rc.native_names(manifest))
        self.assertNotIn("DROPSET_DB_URL", reads.sites)
        self.assertIn("DROPSET_CAP", reads.sites)


if __name__ == "__main__":
    unittest.main()
