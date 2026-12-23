# cspell:word cands
"""Tests for ``db_levers``: each rule tripped once, each exemption once, and
the three probe verdicts, over embedded readings."""

from __future__ import annotations

import datetime
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import db_levers as dl
import db_readings as dr
import linear_api as la
import trim_levers as tl

START = datetime.date(2026, 11, 1)
GIB = dr.GIB


def day(i):
    return (START + datetime.timedelta(days=i)).isoformat()


def stmt_readings(specs, n):
    """``specs``: ``(text, role, per_day)`` with ``per_day(i) -> (calls, avg_ms)``.
    Returns ``n`` cumulative readings, the counters running totals."""
    zero = {c: 0 for c in dr.COUNTERS}
    readings = []
    totals = {i: {"calls": 0, "total_ms": 0.0} for i in range(len(specs))}
    for d in range(n):
        stmts = []
        for i, (text, role, per_day) in enumerate(specs):
            calls, avg = per_day(d)
            totals[i]["calls"] += calls
            totals[i]["total_ms"] += calls * avg
            stmts.append(
                {**zero, "text": text, "role": role, **totals[i], "blocks_read": 0}
            )
        readings.append(
            {"_day": day(d), "statements": stmts, "rest": dict(zero, count=0)}
        )
    return readings


def size_readings(n, table, bytes_at, indexes=None):
    return [
        {
            "_day": day(d),
            "tables": [
                {
                    "name": table,
                    "rows_estimate": 1,
                    "table_bytes": bytes_at(d),
                    "index_bytes": 0,
                }
            ],
            "indexes": indexes(d) if indexes else [],
        }
        for d in range(n)
    ]


def run(statements, sizes, projection=None, today=None):
    today = today or datetime.date.fromisoformat(statements[-1]["_day"])
    ranked, new, _ = dl.find_candidates(
        statements, sizes, today, projection, charge_for=lambda d: None
    )
    return {c["fingerprint"].split(":")[1].rsplit("-", 1)[0]: c for c in ranked}, new


FLAT = size_readings(31, "t", lambda d: 1000)
SEL = "select * from record_raw_exchange where venue = $1"


class SlowerTests(unittest.TestCase):
    def per_day(self, slow_from):
        return lambda d: (200, 10.0 if d < slow_from else 50.0)

    def test_trips_on_three_readings_running(self):
        s = stmt_readings([("select 1", "node", self.per_day(28))], 31)
        found, _ = run(s, FLAT)
        self.assertIn("slower", found)
        self.assertTrue(found["slower"]["fileable"])

    def test_two_readings_is_not_three(self):
        s = stmt_readings([("select 1", "node", self.per_day(29))], 31)
        found, _ = run(s, FLAT)
        self.assertNotIn("slower", found)

    def test_other_role_is_never_a_candidate(self):
        s = stmt_readings([("select 1", "grafana", self.per_day(25))], 31)
        found, _ = run(s, FLAT)
        self.assertNotIn("slower", found)

    def test_under_a_hundred_calls_is_not_judged(self):
        s = stmt_readings(
            [("select 1", "node", lambda d: (50, 10 if d < 25 else 90))], 31
        )
        found, _ = run(s, FLAT)
        self.assertNotIn("slower", found)


