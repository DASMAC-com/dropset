import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import mcp_audit


class FakeSetTool:
    """``mcp_server_set``'s three names, each role resolved from ``sets``."""

    class Refusal(Exception):
        pass

    KNOB_KEYS = {
        "task": "mcp_servers.task",
        "curate": "mcp_servers.curate",
        "schedule": "mcp_servers.schedule",
    }

    def __init__(self, **sets):
        self.sets = sets

    def role_default(self, role):
        value = self.sets.get(role, [])
        if isinstance(value, Exception):
            raise value
        return value


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.home = Path(tmp.name) / "home"
        (self.repo / ".claude/session-substrate/sessions").mkdir(parents=True)
        (self.home / ".claude").mkdir(parents=True)

    def write(self, path: Path, data) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = data if isinstance(data, str) else json.dumps(data)
        path.write_text(text, encoding="utf-8")

    def audit(self, bodies=None):
        """The findings, with no live Linear read: ``bodies`` maps an issue key
        to the names its `**Servers**:` line holds."""
        read = (bodies or {}).get
        return mcp_audit.audit(self.repo, self.home, lambda key: read(key, []))


class TestSilent(Fixture):
    def test_nothing_found_is_an_empty_list(self):
        # An empty record, the user-scope definitions (the set's source) and
        # a settings file with neither flag.
        self.write(self.repo / ".claude/session-substrate/3004.servers", "\n")
        self.write(self.home / ".claude.json", {"mcpServers": {"github": {}}})
        self.write(self.repo / ".claude/settings.json", {"permissions": {}})
        self.assertEqual(self.audit(), [])


class TestKnobs(Fixture):
    """A role's knob is the launch set: a server it names is configured."""

    def knobs(self, tool):
        """Install ``tool`` as the set tool a stale audit would have read."""
        original = sys.modules.get("mcp_server_set")
        sys.modules["mcp_server_set"] = tool
        self.addCleanup(
            lambda: (
                sys.modules.__setitem__("mcp_server_set", original)
                if original
                else sys.modules.pop("mcp_server_set", None)
            )
        )

    def test_a_server_a_knob_names_is_not_listed(self):
        self.knobs(FakeSetTool(task=["github", "linear"], curate=["linear"]))
        self.assertEqual(self.audit(), [])

    def test_only_a_server_outside_the_knob_is_listed(self):
        self.knobs(FakeSetTool(task=["github", "linear"]))
        self.write(self.repo / ".claude/session-substrate/3004.servers", "aws-docs\n")
        self.assertEqual(self.audit(), ["record 3004: aws-docs"])


class TestRecords(Fixture):
    def test_a_record_with_additions_is_named_by_its_key(self):
        base = self.repo / ".claude/session-substrate"
        self.write(base / "3004.servers", "aws-docs\n")
        self.write(base / "sessions/abc.servers", "linear\ngithub\n")
        self.write(base / "3004.tier", "advisor\n")
        self.assertEqual(
            self.audit(),
            ["record 3004: aws-docs", "record sessions/abc: linear github"],
        )

    def test_a_server_the_servers_line_names_is_inside_the_launch_set(self):
        base = self.repo / ".claude/session-substrate"
        self.write(base / "3169.servers", "aws-docs\n")
        self.assertEqual(self.audit({"3169": ["aws-docs"]}), [])

    def test_only_the_names_beyond_the_servers_line_are_listed(self):
        base = self.repo / ".claude/session-substrate"
        self.write(base / "3169.servers", "aws-docs\nlinear\n")
        self.assertEqual(self.audit({"3169": ["aws-docs"]}), ["record 3169: linear"])

    def test_past_the_read_budget_the_record_stays_listed(self):
        base = self.repo / ".claude/session-substrate"
        self.write(base / "3169.servers", "aws-docs\n")
        with unittest.mock.patch.object(mcp_audit, "BODY_READ_BUDGET", -1.0):
            found = self.audit({"3169": ["aws-docs"]})
        self.assertEqual(found, ["record 3169: aws-docs"])

    def test_a_daily_role_key_reads_no_body(self):
        with unittest.mock.patch.object(mcp_audit.linear_api, "env_var") as env:
            self.assertEqual(mcp_audit.body_servers("abc"), [])
        env.assert_not_called()

    def test_a_readable_body_gives_its_servers_line_names(self):
        with (
            unittest.mock.patch.object(
                mcp_audit.linear_api, "env_var", return_value="k"
            ),
            unittest.mock.patch.object(
                mcp_audit.verb_check,
                "fetch_description",
                return_value="x\n**Servers**: aws-docs\n",
            ),
        ):
            self.assertEqual(mcp_audit.body_servers("3169"), ["aws-docs"])

    def test_an_unreadable_body_leaves_the_record_listed(self):
        base = self.repo / ".claude/session-substrate"
        self.write(base / "3169.servers", "aws-docs\n")
        with unittest.mock.patch.object(
            mcp_audit.linear_api, "env_var", side_effect=mcp_audit.VerbCheckError("x")
        ):
            found = mcp_audit.audit(self.repo, self.home)
        self.assertEqual(found, ["record 3169: aws-docs"])

    def test_an_undecodable_record_is_skipped(self):
        path = self.repo / ".claude/session-substrate/9.servers"
        path.write_bytes(b"\xff\xfe\x00")
        self.assertEqual(self.audit(), [])


class TestSettings(Fixture):
    def test_project_scope_servers_under_the_repo(self):
        projects = {
            str(self.repo / ".claude/worktrees/9"): {"mcpServers": {"aws-docs": {}}},
            "/elsewhere": {"mcpServers": {"x": {}}},
            str(self.repo): {"mcpServers": {}},
        }
        self.write(self.home / ".claude.json", {"projects": projects})
        self.assertEqual(
            self.audit(),
            ["setting ~/.claude.json project .claude/worktrees/9: aws-docs"],
        )

    def test_a_repo_mcp_json(self):
        self.write(self.repo / ".mcp.json", {"mcpServers": {"b": {}, "a": {}}})
        self.assertEqual(self.audit(), ["setting .mcp.json: a b"])

    def test_the_project_server_flags(self):
        self.write(
            self.home / ".claude/settings.json", {"enableAllProjectMcpServers": True}
        )
        self.write(
            self.repo / ".claude/settings.local.json",
            {"enabledMcpjsonServers": ["linear"], "enableAllProjectMcpServers": False},
        )
        self.assertEqual(
            self.audit(),
            [
                "setting ~/.claude/settings.json enableAllProjectMcpServers: true",
                'setting .claude/settings.local.json enabledMcpjsonServers: ["linear"]',
            ],
        )

    def test_an_unreadable_file_is_skipped(self):
        self.write(self.repo / ".mcp.json", "{not json")
        self.assertEqual(self.audit(), [])

    def test_an_odd_shape_names_no_server(self):
        # A client file of an unexpected shape is skipped, never a crash.
        self.write(self.home / ".claude.json", {"projects": ["a", "b"]})
        self.write(self.repo / ".mcp.json", {"mcpServers": True})
        self.assertEqual(self.audit(), [])
        projects = {str(self.repo): {"mcpServers": 1}}
        self.write(self.home / ".claude.json", {"projects": projects})
        self.assertEqual(self.audit(), [])


if __name__ == "__main__":
    unittest.main()
