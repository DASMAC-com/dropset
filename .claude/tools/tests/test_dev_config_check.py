#!/usr/bin/env python3
"""Unit tests for ``dev_config_check.py`` (stdlib ``unittest``; no pytest).

Each failure the check names has a fixture here: a small tree built in a
temp directory (manifest, example, shell init, a tool, a skill), so nothing
depends on the real manifest. Two cases run against the committed files: the
new manifest carries exactly one row per live row of the old one, and the
real tree passes ``--static``, the check CI makes.
"""

from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import dev_config_check as dcc

ROWS = [
    {
        "key": "fleet.total",
        "kind": "knob",
        "default": None,
        "env": "DS_FLEET_TOTAL",
        "required": True,
    },
    {
        "key": "gate.slots",
        "kind": "knob",
        "default": 4,
        "env": "DS_GATE_SLOTS",
        "required": False,
    },
    {
        "key": "cargo_pool.enabled",
        "kind": "toggle",
        "default": True,
        "env": "DS_CARGO_POOL",
        "required": False,
    },
    {
        "key": "cargo_pool.lanes",
        "kind": "knob",
        "default": None,
        "env": "DS_CARGO_LANES",
        "required": True,
        "required_unless": {"cargo_pool.enabled": False},
    },
    {
        "key": "models.advisor",
        "kind": "model-id",
        "default": None,
        "env": "DS_MODEL_ADVISOR",
        "pinned": True,
        "required": True,
    },
    {
        "key": "secrets.linear_api_key_ref",
        "kind": "secret-ref",
        "default": None,
        "env": "DS_OP_LINEAR_REF",
        "pinned": True,
        "required": True,
    },
    {
        "key": "linear.team_id",
        "kind": "linear-id",
        "default": None,
        "required": True,
    },
]

ENVIRONMENT = [{"kind": "launcher-set", "name": "DROPSET_PLAN_DATE"}]

SHELL = """\
# DS_GATE_SLOTS in a comment is not a read.
_ds_launch() {
  slots="${DS_GATE_SLOTS:-4}"
  [[ "${DS_CARGO_POOL:-1}" == 0 ]] || lanes="$DS_CARGO_LANES"
  eval "$(python3 .claude/tools/dev_config.py shell models.advisor secrets.linear_api_key_ref)"
  op read "$DS_OP_LINEAR_REF" "$DS_MODEL_ADVISOR"
}
"""

TOOL = """\
import dev_config
total = dev_config.require("fleet.total")
"""

SKILL = """\
Run `python3 .claude/tools/dev_config.py get linear.team_id` for the team.
"""

EXAMPLE = """\
[cargo_pool]
enabled = true
lanes = 4

[fleet]
total = 6

[gate]
slots = 4

[linear]
team_id = "<team-uuid>"

[models]
advisor = "<advisor-model-id>"

[secrets]
linear_api_key_ref = "op://<vault>/<item>/credential"
"""

FILE = """\
[fleet]
total = 6

[cargo_pool]
lanes = 3

[gate]
slots = 9

[models]
advisor = "secret-model-name"

[secrets]
linear_api_key_ref = "op://Private/linear-item/credential"
"""

SECRET_VALUES = ("secret-model-name", "linear-item", "team-uuid-value")


class Tree:
    """A fixture checkout; each part may be overridden per test."""

    def __init__(self, root: Path, rows=None, **parts: str) -> None:
        self.root = root
        self.write_manifest(ROWS if rows is None else rows)
        names = {
            "example": dcc.EXAMPLE,
            "shell": dcc.SHELL_FILES[0],
            "tool": Path(".claude/tools/reader.py"),
            "skill": Path(".claude/skills/team/SKILL.md"),
        }
        texts = {"example": EXAMPLE, "shell": SHELL, "tool": TOOL, "skill": SKILL}
        texts.update(parts)
        for part, text in texts.items():
            rel = names[part]
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")

    def write_manifest(self, rows, environment=None) -> None:
        path = self.root / dcc.MANIFEST
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {"rows": rows, "environment": environment or ENVIRONMENT}
        path.write_text(json.dumps(body), encoding="utf-8")

    def run(self, *argv: str, env=None) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = dcc.main(list(argv), env=env or {}, root=self.root)
        return code, out.getvalue() + err.getvalue()