class IndexTests(unittest.TestCase):
    def idx(self, **kw):
        return lambda d: [
            {"name": "ix", "table": "t", "bytes": 5 * GIB * 100, "scans": 0, **kw}
        ]

    def test_unused_index_trips(self):
        s = size_readings(31, "t", lambda d: 1000, self.idx())
        found, _ = run(stmt_readings([], 31), s)
        self.assertTrue(found["unused-index"]["fileable"])

    def test_key_backing_index_is_exempt(self):
        s = size_readings(31, "t", lambda d: 1000, self.idx(backs_key=True))
        found, _ = run(stmt_readings([], 31), s)
        self.assertNotIn("unused-index", found)

    def test_the_writers_key_indexes_are_exempt_by_name(self):
        # The telemetry job writes name, table, bytes and scans, no key flag.
        names = ["manifest_venue_pkey", "manifest_venue_name_key"]
        s = size_readings(
            31,
            "t",
            lambda d: 1000,
            lambda d: [
                {"name": n, "table": "manifest_venue", "bytes": GIB, "scans": 0}
                for n in names
            ],
        )
        found, _ = run(stmt_readings([], 31), s)
        self.assertNotIn("unused-index", found)

    def test_a_plain_index_named_like_the_writers_is_a_candidate(self):
        s = size_readings(
            31,
            "t",
            lambda d: 1000,
            lambda d: [
                {
                    "name": "record_raw_exchange_20261220_venue_idx",
                    "table": "record_raw_exchange_20261220",
                    "bytes": 5 * GIB * 100,
                    "scans": 1,
                }
            ],
        )
        found, _ = run(stmt_readings([], 31), s)
        self.assertTrue(found["unused-index"]["fileable"])

    def test_a_used_index_is_not_a_candidate(self):
        s = size_readings(
            31, "t", lambda d: 1000, lambda d: [{"name": "ix", "bytes": 1, "scans": d}]
        )
        found, _ = run(stmt_readings([], 31), s)
        self.assertNotIn("unused-index", found)

    def test_under_the_floor_is_reported_never_filed(self):
        s = size_readings(
            31, "t", lambda d: 1000, lambda d: [{"name": "ix", "bytes": 10, "scans": 0}]
        )
        found, _ = run(stmt_readings([], 31), s)
        self.assertFalse(found["unused-index"]["fileable"])


class GrowthTests(unittest.TestCase):
    def test_steady_growth_is_quiet(self):
        s = size_readings(31, "t", lambda d: (100 + d) * GIB)
        found, _ = run(stmt_readings([], 31), s)
        self.assertNotIn("growth", found)

    def test_growth_trips_on_a_jump(self):
        # A step of 40 GiB at reading 27 lifts the seven-day rate over twice
        # the week before on the last three readings.
        s = size_readings(31, "t", lambda d: (100 + d + (40 if d >= 27 else 0)) * GIB)
        found, _ = run(stmt_readings([], 31), s)
        self.assertIn("growth", found)


class MissingTests(unittest.TestCase):
    def test_two_days_late_is_for_the_operator(self):
        statements = stmt_readings([], 31)
        today = datetime.date.fromisoformat(
            statements[-1]["_day"]
        ) + datetime.timedelta(2)
        found, _ = run(statements, FLAT, today=today)
        self.assertTrue(found["missing"]["operator"])
        self.assertTrue(found["missing"]["fileable"])

    def test_one_day_late_is_not(self):
        statements = stmt_readings([], 31)
        today = datetime.date.fromisoformat(
            statements[-1]["_day"]
        ) + datetime.timedelta(1)
        found, _ = run(statements, FLAT, today=today)
        self.assertNotIn("missing", found)


class DollarTests(unittest.TestCase):
    def test_rise_over_both_floors(self):
        found, _ = run(
            stmt_readings([], 31), FLAT, {"projected": 80.0, "previous": 50.0}
        )
        self.assertIn("dollars", found)

    def test_ten_dollar_floor(self):
        found, _ = run(
            stmt_readings([], 31), FLAT, {"projected": 14.0, "previous": 5.0}
        )
        self.assertNotIn("dollars", found)

    def test_no_projection_is_not_measured(self):
        lines = dl.render([], [], 10, {}, None)
        self.assertIn("U11 not measured", lines[-1])


class HeldIdeasTests(unittest.TestCase):
    def test_reader_trips(self):
        s = stmt_readings(
            [
                ("select 1", "node", lambda d: (100, 10.0)),
                ("select 2", "node_read", lambda d: (100, 5.0)),
            ],
            31,
        )
        found, _ = run(s, FLAT)
        self.assertIn("reader", found)

    def test_reader_quiet_below_a_quarter(self):
        s = stmt_readings(
            [
                ("select 1", "node", lambda d: (100, 10.0)),
                ("select 2", "node_read", lambda d: (100, 1.0)),
            ],
            31,
        )
        found, _ = run(s, FLAT)
        self.assertNotIn("reader", found)

    def test_retention_trips_over_twenty_five_dollars(self):
        big = size_readings(31, dr.RAW_TABLE, lambda d: 400 * GIB)
        found, _ = run(stmt_readings([], 31), big)
        self.assertIn("retention", found)

    def test_retention_quiet_when_small(self):
        found, _ = run(
            stmt_readings([], 31), size_readings(31, dr.RAW_TABLE, lambda d: GIB)
        )
        self.assertNotIn("retention", found)

    def test_raw_index_trips_on_a_slow_read(self):
        s = stmt_readings([(SEL, "node_read", lambda d: (10, 1500.0))], 31)
        found, _ = run(s, FLAT)
        self.assertIn("raw-index", found)

    def test_raw_index_ignores_a_fast_read(self):
        s = stmt_readings([(SEL, "node_read", lambda d: (10, 50.0))], 31)
        found, _ = run(s, FLAT)
        self.assertNotIn("raw-index", found)


