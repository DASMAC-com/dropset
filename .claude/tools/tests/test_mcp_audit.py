import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mcp_audit  # noqa: E402

KNOBS = (
    {"task": "DROPSET_MCP_SERVERS_TASK", "curate": "DROPSET_MCP_SERVERS_CURATE"},
    {
        "DROPSET_MCP_SERVERS_TASK": "github linear",
        "DROPSET_MCP_SERVERS_CURATE": "linear",
    },
)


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

    def audit(self, env=None, table=({}, {})):
        return mcp_audit.audit(self.repo, self.home, env or {}, table)


class TestSilent(Fixture):
    def test_nothing_found_is_an_empty_list(self):
        # Every knob emptied, an empty record, the user-scope definitions
        # (the set's source) and a settings file with neither flag.
        env = {"DROPSET_MCP_SERVERS_TASK": "", "DROPSET_MCP_SERVERS_CURATE": " "}
        self.write(self.repo / ".claude/session-substrate/3004.servers", "\n")
        self.write(self.home / ".claude.json", {"mcpServers": {"github": {}}})
        self.write(self.repo / ".claude/settings.json", {"permissions": {}})
        self.assertEqual(self.audit(env, KNOBS), [])

    def test_no_set_tool_checks_no_knob(self):
        self.assertEqual(mcp_audit.knob_findings({}, table=()), [])


class TestKnobs(Fixture):
    def test_an_unset_knob_reads_as_its_default(self):
        env = {"DROPSET_MCP_SERVERS_TASK": ""}
        self.assertEqual(
            self.audit(env, KNOBS),
            ["knob DROPSET_MCP_SERVERS_CURATE (curate, default): linear"],
        )

    def test_a_set_knob_names_its_servers(self):
        env = {"DROPSET_MCP_SERVERS_TASK": "github", "DROPSET_MCP_SERVERS_CURATE": ""}
        self.assertEqual(
            self.audit(env, KNOBS),
            ["knob DROPSET_MCP_SERVERS_TASK (task, set): github"],
        )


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


if __name__ == "__main__":
    unittest.main()
