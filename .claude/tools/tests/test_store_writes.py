"""Tests for store_writes.py — the lint on a tool naming an unlisted store."""

import io
import subprocess
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import store_check
from store_writes import ESCAPE, covered, paths, run

TRACKED = {".claude", ".claude/tools", ".claude/tools/startup.py", ".claude/config"}


def found(source: str) -> list[str]:
    return ["/".join(c) for _, c in paths(textwrap.dedent(source))]


class PathsTests(unittest.TestCase):
    def test_a_literal_and_a_resolved_chain_are_both_read(self):
        source = """
            from pathlib import Path
            STAMP = ".new-stamp.json"
            LOG = Path(".claude") / "scratch" / "close-log.jsonl"
            def stamp(base):
                return base / ".claude" / STAMP
            HOOK = ".claude/hooks/guard.py"
        """
        self.assertEqual(
            sorted(found(source)),
            [
                ".claude/.new-stamp.json",
                ".claude/hooks/guard.py",
                ".claude/scratch/close-log.jsonl",
            ],
        )

    def test_a_chain_stops_at_the_first_runtime_value(self):
        source = """
            def record(base, number):
                return base / ".claude" / "session-substrate" / f"{number}.x" / "y"
        """
        self.assertEqual(found(source), [".claude/session-substrate"])

    def test_prose_and_globs_are_not_paths(self):
        self.assertEqual(
            found('X = ".claude/skills/*/SKILL.md"\nY = ".claude/ is it"'), []
        )


class CoveredTests(unittest.TestCase):
    def setUp(self):
        self.stores = store_check.load()

    def cover(self, path: str) -> bool:
        return covered(path.split("/"), self.stores, TRACKED)

    def test_a_manifest_store_or_a_tracked_path_is_covered(self):
        self.assertTrue(self.cover(".claude/.startup-last-run.json"))
        self.assertTrue(self.cover(".claude/scratch/close-log.jsonl"))
        self.assertTrue(self.cover(".claude/session-substrate"))
        self.assertTrue(self.cover(".claude/session-substrate/sessions/abc"))
        self.assertTrue(self.cover(".claude/tools/startup.py"))
        self.assertTrue(self.cover(".claude/config/dev.toml"))

    def test_an_unlisted_untracked_path_is_not(self):
        self.assertFalse(self.cover(".claude/.new-stamp.json"))
        self.assertFalse(self.cover(".claude/session-substrate/new-ledger.db"))
        self.assertFalse(self.cover(".claude/tools/cache.sqlite"))


class RunTests(unittest.TestCase):
    def _run(self, source: str) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / "tool.py"
            tool.write_text(textwrap.dedent(source))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = run([str(tool)])
            return rc, out.getvalue() + err.getvalue()

    def test_a_tool_writing_a_new_store_fails(self):
        rc, text = self._run(
            """
            NAME = ".new-stamp.json"
            def stamp(base):
                (base / ".claude" / NAME).write_text("{}")
            """
        )
        self.assertEqual(rc, 1)
        self.assertIn(":4: .claude/.new-stamp.json is in no store manifest entry", text)

    def test_a_listed_store_passes_and_the_escape_exempts_a_line(self):
        rc, _ = self._run(
            f"""
            def stamp(base):
                (base / ".claude" / ".startup-last-run.json").write_text("{{}}")
                (base / ".claude" / "fixture.json").read_text()  # {ESCAPE}
            """
        )
        self.assertEqual(rc, 0)

    def test_naming_the_manifest_re_checks_every_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            tools = repo / ".claude" / "tools"
            tools.mkdir(parents=True)
            (tools / "leaky.py").write_text(
                'def f(base):\n    return base / ".claude" / ".leak.json"\n'
            )
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = run(
                    [
                        "--repo",
                        str(repo),
                        str(store_check.MANIFEST),
                    ]
                )
            # Not a git checkout: the tracked set is unreadable, a usage error.
            self.assertEqual(rc, 2)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = run(["--repo", str(repo), str(store_check.MANIFEST)])
            self.assertEqual(rc, 1)
            self.assertIn("leaky.py:2: .claude/.leak.json", out.getvalue())


if __name__ == "__main__":
    unittest.main()
