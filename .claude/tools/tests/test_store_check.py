"""Tests for store_check.py — the store manifest and its accounting walk."""

import io
import json
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import store_check
from store_check import ManifestError, check, load, run, slugify

UUID = "0f00db26-488c-4660-b98e-10290f3a6c74"
IGNORE = "\n".join(
    [
        ".claude/session-substrate/",
        ".claude/session-metrics/",
        ".claude/scratch/",
        ".claude/worktrees/",
        ".claude/.startup-last-run.json",
        ".claude/settings.local.json",
        ".claude/config/dev.toml",
        "__pycache__/",
    ]
)


def write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


class Checkout:
    """A throwaway base checkout holding one entry of each common store."""

    def __init__(self, tmp: Path, worktree: bool = False):
        self.root = tmp / "repo"
        self.root.mkdir()
        git(self.root, "init", "-q")
        if worktree:
            # A worktree's `.git` is a file; the walk reads that alone.
            git_dir = self.root / ".git"
            (tmp / "gitdir").mkdir()
            for child in git_dir.iterdir():
                child.rename(tmp / "gitdir" / child.name)
            git_dir.rmdir()
            git_dir.write_text(f"gitdir: {tmp / 'gitdir'}\n")
        write(self.root / ".gitignore", IGNORE + "\n")
        c = self.root / ".claude"
        write(c / "tools" / "tool.py", "print()\n")
        git(self.root, "add", ".gitignore", ".claude/tools/tool.py")
        for name in (
            "2967",
            "2967.class",
            "2967.kickoff.md",
            "dev-prelaunch-20261211",
        ):
            write(c / "session-substrate" / name)
        write(c / "session-substrate" / "sessions" / UUID)
        write(c / "session-metrics" / "digest-2026-12-11.json")
        write(c / ".startup-last-run.json", "{}")
        write(c / "settings.local.json", "{}")
        write(c / "config" / "dev.toml")
        write(c / "worktrees" / "2967" / "deep" / "tree.txt")
        if worktree:
            write(c / "scratch" / "spec.md")
        else:
            write(c / "scratch" / UUID / "brief.md")
            write(c / "scratch" / "close-log.jsonl")


class LoadTests(unittest.TestCase):
    def test_the_committed_manifest_names_every_store_of_the_survey_table(self):
        names = " | ".join(s.name for s in load()).lower()
        for store in (
            "worktrees",
            "worktree scratch",
            "transcripts",
            "file-history",
            "cli cache",
            "prompt history",
            "memory store",
            "daily digests",
            "ci cache",
            "cost history and true-up",
            "launch markers",
            "per-session records",
            "daily counters",
            "load log and ci verdicts",
            "run stamps",
            "local settings",
            "dev config",
        ):
            self.assertIn(store, names)
        data = json.loads(store_check.MANIFEST.read_text())
        outliers = " | ".join(o["name"] for o in data["outliers"]).lower()
        for outlier in ("temp", "cargo", "pull-throttle", "terminal", "client's own"):
            self.assertIn(outlier, outliers)

    def _manifest(self, tmp: str, pattern: str, **extra) -> Path:
        row = {
            "dirs": [".claude"],
            "entries": [pattern],
            "name": "probe",
            "purge": "p",
            "reader": "r",
            "writer": "w",
            **extra,
        }
        return write(Path(tmp) / "m.json", json.dumps({"stores": [row]}))

    def test_an_unanchored_pattern_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ManifestError, "not anchored"):
                load(self._manifest(tmp, "plan-.*\\.json"))

    def test_a_pattern_loose_enough_to_accept_anything_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ManifestError, "accepts anything"):
                load(self._manifest(tmp, "^.*$"))

    def test_a_store_with_no_purge_rule_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ManifestError, "no purge"):
                load(self._manifest(tmp, "^a$", purge=""))


class WalkTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.stores = load()

    def tearDown(self):
        self._tmp.cleanup()

    def unknown(self, root: Path, projects: Path | None = None) -> list[str]:
        result = check(root, projects, self.stores, time.time())
        return [row["path"] for row in result["unknown"]]

    def test_a_clean_base_tree_reports_nothing(self):
        repo = Checkout(self.tmp)
        self.assertEqual(self.unknown(repo.root), [])

    def test_a_planted_unknown_file_is_reported_and_nothing_else(self):
        repo = Checkout(self.tmp)
        write(repo.root / ".claude" / "session-substrate" / "mystery.bin", "abc")
        write(repo.root / ".claude" / "schedule-26-priorities.json")
        self.assertEqual(
            sorted(self.unknown(repo.root)),
            [
                ".claude/schedule-26-priorities.json",
                ".claude/session-substrate/mystery.bin",
            ],
        )

    def test_a_per_issue_servers_record_is_a_known_store(self):
        repo = Checkout(self.tmp)
        for name in ("3169.servers", "eng-3169.servers"):
            write(repo.root / ".claude" / "session-substrate" / name, "playwright")
        self.assertEqual(self.unknown(repo.root), [])

    def test_the_row_carries_the_path_size_and_age(self):
        repo = Checkout(self.tmp)
        write(repo.root / ".claude" / "stray.log", "12345")
        (row,) = check(repo.root, None, self.stores, time.time() + 86400 * 3)["unknown"]
        self.assertEqual(row["path"], ".claude/stray.log")
        self.assertEqual(row["bytes"], 5)
        self.assertAlmostEqual(row["age_days"], 3.0, delta=0.2)
        self.assertEqual(
            store_check.entry_text(row), ".claude/stray.log (5B, 3 days old)"
        )

    def test_a_tracked_file_is_not_state(self):
        repo = Checkout(self.tmp)
        write(repo.root / ".claude" / "skills" / "new" / "SKILL.md")
        git(repo.root, "add", ".claude/skills/new/SKILL.md")
        self.assertEqual(self.unknown(repo.root), [])

    def test_a_worktree_is_one_entry_and_an_odd_name_beside_it_is_reported(self):
        repo = Checkout(self.tmp)
        write(repo.root / ".claude" / "worktrees" / "junk" / "file")
        self.assertEqual(self.unknown(repo.root), [".claude/worktrees/junk"])

    def test_an_untracked_directory_with_an_ignored_child_is_one_entry(self):
        repo = Checkout(self.tmp)
        write(repo.root / ".claude" / "newdir" / "x")
        write(repo.root / ".claude" / "newdir" / "__pycache__" / "y.pyc")
        self.assertEqual(self.unknown(repo.root), [".claude/newdir"])

    def test_base_scratch_holds_session_directories_only(self):
        repo = Checkout(self.tmp)
        write(repo.root / ".claude" / "scratch" / "curate-brief.md")
        self.assertEqual(self.unknown(repo.root), [".claude/scratch/curate-brief.md"])

    def test_a_worktree_scratch_is_the_session_own_and_not_opened(self):
        repo = Checkout(self.tmp, worktree=True)
        write(repo.root / ".claude" / "scratch" / "anything.txt")
        self.assertEqual(self.unknown(repo.root), [])

    def test_the_home_walk_covers_this_project_and_its_worktrees_only(self):
        repo = Checkout(self.tmp)
        projects = self.tmp / "projects"
        own = projects / slugify(repo.root)
        write(own / f"{UUID}.jsonl")
        write(own / UUID / "subagents" / "a.jsonl")
        write(own / "memory" / "MEMORY.md")
        write(own / "stray.txt")
        write(projects / (slugify(repo.root) + "--claude-worktrees-12") / "odd.bin")
        write(projects / (slugify(repo.root) + "-frontend") / "sub.bin")
        write(projects / "-elsewhere" / "ignored.bin")
        self.assertEqual(
            sorted(self.unknown(repo.root, projects)),
            sorted(
                [
                    f"~/.claude/projects/{own.name}/stray.txt",
                    f"~/.claude/projects/{own.name}--claude-worktrees-12/odd.bin",
                    f"~/.claude/projects/{own.name}-frontend/sub.bin",
                ]
            ),
        )


class RunTests(unittest.TestCase):
    def _run(self, *argv: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = run(list(argv))
        return rc, out.getvalue() + err.getvalue()

    def test_exit_codes_and_the_json_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Checkout(Path(tmp))
            rc, text = self._run("--repo", str(repo.root), "--no-home", "--json")
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(text)["unknown"], [])
            write(repo.root / ".claude" / "leak.json")
            rc, text = self._run("--repo", str(repo.root), "--no-home")
            self.assertEqual(rc, 1)
            self.assertIn("unknown: .claude/leak.json", text)
            # The startup step reads the JSON on exit 1, so it must still print.
            rc, text = self._run("--repo", str(repo.root), "--no-home", "--json")
            self.assertEqual(rc, 1)
            paths = [r["path"] for r in json.loads(text)["unknown"]]
            self.assertEqual(paths, [".claude/leak.json"])
            # A home walk that finds no projects directory fails, never reads clean.
            empty = Path(tmp) / "projects"
            empty.mkdir()
            rc, text = self._run(
                "--repo", str(repo.root), "--projects", str(empty), "--json"
            )
            self.assertEqual(rc, 2)
            self.assertIn("no projects directory", text)
            bad = write(Path(tmp) / "bad.json", "{")
            rc, text = self._run("--repo", str(repo.root), "--manifest", str(bad))
            self.assertEqual(rc, 2)
            self.assertIn("invalid manifest", text)


if __name__ == "__main__":
    unittest.main()
