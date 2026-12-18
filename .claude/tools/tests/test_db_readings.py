"""Tests for ``db_readings``: figures over embedded sample readings."""

from __future__ import annotations

import json
import unittest

import db_readings as dr


def stmt(text, calls=1, blocks_read=0, wal_bytes=0, total_ms=1.0, role="app"):
    return {
        "text": text,
        "role": role,
        "calls": calls,
        "total_ms": total_ms,
        "mean_ms": 1.0,
        "rows": 1,
        "blocks_read": blocks_read,
        "blocks_hit": 0,
        "io_read_ms": 0,
        "io_write_ms": 0,
        "blocks_dirtied": 0,
        "wal_bytes": wal_bytes,
    }


def statements_reading(day, stmts, rest=None):
    zero = {c: 0 for c in dr.COUNTERS}
    return {
        "version": 1,
        "taken_at": f"{day}T00:00:00Z",
        "sql_hash": "abc",
        "_day": day,
        "statements": stmts,
        "rest": {**zero, "count": 3, **(rest or {})},
    }


def sizes_reading(day, raw_bytes, other=1000, db=10 * dr.GIB):
    return {
        "version": 1,
        "taken_at": f"{day}T00:00:00Z",
        "sql_hash": "abc",
        "_day": day,
        "database_bytes": db,
        "tables": [
            {
                "name": "record_raw_exchange_20261201",
                "rows_estimate": 10,
                "table_bytes": raw_bytes // 2,
                "index_bytes": 0,
            },
            {
                "name": "record_raw_exchange_20261202",
                "rows_estimate": 10,
                "table_bytes": raw_bytes // 2,
                "index_bytes": 0,
            },
            {
                "name": "samples",
                "rows_estimate": 5,
                "table_bytes": other,
                "index_bytes": 0,
            },
        ],
        "indexes": [],
    }


class FingerprintTests(unittest.TestCase):
    def test_whitespace_is_collapsed(self):
        self.assertEqual(
            dr.fingerprint("select  1\n from t "), dr.fingerprint("select 1 from t")
        )

    def test_different_text_differs(self):
        self.assertNotEqual(dr.fingerprint("select 1"), dr.fingerprint("select 2"))


class StatementFigureTests(unittest.TestCase):
    def test_two_readings_a_day_apart(self):
        a = statements_reading(
            "2026-12-01", [stmt("select 1", calls=10, blocks_read=100)]
        )
        b = statements_reading(
            "2026-12-02", [stmt("select  1", calls=25, blocks_read=160)]
        )
        fig = dr.statement_figures(b, a)
        self.assertFalse(fig["reset"])
        self.assertEqual(fig["rows"][0]["calls"], 15)
        self.assertEqual(fig["rows"][0]["blocks_read"], 60)

    def test_counter_reset_gives_no_figure(self):
        a = statements_reading("2026-12-01", [stmt("select 1", calls=10)])
        b = statements_reading("2026-12-02", [stmt("select 1", calls=2)])
        fig = dr.statement_figures(b, a)
        self.assertTrue(fig["reset"])
        self.assertEqual(fig["rows"], [])

    def test_statement_in_one_reading_only(self):
        a = statements_reading("2026-12-01", [stmt("select 1", calls=1)])
        b = statements_reading(
            "2026-12-02", [stmt("select 1", calls=3), stmt("select 2", calls=9)]
        )
        fig = dr.statement_figures(b, a)
        self.assertEqual([r["text"] for r in fig["rows"]], ["select 1"])

    def test_role_is_part_of_the_match(self):
        a = statements_reading("2026-12-01", [stmt("select 1", calls=5, role="app")])
        b = statements_reading("2026-12-02", [stmt("select 1", calls=1, role="job")])
        self.assertEqual(dr.statement_figures(b, a)["rows"], [])

    def test_dollars_are_shared_by_blocks_and_wal(self):
        a = statements_reading("2026-12-01", [stmt("a"), stmt("b")])
        b = statements_reading(
            "2026-12-02",
            [
                stmt("a", blocks_read=30, wal_bytes=0),
                stmt("b", blocks_read=10, wal_bytes=100),
            ],
            rest={"blocks_read": 60, "wal_bytes": 100},
        )
        fig = dr.statement_figures(b, a)
        dr.add_dollars(fig, (10.0, 4.0))
        by = {r["text"]: r["est_usd"] for r in fig["rows"]}
        self.assertAlmostEqual(by["a"], 3.0)
        self.assertAlmostEqual(by["b"], 1.0 + 2.0)

    def test_no_charge_gives_no_dollar_figure(self):
        a = statements_reading("2026-12-01", [stmt("a")])
        b = statements_reading("2026-12-02", [stmt("a", calls=2)])
        fig = dr.statement_figures(b, a)
        dr.add_dollars(fig, None)
        self.assertIsNone(fig["rows"][0]["est_usd"])


