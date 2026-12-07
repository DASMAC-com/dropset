"""Tests for deps_bumps.py — run with `make tools-test T=test_deps_bumps`."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import deps_bumps
from deps_bumps import DepsBumpsError, plan, run

NOW = datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)


def adv(ident, ecosystem, severity, fixed=">=1.0.0", ignored=False):
    return {
        "id": ident,
        "ecosystem": ecosystem,
        "severity": severity,
        "package": f"pkg-{ident.lower()}",
        "fixed": fixed,
        "ignored": ignored,
        "version": "0.9.0",
        "title": f"{ident} title",
    }


# The advisory list as `deps_audit.py --advisories-out` writes it: two filed
# bands in each scanned ecosystem, plus every row that must NOT file.
ADVISORIES = [
    adv("GHSA-pqg4-j6r4-53mv", "javascript", "critical"),
    adv("GHSA-w5p7-h5w8-2hfq", "javascript", "high"),
    adv("RUSTSEC-2026-0185", "rust", "high"),
    adv("RUSTSEC-2026-0186", "rust", "high"),
    adv("RUSTSEC-2026-0001", "rust", "moderate"),
    adv("RUSTSEC-2026-0002", "rust", "low"),
    adv("RUSTSEC-2026-0003", "rust", "critical", fixed=None),
    adv("RUSTSEC-2026-0004", "rust", "critical", ignored=True),
    adv("RUSTSEC-2026-0005", "rust", "warning"),
]


class FakeBoard:
    """An in-memory board: filed tasks keep their bodies for the next run."""

    def __init__(self, tasks=None):
        self.tasks = list(tasks or [])
        self.writes = []

    def open_tasks(self):
        return [dict(t) for t in self.tasks]

    def file(self, title, body, priority, dry_run):
        ident = f"ENG-{9000 + len(self.tasks)}"
        self.writes.append(("file", ident, title, priority))
        if not dry_run:
            self.tasks.append(
                {
                    "identifier": ident,
                    "title": f"[Task/Bedrock] {title}",
                    "priority": priority,
                    "description": body,
                    "state_type": "backlog",
                }
            )
        return f"FILED {ident}"

    def append(self, identifier, text, dry_run):
        self.writes.append(("append", identifier, text))
        if not dry_run:
            task = next(t for t in self.tasks if t["identifier"] == identifier)
            task["description"] += "\n\n" + text
        return f"APPENDED to {identifier}"


class PlanTests(unittest.TestCase):
    def test_only_live_fixed_high_and_critical_file(self):
        ids = sorted(a["id"] for a in deps_bumps.fileable(ADVISORIES))
        self.assertEqual(
            ids,
            [
                "GHSA-pqg4-j6r4-53mv",
                "GHSA-w5p7-h5w8-2hfq",
                "RUSTSEC-2026-0185",
                "RUSTSEC-2026-0186",
            ],
        )

    def test_one_task_per_ecosystem_and_urgent_only_with_a_critical(self):
        actions = plan(ADVISORIES, [])
        self.assertEqual([a["action"] for a in actions], ["file", "file"])
        by_eco = {a["ecosystem"]: a for a in actions}
        self.assertEqual(set(by_eco), {"javascript", "rust"})
        self.assertEqual(by_eco["javascript"]["priority"], deps_bumps.URGENT)
        self.assertEqual(by_eco["rust"]["priority"], deps_bumps.HIGH)
        self.assertEqual(len(by_eco["rust"]["parts"]), 2)

    def test_the_body_fingerprints_each_advisory_on_its_own_line(self):
        rust = [a for a in deps_bumps.fileable(ADVISORIES) if a["ecosystem"] == "rust"]
        body = deps_bumps.body_for("rust", rust)
        self.assertEqual(
            deps_bumps.fingerprints_in(body),
            {"deps-rust:rustsec-2026-0185", "deps-rust:rustsec-2026-0186"},
        )
        for line in body.splitlines():
            # An emphasis span never wraps a newline.
            self.assertEqual(line.count("**") % 2, 0, line)
        self.assertNotIn("Claude:", deps_bumps.title_for("rust"))

    def test_a_task_past_backlog_gets_a_fresh_task_not_an_append(self):
        todo = {
            "identifier": "ENG-1",
            "title": f"[Task/Bedrock] {deps_bumps.title_for('rust')}",
            "priority": deps_bumps.HIGH,
            "description": "**Fingerprint**: deps-rust:rustsec-2026-0185",
            "state_type": "unstarted",
        }
        actions = plan(ADVISORIES, [todo])
        rust = next(a for a in actions if a["ecosystem"] == "rust")
        self.assertEqual(rust["action"], "file")
        self.assertEqual([a["id"] for a in rust["parts"]], ["RUSTSEC-2026-0186"])
        self.assertEqual(rust["in_flight"], ["ENG-1"])

    def test_a_python_advisory_files_its_own_task(self):
        actions = plan([adv("GHSA-py00-0000-0001", "python", "high")], [])
        self.assertEqual(actions[0]["ecosystem"], "python")
        self.assertIn("Python", deps_bumps.title_for("python"))


class RunTests(unittest.TestCase):
    def write(self, tmp, advisories, ran_at=NOW):
        path = Path(tmp) / "advisories.json"
        path.write_text(
            json.dumps({"ran_at": ran_at.isoformat(), "advisories": advisories})
        )
        return path

    def run_once(self, path, board, *extra):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(
                    run(["--advisories", str(path), *extra], board=board, now=NOW), 0
                )
        return out.getvalue()

    def test_a_second_run_over_the_same_list_files_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(tmp, ADVISORIES)
            board = FakeBoard()
            self.run_once(path, board)
            self.assertEqual(len(board.writes), 2)
            out = self.run_once(path, board)
            self.assertEqual(len(board.writes), 2)
            self.assertEqual(out.count("HELD"), 2)

    def test_a_new_advisory_appends_to_the_backlog_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            board = FakeBoard()
            self.run_once(self.write(tmp, ADVISORIES), board)
            rust_task = next(t for t in board.tasks if "Rust" in t["title"])
            later = ADVISORIES + [adv("RUSTSEC-2026-0999", "rust", "critical")]
            out = self.run_once(self.write(tmp, later), board)
            kind, ident, text = board.writes[-1]
            self.assertEqual((kind, ident), ("append", rust_task["identifier"]))
            self.assertIn("deps-rust:rustsec-2026-0999", text)
            self.assertEqual(len(board.tasks), 2)
            # A critical joining a High task is the curator's priority write.
            self.assertIn(f"CURATOR {ident} now holds a critical", out)
            self.assertEqual(rust_task["priority"], deps_bumps.HIGH)

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            board = FakeBoard()
            self.run_once(self.write(tmp, ADVISORIES), board, "--dry-run")
            self.assertEqual(board.tasks, [])

    def test_a_stale_list_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = datetime(2026, 12, 4, tzinfo=timezone.utc)
            path = self.write(tmp, ADVISORIES, ran_at=old)
            with self.assertRaises(DepsBumpsError):
                run(["--advisories", str(path)], board=FakeBoard(), now=NOW)

    def test_a_missing_list_is_one_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(DepsBumpsError):
                run(
                    ["--advisories", str(Path(tmp) / "absent.json")],
                    board=FakeBoard(),
                    now=NOW,
                )


if __name__ == "__main__":
    unittest.main()
