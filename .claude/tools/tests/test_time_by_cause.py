"""Tests for time_by_cause.py: the cause table, the trend lines, the log."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import time_by_cause as tbc

NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)


def stamp(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def task(kind="claude", tier="helper", causes=None) -> dict:
    return {"role": "task", "kind": kind, "tier": tier, "causes_s": causes}


class SessionCausesTest(unittest.TestCase):
    def test_splits_wall_and_nets_tests_out_of_the_race(self):
        out = tbc.session_causes(
            3600,
            [
                {"dimension": "verify-race", "seconds": 900},
                {"dimension": "ci-checks", "seconds": 600},
                {"dimension": "ci-queue", "seconds": 300},
                {"dimension": "lock", "seconds": 60},
            ],
            [{"seconds": 120}, {"seconds": None}],
            (400, 400),
        )
        self.assertEqual(out["local_checks"], 500)
        self.assertEqual(out["tools_tests"], 400)
        self.assertEqual(out["rebasing"], 120)
        self.assertEqual(out["rest"], 3600 - 500 - 400 - 600 - 300 - 60 - 120)

    def test_a_bare_run_is_not_netted_out_of_the_race(self):
        out = tbc.session_causes(
            3600, [{"dimension": "verify-race", "seconds": 900}], [], (400, 0)
        )
        self.assertEqual(out["local_checks"], 900)
        self.assertEqual(out["tools_tests"], 400)

    def test_no_wall_time_is_no_record(self):
        self.assertIsNone(tbc.session_causes(None, [], [], 0))


class TableTest(unittest.TestCase):
    def test_groups_by_kind_and_tier_and_counts_left_out(self):
        causes = {"wall_s": 600, "rest": 300, "tools_tests": 300}
        lines = tbc.table_lines(
            [task(causes=causes), task(kind="product", causes=causes), task()]
        )
        text = "\n".join(lines)
        self.assertIn("claude · helper: 1 session(s), 10 min", text)
        self.assertIn("product · helper", text)
        self.assertIn("1 task session(s) left out", text)
        self.assertIn("50%", text)

    def test_series_is_behind_the_flag(self):
        causes = {"wall_s": 60, "rest": 60}
        session = {**task(causes=causes), "issue": "ENG-1"}
        self.assertNotIn("ENG-1", "\n".join(tbc.table_lines([session])))
        self.assertIn("ENG-1", "\n".join(tbc.table_lines([session], series=True)))

    def test_other_roles_are_ignored(self):
        lines = tbc.table_lines([{"role": "chore", "causes_s": {"wall_s": 1}}])
        self.assertIn("none recorded", "\n".join(lines))


class TrendTest(unittest.TestCase):
    def test_prints_when_moved_a_minute_and_a_tenth(self):
        line = tbc.trend_line("remote CI", [1200.0] * 5, [780.0] * 5)
        self.assertEqual(line, "remote CI: up 7 min per run against last week")

    def test_silent_when_too_few_runs(self):
        self.assertIsNone(tbc.trend_line("x", [1200.0] * 4, [60.0] * 5))

    def test_silent_when_the_move_is_small(self):
        self.assertIsNone(tbc.trend_line("x", [630.0] * 5, [600.0] * 5))
        # Over a minute but under a tenth.
        self.assertIsNone(tbc.trend_line("x", [3700.0] * 5, [3600.0] * 5))

    def test_lines_read_each_source(self):
        tests = [
            {"at": stamp(d), "label": tbc.TOOLS_TESTS, "wall_s": 600.0}
            for d in (1, 2, 3, 4, 5)
        ] + [
            {"at": stamp(d), "label": tbc.TOOLS_TESTS, "wall_s": 300.0}
            for d in (8, 9, 10, 11, 12)
        ]
        gates = [{"at": stamp(d), "remote_s": 60.0} for d in range(1, 13)]
        out = tbc.trend_lines(NOW, gates, tests, [])
        self.assertEqual(out, ["- tools' tests: up 5 min per run against last week"])


class TrendSourcesTest(unittest.TestCase):
    def entries(self, days, **fields):
        return {
            "ci": {"entries": [{"started": stamp(d) + "Z", **fields} for d in days]}
        }

    def test_queue_wait_and_down_direction_from_stored_entries(self):
        twins = [
            self.entries((1, 2, 3, 4, 5), queue_wait_min=2.0),
            self.entries((8, 9, 10, 11, 12), queue_wait_min=10.0),
        ]
        out = tbc.trend_lines(NOW, [], [], twins)
        self.assertEqual(
            out, ["- merge queue wait: down 8 min per run against last week"]
        )

    def test_remote_falls_back_to_entry_wall_and_gate_wins_when_present(self):
        twins = [
            self.entries((1, 2, 3, 4, 5), wall_min=20.0),
            self.entries((8, 9, 10, 11, 12), wall_min=10.0),
        ]
        out = tbc.trend_lines(NOW, [], [], twins)
        self.assertEqual(out, ["- remote CI: up 10 min per run against last week"])
        gates = [{"at": stamp(d), "remote_s": 600.0} for d in range(1, 13)]
        self.assertEqual(tbc.trend_lines(NOW, gates, [], twins), [])

    def test_local_gate_reads_local_s(self):
        gates = [{"at": stamp(d), "local_s": 900.0} for d in (1, 2, 3, 4, 5)] + [
            {"at": stamp(d), "local_s": 300.0} for d in (8, 9, 10, 11, 12)
        ]
        out = tbc.trend_lines(NOW, gates, [], [])
        self.assertEqual(out, ["- local gate: up 10 min per run against last week"])


class LogTest(unittest.TestCase):
    def test_record_round_trips_and_sums_by_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            tbc.record(tbc.TOOLS_TESTS, 90.0, 0, state, NOW)
            tbc.record(tbc.TOOLS_TESTS, 30.0, 1, state, NOW, nested=True)
            rows = tbc.read(state / tbc.LOG, tbc.TOOLS_TESTS)
            self.assertEqual([r["wall_s"] for r in rows], [90.0, 30.0])
            for r in rows:
                r["session"] = "abc"
            got = tbc.tests_by_session(rows, stamp(1), stamp(-1))
            self.assertEqual(got, {"abc": (120.0, 30.0)})

    def test_a_missing_log_reads_empty(self):
        self.assertEqual(tbc.read(Path("/nonexistent/cause-times.jsonl")), [])


if __name__ == "__main__":
    unittest.main()
