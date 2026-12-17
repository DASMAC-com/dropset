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

import fcntl
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import warnings
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import dev_config as dc
from tests import dev_config_fixture

REF = "op://Dev/Linear/credential"
GUARD_VAULT = "Mainnet Vault Fixture"

MANIFEST = {
    "rows": [
        {"key": "fleet.total", "kind": "knob", "default": 6},
        {"key": "fleet.label", "kind": "knob", "default": None},
        {
            "aliases": ["iterm.retired_rightmost"],
            "key": "iterm.rightmost",
            "kind": "toggle",
            "default": True,
        },
        {"key": "linear.team_id", "kind": "linear-id"},
        {
            "key": "models.advisor",
            "kind": "model-id",
            "pinned": True,
        },
        {"key": "models.rates", "kind": "rate-table"},
        {
            "key": "secrets.linear_api_key_ref",
            "kind": "secret-ref",
            "pinned": True,
        },
        {
            "key": "mainnet_key_guard.vault_names",
            "kind": "deny-list",
        },
        # A printable kind under the guard's section: refused by section.
        {"key": "mainnet_key_guard.enabled", "kind": "toggle", "default": True},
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


def make_worktree(root: Path) -> tuple[Path, Path]:
    """A real base checkout under ``root`` and one linked worktree of it.

    Signing is off: the suite runs under a global config whose signer may
    be locked.
    """
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    git += ["-c", "commit.gpgsign=false"]
    base = root / "base"
    base.mkdir()
    tree = base / ".claude" / "worktrees" / "123"
    for args in (
        ["init", "-q"],
        ["commit", "-q", "--allow-empty", "-m", "init"],
        ["worktree", "add", "-q", "-b", "eng-123", str(tree)],
    ):
        subprocess.run([*git, *args], cwd=base, check=True, capture_output=True)
    return base, tree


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

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        # Another suite's garbage collected mid-capture can print a
        # ResourceWarning to stderr; only this tool's own output counts.
        with (
            warnings.catch_warnings(),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            warnings.simplefilter("ignore", ResourceWarning)
            code = dc.main(["--manifest", str(self.manifest), *argv])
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

    def test_a_retired_alias_reads_as_the_key(self) -> None:
        self.write("[iterm]\nretired_rightmost = false\n")
        self.assertIs(self.config().get("iterm.rightmost"), False)

    def test_the_key_wins_over_its_alias(self) -> None:
        self.write("[iterm]\nrightmost = true\nretired_rightmost = false\n")
        self.assertIs(self.config().get("iterm.rightmost"), True)

    def test_a_wrong_type_on_an_alias_raises_naming_it(self) -> None:
        self.write('[iterm]\nretired_rightmost = "yes"\n')
        with self.assertRaisesRegex(dc.DevConfigError, "iterm.retired_rightmost"):
            self.config().get("iterm.rightmost")

    def test_an_alias_naming_a_key_is_refused(self) -> None:
        rows = [
            {"key": "a.b", "kind": "toggle", "aliases": ["a.c"]},
            {"key": "a.c", "kind": "toggle"},
        ]
        self.manifest.write_text(json.dumps({"rows": rows}), encoding="utf-8")
        self.write("")
        with self.assertRaisesRegex(dc.DevConfigError, "alias a.c"):
            self.config().get("a.b")

    def test_a_malformed_alias_list_is_refused(self) -> None:
        self.manifest.write_text(
            json.dumps({"rows": [{"key": "a.b", "kind": "toggle", "aliases": "x"}]}),
            encoding="utf-8",
        )
        self.write("")
        with self.assertRaisesRegex(dc.DevConfigError, "aliases"):
            self.config().get("a.b")


class TestFallback(Fixture):
    """The planned PR size: one value per kind of task, the retired single key
    seeding both while it is set."""

    ROWS = [
        {"key": "sizing.lines", "kind": "knob"},
        {
            "key": "sizing.lines_claude",
            "kind": "knob",
            "default": 1000,
            "fallback": "sizing.lines",
        },
        {
            "key": "sizing.lines_product",
            "kind": "knob",
            "default": 1000,
            "fallback": "sizing.lines",
        },
    ]

    def setUp(self) -> None:
        super().setUp()
        self.manifest.write_text(json.dumps({"rows": self.ROWS}), encoding="utf-8")

    def sizes(self) -> tuple[int, int]:
        config = self.config()
        return config.get("sizing.lines_claude"), config.get("sizing.lines_product")

    def test_a_claude_task_and_a_product_task_each_read_their_own_value(self) -> None:
        self.write("[sizing]\nlines_claude = 400\nlines_product = 1200\n")
        self.assertEqual(self.sizes(), (400, 1200))

    def test_the_retired_key_seeds_both_kinds(self) -> None:
        self.write("[sizing]\nlines = 700\n")
        self.assertEqual(self.sizes(), (700, 700))

    def test_a_kinds_own_key_wins_over_the_retired_one(self) -> None:
        self.write("[sizing]\nlines = 700\nlines_claude = 300\n")
        self.assertEqual(self.sizes(), (300, 700))

    def test_with_neither_set_each_reads_its_default(self) -> None:
        self.write("")
        self.assertEqual(self.sizes(), (1000, 1000))

    def test_a_wrong_type_on_the_fallback_raises_naming_it(self) -> None:
        self.write("[sizing]\nlines = [1]\n")
        with self.assertRaisesRegex(dc.DevConfigError, "sizing.lines is not"):
            self.sizes()

    def test_a_fallback_naming_no_row_is_refused(self) -> None:
        rows = [{"key": "a.b", "kind": "knob", "fallback": "a.gone"}]
        self.manifest.write_text(json.dumps({"rows": rows}), encoding="utf-8")
        self.write("")
        with self.assertRaisesRegex(dc.DevConfigError, "fallback a.gone"):
            self.config().get("a.b")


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

    def test_a_same_mtime_rewrite_of_another_size_parses_again(self) -> None:
        self.write()
        config = self.config()
        stamp = self.path.stat().st_mtime_ns
        self.assertEqual(config.get("fleet.total"), 9)
        self.write(FILE.replace("total = 9", "total = 1234"))
        os.utime(self.path, ns=(stamp, stamp))
        self.assertEqual(config.get("fleet.total"), 1234)

    def test_a_returned_table_is_a_copy(self) -> None:
        self.write()
        config = self.config()
        config.get("mainnet_key_guard.vault_names").append("edited")
        self.assertEqual(config.get("mainnet_key_guard.vault_names"), [GUARD_VAULT])

    def test_each_read_from_a_real_worktree_is_one_stat(self) -> None:
        # The resolution path proper: no override, a real worktree pointer.
        # Spy on os.stat and os.lstat, which every Path.is_dir, is_file,
        # stat and resolve reaches, not on Path.stat alone.
        base, tree = make_worktree(Path(self.dir).resolve())
        path = base / ".claude" / "config" / "dev.toml"
        path.parent.mkdir(parents=True)
        path.write_text(FILE, encoding="utf-8")
        calls: list[str] = []
        real_stat, real_lstat = os.stat, os.lstat

        def stat(target, *args, **kwargs):
            calls.append(str(target))
            return real_stat(target, *args, **kwargs)

        def lstat(target, *args, **kwargs):
            calls.append(str(target))
            return real_lstat(target, *args, **kwargs)

        with (
            mock.patch.dict(os.environ, clear=True),
            mock.patch.object(dc, "tool_root", return_value=tree),
        ):
            config = self.config()
            self.assertEqual(config.get("fleet.total"), 9)
            with (
                mock.patch.object(os, "stat", stat),
                mock.patch.object(os, "lstat", lstat),
            ):
                config.get("fleet.total")
                config.get("fleet.label")
        self.assertEqual(calls, [str(path), str(path)])


class TestBrokenFile(Fixture):
    def test_a_malformed_file_fails_a_key_with_a_default(self) -> None:
        self.write("[fleet]\ntotal = 9\nlanes = = 2\n")
        with self.assertRaises(dc.DevConfigError) as caught:
            self.config().get("cargo_pool.lanes")
        self.assertIn(str(self.path), str(caught.exception))
        self.assertIn("line 3", str(caught.exception))

    def test_an_absent_file_names_the_path_and_the_template(self) -> None:
        with self.assertRaises(dc.DevConfigError) as caught:
            self.config().get("cargo_pool.lanes")
        message = str(caught.exception)
        self.assertIn(str(self.path), message)
        self.assertIn(str(self.dir / dc.TEMPLATE_NAME), message)


class TestResolution(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_a_real_worktree_resolves_to_its_base_checkout(self) -> None:
        base, tree = make_worktree(self.root)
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

    def test_a_pointer_that_is_not_a_linked_worktree_raises(self) -> None:
        # A submodule's pointer: `.git/modules/<name>`, no commondir.
        (self.root / "super" / ".git" / "modules" / "sub").mkdir(parents=True)
        tree = self.root / "super" / "sub"
        tree.mkdir()
        (tree / ".git").write_text("gitdir: ../.git/modules/sub\n")
        with self.assertRaisesRegex(dc.DevConfigError, "not a linked worktree"):
            dc.base_checkout(tree)

    def test_a_common_directory_not_named_git_raises(self) -> None:
        bare = self.root / "repo.git"
        (bare / "worktrees" / "w").mkdir(parents=True)
        tree = self.root / "w"
        tree.mkdir()
        (tree / ".git").write_text(f"gitdir: {bare}/worktrees/w\n")
        with self.assertRaisesRegex(dc.DevConfigError, "no checkout"):
            dc.base_checkout(tree)

    def test_a_malformed_or_dangling_pointer_raises(self) -> None:
        tree = self.root / "w"
        tree.mkdir()
        (tree / ".git").write_text("not a pointer\n")
        with self.assertRaisesRegex(dc.DevConfigError, "not a gitdir pointer"):
            dc.base_checkout(tree)
        gitdir = self.root / "gone" / "worktrees" / "w"
        gitdir.mkdir(parents=True)
        (gitdir / "commondir").write_text("../../missing\n")
        (tree / ".git").write_text(f"gitdir: {gitdir}\n")
        with self.assertRaisesRegex(dc.DevConfigError, "missing git directory"):
            dc.base_checkout(tree)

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

    def test_a_shell_suite_child_is_a_test_run_only_while_the_lock_holds(self):
        # Its zsh runs the reader as a command: no unittest in that process.
        held = str(dc.hold_test_run())
        with mock.patch.dict(sys.modules):
            sys.modules.pop("unittest", None)
            with mock.patch.dict(os.environ, {dc.RUN_ENV: held}):
                self.assertTrue(dc.in_test_run())
            with mock.patch.dict(os.environ, {dc.RUN_ENV: "/nonexistent/run"}):
                self.assertFalse(dc.in_test_run())
            # The retired bare marker no longer vouches.
            env = {"DROPSET_DEV_CONFIG_TEST_RUN": "1", dc.RUN_ENV: ""}
            with mock.patch.dict(os.environ, env):
                self.assertFalse(dc.in_test_run())
            with self.assertRaisesRegex(dc.DevConfigError, "unittest process only"):
                dc.hold_test_run()


class TestSubprocess(unittest.TestCase):
    """A tool a test runs as a script reads the case's fixture, vouched for
    by the run's held lock, and nothing else carries the override."""

    TOOL = Path(dc.__file__).resolve()

    def setUp(self) -> None:
        dev_config_fixture.use(self, {"gate.slots": 3})

    def run_get(self, env: dict[str, str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(self.TOOL), "get", "gate.slots"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def unlocked(self, name: str = dc.RUN_PREFIX + "x.lock") -> str:
        """A file named like a run file that no run holds."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / name
        path.touch()
        return str(path)

    def test_a_child_of_the_run_reads_the_case_fixture(self) -> None:
        out = self.run_get(dict(os.environ))
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, "3\n", ""))

    def test_a_run_file_no_run_holds_is_refused(self) -> None:
        out = self.run_get({**os.environ, dc.RUN_ENV: self.unlocked()})
        self.assertEqual(out.returncode, 1)
        self.assertIn(f"{dc.ENV_OVERRIDE} is honoured only in a test run", out.stderr)
        self.assertEqual(out.stdout, "")

    def test_the_override_alone_is_refused(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != dc.RUN_ENV}
        out = self.run_get(env)
        self.assertEqual(out.returncode, 1)
        self.assertIn(dc.ENV_OVERRIDE, out.stderr)

    def test_run_vouched_reads_the_lock_not_the_name(self) -> None:
        self.assertTrue(dc.run_vouched())
        self.assertFalse(dc.run_vouched({dc.RUN_ENV: self.unlocked()}))
        self.assertFalse(dc.run_vouched({dc.RUN_ENV: "/nonexistent/run.lock"}))
        self.assertFalse(dc.run_vouched({}))

    def test_a_held_lock_on_another_file_does_not_vouch(self) -> None:
        # A gate slot, say: exclusively locked, but not a run file.
        other = self.unlocked("slot-0.lock")
        fd = os.open(other, os.O_WRONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.assertFalse(dc.run_vouched({dc.RUN_ENV: other}))

    def test_a_fifo_named_as_the_run_file_is_refused_not_waited_on(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fifo = Path(tmp.name) / (dc.RUN_PREFIX + "fifo")
        os.mkfifo(fifo)
        self.assertFalse(dc.run_vouched({dc.RUN_ENV: str(fifo)}))


class TestSecrets(Fixture):
    def test_token_shapes_are_refused_and_coordinates_pass(self) -> None:
        for token in ("lin_api_abc", "ghp_abc", "github_pat_abc", "ops_abc", "x" * 40):
            self.assertTrue(dc.token_shaped(token), token)
        for coordinate in (REF, "my.1password.com", "ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
            self.assertFalse(dc.token_shaped(coordinate), coordinate)

    def test_a_base64_secret_with_slashes_is_refused(self) -> None:
        # An AWS secret access key's shape: 40 base64 characters, no prefix.
        self.assertTrue(dc.token_shaped("wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"))

    def test_op_paths_are_names_unless_a_segment_is_a_token(self) -> None:
        for coordinate in (
            "op://Private/Linear API/credential",
            "op://Eng/lin_api_key/credential",
            "op://Engineering/LinearAPIKey/credential",
            "op://Eng/dropset_mainnet_deploy_keypair_backup/f",
            "op://Ops/ASIA-Pacific/f",
        ):
            self.assertFalse(dc.token_shaped(coordinate), coordinate)
        self.assertTrue(dc.token_shaped("op://v/ghp_" + "q" * 36 + "/f"))

    def test_a_pasted_secret_fails_at_read_naming_only_the_key(self) -> None:
        token = "lin_api_" + "s3cr3t" * 6
        self.write(f'[secrets]\nlinear_api_key_ref = "{token}"\n')
        with self.assertRaises(dc.DevConfigError) as caught:
            self.config().get("secrets.linear_api_key_ref")
        self.assertIn("secrets.linear_api_key_ref", str(caught.exception))
        self.assertNotIn(token, str(caught.exception))

    def test_a_pasted_secret_fails_every_read_not_only_its_own(self) -> None:
        token = "ghp_" + "q" * 36
        self.write(f'[secrets]\nlinear_api_key_ref = "{token}"\n')
        with self.assertRaises(dc.DevConfigError) as caught:
            self.config().get("cargo_pool.lanes")
        self.assertIn("secrets.linear_api_key_ref", str(caught.exception))
        self.assertNotIn(token, str(caught.exception))

    def test_a_secrets_key_without_ref_fails_the_manifest(self) -> None:
        bad = {"rows": [{"key": "secrets.linear_api_key", "kind": "secret-ref"}]}
        self.manifest.write_text(json.dumps(bad), encoding="utf-8")
        with self.assertRaisesRegex(dc.DevConfigError, "_ref"):
            self.config().rows


class TestManifest(Fixture):
    def refused(self, data, pattern: str) -> None:
        self.manifest.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(dc.DevConfigError, pattern):
            self.config().rows

    def test_each_bad_manifest_is_refused(self) -> None:
        cases = [
            ([], "rows list"),
            ({"rows": ["x"]}, "not an object"),
            ({"rows": [{"key": "plain", "kind": "knob"}]}, "section.name"),
            ({"rows": [{"key": "9x.y", "kind": "knob"}]}, "section.name"),
            ({"rows": [{"key": "a.b-c", "kind": "knob"}]}, "section.name"),
            ({"rows": [{"key": "a.b", "kind": "nope"}]}, "unknown kind"),
            (
                {
                    "rows": [
                        {"key": "a.b", "kind": "knob"},
                        {"key": "a.b", "kind": "knob"},
                    ]
                },
                "appears twice",
            ),
            ({"rows": [{"key": "secrets.x_ref", "kind": "knob"}]}, "secret-ref"),
            ({"rows": [{"key": "a.x_ref", "kind": "secret-ref"}]}, "secret-ref"),
            ({"rows": [{"key": "a.names", "kind": "deny-list"}]}, "deny-list"),
            (
                {
                    "rows": [
                        {"key": "a.b_c", "kind": "knob"},
                        {"key": "a_b.c", "kind": "knob"},
                    ]
                },
                "shell name a_b_c",
            ),
        ]
        for data, pattern in cases:
            with self.subTest(pattern=pattern):
                self.refused(data, pattern)

    def test_a_missing_or_malformed_manifest_is_refused(self) -> None:
        self.manifest.unlink()
        with self.assertRaisesRegex(dc.DevConfigError, "no manifest"):
            self.config().rows
        self.manifest.write_text("{\n  nope", encoding="utf-8")
        with self.assertRaisesRegex(dc.DevConfigError, "malformed at line 2"):
            self.config().rows


class TestTypes(Fixture):
    def test_each_kind_refuses_a_wrong_type(self) -> None:
        rate = '"m" = { input = 1.0, output = 2.0, cache_read = 0.1 }'
        for text, key in (
            ("[fleet]\ntotal = [1]\n", "fleet.total"),
            ("[linear]\nteam_id = 5\n", "linear.team_id"),
            (f"[models.rates]\n{rate}\n", "models.rates"),
            (
                '[mainnet_key_guard]\nvault_names = "one"\n',
                "mainnet_key_guard.vault_names",
            ),
        ):
            with self.subTest(key=key):
                self.write(text)
                with self.assertRaisesRegex(dc.DevConfigError, key):
                    self.config().get("cargo_pool.lanes")


class TestScalarSection(Fixture):
    def test_a_scalar_where_a_section_belongs_fails_every_read(self) -> None:
        self.write("fleet = 5\n")
        with self.assertRaisesRegex(dc.DevConfigError, r"fleet is set as a value"):
            self.config().get("cargo_pool.lanes")


class TestModuleReader(Fixture):
    def test_module_get_and_require_read_the_default_manifest(self) -> None:
        self.write()
        # Restored, not cleared: the package pins the run's reader.
        self.addCleanup(setattr, dc, "_default", dc._default)
        dc._default = None
        with mock.patch.object(dc, "default_manifest", return_value=self.manifest):
            self.assertEqual(dc.get("fleet.total"), 9)
            self.assertEqual(dc.require("cargo_pool.lanes"), 2)
            with self.assertRaises(dc.DevConfigError):
                dc.require("fleet.unknown")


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

    def test_the_rate_table_prints_its_model_ids_alone(self) -> None:
        self.write()
        code, out, _ = self.run_cli("shell", "models.rates")
        self.assertEqual((code, out), (0, "models_rates=anthropic.claude:v1\n"))

    def test_the_guard_names_are_refused(self) -> None:
        self.write()
        for key in (
            "mainnet_key_guard.vault_names",
            "mainnet_key_guard.enabled",
            "fleet.stray",
        ):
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
            "mainnet_key_guard.enabled",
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


class TestFromText(Fixture):
    """``from_text``: a row's value written as text, typed as the file holds it."""

    def typed(self, key: str, text: str):
        return dc.from_text(self.config().rows[key], text)

    def test_each_kind_is_typed(self) -> None:
        self.assertEqual(self.typed("fleet.total", " 7\n"), 7)
        self.assertEqual(self.typed("fleet.label", 'a "label"'), 'a "label"')
        self.assertIs(self.typed("iterm.rightmost", "0"), False)
        rates = self.typed(
            "models.rates", "anthropic.claude:v1 5 25 0.5 10\n\nother 1 2 0.1 2\n"
        )
        self.assertEqual(rates["other"]["cache_read"], 0.1)
        self.assertEqual(
            self.typed(
                "mainnet_key_guard.vault_names", f"{GUARD_VAULT}, Second; Third"
            ),
            [GUARD_VAULT, "Second", "Third"],
        )
        self.assertEqual(self.typed("linear.team_id", " team-uuid\n"), "team-uuid")
        self.assertEqual(self.typed("secrets.linear_api_key_ref", REF + "\n"), REF)

    def test_a_token_for_a_coordinate_is_refused_and_not_echoed(self) -> None:
        token = "ghp_" + "q" * 36
        with self.assertRaises(dc.DevConfigError) as caught:
            self.typed("secrets.linear_api_key_ref", token)
        self.assertIn("secrets.linear_api_key_ref", str(caught.exception))
        self.assertNotIn(token, str(caught.exception))

    def test_each_malformed_value_is_refused_naming_its_key(self) -> None:
        for key, text in (
            ("models.rates", "model 1 2 3\n"),
            ("models.rates", "m 1 2 3 4\nm 1 2 3 4\n"),
            ("models.rates", "m 1 two 3 4\n"),
            ("models.rates", "m 1 -2 3 4\n"),
            ("iterm.rightmost", "maybe"),
        ):
            with self.subTest(key=key, text=text):
                with self.assertRaises(dc.DevConfigError) as caught:
                    self.typed(key, text)
                self.assertIn(key, str(caught.exception))

    def test_control_and_astral_characters_round_trip(self) -> None:
        values = {
            "a.text": 'tab\t del\x7f zero\x00 quote" back\\ é \U0001f600',
            "models.rates": {"m\U0001f600:v1": dict.fromkeys(dc.RATE_FIELDS, 1.0)},
        }
        self.assertEqual(
            dc.tomllib.loads(dc.render_toml(values)),
            {
                "a": {"text": values["a.text"]},
                "models": {"rates": values["models.rates"]},
            },
        )

    def test_import_env_is_gone(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            dc.main(["--manifest", str(self.manifest), "import-env"])


if __name__ == "__main__":
    unittest.main()
