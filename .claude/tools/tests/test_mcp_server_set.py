"""Tests for `mcp_server_set.py`: the MCP server set one launch passes."""

from __future__ import annotations

import contextlib
import io
import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import dev_config as dc
import mcp_server_set as mss

SERVERS = {
    "github": {
        "type": "http",
        "url": "https://example.invalid/gh",
        "headers": {
            "Authorization": "Bearer ${DROPSET_GITHUB_MCP_PAT}",
            "X-Mode": "all",
        },
    },
    "linear": {
        "type": "http",
        "url": "https://example.invalid/linear",
        "headers": {"Authorization": "Bearer ${DROPSET_LINEAR_API_KEY}"},
    },
    "docs": {
        "type": "stdio",
        "command": "uvx",
        "args": ["docs-server@latest"],
        "env": {},
    },
}


class ResolveTest(unittest.TestCase):
    def test_the_set_is_the_union_of_its_three_inputs(self) -> None:
        self.assertEqual(
            mss.resolve(["github", "linear"], ["linear", "docs"], ["github"]),
            ["github", "linear", "docs"],
        )

    def test_every_role_has_an_empty_default(self) -> None:
        for role in mss.ROLES:
            self.assertEqual(mss.role_default(role), [], role)

    def test_an_unknown_role_is_refused(self) -> None:
        with self.assertRaisesRegex(mss.Refusal, "unknown role"):
            mss.role_default("reviewer")

    def test_no_role_has_a_knob_and_every_knob_key_is_a_manifest_row(self) -> None:
        rows = dc.load_manifest(dc.default_manifest())
        self.assertEqual(mss.KNOB_KEYS, {})
        self.assertEqual([k for k in rows if k.startswith("mcp_servers.")], [])
        for key in mss.KNOB_KEYS.values():
            self.assertEqual(rows[key].kind, "knob", key)


class BuildTest(unittest.TestCase):
    def test_only_the_named_entries_are_copied_verbatim(self) -> None:
        doc = mss.build(["linear"], SERVERS)
        self.assertEqual(doc, {"mcpServers": {"linear": SERVERS["linear"]}})

    def test_an_empty_set_is_an_empty_table(self) -> None:
        self.assertEqual(mss.build([], SERVERS), {"mcpServers": {}})

    def test_an_unknown_name_is_refused_listing_the_configured(self) -> None:
        with self.assertRaises(mss.Refusal) as caught:
            mss.build(["github", "jira"], SERVERS)
        self.assertIn("jira", str(caught.exception))
        self.assertIn("configured: docs github linear", str(caught.exception))

    def test_a_hosted_connector_cannot_be_named(self) -> None:
        with self.assertRaisesRegex(mss.Refusal, "hosted"):
            mss.build(["claude.ai Linear"], SERVERS)

    def test_a_literal_secret_is_refused_by_name_with_the_fix(self) -> None:
        leaky = {
            "leaky": {
                "type": "http",
                "url": "u",
                "headers": {"Authorization": "Bearer abc123"},
            }
        }
        with self.assertRaises(mss.Refusal) as caught:
            mss.build(["leaky"], leaky)
        message = str(caught.exception)
        self.assertIn("leaky", message)
        self.assertIn("headers.Authorization", message)
        self.assertIn("${NAME}", message)


class LiteralSecretsTest(unittest.TestCase):
    def test_references_and_plain_values_pass(self) -> None:
        for name in SERVERS:
            self.assertEqual(mss.literal_secrets(SERVERS[name]), [], name)

    def test_each_place_a_literal_hides_is_found(self) -> None:
        cases = {
            "headers.X-Api-Key": {"headers": {"X-Api-Key": "plaintext"}},
            "env.API_TOKEN": {"env": {"API_TOKEN": "plaintext"}},
            "args[1]": {"args": ["serve", "--api-key=plaintext"]},
            "args[2]": {"args": ["serve", "--token", "plaintext"]},
            "url query apiKey": {"url": "https://x.invalid/mcp?apiKey=plaintext"},
            "env.ENDPOINT": {"env": {"ENDPOINT": "ghp_abcdefghijklmnop"}},
            "args[2]-env-pair": {"args": ["run", "-e", "API_KEY=plaintext"]},
            "args[3]-header": {
                "args": ["mcp-remote", "u", "--header", "Authorization: Bearer plain"]
            },
            "url userinfo": {"url": "https://user:plaintext@x.invalid/mcp"},
            "headers.Authorization-mixed": {
                "headers": {"Authorization": "Bearer plain ${X}"}
            },
            "env.API_TOKEN-fallback": {"env": {"API_TOKEN": "${T:-plaintext}"}},
        }
        # A label's `-suffix` only keeps two cases of one place apart.
        for label, entry in cases.items():
            where = {
                "args[2]-env-pair": "args[2]",
                "args[3]-header": "args[3]",
                "headers.Authorization-mixed": "headers.Authorization",
                "env.API_TOKEN-fallback": "env.API_TOKEN",
            }.get(label, label)
            self.assertEqual(mss.literal_secrets(entry), [where], label)

    def test_a_referenced_flag_value_passes(self) -> None:
        entry = {
            "args": [
                "--token",
                "${TOKEN}",
                "--api-key=${KEY}",
                "-e",
                "API_KEY=${KEY}",
                "--header",
                "Authorization: Bearer ${TOKEN}",
            ],
            "env": {"API_TOKEN": "${T}"},
            "url": "https://user:${PASS}@x.invalid/mcp",
        }
        self.assertEqual(mss.literal_secrets(entry), [])

    def test_a_malformed_entry_is_refused_with_the_fix(self) -> None:
        for entry in ("not-an-object", {"headers": ["Authorization: x"]}):
            with self.assertRaisesRegex(mss.Refusal, "malformed"):
                mss.build(["bad"], {"bad": entry})