def rows_with(target: str, **changes) -> list[dict]:
    rows = copy.deepcopy(ROWS)
    for row in rows:
        if row["key"] == target:
            row.update(changes)
    return rows


class StaticTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def static(self, rows=None, **parts) -> tuple[int, str]:
        return Tree(self.root, rows, **parts).run("--static")

    def test_clean_tree_passes(self) -> None:
        code, out = self.static()
        self.assertEqual(code, 0, out)
        self.assertIn("0 problem(s) over 7 rows", out)

    def test_unknown_getter_key(self) -> None:
        tool = TOOL + 'x = dev_config.get("fleet.nonexistent")\n'
        code, out = self.static(tool=tool)
        self.assertEqual(code, 1)
        self.assertIn("unknown key: fleet.nonexistent (.claude/tools/reader.py:3)", out)

    def test_bare_getter_in_an_importing_file_is_a_read(self) -> None:
        tool = "from dev_config import require\ntotal = require('fleet.nonexistent')\n"
        tool += 'd = {}.get("not.a_section")\n'
        code, out = self.static(tool=tool)
        self.assertIn("unknown key: fleet.nonexistent", out)
        self.assertNotIn("not.a_section", out)

    def test_aliased_and_instance_getters_are_reads(self) -> None:
        tool = TOOL + "import dev_config as dc\n"
        tool += 'a = dc.require("models.advisor")\n'
        tool += 'b = dc.DevConfig().get("fleet.nonexistent")\n'
        code, out = self.static(tool=tool)
        self.assertIn("pinned read: models.advisor is read outside the launcher", out)
        self.assertIn("unknown key: fleet.nonexistent (.claude/tools/reader.py:5)", out)

    def test_unknown_cli_key_in_a_skill(self) -> None:
        skill = "`python3 .claude/tools/dev_config.py get linear.team`\n"
        code, out = self.static(skill=skill)
        self.assertIn("unknown key: linear.team (.claude/skills/team/SKILL.md:1)", out)

    def test_cli_with_a_quoted_path_stops_at_a_redirect(self) -> None:
        skill = 'python3 "$t/dev_config.py" get linear.team_id > out.txt # see a.md\n'
        code, out = self.static(skill=skill)
        self.assertEqual(code, 0, out)

    def test_cli_quoted_keys_are_reads(self) -> None:
        skill = (
            "dev_config.py shell 'linear.tem' \"models.advisor\" fleet.nonexistent\n"
        )
        code, out = self.static(skill=skill)
        self.assertIn("unknown key: linear.tem", out)
        self.assertIn("unknown key: fleet.nonexistent", out)
        self.assertIn("pinned read: models.advisor", out)

    def test_cli_with_a_quoted_path_is_a_read(self) -> None:
        skill = 'python3 "$t/dev_config.py" get linear.tem\n'
        code, out = self.static(skill=skill)
        self.assertIn("unknown key: linear.tem", out)

    def test_stale_row(self) -> None:
        code, out = self.static(skill="nothing here\n")
        self.assertEqual(code, 1)
        self.assertIn("stale row: linear.team_id is read nowhere", out)

    def test_env_read_alone_keeps_a_row_live(self) -> None:
        code, out = self.static(
            skill="Run `printenv LINEAR_TEAM_ID`.\n",
            rows=rows_with("linear.team_id", env="LINEAR_TEAM_ID"),
        )
        self.assertEqual(code, 0, out)

    def test_the_shell_helper_reads_across_a_continuation(self) -> None:
        shell = (
            "_ds_go() {\n  local x\n  _ds_cfg models.advisor \\\n"
            "    secrets.linear_api_key_ref fleet.nonexistent || return 1\n}\n"
        )
        code, out = self.static(
            shell=shell, rows=rows_with("gate.slots", env=None, default=None)
        )
        self.assertIn("unknown key: fleet.nonexistent (.claude/shell/init.zsh:3)", out)
        self.assertNotIn("models.advisor is read nowhere", out)
        self.assertNotIn("secrets.linear_api_key_ref is read nowhere", out)
        self.assertNotIn("pinned read", out)

    def test_moved_row_still_read_by_env(self) -> None:
        code, out = self.static(rows=rows_with("gate.slots", moved=True))
        self.assertEqual(code, 1)
        self.assertIn("moved row: gate.slots still read as DS_GATE_SLOTS", out)

    def test_pinned_read_outside_the_launcher(self) -> None:
        tool = TOOL + 'm = dev_config.get("models.advisor")\n'
        code, out = self.static(tool=tool)
        self.assertEqual(code, 1)
        self.assertIn(
            "pinned read: models.advisor is read outside the launcher"
            " (.claude/tools/reader.py:3)",
            out,
        )
        self.assertNotIn(".claude/shell/init.zsh", out)

    def test_default_drift_against_a_shell_default(self) -> None:
        code, out = self.static(rows=rows_with("gate.slots", default=5))
        self.assertEqual(code, 1)
        self.assertIn("default drift: gate.slots manifest 5, code ['4']", out)

    def test_default_compares_typed(self) -> None:
        # The shell's `1` is the toggle `true`, its `4` the knob 4.
        code, out = self.static()
        self.assertNotIn("default drift", out)

    def test_default_drift_against_a_tool_default(self) -> None:
        tool = TOOL + 'w = knob("DS_FLEET_TOTAL", 8)\n'
        code, out = self.static(tool=tool)
        self.assertIn(
            "default drift: fleet.total has none, the code applies ['8']", out
        )

    def test_example_gap(self) -> None:
        example = EXAMPLE.replace("[gate]\nslots = 4\n", "")
        code, out = self.static(example=example)
        self.assertEqual(code, 1)
        self.assertIn("example gap: gate.slots is not set", out)

    def test_example_extra(self) -> None:
        code, out = self.static(example=EXAMPLE + "\n[typo]\nkey = 1\n")
        self.assertIn("example extra: typo in", out)

    def test_example_invalid(self) -> None:
        example = EXAMPLE.replace("slots = 4", 'slots = ["4"]')
        code, out = self.static(example=example)
        self.assertIn("example invalid:", out)
        self.assertIn("gate.slots is not a valid knob", out)

    def test_example_with_a_pasted_token_is_invalid(self) -> None:
        example = EXAMPLE.replace(
            "op://<vault>/<item>/credential", "lin_api_" + "x" * 40
        )
        code, out = self.static(example=example)
        self.assertIn("holds a token", out)
        self.assertNotIn("x" * 40, out)

    def test_example_unreadable(self) -> None:
        code, out = self.static(example="[gate\n")
        self.assertIn("example unreadable:", out)

    def test_example_with_a_value_for_a_section_is_invalid(self) -> None:
        example = "gate = 4\n" + EXAMPLE.replace("[gate]\nslots = 4\n", "")
        code, out = self.static(example=example)
        self.assertEqual(code, 1)
        self.assertIn("example invalid: gate is set as a value", out)


class ManifestTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def assert_manifest_error(self, rows, needle: str, environment=None) -> None:
        tree = Tree(self.root, rows)
        tree.write_manifest(rows, environment)
        code, out = tree.run("--static")
        self.assertEqual(code, 2, out)
        self.assertIn(needle, out)

    def test_secrets_name_without_ref(self) -> None:
        rows = rows_with("secrets.linear_api_key_ref", key="secrets.linear_api_key")
        self.assert_manifest_error(rows, "under [secrets] without _ref")

    def test_required_must_be_a_bool(self) -> None:
        self.assert_manifest_error(
            rows_with("gate.slots", required="no"), "`required` must be"
        )

    def test_opaque_or_required_row_carries_no_default(self) -> None:
        self.assert_manifest_error(
            rows_with("models.advisor", default="m"), "only an optional knob"
        )
        self.assert_manifest_error(
            rows_with("fleet.total", default=6), "only an optional knob"
        )

    def test_env_name_shared(self) -> None:
        self.assert_manifest_error(
            rows_with("gate.slots", env="DS_FLEET_TOTAL"), "DS_FLEET_TOTAL is"
        )

    def test_required_unless_names_a_row(self) -> None:
        rows = rows_with("cargo_pool.lanes", required_unless={"pool.on": False})
        self.assert_manifest_error(rows, "names pool.on, not a row")

    def test_pinned_and_moved_must_be_bools(self) -> None:
        self.assert_manifest_error(
            rows_with("gate.slots", pinned="yes"), "`pinned` and `moved`"
        )
        self.assert_manifest_error(
            rows_with("gate.slots", moved=1), "`pinned` and `moved`"
        )

    def test_env_must_be_an_environment_name(self) -> None:
        self.assert_manifest_error(
            rows_with("gate.slots", env="ds_gate_slots"), "`env` is an environment"
        )

    def test_required_unless_only_on_a_required_row(self) -> None:
        self.assert_manifest_error(
            rows_with("gate.slots", required_unless={"cargo_pool.enabled": False}),
            "`required_unless` is a map on a required row",
        )
        self.assert_manifest_error(
            rows_with("cargo_pool.lanes", required_unless=["cargo_pool.enabled"]),
            "`required_unless` is a map on a required row",
        )

    def test_environment_entry_must_be_an_environment_name(self) -> None:
        self.assert_manifest_error(
            ROWS, "environment: 'bad' is not an environment name", [{"name": "bad"}]
        )

    def test_environment_entry_listed_twice(self) -> None:
        self.assert_manifest_error(
            ROWS, "DROPSET_PLAN_DATE is listed twice", ENVIRONMENT + ENVIRONMENT
        )

    def test_environment_name_collides_with_a_row_env(self) -> None:
        self.assert_manifest_error(
            ROWS,
            "environment: DS_FLEET_TOTAL is fleet.total's env too",
            [{"name": "DS_FLEET_TOTAL"}],
        )

    def test_unreadable_manifest(self) -> None:
        tree = Tree(self.root)
        (self.root / dcc.MANIFEST).write_text("{", encoding="utf-8")
        code, out = tree.run("--static")
        self.assertEqual(code, 2)
        self.assertIn("malformed", out)


class LiveTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tree = Tree(self.root)
        self.file = self.root / "dev.toml"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def live(self, text: str, *extra: str, env=None) -> tuple[int, str]:
        self.file.write_text(text, encoding="utf-8")
        return self.tree.run("--live", "--file", str(self.file), *extra, env=env)

    def test_missing_required_row_fails(self) -> None:
        code, out = self.live(FILE)
        self.assertEqual(code, 1)
        self.assertIn("MISSING: linear.team_id", out)
        self.assertIn("1 required missing", out)

    def test_required_unless_lifts_the_requirement(self) -> None:
        text = FILE.replace("lanes = 3", "enabled = false")
        text += '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text)
        self.assertEqual(code, 0, out)
        self.assertNotIn("MISSING", out)

    def test_unknown_key_is_named_and_does_not_fail(self) -> None:
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n[fleet.extra]\nx = 1\n'
        code, out = self.live(text.replace("[fleet]\n", "[fleet]\nnonexistent = 2\n"))
        self.assertEqual(code, 0, out)
        self.assertIn("unknown: fleet.nonexistent", out)
        self.assertIn("unknown: fleet.extra\n", out)

    def test_a_mistyped_rate_table_never_prints_a_model_id(self) -> None:
        text = FILE + '\n[models.rate]\n"vendor.model-v1:0" = { input = 1.0 }\n'
        text += '[models.rates]\n"vendor.model-v2:0" = { input = 1.0, output = 2.0,'
        text += " cache_read = 0.1, cache_write_1h = 2.5 }\n"
        rows = ROWS + [{"key": "models.rates", "kind": "rate-table", "required": False}]
        self.tree.write_manifest(rows)
        code, out = self.live(text)
        self.assertIn("unknown: models.rate\n", out)
        self.assertNotIn("vendor", out)

    def test_an_unknown_key_that_is_no_plain_name_is_masked(self) -> None:
        text = FILE.replace("[fleet]\n", '[fleet]\n"vendor.model-v1" = 1\n')
        code, out = self.live(text)
        self.assertIn("unknown: fleet.<key>", out)
        self.assertNotIn("vendor", out)

    def test_an_unset_toggle_equals_an_environment_zero(self) -> None:
        rows = ROWS + [
            {
                "key": "upkeep.skip",
                "kind": "toggle",
                "default": None,
                "env": "DS_SKIP_UPKEEP",
                "required": False,
            }
        ]
        self.tree.write_manifest(rows)
        code, out = self.live(FILE, env={"DS_SKIP_UPKEEP": "0"})
        self.assertNotIn("upkeep.skip (", out)
        code, out = self.live(FILE, env={"DS_SKIP_UPKEEP": "1"})
        self.assertIn("differs: upkeep.skip (DS_SKIP_UPKEEP)", out)

    def test_an_unparsable_environment_value_differs_unprinted(self) -> None:
        code, out = self.live(FILE, env={"DS_CARGO_POOL": "maybe-later"})
        self.assertIn("differs: cargo_pool.enabled (DS_CARGO_POOL)", out)
        self.assertNotIn("maybe-later", out)

    def test_differs_names_the_key_never_the_value(self) -> None:
        env = {
            "DS_GATE_SLOTS": "4",
            "DS_FLEET_TOTAL": "6",
            "DS_MODEL_ADVISOR": "other-model",
            "DS_CARGO_POOL": "1",
        }
        code, out = self.live(FILE, env=env)
        self.assertIn("differs: gate.slots (DS_GATE_SLOTS)", out)
        self.assertIn("differs: models.advisor (DS_MODEL_ADVISOR)", out)
        self.assertNotIn("fleet.total (", out)
        self.assertNotIn("cargo_pool.enabled (", out)
        self.assertNotIn("other-model", out)

    def test_verbose_prints_knobs_only(self) -> None:
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text, "--verbose")
        self.assertIn("set: gate.slots = 9 (default 4)", out)
        self.assertIn("set: fleet.total = 6 (default none)", out)
        self.assertIn("set: models.advisor\n", out)
        self.assertIn("set: linear.team_id\n", out)
        for value in SECRET_VALUES:
            self.assertNotIn(value, out)

    def test_unreadable_file_fails_without_a_value(self) -> None:
        code, out = self.live('[models]\nadvisor = "secret-model-name"\n[gate\n')
        self.assertEqual(code, 1)
        self.assertIn("malformed TOML", out)
        self.assertNotIn("secret-model-name", out)

    def test_absent_file_names_the_example(self) -> None:
        code, out = self.tree.run("--live", "--file", str(self.root / "nope.toml"))
        self.assertEqual(code, 1)
        self.assertIn("dev.example.toml", out)

    def test_json_leads_with_the_missing_row(self) -> None:
        code, out = self.live(FILE, "--json")
        data = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual(data["missing"], ["linear.team_id"])
        self.assertTrue(data["line"].startswith("config: MISSING linear.team_id; "))
        for value in SECRET_VALUES:
            self.assertNotIn(value, out)

    def test_json_clean_and_unreadable(self) -> None:
        code, out = self.live(
            FILE + '\n[linear]\nteam_id = "team-uuid-value"\n', "--json"
        )
        self.assertEqual((code, json.loads(out)["missing"]), (0, []))
        code, out = self.live(
            '[models]\nadvisor = "secret-model-name"\n[gate\n', "--json"
        )
        data = json.loads(out)
        self.assertEqual(code, 1)
        self.assertIn("malformed TOML", data["error"])
        self.assertNotIn("secret-model-name", out)


class CommittedTest(unittest.TestCase):
    OLD = dcc.REPO / ".claude/shell/runtime-config.manifest.json"

    def test_every_live_old_row_has_exactly_one_new_row(self) -> None:
        old = json.loads(self.OLD.read_text(encoding="utf-8"))
        new = json.loads((dcc.REPO / dcc.MANIFEST).read_text(encoding="utf-8"))
        envs = [r.get("env") for r in new["rows"]]
        envs += [e["name"] for e in new["environment"]]
        for row in old["variables"]:
            name = row["name"]
            if row["kind"] == "retired" or name in new["external"]:
                continue
            with self.subTest(name=name):
                self.assertEqual(envs.count(name), 1)
        live = {r["name"] for r in old["variables"] if r["kind"] != "retired"}
        # A moved row has left the environment, so its old row is gone; it
        # keeps its `env` name only for `import-env`.
        moved = {r["env"] for r in new["rows"] if r.get("moved") and r.get("env")}
        self.assertEqual(moved & live, set())
        self.assertEqual({e for e in envs if e} - live - moved, set())

    def test_real_tree_passes_static(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = dcc.main(["--static"], env={})
        self.assertEqual(code, 0, out.getvalue())


if __name__ == "__main__":
    unittest.main()
