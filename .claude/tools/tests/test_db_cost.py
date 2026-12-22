"""Tests for db_cost.py over embedded Cost Explorer fixtures."""

from __future__ import annotations

import contextlib
import datetime
import io
import json
import unittest

import db_cost as dc

TODAY = datetime.date(2026, 12, 21)
TAGGED = f"project${dc.TAG_VALUE}"


def group(usage_type, cost, qty="1", tag=TAGGED):
    return {
        "Keys": [usage_type, tag],
        "Metrics": {
            "UnblendedCost": {"Amount": str(cost), "Unit": "USD"},
            "UsageQuantity": {"Amount": qty, "Unit": "N/A"},
        },
    }


def period(day, groups, estimated=False):
    nxt = (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat()
    return {
        "TimePeriod": {"Start": day, "End": nxt},
        "Estimated": estimated,
        "Groups": groups,
    }


def month(first, count, per_day, tag=TAGGED):
    start = datetime.date.fromisoformat(first)
    return [
        period(
            (start + datetime.timedelta(days=i)).isoformat(),
            [
                group("USE1-InstanceUsage:db.r5.large", per_day, tag=tag),
                group("USE1-Aurora:StorageUsage", 0.5, tag=tag),
                group("USE1-Aurora:StorageIOUsage", 0.25, tag=tag),
                group("USE1-Aurora:BackupUsage", 0.25, tag=tag),
            ],
        )
        for i in range(count)
    ]


def reply(periods):
    return json.dumps({"ResultsByTime": periods})


def runner(periods, seen=None):
    def run(args):
        if seen is not None:
            seen.append(args)
        return reply(periods)

    return run


def normal():
    # November 30 days at $1 + 1 a day; December 1..21 at $4 a day.
    return month("2026-11-01", 30, 0.0) + month("2026-12-01", 21, 3.0)


class ClassifyTests(unittest.TestCase):
    def test_known_types(self):
        self.assertEqual(dc.classify("USE1-InstanceUsage:db.r5.large"), dc.CAPACITY)
        self.assertEqual(dc.classify("USE1-Aurora:ServerlessV2Usage"), dc.CAPACITY)
        self.assertEqual(dc.classify("USE1-Aurora:StorageUsage"), dc.STORED)
        self.assertEqual(dc.classify("USE1-Aurora:StorageIOUsage"), dc.IO)
        self.assertEqual(dc.classify("USE1-Aurora:BackupUsage"), dc.BACKUP)

    def test_unknown_keeps_its_name(self):
        self.assertEqual(dc.classify("USE1-Odd:Thing"), "USE1-Odd:Thing")


class ReportTests(unittest.TestCase):
    def data(self, periods):
        return dc.fetch(*dc.window(TODAY), run=runner(periods))

    def test_normal_month(self):
        seen: list = []
        data = dc.fetch(*dc.window(TODAY), run=runner(normal(), seen))
        self.assertEqual(len(seen), 1)
        self.assertIn("Start=2026-11-01,End=2026-12-22", seen[0])
        out = "\n".join(dc.report(data, TODAY))
        self.assertIn("database 2026-12-20: $4.00", out)
        self.assertNotIn("estimated", out)
        self.assertIn("month to date: $84.00", out)  # 21 days
        self.assertIn("month projected: $124.00 (average of 20 complete day(s))", out)
        for line in dc.LINES:
            self.assertIn(f"  {line}: ", out)
        self.assertIn("  reads and writes: $5.25", out)
        self.assertNotIn("covers every database", out)
        self.assertIn("candidate: database projected", out)  # vs $30 before

    def test_no_finding_when_flat(self):
        periods = month("2026-11-01", 30, 3.0) + month("2026-12-01", 21, 3.0)
        out = "\n".join(dc.report(self.data(periods), TODAY))
        self.assertNotIn("candidate", out)

    def test_no_finding_without_a_month_before(self):
        out = "\n".join(dc.report(self.data(month("2026-12-01", 21, 3.0)), TODAY))
        self.assertNotIn("candidate", out)

    def test_empty_result(self):
        periods = [period("2026-12-01", [])]
        self.assertEqual(
            dc.report(self.data(periods), TODAY), ["no database charges yet"]
        )

    def test_unknown_usage_type_is_printed(self):
        periods = month("2026-12-01", 21, 3.0)
        periods[0]["Groups"].append(group("USE1-Odd:Thing", 2.0))
        out = "\n".join(dc.report(self.data(periods), TODAY))
        self.assertIn("  USE1-Odd:Thing: $2.00", out)

    def test_estimated_day(self):
        periods = month("2026-12-01", 21, 3.0)
        periods[19]["Estimated"] = True  # the 20th, the latest complete day
        out = "\n".join(dc.report(self.data(periods), TODAY))
        self.assertIn("database 2026-12-20: $4.00 (estimated)", out)
        self.assertIn("1 estimated day(s)", out)

    def test_tag_inactive_covers_every_database(self):
        periods = month("2026-12-01", 21, 3.0, tag="project$")
        data = self.data(periods)
        self.assertTrue(data["covers_all"])
        out = "\n".join(dc.report(data, TODAY))
        self.assertIn("cover every database in the account", out)
        self.assertIn("month to date: $84.00", out)

    def test_tag_active_drops_untagged_rows(self):
        periods = month("2026-12-01", 21, 3.0)
        periods[0]["Groups"].append(group("USE1-InstanceUsage:x", 99.0, tag="project$"))
        data = self.data(periods)
        self.assertFalse(data["covers_all"])
        self.assertIn("month to date: $84.00", "\n".join(dc.report(data, TODAY)))

    def test_tag_activated_mid_window_keeps_earlier_days(self):
        periods = month("2026-11-01", 30, 0.0, tag="project$") + month(
            "2026-12-01", 21, 3.0
        )
        data = self.data(periods)
        self.assertTrue(data["covers_all"])
        self.assertTrue(data["mixed"])
        out = "\n".join(dc.report(data, TODAY))
        self.assertNotIn("candidate", out)
        self.assertEqual(dc.figures(data, TODAY)["before"], 30.0)

    def test_a_paged_reply_is_refused(self):
        paged = json.dumps({"ResultsByTime": [], "NextPageToken": "abc"})
        with self.assertRaises(dc.ReadError):
            dc.fetch(*dc.window(TODAY), run=lambda args: paged)

    def test_series_is_behind_the_flag(self):
        data = self.data(month("2026-12-01", 21, 3.0))
        self.assertNotIn("daily series", "\n".join(dc.report(data, TODAY)))
        self.assertIn("daily series", "\n".join(dc.report(data, TODAY, series=True)))


class IoChargeTests(unittest.TestCase):
    def test_sums_the_reads_and_writes_line(self):
        run = runner([period("2026-12-20", [group("USE1-Aurora:StorageIOUsage", 1.5)])])
        self.assertAlmostEqual(dc.io_charge("2026-12-20", run), 1.5)

    def test_none_without_a_figure(self):
        run = runner([period("2026-12-20", [group("USE1-Aurora:BackupUsage", 1.5)])])
        self.assertIsNone(dc.io_charge("2026-12-20", run))
        self.assertIsNone(dc.io_charge("2026-12-19", run))
        self.assertIsNone(dc.io_charge("not a day", run))

    def test_none_with_no_login(self):
        def run(args):
            raise dc.ReadError("no database cost: not logged in")

        self.assertIsNone(dc.io_charge("2026-12-20", run))


class MonthProjectionTests(unittest.TestCase):
    def test_the_projected_month_and_the_month_before(self):
        got = dc.month_projection(TODAY, runner(normal()))
        self.assertEqual(set(got), {"projected", "previous"})
        self.assertAlmostEqual(got["projected"], 4.0 * 31)
        self.assertAlmostEqual(got["previous"], 30.0)

    def test_none_without_a_month_before(self):
        run = runner(month("2026-12-01", 21, 3.0))
        self.assertIsNone(dc.month_projection(TODAY, run))

    def test_none_without_a_complete_day(self):
        run = runner(month("2026-11-01", 30, 0.0) + month("2026-12-21", 1, 3.0))
        self.assertIsNone(dc.month_projection(TODAY, run))

    def test_none_on_two_bases(self):
        november = month("2026-11-01", 30, 0.0, tag="project$other")
        run = runner(november + month("2026-12-01", 21, 3.0))
        self.assertIsNone(dc.month_projection(TODAY, run))

    def test_none_with_no_login(self):
        def run(args):
            raise dc.ReadError("no database cost: not logged in")

        self.assertIsNone(dc.month_projection(TODAY, run))


class MainTests(unittest.TestCase):
    def call(self, run, argv=()):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = dc.main(list(argv), run=run, today=TODAY)
        return code, buf.getvalue()

    def test_no_login_is_one_line_and_exit_zero(self):
        def run(args):
            raise dc.ReadError("no database cost: aws ce failed: expired token")

        code, out = self.call(run)
        self.assertEqual(code, 0)
        self.assertEqual(len(out.strip().splitlines()), 1)

    def test_empty_prints_only_the_one_line(self):
        code, out = self.call(runner([]))
        self.assertEqual((code, out), (0, "no database charges yet\n"))

    def test_garbage_reply_is_one_line(self):
        code, out = self.call(lambda args: "not json")
        self.assertEqual(code, 0)
        self.assertEqual(len(out.strip().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
