#!/usr/bin/env python3
"""Unit tests for ``dev_config.py`` (stdlib ``unittest``; no pytest).

The load-bearing properties: the file resolves to the BASE checkout from a
real worktree's pointer file; a read is typed by the manifest and falls back
to its default; a malformed or absent file fails every read; and no
subcommand ever writes a secret coordinate or a guard name to an output
stream, an error included. Every case runs on a fixture manifest and a temp
file, so nothing depends on the real config.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import dev_config as dc

REF = "op://Dev/Linear/credential"
GUARD_VAULT = "Mainnet Vault Fixture"

MANIFEST = {
    "rows": [
        {"key": "fleet.total", "kind": "knob", "default": 6, "env": "DS_FLEET_TOTAL"},
        {"key": "fleet.label", "kind": "knob", "default": None, "env": "DS_LABEL"},
        {
            "key": "iterm.rightmost",
            "kind": "toggle",
            "default": True,
            "env": "DS_RIGHTMOST",
        },
        {"key": "linear.team_id", "kind": "linear-id", "env": "DS_LINEAR_TEAM"},
        {
            "key": "models.advisor",
            "kind": "model-id",
            "pinned": True,
            "env": "DS_MODEL_ADVISOR",
        },
        {"key": "models.rates", "kind": "rate-table", "env": "DS_MODEL_RATES"},
        {
            "key": "secrets.linear_api_key_ref",
            "kind": "secret-ref",
            "pinned": True,
            "env": "DS_LINEAR_REF",
        },
        {
            "key": "mainnet_key_guard.vault_names",
            "kind": "deny-list",
            "env": "DS_GUARD_VAULTS",
        },
        {"key": "cargo_pool.lanes", "kind": "knob", "default": 2},
    ]
}

FILE = f"""\
[fleet]
total = 9
label = "it's quoted"
stray = 1

[iterm]
rightmost = false

[linear]
team_id = "team-uuid"

[models]
advisor = "claude-advisor"

[models.rates]
"anthropic.claude:v1" = {{ input = 5.0, output = 25.0, cache_read = 0.5, cache_write_1h = 10.0 }}

[secrets]
linear_api_key_ref = "{REF}"

