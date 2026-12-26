"""`zsh_test_env.hermetic_env` — what the zsh suites' child env keeps and drops."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zsh_test_env import GUARD_BIN, LAUNCHER_SET_NAMES, hermetic_env

import dev_config  # on sys.path once zsh_test_env is imported

_OPERATOR = {
    "PATH": "/usr/bin",
    "HOME": "/home/someone",
    "DROPSET_MODEL_EXECUTOR": "real-model",
    "DROPSET_MODEL_RATES": "claude-real 1 2 3 4",
    "LINEAR_TEAM_ID": "real-team",
    "_DROPSET_REPO": "/repo",
    "ANTHROPIC_MODEL": "real-model",
    "AWS_PROFILE": "ds-dev",
    "CLAUDE_CODE_USE_BEDROCK": "1",
    "OP_SESSION_acct": "secret",
    "CLAUDE_CONFIG_DIR": "/home/someone/.claude",
    "ENABLE_PROMPT_CACHING_1H": "1",
    "CARGO_TARGET_DIR": "/pool",
}


class HermeticEnv(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = str(Path(self._tmp.name) / "home")

    def build(self, *also, env=None, config=None):
        with mock.patch.dict(os.environ, _OPERATOR, clear=True):
            return hermetic_env(self.home, *also, env=env, config=config)

    def test_every_operator_family_is_dropped(self):
        child = self.build()
        for name in (
            "DROPSET_MODEL_EXECUTOR",
            "DROPSET_MODEL_RATES",
            "LINEAR_TEAM_ID",
            "_DROPSET_REPO",
            "ANTHROPIC_MODEL",
            "AWS_PROFILE",
            "CLAUDE_CODE_USE_BEDROCK",
            "OP_SESSION_acct",
            "ENABLE_PROMPT_CACHING_1H",
        ):
            with self.subTest(name=name):
                self.assertNotIn(name, child)

    def test_a_launcher_set_name_in_the_parent_is_absent_from_the_child(self):
        """Read from the manifest, not listed by hand: a live key, token or
        plan date under a new name must not reach the suite's children."""
        self.assertIn("DROPSET_LINEAR_API_KEY", LAUNCHER_SET_NAMES)
        self.assertIn("DROPSET_GITHUB_MCP_PAT", LAUNCHER_SET_NAMES)
        self.assertIn("DROPSET_DAILY_DATE", LAUNCHER_SET_NAMES)
        live = {name: "live" for name in LAUNCHER_SET_NAMES}
        with mock.patch.dict(os.environ, {**_OPERATOR, **live}, clear=True):
            child = hermetic_env(self.home)
        for name in LAUNCHER_SET_NAMES:
            with self.subTest(name=name):
                self.assertNotIn(name, child)

    def test_a_suite_sets_a_launcher_set_name_after_the_scrub(self):
        child = self.build(env={"DROPSET_LINEAR_API_KEY": "held"})
        self.assertEqual(child["DROPSET_LINEAR_API_KEY"], "held")

    def test_the_transcript_tree_is_the_scratch_one(self):
        self.assertEqual(self.build()["CLAUDE_CONFIG_DIR"], self.home)

    def test_config_is_a_fixture_file_the_child_reader_honours(self):
        child = self.build(config={"fleet.total": 3, "models.executor": "m[1m]"})
        self.assertTrue(dev_config.run_vouched(child))
        reader = dev_config.DevConfig(path=Path(child[dev_config.ENV_OVERRIDE]))
        self.assertEqual(reader.get("fleet.total"), 3)
        self.assertEqual(reader.get("models.executor"), "m[1m]")
        # The base every case starts from: no iTerm escape, no network probe.
        self.assertIs(reader.get("iterm.disabled"), True)
        self.assertIs(reader.get("fleet.secrets_verify"), False)

    def test_the_rest_of_the_environment_survives(self):
        child = self.build()
        self.assertEqual(child["PATH"], f"{GUARD_BIN}{os.pathsep}/usr/bin")
        self.assertEqual(child["CARGO_TARGET_DIR"], "/pool")

    def test_the_du_guard_outranks_a_case_path(self):
        child = self.build(env={"PATH": "/case/bin"})
        self.assertEqual(child["PATH"], f"{GUARD_BIN}{os.pathsep}/case/bin")

    def test_a_suite_can_drop_its_own_names(self):
        self.assertNotIn("CARGO_TARGET_DIR", self.build("CARGO_TARGET_DIR"))

    def test_iterm_is_always_disabled(self):
        self.assertEqual(self.build()["DROPSET_ITERM_DISABLED"], "1")

    def test_the_case_env_wins(self):
        child = self.build(env={"DROPSET_MODEL_EXECUTOR": "placeholder"})
        self.assertEqual(child["DROPSET_MODEL_EXECUTOR"], "placeholder")

    def test_the_case_env_wins_over_the_forced_values_too(self):
        child = self.build(env={"CLAUDE_CONFIG_DIR": "/elsewhere"})
        self.assertEqual(child["CLAUDE_CONFIG_DIR"], "/elsewhere")


@unittest.skipUnless(shutil.which("du"), "no du on this machine")
class DuGuard(unittest.TestCase):
    """No suite spawns a `du` that walks outside its temp directory."""

    def du(self, *argv: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as home:
            return subprocess.run(
                ["du", *argv],
                capture_output=True,
                text=True,
                env=hermetic_env(home),
                check=False,
            )

    def test_a_path_outside_the_temp_root_is_refused_before_any_walk(self):
        proc = self.du("-sk", str(Path.home()))
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, "")
        self.assertIn("du guard: refused", proc.stderr)

    def test_one_outside_path_refuses_the_whole_call(self):
        with tempfile.TemporaryDirectory() as inside:
            proc = self.du("-k", "-d", "1", inside, "/")
        self.assertEqual(proc.returncode, 2)

    def test_no_operand_is_the_working_directory_and_refused(self):
        # The child inherits this process's cwd, the repo, outside the root.
        self.assertEqual(self.du("-sk").returncode, 2)

    def test_a_temp_path_runs_the_real_du(self):
        with tempfile.TemporaryDirectory() as inside:
            proc = self.du("-k", "-d", "1", inside)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(inside.rstrip("/"), proc.stdout)


@unittest.skipUnless(shutil.which("zsh"), "no zsh on this machine")
class OperatorZshenvDoesNotRun(unittest.TestCase):
    """zsh sources `.zshenv` even for `zsh -c`, so the name scrub alone would
    lose to an operator `.zshenv` that re-exports a scrubbed variable."""

    def test_a_zshenv_cannot_re_export_a_scrubbed_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            operator_home = Path(tmp) / "operator"
            operator_home.mkdir()
            (operator_home / ".zshenv").write_text(
                "export DROPSET_MODEL_EXECUTOR=leaked\n", encoding="utf-8"
            )
            with mock.patch.dict(
                os.environ, {"HOME": str(operator_home), "ZDOTDIR": str(operator_home)}
            ):
                env = hermetic_env(Path(tmp) / "scratch")
            out = subprocess.run(
                ["zsh", "-c", 'print -r -- "${DROPSET_MODEL_EXECUTOR-unset}"'],
                capture_output=True,
                text=True,
                check=True,
                env=env,
            ).stdout.strip()
        self.assertEqual(out, "unset")


if __name__ == "__main__":
    unittest.main()