class SizeTests(unittest.TestCase):
    def test_partitions_are_summed(self):
        sizes = dr.table_sizes(sizes_reading("2026-12-01", 400))
        self.assertEqual(sizes["record_raw_exchange"]["bytes"], 400)
        self.assertEqual(sizes["record_raw_exchange"]["rows"], 20)
        self.assertIn("samples", sizes)

    def test_fewer_than_eight_readings(self):
        readings = [sizes_reading(f"2026-12-0{i}", 100 * i) for i in range(1, 8)]
        self.assertIsNone(dr.growth(readings))
        out = dr.report([], readings)
        self.assertIn("growth a day: not enough readings", out)
        self.assertNotIn("measured figures for the storage design", out)

    def test_growth_over_seven_readings(self):
        readings = [sizes_reading(f"2026-12-0{i}", 100 * i) for i in range(1, 9)]
        g = dr.growth(readings)
        self.assertAlmostEqual(g["record_raw_exchange"]["bytes_a_day"], 100.0)
        self.assertEqual(g["samples"]["bytes_a_day"], 0)
        out = dr.report([], readings)
        self.assertIn("measured figures for the storage design", out)

    def test_projection(self):
        self.assertAlmostEqual(
            dr.projected_month_cost(dr.GIB, 0), dr.AURORA_USD_PER_GB_MONTH
        )


class ReaderTests(unittest.TestCase):
    def fake(self, objects):
        def run(args):
            if args[0] == "cloudformation":
                return json.dumps(
                    {"Exports": [{"Name": "x" + dr.BUCKET_EXPORT_SUFFIX, "Value": "b"}]}
                )
            if args[0] == "s3api":
                return json.dumps(sorted(objects))
            return json.dumps(objects[args[2].split("/", 3)[3]])

        return run

    def test_unknown_version_is_skipped_with_a_line(self):
        good = {"version": 1, "statements": [], "rest": {}}
        objs = {
            "statements/2026-12-01.json": good,
            "statements/2026-12-02.json": {"version": 9},
        }
        readings, notes = dr.load_readings("statements", 2, run=self.fake(objs))
        self.assertEqual(len(readings), 1)
        self.assertEqual(len(notes), 1)
        self.assertIn("unknown version", notes[0])

    def test_no_login_is_one_line_and_exit_zero(self):
        def refuse(args):
            raise dr.ReadError(
                "no readings: aws cloudformation list-exports failed: expired"
            )

        with self.assertRaises(dr.ReadError):
            dr.find_bucket(run=refuse)
        orig = dr.find_bucket
        dr.find_bucket = lambda *a, **k: refuse([])
        try:
            self.assertEqual(dr.main([]), 0)
        finally:
            dr.find_bucket = orig

    def test_no_bucket_export(self):
        def run(args):
            return json.dumps({"Exports": []})

        with self.assertRaises(dr.ReadError):
            dr.find_bucket(run=run)

    def test_no_object(self):
        def run(args):
            return "null" if args[0] == "s3api" else json.dumps({"Exports": []})

        with self.assertRaises(dr.ReadError):
            dr.load_readings("sizes", 8, run=run, bucket="b")


if __name__ == "__main__":
    unittest.main()