class NewStatementTests(unittest.TestCase):
    def test_a_statement_entering_the_top_twenty_is_named(self):
        specs = [
            (f"select {i}", "node", lambda d, i=i: (10, 100.0 + i)) for i in range(20)
        ]
        specs.append(
            ("select new", "node", lambda d: (10, 10000.0) if d == 30 else (10, 0.0))
        )
        _, new = run(stmt_readings(specs, 31), FLAT)
        self.assertEqual(len(new), 1)
        self.assertIn("select new", new[0])


class RankTests(unittest.TestCase):
    def test_ranked_by_dollars_then_seconds(self):
        a = dl.candidate("slower", "a", "a", usd=1.0, seconds=9)
        b = dl.candidate("slower", "b", "b", usd=5.0, seconds=1)
        self.assertEqual(dl.rank([a, b])[0]["what"], "b")

    def test_operator_then_fileable_then_report_only(self):
        rep = dl.candidate("slower", "r", "r", usd=0.9)
        fil = dl.candidate("slower", "f", "f", seconds=500)
        op = dl.candidate("missing", "o", "o", operator=True)
        order = [c["what"] for c in dl.rank([rep, fil, op])]
        self.assertEqual(order, ["o", "f", "r"])

    def test_one_text_under_two_roles_is_one_candidate(self):
        s = stmt_readings(
            [
                ("select 1", "node", lambda d: (200, 10.0 if d < 28 else 50.0)),
                ("select 1", "node_read", lambda d: (200, 10.0 if d < 28 else 50.0)),
            ],
            31,
        )
        found, _ = run(s, FLAT)
        self.assertIn("slower", found)
        ranked, _, _ = dl.find_candidates(
            s, FLAT, datetime.date.fromisoformat(s[-1]["_day"]), None, lambda d: None
        )
        self.assertEqual(sum(c["rule"] == "slower" for c in ranked), 1)

    def test_title_is_one_line(self):
        c = dl.candidate("slower", "x", "select 1\n  from   t\nwhere a = 1")
        self.assertNotIn("\n", dl.title(c))
        self.assertIn("select 1 from t", dl.title(c))

    def test_fingerprint_shape(self):
        c = dl.candidate("slower", "x", "x")
        self.assertRegex(c["fingerprint"], r"^node-db:slower-[0-9a-f]{8}$")

    def test_ten_shown_the_rest_counted(self):
        cands = [dl.candidate("slower", str(i), str(i), usd=i) for i in range(12)]
        lines = dl.render(dl.rank(cands), [], 10, {}, {})
        self.assertIn("2 more", lines[10])


class VerdictTests(unittest.TestCase):
    NOW = datetime.datetime(2026, 12, 21, tzinfo=datetime.timezone.utc)

    def issue(self, kind, done=None):
        return {"state": {"type": kind}, "completedAt": done}

    def test_no_match_files(self):
        self.assertEqual(dl.verdict([], self.NOW), "FILE")

    def test_open_is_not_filed(self):
        self.assertEqual(dl.verdict([self.issue("unstarted")], self.NOW), "OPEN")

    def test_canceled_never_again(self):
        matches = [
            self.issue("completed", "2026-01-01T00:00:00Z"),
            self.issue("canceled"),
        ]
        self.assertEqual(dl.verdict(matches, self.NOW), "CANCELED")

    def test_done_waits_fourteen_days(self):
        recent = self.issue("completed", "2026-12-15T00:00:00Z")
        old = self.issue("completed", "2026-12-01T00:00:00Z")
        self.assertEqual(dl.verdict([recent], self.NOW), "WAIT")
        self.assertEqual(dl.verdict([old], self.NOW), "FILE")


def fileable(n):
    return [dl.candidate("slower", f"s{i}", f"s{i}", seconds=500 - i) for i in range(n)]


