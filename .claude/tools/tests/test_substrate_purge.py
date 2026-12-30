"""Tests for ``substrate_purge`` — the substrate stores' purge rules."""

from __future__ import annotations

import datetime
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fleet_cost
import substrate_purge as sp

DAY = sp.SECONDS_PER_DAY
# 2026-12-11 12:00 UTC.
NOW = datetime.datetime(2026, 12, 11, 12, tzinfo=datetime.timezone.utc).timestamp()


class MarkerNameTests(unittest.TestCase):
    def test_every_launch_marker_shape_keys_on_its_number(self):
        for name in (
            "2410",
            "2410.class",
            "2410.tier",
            "2410.task-tier",
            "2410.ran-tier",
            "2410.token",
            "2410.claude",
            "2410.servers",
            "eng-2410",
            "eng-2410.servers",
        ):
            with self.subTest(name=name):
                self.assertEqual(sp.marker_number(name), 2410)

    def test_other_names_are_no_marker(self):
        for name in (
            "2410.kickoff.md",
            "eng-2410.token",
            "schedule-cycle-20261211",
            "old-prelaunch-20261211",
            "fleet-load.log",
            "ratify-ask-ENG-2410.json",
            "sessions",
        ):
            with self.subTest(name=name):
                self.assertIsNone(sp.marker_number(name))

    def test_groups_hold_only_regular_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("7", "7.tier", "eng-7", "8.token", "notes"):
                (root / name).write_text("x", encoding="utf-8")
            (root / "9").mkdir()
            (root / "10").symlink_to(root / "notes")
            groups = sp.marker_groups(root)
        self.assertEqual(
            {n: sorted(p.name for p in ps) for n, ps in groups.items()},
            {7: ["7", "7.tier", "eng-7"], 8: ["8.token"]},
        )

    def test_a_numbers_record_and_mcp_set_file_go_with_its_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mcp").mkdir()
            for name in ("7", "7.servers", "mcp/7.json", "mcp/schedule.json"):
                (root / name).write_text("x", encoding="utf-8")
            groups = sp.marker_groups(root)
        self.assertEqual(
            {n: sorted(p.name for p in ps) for n, ps in groups.items()},
            {7: ["7", "7.json", "7.servers"]},
        )


class DecideLaunchMarkerTests(unittest.TestCase):
    CUTOFF = NOW - sp.MARKER_QUIET_DAYS * DAY

    def _decide(self, number=5, newest=0.0, resolved=(5,), live=()):
        return sp.decide_launch_marker(
            number,
            newest,
            resolved=set(resolved),
            live_numbers=set(live),
            quiet_cutoff=self.CUTOFF,
        )

    def test_a_resolved_quiet_issue_goes(self):
        self.assertTrue(self._decide()[0])

    def test_an_open_or_unread_status_keeps_it(self):
        self.assertEqual(
            self._decide(resolved=()), (False, "issue open or status unread")
        )

    def test_a_live_worktree_keeps_it_whatever_the_status(self):
        # A paused session reopens on its markers' substrate and tier.
        self.assertEqual(self._decide(live=(5,)), (False, "worktree still exists"))

    def test_a_session_within_the_quiet_span_keeps_it(self):
        self.assertFalse(self._decide(newest=self.CUTOFF + 1)[0])

    def test_the_quiet_span_covers_the_cost_reports_window(self):
        # Its complete local days open at a midnight up to one day further back,
        # and a chore still running days past its last launch is allowed for.
        self.assertEqual(
            sp.MARKER_QUIET_DAYS,
            fleet_cost.LOCAL_DAYS + 1 + sp.SESSION_ALLOWANCE_DAYS,
        )

    def test_a_chore_launched_ten_days_ago_keeps_its_markers(self):
        # Its transcript is the base checkout's, never read here; its markers'
        # mtime is its last launch, which the cost window can still reach past.
        self.assertFalse(self._decide(newest=NOW - 10 * DAY)[0])

    def test_a_worktree_name_carries_its_number_in_either_shape(self):
        self.assertEqual(sp.worktree_number("2963"), 2963)
        self.assertEqual(sp.worktree_number("eng-2963"), 2963)
        self.assertIsNone(sp.worktree_number("scratch"))


class DecideSessionRecordTests(unittest.TestCase):
    CUTOFF = NOW - sp.SESSION_RECORD_DAYS * DAY

    def _decide(self, newest):
        return sp.decide_session_record(newest, quiet_cutoff=self.CUTOFF)

    def test_a_quiet_session_goes(self):
        self.assertTrue(self._decide(self.CUTOFF - 1)[0])

    def test_a_recently_written_session_keeps_its_files(self):
        self.assertFalse(self._decide(self.CUTOFF + 1)[0])
        self.assertFalse(self._decide(self.CUTOFF)[0])

    def test_an_unreadable_age_keeps_them(self):
        self.assertEqual(self._decide(0.0), (False, "age unreadable"))

    def test_the_span_outlasts_the_digest_window(self):
        # The digest reads a launch record only inside its one-day window.
        self.assertGreater(sp.SESSION_RECORD_DAYS, 2)

    def test_only_load_and_class_are_decided(self):
        self.assertEqual(sp.SESSION_RECORD_SUFFIXES, (".load", ".class"))