[mainnet_key_guard]
vault_names = ["{GUARD_VAULT}"]
"""


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.manifest = self.dir / "dev.manifest.json"
        self.manifest.write_text(json.dumps(MANIFEST), encoding="utf-8")
        self.path = self.dir / "dev.toml"
        patcher = mock.patch.dict(os.environ, {dc.ENV_OVERRIDE: str(self.path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, text: str = FILE) -> None:
        self.path.write_text(text, encoding="utf-8")

    def config(self) -> dc.DevConfig:
        return dc.DevConfig(manifest=self.manifest)

    def run_cli(self, *argv: str, environ: dict | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = dc.main(["--manifest", str(self.manifest), *argv], environ=environ)
        return code, out.getvalue(), err.getvalue()


class TestGet(Fixture):
    def test_values_are_typed_by_the_file(self) -> None:
        self.write()
        config = self.config()
        self.assertEqual(config.get("fleet.total"), 9)
        self.assertIs(config.get("iterm.rightmost"), False)
        self.assertEqual(
            config.get("models.rates")["anthropic.claude:v1"]["cache_write_1h"], 10.0
        )
        self.assertEqual(config.get("mainnet_key_guard.vault_names"), [GUARD_VAULT])

    def test_an_unset_key_reads_the_manifest_default(self) -> None:
        self.write()
        self.assertEqual(self.config().get("cargo_pool.lanes"), 2)

    def test_an_unknown_key_raises_naming_it(self) -> None:
        self.write()
        with self.assertRaisesRegex(dc.DevConfigError, "fleet.stray"):
            self.config().get("fleet.stray")

    def test_require_raises_with_neither_value_nor_default(self) -> None:
        self.write("[fleet]\ntotal = 1\n")
        config = self.config()
        self.assertEqual(config.require("cargo_pool.lanes"), 2)
        with self.assertRaisesRegex(dc.DevConfigError, r"linear\.team_id.*\[linear\]"):
            config.require("linear.team_id")

    def test_a_wrong_type_raises_naming_the_key(self) -> None:
        self.write('[iterm]\nrightmost = "yes"\n')
        with self.assertRaisesRegex(dc.DevConfigError, "iterm.rightmost.*toggle"):
            self.config().get("iterm.rightmost")


class TestReload(Fixture):
    def test_a_read_parses_again_only_on_a_new_mtime(self) -> None:
        self.write()
        config = self.config()
        with mock.patch.object(dc.tomllib, "load", wraps=dc.tomllib.load) as load:
            config.get("fleet.total")
            config.get("fleet.label")
            self.assertEqual(load.call_count, 1)
            self.write(FILE.replace("total = 9", "total = 3"))
            stamp = self.path.stat().st_mtime_ns + 1_000_000_000
            os.utime(self.path, ns=(stamp, stamp))
            self.assertEqual(config.get("fleet.total"), 3)
            self.assertEqual(load.call_count, 2)

    def test_each_read_is_one_stat(self) -> None:
        self.write()
        config = self.config()
        config.get("fleet.total")
        real = Path.stat
        calls = []

        def counted(path, *args, **kwargs):
            calls.append(path)
            return real(path, *args, **kwargs)

        with mock.patch.object(Path, "stat", counted):
            config.get("fleet.total")
        self.assertEqual(calls, [self.path])


class TestBrokenFile(Fixture):
    def test_a_malformed_file_fails_a_key_with_a_default(self) -> None:
        self.write("[fleet]\ntotal = 9\nlanes = = 2\n")
        with self.assertRaises(dc.DevConfigError) as caught:
            self.config().get("cargo_pool.lanes")
        self.assertIn(str(self.path), str(caught.exception))
        self.assertIn("line 3", str(caught.exception))

    def test_an_absent_file_names_the_path_and_the_example(self) -> None:
        with self.assertRaises(dc.DevConfigError) as caught:
            self.config().get("cargo_pool.lanes")
        message = str(caught.exception)
        self.assertIn(str(self.path), message)
        self.assertIn(str(self.dir / dc.EXAMPLE_NAME), message)


class TestResolution(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def git(self, *args: str, cwd: Path) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
        )

    def test_a_real_worktree_resolves_to_its_base_checkout(self) -> None:
        base = self.root / "base"
        base.mkdir()
        self.git("init", "-q", cwd=base)
        self.git("commit", "-q", "--allow-empty", "-m", "init", cwd=base)
        tree = base / ".claude" / "worktrees" / "123"
        self.git("worktree", "add", "-q", "-b", "eng-123", str(tree), cwd=base)
        self.assertTrue((tree / ".git").is_file())
        self.assertEqual(dc.base_checkout(tree), base)
        self.assertEqual(dc.base_checkout(base), base)
        with mock.patch.dict(os.environ, clear=True):
            self.assertEqual(
                dc.config_path(tree), base / ".claude" / "config" / "dev.toml"
            )

    def test_a_relative_pointer_without_commondir_is_followed(self) -> None:
        base = self.root / "base"
        gitdir = base / ".git" / "worktrees" / "w"
        gitdir.mkdir(parents=True)
        tree = self.root / "w"
        tree.mkdir()
        (tree / ".git").write_text("gitdir: ../base/.git/worktrees/w\n")
        self.assertEqual(dc.base_checkout(tree), base)

    def test_no_git_at_all_raises(self) -> None:
        with self.assertRaisesRegex(dc.DevConfigError, "no .git"):
            dc.base_checkout(self.root)

    def test_the_override_is_refused_outside_a_test_run(self) -> None:
        with (
            mock.patch.dict(os.environ, {dc.ENV_OVERRIDE: "/tmp/x.toml"}),
            mock.patch.object(dc, "in_test_run", return_value=False),
            self.assertRaisesRegex(dc.DevConfigError, dc.ENV_OVERRIDE),
        ):
            dc.config_path()

    def test_the_override_is_honoured_in_a_test_run(self) -> None:
        with mock.patch.dict(os.environ, {dc.ENV_OVERRIDE: "/tmp/x.toml"}):
            self.assertEqual(dc.config_path(), Path("/tmp/x.toml"))


class TestSecrets(Fixture):
    def test_token_shapes_are_refused_and_coordinates_pass(self) -> None:
        for token in ("lin_api_abc", "ghp_abc", "github_pat_abc", "ops_abc", "x" * 40):
            self.assertTrue(dc.token_shaped(token), token)
        for coordinate in (REF, "my.1password.com", "ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
            self.assertFalse(dc.token_shaped(coordinate), coordinate)

    def test_a_pasted_secret_fails_at_read_naming_only_the_key(self) -> None:
        token = "lin_api_" + "s3cr3t" * 6
        self.write(f'[secrets]\nlinear_api_key_ref = "{token}"\n')
        with self.assertRaises(dc.DevConfigError) as caught:
            self.config().get("secrets.linear_api_key_ref")
        self.assertIn("secrets.linear_api_key_ref", str(caught.exception))
        self.assertNotIn(token, str(caught.exception))

    def test_a_secrets_key_without_ref_fails_the_manifest(self) -> None:
        bad = {"rows": [{"key": "secrets.linear_api_key", "kind": "secret-ref"}]}
        self.manifest.write_text(json.dumps(bad), encoding="utf-8")
        with self.assertRaisesRegex(dc.DevConfigError, "_ref"):
            self.config().rows


class TestShell(Fixture):
    def test_lines_are_quoted_locals_and_toggles_are_digits(self) -> None:
        self.write()
        code, out, err = self.run_cli(
            "shell", "fleet.total", "fleet.label", "iterm.rightmost", "cargo_pool.lanes"
        )
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            out.splitlines(),
            [
                "fleet_total=9",
                "fleet_label='it'\"'\"'s quoted'",
                "iterm_rightmost=0",
                "cargo_pool_lanes=2",
            ],
        )
        self.assertNotIn("export", out)

    def test_the_output_round_trips_through_zsh(self) -> None:
        self.write()
        _, out, _ = self.run_cli("shell", "fleet.label")
        shell = "/bin/zsh" if Path("/bin/zsh").exists() else "/bin/sh"
        echoed = subprocess.run(
            [shell, "-c", out + 'printf %s "$fleet_label"'],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertEqual(echoed, "it's quoted")

    def test_the_launcher_reads_a_coordinate(self) -> None:
        self.write()
        code, out, _ = self.run_cli("shell", "secrets.linear_api_key_ref")
        self.assertEqual((code, out), (0, f"secrets_linear_api_key_ref={REF}\n"))

    def test_the_guard_names_and_the_rate_table_are_refused(self) -> None:
        self.write()
        for key in ("mainnet_key_guard.vault_names", "models.rates"):
            code, out, err = self.run_cli("shell", key)
            self.assertEqual((code, out), (1, ""), key)
            self.assertIn(key, err)
            self.assertNotIn(GUARD_VAULT, err)


class TestGetCommand(Fixture):
    def test_a_knob_toggle_and_linear_id_print(self) -> None:
        self.write()
        for key, value in (
            ("fleet.total", "9"),
            ("iterm.rightmost", "0"),
            ("linear.team_id", "team-uuid"),
            ("cargo_pool.lanes", "2"),
        ):
            self.assertEqual(self.run_cli("get", key), (0, value + "\n", ""), key)

    def test_each_opaque_kind_is_refused_naming_the_key_only(self) -> None:
        self.write()
        for key in (
            "secrets.linear_api_key_ref",
            "models.advisor",
            "models.rates",
            "mainnet_key_guard.vault_names",
        ):
            code, out, err = self.run_cli("get", key)
            self.assertEqual((code, out), (1, ""), key)
            self.assertIn(key, err)
            for value in (REF, "claude-advisor", "anthropic.claude", GUARD_VAULT):
                self.assertNotIn(value, err, key)

    def test_an_unset_key_with_no_default_prints_nothing(self) -> None:
        self.write("[fleet]\ntotal = 1\n")
        code, out, err = self.run_cli("get", "linear.team_id")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("linear.team_id", err)

    def test_an_unknown_key_is_refused(self) -> None:
        self.write()
        code, out, err = self.run_cli("get", "fleet.stray")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("fleet.stray", err)


class TestImportEnv(Fixture):
    ENV = {
        "DS_FLEET_TOTAL": "7",
        "DS_LABEL": 'a "label"',
        "DS_RIGHTMOST": "0",
        "DS_LINEAR_TEAM": "team-uuid",
        "DS_MODEL_ADVISOR": "claude-advisor",
        "DS_MODEL_RATES": "anthropic.claude:v1 5 25 0.5 10\n\nother 1 2 0.1 2\n",
        "DS_LINEAR_REF": REF,
        "DS_GUARD_VAULTS": f"{GUARD_VAULT}, Second; Third",
        "UNRELATED": "ignored",
    }

    def test_it_writes_typed_values_and_prints_only_key_names(self) -> None:
        code, out, err = self.run_cli("import-env", environ=self.ENV)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            sorted(out.splitlines()),
            sorted(row["key"] for row in MANIFEST["rows"] if "env" in row),
        )
        for value in (REF, GUARD_VAULT, "claude-advisor", "team-uuid"):
            self.assertNotIn(value, out)
        config = self.config()
        self.assertEqual(config.get("fleet.total"), 7)
        self.assertEqual(config.get("fleet.label"), 'a "label"')
        self.assertIs(config.get("iterm.rightmost"), False)
        self.assertEqual(config.get("models.rates")["other"]["cache_read"], 0.1)
        self.assertEqual(config.get("secrets.linear_api_key_ref"), REF)
        self.assertEqual(
            config.get("mainnet_key_guard.vault_names"),
            [GUARD_VAULT, "Second", "Third"],
        )
        self.assertEqual(config.get("cargo_pool.lanes"), 2)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_an_unset_name_is_not_written(self) -> None:
        code, out, _ = self.run_cli("import-env", environ={"DS_FLEET_TOTAL": "3"})
        self.assertEqual((code, out), (0, "fleet.total\n"))
        self.assertEqual(self.path.read_text(), "[fleet]\ntotal = 3\n")

    def test_an_existing_file_needs_force(self) -> None:
        self.write()
        code, out, err = self.run_cli("import-env", environ={"DS_FLEET_TOTAL": "3"})
        self.assertEqual((code, out), (1, ""))
        self.assertIn("--force", err)
        self.assertEqual(self.path.read_text(), FILE)
        code, _, _ = self.run_cli(
            "import-env", "--force", environ={"DS_FLEET_TOTAL": "3"}
        )
        self.assertEqual(code, 0)
        self.assertEqual(self.config().get("fleet.total"), 3)

    def test_a_token_in_a_secret_name_is_refused_and_not_echoed(self) -> None:
        token = "ghp_" + "q" * 36
        code, out, err = self.run_cli("import-env", environ={"DS_LINEAR_REF": token})
        self.assertEqual((code, out), (1, ""))
        self.assertIn("secrets.linear_api_key_ref", err)
        self.assertNotIn(token, err)
        self.assertFalse(self.path.exists())

    def test_a_malformed_rate_line_is_refused(self) -> None:
        code, _, err = self.run_cli(
            "import-env", environ={"DS_MODEL_RATES": "model 1 2 3\n"}
        )
        self.assertEqual(code, 1)
        self.assertIn("DS_MODEL_RATES", err)


if __name__ == "__main__":
    unittest.main()