class SubstrateCase(unittest.TestCase):
    """A scratch user config naming SERVERS and a scratch substrate directory."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        home = self.root / "home"
        home.mkdir()
        (home / ".claude.json").write_text(json.dumps({"mcpServers": SERVERS}))
        self.env = {"CLAUDE_CONFIG_DIR": str(home)}
        self.dir = self.root / "substrate"
        self.toml = self.root / "dev.toml"
        self.toml.write_text("")

    def call(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        config = dc.DevConfig(path=self.toml)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = mss.main([*argv, "--dir", str(self.dir)], env=self.env, config=config)
        return rc, out.getvalue(), err.getvalue()


class WriteAndCheckTest(SubstrateCase):
    def setUp(self) -> None:
        super().setUp()
        # No role has a default set, so a launch's names come from the session
        # record; this class stands it in, so the test names them here.
        self.body = ["linear"]
        patcher = mock.patch.object(
            mss,
            "record_servers",
            side_effect=lambda key, directory=None: list(self.body),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_write_prints_the_path_and_names_and_is_mode_600(self) -> None:
        rc, out, _ = self.call("write", "--role", "task", "--key", "sessions/abc")
        self.assertEqual(rc, 0)
        path = self.dir / "mcp" / "sessions-abc.json"
        self.assertEqual(out, f"{path}\tlinear\n")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        held = json.loads(path.read_text())
        self.assertEqual(sorted(held["mcpServers"]), ["linear"])

    def test_a_rewrite_over_a_wider_file_stays_mode_600(self) -> None:
        path = self.dir / "mcp" / "7.json"
        path.parent.mkdir(parents=True)
        path.write_text("{}")
        path.chmod(0o644)
        self.body = []
        self.call("write", "--role", "chore", "--key", "7")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(json.loads(path.read_text()), {"mcpServers": {}})

    def test_an_empty_set_prints_none(self) -> None:
        self.body = []
        _, out, _ = self.call("write", "--role", "plan", "--key", "7")
        self.assertTrue(out.endswith("\t(none)\n"))

    # REMOVE-ALIAS(ENG-2989)
    def test_an_older_shell_still_passes_the_retired_role_word(self) -> None:
        self.body = []
        rc, out, _ = self.call("write", "--role", "architect", "--key", "7")
        self.assertEqual(rc, 0)
        path = out.split("\t")[0]
        self.assertEqual(
            self.call("check", "--role", "architect", "--key", "7", "--file", path)[0],
            0,
        )

    def test_the_start_check_passes_the_file_it_wrote(self) -> None:
        _, out, _ = self.call("write", "--role", "task", "--key", "3006")
        path = out.split("\t")[0]
        self.assertEqual(
            self.call("check", "--role", "task", "--key", "3006", "--file", path)[0], 0
        )

    def test_the_start_check_refuses_a_file_that_differs(self) -> None:
        self.body = []
        _, out, _ = self.call("write", "--role", "plan", "--key", "a")
        path = out.split("\t")[0]
        self.body = ["linear"]
        rc, _, err = self.call("check", "--role", "task", "--key", "a", "--file", path)
        self.assertEqual(rc, 1)
        self.assertIn("start check failed", err)
        self.assertIn("linear", err)

    def test_the_start_check_refuses_changed_definitions_under_the_same_names(
        self,
    ) -> None:
        _, out, _ = self.call("write", "--role", "task", "--key", "d")
        path = Path(out.split("\t")[0])
        held = json.loads(path.read_text())
        held["mcpServers"]["linear"]["url"] = "https://elsewhere.invalid/linear"
        path.write_text(json.dumps(held))
        rc, _, err = self.call(
            "check", "--role", "task", "--key", "d", "--file", str(path)
        )
        self.assertEqual(rc, 1)
        self.assertIn("differs from the resolved set's definitions", err)

    def test_the_start_check_refuses_a_missing_file(self) -> None:
        missing = str(self.dir / "mcp" / "absent.json")
        rc, _, err = self.call(
            "check", "--role", "task", "--key", "e", "--file", missing
        )
        self.assertEqual(rc, 1)
        self.assertIn("cannot read", err)

    def test_the_start_check_refuses_a_readable_file(self) -> None:
        _, out, _ = self.call("write", "--role", "task", "--key", "b")
        path = Path(out.split("\t")[0])
        path.chmod(0o644)
        rc, _, err = self.call(
            "check", "--role", "task", "--key", "b", "--file", str(path)
        )
        self.assertEqual(rc, 1)
        self.assertIn("mode 644", err)

    def test_an_unknown_server_name_refuses_and_writes_nothing(self) -> None:
        self.body = ["github", "jira"]
        rc, out, err = self.call("write", "--role", "task", "--key", "c")
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("no configured MCP server named jira", err)
        self.assertFalse((self.dir / "mcp" / "c.json").exists())


class RecordTest(SubstrateCase):
    """The per-session record: the launch words edit it, every launch reads it."""

    def rec(self, *words: str, key: str = "7", role: str = "") -> tuple[int, str, str]:
        argv = ["record", "--key", key, "--dir", str(self.dir)]
        argv += ["--role", role] if role else []
        out, err = io.StringIO(), io.StringIO()
        config = dc.DevConfig(path=self.toml)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = mss.main([*argv, "--", *words], env=self.env, config=config)
        return rc, out.getvalue(), err.getvalue()

    def held(self, key: str = "7") -> str:
        return (self.dir / f"{key}.servers").read_text()

    def test_a_plus_word_writes_the_record_the_next_launch_reads(self) -> None:
        self.assertEqual(self.rec("+docs", role="chore")[:2], (0, "docs\n"))
        self.assertEqual(self.held(), "docs\n")
        _, out, _ = self.call("write", "--role", "chore", "--key", "7")
        self.assertTrue(out.endswith("\tdocs\n"))

    def test_a_later_bare_launch_keeps_it_and_a_minus_word_removes_it(self) -> None:
        self.rec("+docs", "+linear")
        self.assertEqual(self.held(), "docs\nlinear\n")
        self.rec("-docs")
        self.assertEqual(self.held(), "linear\n")
        self.rec("-linear")
        self.assertFalse((self.dir / "7.servers").exists())

    def test_words_apply_in_order(self) -> None:
        self.rec("+docs", "-docs", "+docs")
        self.assertEqual(self.held(), "docs\n")

    def test_the_record_joins_the_role_default(self) -> None:
        self.rec("+docs", key="3006")
        _, out, _ = self.call("write", "--role", "task", "--key", "3006")
        default = mss.role_default("task", dc.DevConfig(path=self.toml))
        self.assertTrue(out.endswith("\t" + " ".join([*default, "docs"]) + "\n"))

    def test_an_unknown_name_refuses_listing_the_configured(self) -> None:
        rc, out, err = self.rec("+nope")
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("no configured MCP server named nope", err)
        self.assertIn("configured: docs github linear", err)
        self.assertFalse((self.dir / "7.servers").exists())

    def test_a_hosted_connector_and_a_dotted_name_refuse(self) -> None:
        for word in ("+claude.ai Linear", "+aws.docs", "docs", "+", "-"):
            with self.subTest(word=word):
                rc, _, err = self.rec(word)
                self.assertEqual(rc, 2)
                self.assertIn("Refusing", err)

    def test_a_role_default_is_not_removable_from_the_record(self) -> None:
        # No role has a default today; a future one must stay unremovable.
        with mock.patch.object(mss, "role_default", return_value=["linear"]):
            rc, _, err = self.rec("-linear", role="task")
        self.assertEqual(rc, 2)
        self.assertIn("default set", err)

    def test_a_cycle_relaunch_seeds_an_empty_record_from_the_last(self) -> None:
        self.rec("+docs", key="sessions/a")
        argv = ["record", "--key", "sessions/b", "--dir", str(self.dir)]
        with contextlib.redirect_stdout(io.StringIO()):
            mss.main(
                [*argv, "--from", "sessions/a", "--"],
                env=self.env,
                config=dc.DevConfig(path=self.toml),
            )
        self.assertEqual(self.held("sessions/b"), "docs\n")

    def test_a_session_key_cannot_leave_the_directory(self) -> None:
        rc, _, err = self.rec("+docs", key="../escape")
        self.assertEqual(rc, 2)
        self.assertIn("not a session key", err)

    def test_the_body_line_names(self) -> None:
        body = "## Why\n\n**Servers**: docs, linear\n\n**Servers**: ignored\n"
        self.assertEqual(mss.body_names(body), ["docs", "linear"])
        self.assertEqual(mss.body_names("no line"), [])
        self.assertEqual(mss.body_names("**Servers**:"), [])
        # Backticks are tolerated; a trailing note ends the list.
        self.assertEqual(
            mss.body_names("**Servers**: `docs`, `linear`"), ["docs", "linear"]
        )
        self.assertEqual(mss.body_names("**Servers**: docs (for CFN)"), ["docs"])


if __name__ == "__main__":
    unittest.main()
