#!/usr/bin/env python3
"""Unit tests for ``dev_config_check.py`` (stdlib ``unittest``; no pytest).

Each failure the check names has a fixture here: a small tree built in a
temp directory (manifest, template, shell init, a tool, a skill, a shell
profile), so nothing depends on the real manifest. Two cases run against the
committed files: the manifest loads with the retired secret names listed, and
the real tree passes ``check``, the check CI makes.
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
        "required": True,
    },
    {
        "key": "gate.slots",
        "kind": "knob",
        "default": 4,
        "required": False,
    },
    {
        "key": "cargo_pool.enabled",
        "kind": "toggle",
        "default": True,
        "required": False,
    },
    {
        "key": "cargo_pool.lanes",
        "kind": "knob",
        "default": None,
        "required": True,
        "required_unless": {"cargo_pool.enabled": False},
    },
    {
        "key": "models.advisor",
        "kind": "model-id",
        "default": None,
        "pinned": True,
        "required": True,
    },
    {
        "key": "secrets.linear_api_key_ref",
        "kind": "secret-ref",
        "default": None,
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

for _row in ROWS:
    _row["desc"] = f"The {_row['key']} test row"

ENVIRONMENT = [{"kind": "launcher-set", "name": "DROPSET_DAILY_DATE"}]
RETIRED = ["DROPSET_FLEET_TOTAL", "LINEAR_API_KEY"]

SHELL = """\
# _dropset_cfg fleet.missing in a comment is not a read.
_dropset_launch() {
  _dropset_cfg gate.slots cargo_pool.enabled cargo_pool.lanes
  eval "$(python3 .claude/tools/dev_config.py shell models.advisor secrets.linear_api_key_ref)"
  op read "$secrets_linear_api_key_ref" "$models_advisor"
}
"""

TOOL = """\
import dev_config
total = dev_config.require("fleet.total")
"""

SKILL = """\
Run `python3 .claude/tools/dev_config.py get linear.team_id` for the team.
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


def tuning_text(rows, skip=(), extra=()) -> str:
    """A tuning doc with one line per live knob or toggle row of ``rows``."""
    keys = [
        r["key"]
        for r in rows
        if r["kind"] in ("knob", "toggle") and not r.get("retired")
    ]
    lines = [f"* `{k}`: what it moves." for k in [*keys, *extra] if k not in skip]
    return "# Tuning\n\n## What can be tuned\n\n" + "\n".join(lines) + "\n\n## After\n"