class CounterTests(unittest.TestCase):
    def test_a_counter_past_fourteen_days_expires(self):
        today = datetime.datetime.fromtimestamp(NOW).date()
        old = (today - datetime.timedelta(days=15)).strftime("%Y%m%d")
        edge = (today - datetime.timedelta(days=14)).strftime("%Y%m%d")
        for prefix in (
            "schedule-cycle-",
            "curate-cycle-",
            "dev-prelaunch-",
            "old-prelaunch-",
        ):
            with self.subTest(prefix=prefix):
                self.assertTrue(sp.counter_expired(f"{prefix}{old}", NOW))
                self.assertFalse(sp.counter_expired(f"{prefix}{edge}", NOW))

    def test_a_name_whose_day_does_not_parse_is_no_counter(self):
        for name in (
            "schedule-cycle-snooze",
            "curate-starting-20261101",
            "schedule-cycle-2026",
        ):
            with self.subTest(name=name):
                self.assertIsNone(sp.counter_expired(name, NOW))

    def test_kickoff_names(self):
        self.assertTrue(sp.is_kickoff("2635.kickoff.md"))
        self.assertFalse(sp.is_kickoff("notes.kickoff.md"))


class RowStampTests(unittest.TestCase):
    def test_both_log_shapes_read(self):
        self.assertEqual(
            sp.row_stamp('{"at": "2026-12-01T00:00:00Z", "tool": "x"}\n'),
            "2026-12-01T00:00:00Z",
        )
        self.assertEqual(
            sp.row_stamp("2026-12-01T00:00:00Z builders=1 builds=0\n"),
            "2026-12-01T00:00:00Z",
        )

    def test_an_unstamped_row_reads_none(self):
        for line in ("{not json\n", '{"tool": "x"}\n', "builders=1\n", "\n", "[1]\n"):
            with self.subTest(line=line):
                self.assertIsNone(sp.row_stamp(line))


class TrimTests(unittest.TestCase):
    AGE = sp.LogCap(Path("x.log"), days=30)

    def _lines(self):
        return [
            "2026-10-01T00:00:00Z builders=1\n",  # past 30 days
            "garbage\n",  # unstamped: kept
            json.dumps({"at": "2026-10-02T00:00:00Z"}) + "\n",  # past
            "2026-12-01T00:00:00Z builders=2\n",  # within
        ]

    def test_an_age_cap_drops_old_rows_and_keeps_unstamped_ones(self):
        kept = sp.trim_lines(self._lines(), self.AGE, NOW)
        self.assertEqual(kept, ["garbage\n", "2026-12-01T00:00:00Z builders=2\n"])

    def test_a_row_cap_keeps_the_newest_rows(self):
        cap = sp.LogCap(Path("x"), rows=2)
        self.assertEqual(sp.trim_lines(list("abcd"), cap, NOW), ["c", "d"])
        self.assertEqual(sp.trim_lines(list("ab"), cap, NOW), ["a", "b"])

    def test_plan_and_apply_trim_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.log"
            path.write_text("".join(self._lines()), encoding="utf-8")
            os.chmod(path, 0o640)
            plan = sp.plan_trim(path, self.AGE, NOW)
            self.assertEqual(plan.dropped, 2)
            freed = sp.apply_trim(path, self.AGE, NOW)
            self.assertEqual(freed, plan.freed)
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)
            self.assertEqual(
                path.read_text(encoding="utf-8"),
                "garbage\n2026-12-01T00:00:00Z builders=2\n",
            )
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["x.log"])
            # Nothing left to drop.
            self.assertIsNone(sp.plan_trim(path, self.AGE, NOW))

    def test_a_log_that_grew_mid_trim_is_left_whole(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.log"
            path.write_text("".join(self._lines()), encoding="utf-8")
            real_stat = Path.stat

            def grown(self_, *a, **k):
                st = real_stat(self_, *a, **k)
                if self_ == path:
                    return os.stat_result((*st[:6], st.st_size + 1, *st[7:]))
                return st

            with mock.patch.object(Path, "stat", grown):
                self.assertEqual(sp.apply_trim(path, self.AGE, NOW), 0)
            self.assertEqual(len(path.read_text(encoding="utf-8").splitlines()), 4)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["x.log"])

    def test_a_missing_or_symlinked_log_is_no_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "real.log"
            target.write_text("2026-01-01T00:00:00Z a\n", encoding="utf-8")
            link = Path(tmp) / "link.log"
            link.symlink_to(target)
            self.assertIsNone(sp.plan_trim(link, self.AGE, NOW))
            self.assertIsNone(sp.plan_trim(Path(tmp) / "absent", self.AGE, NOW))


if __name__ == "__main__":
    unittest.main()