class ProbeVerdictTests(unittest.TestCase):
    NOW = datetime.datetime(2026, 12, 21, tzinfo=datetime.timezone.utc)

    def probe(self, cands, found=None):
        """Run ``probe_verdicts`` with the board stubbed; returns the verdicts
        and the keys the probe was asked about."""
        asked = []

        def probe_many(key, project, keys):
            asked.extend(keys)
            return {k: (found or {}).get(k, []) for k in keys}

        with (
            mock.patch.object(tl, "probe_many", probe_many),
            mock.patch.object(tl, "env_var", lambda name: "key"),
            mock.patch.object(la, "project_id", lambda **kw: "project"),
        ):
            return dl.probe_verdicts(cands, self.NOW), asked

    def test_three_files_the_rest_are_later(self):
        cands = fileable(5)
        got, _ = self.probe(cands)
        order = [c["fingerprint"] for c in cands]
        self.assertEqual(
            [got[k] for k in order], ["FILE", "FILE", "FILE", "LATER", "LATER"]
        )

    def test_a_skipped_verdict_does_not_use_a_slot(self):
        cands = fileable(5)
        found = {cands[0]["fingerprint"]: [{"state": {"type": "unstarted"}}]}
        got, _ = self.probe(cands, found)
        self.assertEqual(got[cands[0]["fingerprint"]], "OPEN")
        files = [k for k, v in got.items() if v == "FILE"]
        self.assertEqual(len(files), 3)
        self.assertEqual(got[cands[4]["fingerprint"]], "LATER")

    def test_an_operator_candidate_is_never_probed(self):
        op = dl.candidate("missing", "o", "o", operator=True)
        cands = [op, *fileable(1)]
        got, asked = self.probe(cands)
        self.assertNotIn(op["fingerprint"], asked)
        self.assertNotIn(op["fingerprint"], got)
        self.assertEqual(got[cands[1]["fingerprint"]], "FILE")

    def test_a_report_only_candidate_is_never_probed(self):
        rep = dl.candidate("slower", "r", "r", usd=0.1)
        got, asked = self.probe([rep])
        self.assertEqual((got, asked), ({}, []))


class OutDirTests(unittest.TestCase):
    """``main`` writes the body of each ``FILE`` candidate, and no other."""

    def call(self, cands, verdicts, out):
        lines = []
        with (
            mock.patch.object(dr, "load_readings", lambda kind, n: ([], None)),
            mock.patch.object(dl, "month_projection", lambda: None),
            mock.patch.object(dl, "find_candidates", lambda *a: (cands, [], None)),
            mock.patch.object(dl, "probe_verdicts", lambda c: verdicts),
            mock.patch("builtins.print", lambda *a: lines.append(" ".join(a))),
        ):
            dl.main(["--probe", "--out-dir", str(out)])
        return lines

    def test_only_file_verdicts_are_written(self):
        cands = fileable(3)
        fps = [c["fingerprint"] for c in cands]
        verdicts = {fps[0]: "FILE", fps[1]: "OPEN", fps[2]: "LATER"}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "bodies"
            lines = self.call(cands, verdicts, out)
            written = sorted(p.name for p in out.iterdir())
            self.assertEqual(written, [fps[0].replace(":", "-") + ".md"])
            text = (out / written[0]).read_text()
        self.assertEqual(text, dl.body(cands[0]))
        self.assertTrue(text.startswith(f"**Fingerprint**: {fps[0]}\n"))
        self.assertEqual(sum(ln.startswith("FILE ") for ln in lines), 1)
        self.assertIn(
            dl.title(cands[0]), [ln for ln in lines if ln.startswith("FILE ")][0]
        )

    def test_no_file_verdict_writes_nothing(self):
        cands = fileable(2)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "bodies"
            self.call(cands, {c["fingerprint"]: "OPEN" for c in cands}, out)
            self.assertEqual(list(out.iterdir()), [])


class BodyTests(unittest.TestCase):
    def test_body_leads_with_the_fields(self):
        c = dl.candidate("unused-index", "ix", "index ix on t", usd=3.0, figures=["a"])
        text = dl.body(c)
        self.assertTrue(text.startswith("**Fingerprint**: node-db:unused-index-"))
        self.assertIn("**Estimate**: ~40 changed lines", text)
        self.assertIn("```\nindex ix on t\n```", text)


if __name__ == "__main__":
    unittest.main()