class Tree:
    """A fixture checkout; each part may be overridden per test."""

    def __init__(self, root: Path, rows=None, **parts: str) -> None:
        self.root = root
        self.write_manifest(ROWS if rows is None else rows)
        names = {
            "template": dcc.TEMPLATE,
            "shell": dcc.SHELL_FILES[0],
            "tool": Path(".claude/tools/reader.py"),
            "skill": Path(".claude/skills/team/SKILL.md"),
            "tuning": dcc.TUNING_DOC,
            "make": dcc.MAKE_FILES[0],
        }
        texts = {"template": self.generated(), "shell": SHELL, "tool": TOOL}
        texts["tuning"] = tuning_text(rows if rows is not None else ROWS)
        texts["skill"] = SKILL
        texts.update(parts)
        for part, text in texts.items():
            rel = names[part]
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")

    def generated(self) -> str:
        """The template the manifest generates, empty when it cannot."""
        try:
            return dcc.generate(dcc.load(self.root / dcc.MANIFEST))
        except (dcc.ManifestError, dcc.TemplateError, KeyError):
            return ""

    def write_manifest(self, rows, environment=None, retired=None) -> None:
        path = self.root / dcc.MANIFEST
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {"rows": rows, "environment": environment or ENVIRONMENT}
        body["retired"] = RETIRED if retired is None else retired
        path.write_text(json.dumps(body), encoding="utf-8")

    def run(self, *argv: str, env=None, command="check") -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = dcc.main(list(argv), env=env or {}, root=self.root, command=command)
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
        return Tree(self.root, rows, **parts).run()

    def test_clean_tree_passes(self) -> None:
        code, out = self.static()
        self.assertEqual(code, 0, out)
        self.assertIn("0 problem(s) over 7 rows", out)

    def test_retired_prefix_fails_wherever_it_is_scanned(self) -> None:
        # The old spelling is assembled so this file does not hold it.
        old = "D" + "S"
        func = "_" + old.lower() + "_claude"
        var = old + "_FLEET_TOTAL"
        code, out = self.static(
            tool=TOOL + f"# {func} reads {var}\n",
            skill=f"run `{func}`\n",
            shell=SHELL + f"{func}() {{ :; }}\n",
        )
        self.assertEqual(code, 1)
        self.assertIn("retired prefix: the old short prefix is named", out)
        self.assertIn(".claude/tools/reader.py:3)", out)
        self.assertIn(".claude/skills/team/SKILL.md:1)", out)
        self.assertIn(".claude/shell/init.zsh:", out)

    def test_finder_litter_and_the_new_prefix_pass(self) -> None:
        code, out = self.static(
            tool=TOOL + "# _dropset_claude, DROPSET_X and .DS_Store are fine\n"
        )
        self.assertEqual(code, 0, out)

    def test_a_makefile_read_counts_and_an_unknown_key_there_fails(self) -> None:
        recipe = "\t$(shell python3 .claude/tools/dev_config.py get {})\n"
        code, out = self.static(make=recipe.format("fleet.nonexistent"))
        self.assertEqual(code, 1)
        self.assertIn("unknown key: fleet.nonexistent (Makefile:1)", out)
        # A key read only there is no longer a stale row.
        rows = rows_with("gate.slots", desc="The gate.slots test row")
        shell = SHELL.replace("gate.slots ", "")
        code, out = self.static(rows, shell=shell, make=recipe.format("gate.slots"))
        self.assertEqual(code, 0, out)

    def test_a_row_hint_replaces_the_kind_placeholder_in_the_template(self) -> None:
        hint = '"<account>.1password.com"'
        rows = rows_with("secrets.linear_api_key_ref", hint=hint)
        text = Tree(self.root, rows).generated()
        self.assertIn(f"# linear_api_key_ref = {hint}", text)
        self.assertNotIn("op://<vault>", text)
        code, out = self.static(rows)
        self.assertEqual(code, 0, out)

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

    def test_a_knob_with_no_tuning_line_fails(self) -> None:
        text = tuning_text(ROWS, skip=("gate.slots",))
        code, out = self.static(tuning=text)
        self.assertEqual(code, 1)
        self.assertIn("tuning: gate.slots has no line in", out)

    def test_a_tuning_line_for_a_dropped_key_fails(self) -> None:
        text = tuning_text(ROWS, extra=("gate.gone",))
        code, out = self.static(tuning=text)
        self.assertEqual(code, 1)
        self.assertIn("tuning: docs/conventions/tuning.md lists gate.gone", out)

    def test_a_line_outside_the_section_does_not_count(self) -> None:
        text = tuning_text(ROWS, skip=("gate.slots",)) + "* `gate.slots`: x\n"
        code, out = self.static(tuning=text)
        self.assertIn("tuning: gate.slots has no line in", out)

    def test_a_missing_tuning_doc_fails(self) -> None:
        tree = Tree(self.root)
        (self.root / dcc.TUNING_DOC).unlink()
        code, out = tree.run()
        self.assertEqual(code, 1)
        self.assertIn("tuning: docs/conventions/tuning.md is missing", out)

    def test_stale_row(self) -> None:
        code, out = self.static(skill="nothing here\n")
        self.assertEqual(code, 1)
        self.assertIn("stale row: linear.team_id is read nowhere", out)

    def test_an_environment_read_does_not_keep_a_row_live(self) -> None:
        code, out = self.static(skill="Run `printenv LINEAR_TEAM_ID`.\n")
        self.assertEqual(code, 1)
        self.assertIn("stale row: linear.team_id is read nowhere", out)

    def test_the_shell_helper_reads_across_a_continuation(self) -> None:
        shell = (
            "_dropset_go() {\n  local x\n  _dropset_cfg models.advisor \\\n"
            "    secrets.linear_api_key_ref fleet.nonexistent || return 1\n}\n"
        )
        code, out = self.static(shell=shell)
        self.assertIn("unknown key: fleet.nonexistent (.claude/shell/init.zsh:3)", out)
        self.assertNotIn("models.advisor is read nowhere", out)
        self.assertNotIn("secrets.linear_api_key_ref is read nowhere", out)
        self.assertNotIn("pinned read", out)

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

    def test_the_cost_check_alone_may_read_a_pinned_key(self) -> None:
        """The named exception is by tool and key: `fleet_cost.py` reads a
        model tier, while the same read from any other tool is refused."""
        tree = Tree(self.root)
        read = TOOL + 'm = dev_config.get("models.advisor")\n'
        for name in ("fleet_cost.py", "other.py"):
            (self.root / ".claude/tools" / name).write_text(read, encoding="utf-8")
        code, out = tree.run()
        self.assertEqual(code, 1)
        self.assertIn("is read outside the launcher (.claude/tools/other.py:3)", out)
        self.assertNotIn("fleet_cost.py", out)

    def test_a_makefile_may_read_only_the_account_key_of_the_pinned_ones(self) -> None:
        recipe = "\t$(shell python3 .claude/tools/dev_config.py shell {})\n"
        code, out = self.static(make=recipe.format("models.advisor"))
        self.assertEqual(code, 1)
        self.assertIn("pinned read: models.advisor is read outside the launcher", out)
        self.assertIn("(Makefile:1)", out)

    def test_the_exceptions_are_the_model_tiers_and_the_make_account(self) -> None:
        self.assertEqual(
            {(p.name, k) for p, k in dcc.PINNED_READ_EXCEPTIONS},
            {
                *(
                    ("fleet_cost.py", f"models.{t}")
                    for t in ("advisor", "background", "executor", "helper")
                ),
                ("Makefile", "secrets.onepassword_account_ref"),
            },
        )

    def test_template_one_byte_changed_is_stale(self) -> None:
        template = Tree(self.root).generated()
        code, out = self.static(template=template + " ")
        self.assertEqual(code, 1)
        self.assertIn("template stale:", out)
        self.assertIn(dcc.REGENERATE, out)

    def test_row_added_with_no_regenerate_is_stale(self) -> None:
        template = Tree(self.root).generated()
        extra = {
            "key": "gate.extra",
            "kind": "knob",
            "default": 1,
            "required": False,
            "desc": "Another row",
        }
        code, out = self.static(ROWS + [extra], template=template)
        self.assertEqual(code, 1)
        self.assertIn("template stale:", out)

    def test_template_unreadable(self) -> None:
        tree = Tree(self.root)
        (self.root / dcc.TEMPLATE).unlink()
        code, out = tree.run()
        self.assertEqual(code, 1)
        self.assertIn("template unreadable:", out)

    def test_desc_removed(self) -> None:
        rows = copy.deepcopy(ROWS)
        del rows[0]["desc"]
        code, out = self.static(rows)
        self.assertEqual(code, 1)
        self.assertIn("desc missing: fleet.total", out)

    def test_desc_empty_long_or_multiline(self) -> None:
        for desc, needle in (
            ("", "desc missing: gate.slots"),
            ("x" * 73, "desc invalid: gate.slots is over 72 characters"),
            ("a\nb", "desc invalid: gate.slots holds a newline"),
        ):
            with self.subTest(desc=desc[:5]):
                code, out = self.static(rows_with("gate.slots", desc=desc))
                self.assertEqual(code, 1)
                self.assertIn(needle, out)

    def test_a_72_character_desc_passes(self) -> None:
        code, out = self.static(rows_with("gate.slots", desc="x" * 72))
        self.assertEqual(code, 0, out)

    def test_template_lines_stay_within_80_columns(self) -> None:
        rows = rows_with("gate.slots", desc="word " * 14 + "end")
        text = Tree(self.root, rows).generated()
        self.assertLessEqual(max(map(len, text.splitlines())), dcc.WIDTH)

    def test_desc_that_breaks_the_generated_line_is_refused(self) -> None:
        for desc in ("[x] a table lookalike", "Ends with a period."):
            with self.subTest(desc=desc):
                code, out = self.static(rows_with("gate.slots", desc=desc))
                self.assertEqual(code, 1)
                self.assertIn("desc invalid: gate.slots starts with [ or ends", out)

    def test_generated_shape(self) -> None:
        text = Tree(self.root).generated()
        self.assertTrue(text.startswith("# The dev config template, generated"))
        self.assertIn(f"#   {dcc.REGENERATE}\n", text)
        self.assertIn("# The fleet.total test row. Required, no default.\n", text)
        self.assertIn("# total = <number>\n", text)
        self.assertIn("slots = 4\n", text)
        self.assertIn("Required unless cargo_pool.enabled is false.", text)
        self.assertIn('# advisor = "<model ID>"\n', text)
        self.assertIn('# team_id = "<UUID>"\n', text)
        self.assertIn('# linear_api_key_ref = "op://<vault>/<item>/<field>"\n', text)

    def test_required_unless_with_two_keys_reads_as_an_or(self) -> None:
        unless = {"cargo_pool.enabled": False, "gate.slots": 0}
        rows = rows_with("cargo_pool.lanes", required_unless=unless)
        text = Tree(self.root, rows).generated()
        flat = " ".join(line.removeprefix("# ") for line in text.splitlines())
        self.assertIn(
            "Required unless cargo_pool.enabled is false or gate.slots is 0.", flat
        )

    def test_a_toggle_without_default_shows_its_hint(self) -> None:
        rows = rows_with("cargo_pool.enabled", default=None)
        text = Tree(self.root, rows).generated()
        self.assertIn("# enabled = <true or false>\n", text)

    def test_note_and_toggle_without_default(self) -> None:
        rows = rows_with("gate.slots", note="a note")
        rows.append(
            {
                "key": "gate.flag",
                "kind": "toggle",
                "default": None,
                "required": False,
                "desc": "A flag",
            }
        )
        text = Tree(self.root, rows).generated()
        self.assertIn("# Note: a note\nslots = 4\n", text)
        self.assertIn("# A flag. No default: unset reads as off.\n", text)

    def test_deny_list_and_rate_table_hints(self) -> None:
        rows = [
            {
                "key": "mainnet_key_guard.item_names",
                "kind": "deny-list",
                "default": None,
                "required": True,
                "desc": "Names",
            },
            {
                "key": "models.rates",
                "kind": "rate-table",
                "default": None,
                "required": True,
                "desc": "Prices",
            },
        ]
        text = Tree(self.root, rows).generated()
        self.assertIn('# item_names = [\n#   "<name>",\n# ]\n', text)
        self.assertIn(
            '# [models.rates."<model ID>"]\n# cache_read = <number>\n'
            "# cache_write_1h = <number>\n# input = <number>\n# output = <number>\n",
            text,
        )
        self.assertNotIn("\n[models.rates", text)

    def test_a_list_default_is_refused_naming_the_row(self) -> None:
        tree = Tree(self.root)
        (self.root / dcc.MANIFEST).write_text(
            json.dumps(
                {
                    "rows": rows_with("gate.slots", default=[1]),
                    "environment": ENVIRONMENT,
                    "retired": RETIRED,
                }
            ),
            encoding="utf-8",
        )
        code, out = tree.run()
        self.assertEqual(code, 1)
        self.assertIn("gate.slots: a default is a number, string or boolean", out)

    def test_filled_template_the_reader_refuses_is_invalid(self) -> None:
        template = Tree(self.root).generated()
        # A kind the reader types differently from the template's hint.
        bad = template.replace("# total = <number>", "total = <number>")
        code, out = self.static(template=bad)
        self.assertEqual(code, 1)
        self.assertIn("template stale:", out)
        self.assertIn("template invalid:", out)

    def test_template_with_a_row_missing_has_a_gap(self) -> None:
        template = Tree(self.root).generated()
        code, out = self.static(template=template.replace("# total = <number>\n", ""))
        self.assertIn("template gap: fleet.total", out)

    def test_template_subcommand_prints_and_writes(self) -> None:
        tree = Tree(self.root)
        args = dcc.dc.build_parser().parse_args(["template"])
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(dcc.run(args, root=self.root), 0)
        self.assertEqual(out.getvalue(), tree.generated())
        (self.root / dcc.TEMPLATE).write_text("old", encoding="utf-8")
        args = dcc.dc.build_parser().parse_args(["template", "--write"])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(dcc.run(args, root=self.root), 0)
        self.assertEqual(
            (self.root / dcc.TEMPLATE).read_text(encoding="utf-8"), tree.generated()
        )

    def test_write_refuses_a_manifest_other_than_the_committed_one(self) -> None:
        tree = Tree(self.root)
        (self.root / dcc.TEMPLATE).write_text("old", encoding="utf-8")
        args = dcc.dc.build_parser().parse_args(
            ["--manifest", str(self.root / dcc.MANIFEST), "template", "--write"]
        )
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(dcc.run(args, root=self.root), 1)
        self.assertIn("drop --manifest", err.getvalue())
        self.assertEqual((self.root / dcc.TEMPLATE).read_text(encoding="utf-8"), "old")
        self.assertTrue(tree.generated())


class ManifestTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def assert_manifest_error(
        self, rows, needle: str, environment=None, retired=None
    ) -> None:
        tree = Tree(self.root, rows)
        tree.write_manifest(rows, environment, retired)
        code, out = tree.run()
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

    def test_required_unless_names_a_row(self) -> None:
        rows = rows_with("cargo_pool.lanes", required_unless={"pool.on": False})
        self.assert_manifest_error(rows, "names pool.on, not a row")

    def test_pinned_must_be_a_bool(self) -> None:
        self.assert_manifest_error(
            rows_with("gate.slots", pinned="yes"), "`pinned` is true or false"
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
            ROWS, "DROPSET_DAILY_DATE is listed twice", ENVIRONMENT + ENVIRONMENT
        )

    def test_retired_name_must_be_an_environment_name(self) -> None:
        self.assert_manifest_error(
            ROWS, "retired: 'ds_old' is not an environment name", retired=["ds_old"]
        )
        self.assert_manifest_error(
            ROWS, "retired: a list of environment names", retired="DROPSET_OLD"
        )

    def test_retired_name_listed_twice(self) -> None:
        self.assert_manifest_error(
            ROWS, "retired: a name is listed twice", retired=["DROPSET_A", "DROPSET_A"]
        )

    def test_retired_name_collides_with_a_launcher_set_name(self) -> None:
        self.assert_manifest_error(
            ROWS,
            "retired: DROPSET_DAILY_DATE is a launcher-set name too",
            retired=["DROPSET_DAILY_DATE"],
        )

    def test_a_retired_row_read_nowhere_passes(self) -> None:
        rows = rows_with("gate.slots", retired=True)
        shell = SHELL.replace("gate.slots ", "")
        code, out = Tree(self.root, rows, shell=shell).run()
        self.assertEqual(code, 0, out)

    def test_a_retired_row_that_is_read_fails(self) -> None:
        code, out = Tree(self.root, rows_with("gate.slots", retired=True)).run()
        self.assertEqual(code, 1)
        self.assertIn("retired row read: gate.slots", out)
        self.assertNotIn("stale row", out)

    def test_a_template_holding_a_retired_row_is_stale(self) -> None:
        rows = rows_with("gate.slots", retired=True)
        shell = SHELL.replace("gate.slots ", "")
        tree = Tree(self.root, rows, shell=shell)
        (self.root / dcc.TEMPLATE).write_text(
            dcc.generate(dcc.load(self.root / dcc.MANIFEST)) + "[gate]\nslots = 4\n",
            encoding="utf-8",
        )
        code, out = tree.run()
        self.assertEqual(code, 1)
        self.assertIn("template stale", out)

    def test_unreadable_manifest(self) -> None:
        tree = Tree(self.root)
        (self.root / dcc.MANIFEST).write_text("{", encoding="utf-8")
        code, out = tree.run()
        self.assertEqual(code, 2)
        self.assertIn("malformed", out)


class CompareTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tree = Tree(self.root)
        self.file = self.root / "dev.toml"
        self.worktrees = self.root / "worktrees"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def live(self, text: str, *extra: str, env=None) -> tuple[int, str]:
        self.file.write_text(text, encoding="utf-8")
        return self.tree.run(
            "--file",
            str(self.file),
            "--worktrees",
            str(self.worktrees),
            *extra,
            env=env,
            command="compare",
        )

    def worktree(self, name: str, rows=None, raw: str | None = None) -> None:
        path = self.worktrees / name / dcc.MANIFEST
        path.parent.mkdir(parents=True)
        path.write_text(raw or json.dumps({"rows": rows}), encoding="utf-8")

    def profile(self, body: str, *extra: str) -> tuple[int, str]:
        """A clean file, the profile ``body`` found under ``$HOME``."""
        home = self.root / "home"
        home.mkdir(exist_ok=True)
        (home / ".zshrc").write_text(body, encoding="utf-8")
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        return self.live(text, *extra, env={"HOME": str(home)})

    def test_missing_required_row_fails(self) -> None:
        code, out = self.live(FILE)
        self.assertEqual(code, 1)
        self.assertIn("MISSING: linear.team_id", out)
        self.assertIn("1 required missing", out)

    def test_json_names_exactly_the_omitted_optional_key(self) -> None:
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text, "--json")
        # `cargo_pool.enabled` is the one optional row the file omits.
        self.assertEqual(
            json.loads(out)["unset"],
            [
                {
                    "key": "cargo_pool.enabled",
                    "default": True,
                    "desc": "The cargo_pool.enabled test row",
                }
            ],
        )
        full = text.replace("[cargo_pool]", "[cargo_pool]\nenabled = true")
        code, out = self.live(full, "--json")
        self.assertEqual(json.loads(out)["unset"], [])

    def test_a_lifted_required_row_is_not_reported_unset(self) -> None:
        text = FILE.replace("lanes = 3", "enabled = false")
        text += '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text, "--json")
        self.assertEqual(json.loads(out)["unset"], [])

    def test_required_unless_lifts_the_requirement(self) -> None:
        text = FILE.replace("lanes = 3", "enabled = false")
        text += '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text)
        self.assertEqual(code, 0, out)
        self.assertNotIn("MISSING", out)

    def test_an_untracked_key_is_named_and_fails(self) -> None:
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n[fleet.extra]\nx = 1\n'
        code, out = self.live(text.replace("[fleet]\n", "[fleet]\nnonexistent = 2\n"))
        self.assertEqual(code, 1, out)
        self.assertIn("UNTRACKED: fleet.nonexistent", out)
        self.assertIn("UNTRACKED: fleet.extra\n", out)

    def test_a_file_still_carrying_an_untracked_table_names_it_once(self) -> None:
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        text += "[startup]\narmed = false\nskip = false\n"
        text = text.replace("[models]\n", '[models]\nadvisor_substrate = "anthropic"\n')
        code, out = self.live(text)
        self.assertEqual(code, 1, out)
        # An unknown table is named once, not walked.
        for key in ("startup", "models.advisor_substrate"):
            self.assertIn(f"UNTRACKED: {key}\n", out)
        code, out = self.live(FILE + '\n[linear]\nteam_id = "team-uuid-value"\n')
        self.assertEqual(code, 0, out)
        self.assertNotIn("UNTRACKED", out)

    def test_each_status_is_reported(self) -> None:
        text = FILE.replace("lanes = 3", "enabled = true\nlanes = 3")
        code, out = self.live(text)
        self.assertIn("MISSING: linear.team_id --", out)
        self.assertIn("default: cargo_pool.enabled = 1 (default 1) --", out)
        self.assertIn("differs from default: gate.slots = 9 (default 4) --", out)
        self.assertIn("set: fleet.total = 6 (default none) --", out)
        code, out = self.live(FILE.replace("slots = 9\n", ""))
        self.assertIn("unset: gate.slots --", out)
        self.assertNotIn("(default 4)", out)

    def test_a_value_shows_for_knobs_and_toggles_only(self) -> None:
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text)
        self.assertEqual(code, 0, out)
        self.assertIn("set: models.advisor --", out)
        self.assertIn("set: secrets.linear_api_key_ref --", out)
        self.assertIn("set: linear.team_id --", out)
        for value in SECRET_VALUES:
            self.assertNotIn(value, out)

    def test_the_output_names_the_manifest_it_read(self) -> None:
        code, out = self.live(FILE)
        self.assertIn(f"manifest read: {self.root / dcc.MANIFEST}", out)

    def retire(self, key: str) -> None:
        self.tree.write_manifest(rows_with(key, retired=True))

    def test_a_retired_row_set_is_a_warning_with_no_value(self) -> None:
        self.retire("gate.slots")
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text)
        self.assertEqual(code, 0, out)
        self.assertIn("retired: gate.slots --", out)
        self.assertNotIn("slots = 9", out)
        self.assertIn("1 retired", out)
        # Unset, it is no line at all.
        code, out = self.live(text.replace("slots = 9\n", ""))
        self.assertNotIn("gate.slots", out)

    def test_a_retired_key_with_no_worktree_reading_it(self) -> None:
        self.retire("gate.slots")
        self.worktree("eng-1", rows_with("gate.slots", retired=True))
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text)
        self.assertIn("gate.slots: no checkout reads it", out)

    def test_a_retired_key_a_worktree_still_reads(self) -> None:
        self.retire("gate.slots")
        self.worktree("eng-1", rows_with("gate.slots", retired=True))
        self.worktree("eng-2", ROWS)
        self.worktree("eng-3", ROWS)
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text)
        self.assertIn("gate.slots: still read by eng-2, eng-3\n", out)

    def test_an_untracked_key_a_worktree_row_covers_is_still_read(self) -> None:
        self.worktree("eng-1", ROWS + [{"key": "startup.armed", "kind": "toggle"}])
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n[startup]\narmed = 1\n'
        code, out = self.live(text.replace("armed = 1", "armed = true"))
        self.assertIn("startup: still read by eng-1\n", out)

    def test_an_unreadable_worktree_manifest_counts_as_reading(self) -> None:
        self.retire("gate.slots")
        self.worktree("eng-1", raw="{")
        (self.worktrees / "eng-2").mkdir()
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text)
        self.assertIn(
            "gate.slots: still read by eng-1 (unknown), eng-2 (unknown)\n", out
        )

    def test_a_retired_alias_in_the_file_is_known_and_read(self) -> None:
        rows = [
            {**row, "aliases": ["gate.old_slots"]}
            if row["key"] == "gate.slots"
            else row
            for row in ROWS
        ]
        self.tree.write_manifest(rows)
        text = FILE.replace("slots = 9", "old_slots = 9")
        text += '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text)
        self.assertEqual(code, 0, out)
        self.assertNotIn("unknown:", out)
        self.assertIn("differs from default: gate.slots = 9", out)

    def test_a_key_set_only_under_an_alias_is_reported_with_its_value(self) -> None:
        rows = [
            {**row, "aliases": ["gate.old_slots"]}
            if row["key"] == "gate.slots"
            else row
            for row in ROWS
        ]
        self.tree.write_manifest(rows)
        text = FILE.replace("slots = 9", "old_slots = 9")
        text += '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text)
        self.assertIn("ALIASED: gate.old_slots is read as gate.slots", out)
        code, out = self.live(text, "--json")
        entry = json.loads(out)["aliased"]
        self.assertEqual(
            entry, [{"old": "gate.old_slots", "new": "gate.slots", "value": "9"}]
        )
        # Once the new name is set the alias is no longer reported.
        code, out = self.live(
            text.replace("old_slots = 9", "old_slots = 9\nslots = 9"), "--json"
        )
        self.assertEqual(json.loads(out)["aliased"], [])

    def test_an_aliased_model_id_is_reported_without_its_value(self) -> None:
        rows = [
            {**row, "aliases": ["models.old_advisor"]}
            if row["key"] == "models.advisor"
            else row
            for row in ROWS
        ]
        self.tree.write_manifest(rows)
        text = FILE.replace("advisor =", "old_advisor =")
        text += '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text, "--json")
        entry = json.loads(out)["aliased"]
        self.assertEqual(entry[0]["old"], "models.old_advisor")
        self.assertIsNone(entry[0]["value"])
        self.assertNotIn("secret-model-name", out)

    def test_a_mistyped_rate_table_never_prints_a_model_id(self) -> None:
        text = FILE + '\n[models.rate]\n"vendor.model-v1:0" = { input = 1.0 }\n'
        text += '[models.rates]\n"vendor.model-v2:0" = { input = 1.0, output = 2.0,'
        text += " cache_read = 0.1, cache_write_1h = 2.5 }\n"
        rate = {"key": "models.rates", "kind": "rate-table", "required": False}
        rows = ROWS + [{**rate, "desc": "The rate table"}]
        self.tree.write_manifest(rows)
        code, out = self.live(text)
        self.assertIn("UNTRACKED: models.rate\n", out)
        self.assertNotIn("vendor", out)

    def test_an_unknown_key_that_is_no_plain_name_is_masked(self) -> None:
        text = FILE.replace("[fleet]\n", '[fleet]\n"vendor.model-v1" = 1\n')
        code, out = self.live(text)
        self.assertIn("UNTRACKED: fleet.<key>", out)
        self.assertIn("fleet.<key>: unknown (a masked key", out)
        self.assertNotIn("vendor", out)

    def test_a_profile_setting_a_manifest_name_fails_naming_it(self) -> None:
        body = (
            "# export DROPSET_FLEET_TOTAL=4 in a comment is no line\n"
            "export DROPSET_FLEET_TOTAL=6\n"
            "DROPSET_DAILY_DATE='secret-date-value'\n"
            "export LINEAR_API_KEY\n"
            "export CARGO_BUILD_JOBS=8\n"
        )
        code, out = self.profile(body)
        self.assertEqual(code, 1, out)
        self.assertIn("profile sets: DROPSET_FLEET_TOTAL\n", out)
        self.assertIn("profile sets: DROPSET_DAILY_DATE\n", out)
        self.assertIn("profile sets: LINEAR_API_KEY\n", out)
        self.assertIn("3 set in the profile", out)
        self.assertNotIn("CARGO_BUILD_JOBS", out)
        self.assertNotIn("secret-date-value", out)

    def test_a_profile_naming_a_manifest_name_only_in_a_read_passes(self) -> None:
        body = (
            "# dropset: begin\n"
            '[[ -r ~/repos/dropset/.claude/shell/init.zsh ]] && source "$_"\n'
            "# dropset: end\n"
            'echo "$DROPSET_FLEET_TOTAL"\n'
            "OTHER=${LINEAR_API_KEY:-x}\n"
            "MY_DROPSET_FLEET_TOTAL=1\n"
        )
        code, out = self.profile(body)
        self.assertEqual(code, 0, out)
        self.assertIn("0 set in the profile", out)

    def test_an_absent_profile_is_clean_and_zdotdir_wins(self) -> None:
        config_dir = self.root / "config-dir"
        config_dir.mkdir()
        profile = config_dir / ".zshrc"
        profile.write_text("export DROPSET_FLEET_TOTAL=6\n", encoding="utf-8")
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        env = {"HOME": str(self.root / "no-home"), "ZDOTDIR": str(config_dir)}
        code, out = self.live(text, env=env)
        self.assertIn("profile sets: DROPSET_FLEET_TOTAL", out)
        code, out = self.live(text, env={"HOME": str(self.root / "no-home")})
        self.assertEqual(code, 0, out)

    def test_json_leads_with_the_profile_names(self) -> None:
        code, out = self.profile("export DROPSET_FLEET_TOTAL=6\n", "--json")
        data = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual(data["profile"], ["DROPSET_FLEET_TOTAL"])
        self.assertTrue(
            data["line"].startswith("config: PROFILE SETS DROPSET_FLEET_TOTAL; ")
        )

    def test_every_assignment_and_export_form_is_caught(self) -> None:
        for line in (
            "DROPSET_FLEET_TOTAL+=1",
            "DROPSET_FLEET_TOTAL[1]=x",
            "typeset -gx DROPSET_FLEET_TOTAL=6",
            "declare -x DROPSET_FLEET_TOTAL",
            "export OTHER DROPSET_FLEET_TOTAL",
            "true; export DROPSET_FLEET_TOTAL=6  # set for the fleet",
        ):
            with self.subTest(line=line):
                code, out = self.profile(line + "\n")
                self.assertIn("profile sets: DROPSET_FLEET_TOTAL\n", out)

    def test_a_trailing_comment_naming_a_name_is_no_assignment(self) -> None:
        code, out = self.profile("source ~/x.zsh  # was: export LINEAR_API_KEY=1\n")
        self.assertEqual(code, 0, out)

    def test_zshenv_and_zprofile_are_read_too(self) -> None:
        home = self.root / "home"
        home.mkdir()
        (home / ".zshenv").write_text(
            "export DROPSET_FLEET_TOTAL=6\n", encoding="utf-8"
        )
        (home / ".zprofile").write_text("LINEAR_API_KEY=x\n", encoding="utf-8")
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text, env={"HOME": str(home)})
        self.assertIn("profile sets: DROPSET_FLEET_TOTAL\n", out)
        self.assertIn("profile sets: LINEAR_API_KEY\n", out)

    def test_an_explicit_profile_is_the_one_file_read(self) -> None:
        home = self.root / "home"
        home.mkdir()
        (home / ".zshrc").write_text("export DROPSET_FLEET_TOTAL=6\n", encoding="utf-8")
        other = self.root / "profile.zsh"
        other.write_text("export LINEAR_API_KEY=x\n", encoding="utf-8")
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        code, out = self.live(text, "--profile", str(other), env={"HOME": str(home)})
        self.assertIn("profile sets: LINEAR_API_KEY\n", out)
        self.assertNotIn("DROPSET_FLEET_TOTAL", out)

    def test_an_unreadable_profile_is_an_unreadable_config_in_json(self) -> None:
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        home = self.root / "home"
        (home / ".zshrc").mkdir(parents=True)
        code, out = self.live(text, "--json", env={"HOME": str(home)})
        data = json.loads(out)
        self.assertEqual(code, 1)
        self.assertIn("unreadable (IsADirectoryError)", data["error"])

    def test_an_explicit_profile_that_is_no_file_fails(self) -> None:
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        for path in (self.root / "typo.zsh", self.root):
            with self.subTest(path=path):
                code, out = self.live(text, "--profile", str(path), "--json")
                self.assertEqual(code, 1)
                self.assertIn("is not a file", json.loads(out)["error"])

    def test_home_zshenv_is_read_when_zdotdir_points_elsewhere(self) -> None:
        home, config_dir = self.root / "home", self.root / "config-dir"
        home.mkdir()
        config_dir.mkdir()
        (home / ".zshenv").write_text(
            "export DROPSET_FLEET_TOTAL=6\n", encoding="utf-8"
        )
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        env = {"HOME": str(home), "ZDOTDIR": str(config_dir)}
        code, out = self.live(text, env=env)
        self.assertIn("profile sets: DROPSET_FLEET_TOTAL\n", out)

    def test_unreadable_file_fails_without_a_value(self) -> None:
        code, out = self.live('[models]\nadvisor = "secret-model-name"\n[gate\n')
        self.assertEqual(code, 1)
        self.assertIn("malformed TOML", out)
        self.assertNotIn("secret-model-name", out)

    def test_absent_file_names_the_template(self) -> None:
        code, out = self.tree.run(
            "--file", str(self.root / "nope.toml"), command="compare"
        )
        self.assertEqual(code, 1)
        self.assertIn("dev.template.toml", out)

    def test_json_leads_with_the_missing_row(self) -> None:
        code, out = self.live(FILE, "--json")
        data = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual(data["missing"], ["linear.team_id"])
        self.assertTrue(data["line"].startswith("config: MISSING linear.team_id; "))
        for value in SECRET_VALUES:
            self.assertNotIn(value, out)

    def test_json_splits_dead_keys_from_held_ones(self) -> None:
        self.worktree("eng-1", ROWS + [{"key": "startup.armed", "kind": "toggle"}])
        text = FILE + '\n[linear]\nteam_id = "team-uuid-value"\n'
        text += "[startup]\narmed = true\n[gone]\nx = 1\n"
        code, out = self.live(text, "--json")
        data = json.loads(out)
        self.assertEqual(data["dead"], ["gone"])
        self.assertEqual(data["held"], {"startup": ["eng-1"]})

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
    def test_the_retired_names_include_the_two_old_secret_names(self) -> None:
        manifest = dcc.load(dcc.REPO / dcc.MANIFEST)
        self.assertLessEqual({"LINEAR_API_KEY", "GITHUB_MCP_PAT"}, manifest.retired)
        self.assertLessEqual({"DROPSET_LINEAR_API_KEY"}, manifest.environment)

    def test_the_github_mcp_token_is_retired_not_a_launcher_name(self) -> None:
        manifest = dcc.load(dcc.REPO / dcc.MANIFEST)
        self.assertIn("DROPSET_GITHUB_MCP_PAT", manifest.retired)
        self.assertNotIn("DROPSET_GITHUB_MCP_PAT", manifest.environment)
        self.assertNotIn("secrets.github_mcp_pat_ref", manifest.rows)

    def test_a_profile_still_setting_the_compact_window_is_told_the_fix(self) -> None:
        name = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
        manifest = dcc.load(dcc.REPO / dcc.MANIFEST)
        self.assertIn(name, manifest.environment)
        profile = Path(tempfile.mkdtemp()) / ".zshrc"
        self.addCleanup(profile.parent.rmdir)
        self.addCleanup(profile.unlink)
        profile.write_text(f"export {name}=700000\n", encoding="utf-8")
        self.assertEqual(dcc.profile_names(manifest, [profile]), [name])
        self.assertIn("session.autocompact_window", dcc.PROFILE_HINTS[name])

    def test_the_planned_size_reads_per_kind_with_the_old_key_set_unset_or_both(
        self,
    ) -> None:
        """The check names the retired single key and never fails on it, and
        each kind of task reads its own value, the old key seeding both."""
        manifest = dcc.load(dcc.REPO / dcc.MANIFEST)
        old, claude, product = (
            "breakdown.pr_target_lines",
            "breakdown.pr_target_lines_claude",
            "breakdown.pr_target_lines_product",
        )
        self.assertIn(old, manifest.retired_rows)
        cases = {
            "": (1000, 1000, []),
            "[breakdown]\npr_target_lines = 700\n": (700, 700, [old]),
            "[breakdown]\npr_target_lines = 700\npr_target_lines_claude = 300\n"
            "pr_target_lines_product = 900\n": (300, 900, [old]),
        }
        for text, (want_claude, want_product, retired) in cases.items():
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "dev.toml"
                path.write_text(text, encoding="utf-8")
                config = dcc.dc.DevConfig(manifest=dcc.REPO / dcc.MANIFEST, path=path)
                self.assertEqual(config.get(claude), want_claude)
                self.assertEqual(config.get(product), want_product)
                lines, untracked = dcc.compare_report(manifest, config)
                self.assertEqual(
                    [x.key for x in lines if x.status == dcc.RETIRED], retired
                )
                self.assertEqual(untracked, [])

    def test_a_profile_still_setting_the_job_bound_is_told_the_fix(self) -> None:
        name = "CARGO_BUILD_JOBS"
        manifest = dcc.load(dcc.REPO / dcc.MANIFEST)
        self.assertIn(name, manifest.environment)
        profile = Path(tempfile.mkdtemp()) / ".zshrc"
        self.addCleanup(profile.parent.rmdir)
        self.addCleanup(profile.unlink)
        profile.write_text(f"export {name}=8\n", encoding="utf-8")
        self.assertEqual(dcc.profile_names(manifest, [profile]), [name])
        self.assertIn("cargo_pool.build_jobs", dcc.PROFILE_HINTS[name])

    def test_real_tree_passes_check(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = dcc.main([], env={})
        self.assertEqual(code, 0, out.getvalue())


if __name__ == "__main__":
    unittest.main()
