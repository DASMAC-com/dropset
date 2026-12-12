import json
import tempfile
import unittest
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


EMPTY = FakeSetTool()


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

    def audit(self, tool=EMPTY):
        return mcp_audit.audit(self.repo, self.home, tool)


class TestSilent(Fixture):
    def test_nothing_found_is_an_empty_list(self):
        # Every knob emptied, an empty record, the user-scope definitions
        # (the set's source) and a settings file with neither flag.
        self.write(self.repo / ".claude/session-substrate/3004.servers", "\n")
        self.write(self.home / ".claude.json", {"mcpServers": {"github": {}}})
        self.write(self.repo / ".claude/settings.json", {"permissions": {}})
        self.assertEqual(self.audit(), [])

    def test_no_set_tool_checks_no_knob(self):
        self.assertEqual(mcp_audit.knob_findings(False), [])


class TestKnobs(Fixture):
    def test_each_role_still_naming_a_server(self):
        tool = FakeSetTool(task=["github", "linear"], curate=["linear"])
        self.assertEqual(
            self.audit(tool),
            [
                "knob mcp_servers.curate (curate): linear",
                "knob mcp_servers.task (task): github linear",
            ],
        )

    def test_a_refused_read_adds_nothing(self):
        tool = FakeSetTool(task=FakeSetTool.Refusal("dev.toml unreadable"))
        self.assertEqual(self.audit(tool), [])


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


class TestSetToolImport(unittest.TestCase):
    def importing(self, exc):
        def fake(name):
            raise exc

        original = mcp_audit.importlib.import_module
        mcp_audit.importlib.import_module = fake
        self.addCleanup(setattr, mcp_audit.importlib, "import_module", original)

    def test_an_absent_set_tool_checks_no_knob(self):
        self.importing(ModuleNotFoundError("no", name="mcp_server_set"))
        self.assertEqual(mcp_audit.knob_findings(), [])

    def test_a_broken_set_tool_is_one_finding(self):
        self.importing(ImportError("cannot import name x", name="dev_config"))
        (line,) = mcp_audit.knob_findings()
        self.assertTrue(line.startswith("knob check unavailable: ImportError"))


if __name__ == "__main__":
    unittest.main()
