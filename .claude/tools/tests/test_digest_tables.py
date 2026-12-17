"""Stdlib ``unittest`` tests for ``digest_tables.py``: the role-and-model day
tables and the rollup over stored digests. Run via ``make tools-tests``."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import digest_tables as dt


def pr(sid, lines, estimate=None, cost=10.0, rebases=1, forced=0, kind="claude"):
    episodes = [
        {"kind": "rebase", "phase": "review", "moved": True, "turns": 4, "cost": 0.5}
        for _ in range(forced)
    ]
    episodes.append(
        {"kind": "rebase", "phase": "opening", "moved": True, "turns": 9, "cost": 9.0}
    )
    return {
        "session_id": sid,
        "role": "task",
        "kind": kind,
        "model": "claude-sonnet-5-5",
        "turns": 100,
        "input": 1,
        "output": 2,
        "cache_creation": 3,
        "cache_read": 4,
        "changed_lines": lines,
        "estimate_lines": estimate,
        "cumulative_dollars": cost,
        "window_dollars": cost,
        "rebases": rebases,
        "rebase_episodes": episodes,
    }


def twin(date, sessions, target=1000):
    return {
        "date": date,
        "knobs": {dt.TARGET_KEY: target},
        "sessions": sessions,
    }


TOO_FEW = dt.TOO_FEW


class DayTables(unittest.TestCase):
    def sessions(self, n):
        out = [pr(f"s{i}", 100, forced=1) for i in range(n)]
        out.append({**pr("x", 0), "role": "curate", "kind": None, "rebases": None})
        return out

    def test_sessions_and_forced_tables(self):
        text = "\n".join(dt.day_lines("12-10", self.sessions(6)))
        self.assertIn("Sessions, 12-10", text)
        self.assertIn("Claude task", text)
        self.assertIn("Curator", text)
        self.assertIn("Forced rebases, 12-10", text)
        # 6 forced at 4 turns and $0.50, over $60 of session cost.
        forced = [ln for ln in text.splitlines() if "Claude task" in ln][-1]
        self.assertIn("4.0", forced)
        self.assertIn("$0.500", forced)
        self.assertTrue(forced.endswith("5%"))

    def test_too_few_prints_count_only(self):
        text = "\n".join(dt.day_lines("12-10", self.sessions(3)))
        self.assertIn("too few", text)

    def test_unknown_rebase_count_is_left_out(self):
        sessions = self.sessions(6) + [pr("u", 50, rebases=None)]
        text = "\n".join(dt.day_lines("12-10", sessions))
        self.assertIn("1 task session(s) (rebase count unknown)", text)

    def test_too_few_row_keeps_token_cells_blank(self):
        lines = dt.day_lines("d", self.sessions(3), tokens=True)
        few = [ln for ln in lines if TOO_FEW in ln][0]
        self.assertEqual(few.split()[-2:], ["too", "few"])

    def test_tokens_behind_flag(self):
        sessions = self.sessions(6)
        self.assertNotIn("Cache wr", "\n".join(dt.day_lines("d", sessions)))
        self.assertIn("Cache wr", "\n".join(dt.day_lines("d", sessions, tokens=True)))


class Rollup(unittest.TestCase):
    def twins(self):
        a = [pr(f"a{i}", 100, estimate=80, forced=1) for i in range(5)]
        a += [pr("big1", 1200, estimate=900)]
        b = [pr(f"b{i}", 200, estimate=150) for i in range(5)]
        b += [pr("plain", 120, rebases=None)]
        return [twin("2026-12-09", a), twin("2026-12-10", b)]

    def test_bands_and_too_few(self):
        rec = dt.rollup_record(self.twins())
        bands = {b["key"]: b for b in rec["bands"]}
        self.assertEqual(bands["under_150"]["prs"], 6)
        self.assertFalse(bands["under_150"]["too_few"])
        self.assertEqual(bands["150_299"]["prs"], 5)
        self.assertEqual(bands["1000_plus"]["prs"], 1)
        self.assertTrue(bands["1000_plus"]["too_few"])
        text = "\n".join(dt.rollup_lines(rec))
        self.assertIn("1,000+", text)
        self.assertIn("too few", text)
        self.assertIn("1 PR(s) (rebase count unknown)", text)

    def test_estimate_against_actual(self):
        rec = dt.rollup_record(self.twins())
        roles = {r["role"]: r for r in rec["estimate"]["roles"]}
        row = roles["Claude task"]
        self.assertEqual(row["prs"], 11)
        self.assertEqual(row["estimated"], 150)
        self.assertEqual(row["actual"], 200)
        self.assertAlmostEqual(row["drift"], 200 / 150 - 1)
        self.assertEqual(rec["left_out"]["no_estimate"], 1)
        # big1 planned at 900, under 1,000, ended at 1,200.
        self.assertEqual(rec["estimate"]["over_target_planned_under"], 1)
        self.assertIn("+33%", "\n".join(dt.rollup_lines(rec)))

    def test_a_session_spanning_days_counts_once(self):
        s = pr("same", 100)
        rec = dt.rollup_record([twin("2026-12-09", [s]), twin("2026-12-10", [s])])
        self.assertEqual(rec["prs"], 1)

    def test_report_keys_summed(self):
        s = {**pr("k", 100), "rebases_unknown_count": 2, "enqueues_unread": 3}
        rec = dt.rollup_record([twin("2026-12-10", [s]), twin("2026-12-11", [s])])
        # The same session in two digests counts once.
        self.assertEqual(rec["rebases_unknown_count"], 2)
        text = "\n".join(dt.rollup_lines(rec))
        self.assertIn("at most", text)

    def test_target_from_the_newest_knobs(self):
        rec = dt.rollup_record([twin("2026-12-10", [pr("a", 100)], target=500)])
        self.assertEqual(rec["target"], 500)


class ReadDigests(unittest.TestCase):
    def write(self, directory, date, sessions):
        (Path(directory) / f"digest-{date}.json").write_text(
            json.dumps(twin(date, sessions)), encoding="utf-8"
        )

    def test_skips_old_digests_and_starts_at_first_with_episodes(self):
        old = {"session_id": "o", "role": "task"}  # no `turns`: before task A
        no_episodes = {**pr("n", 100), "rebase_episodes": []}
        with tempfile.TemporaryDirectory() as tmp:
            self.write(tmp, "2026-12-05", [old])
            self.write(tmp, "2026-12-06", [no_episodes])
            self.write(tmp, "2026-12-07", [pr("a", 100)])
            self.write(tmp, "2026-12-08", [no_episodes])
            self.write(tmp, "2026-12-11", [pr("late", 100)])
            found = dt.read_digests(Path(tmp), "2026-12-10", 14)
        self.assertEqual([t["date"] for t in found], ["2026-12-07", "2026-12-08"])

    def test_malformed_digests_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "digest-2026-12-06.json").write_text("[]", encoding="utf-8")
            self.write(tmp, "2026-12-07", [{"role": "task", "turns": 1}])
            Path(tmp, "digest-2026-12-08.json").write_text(
                json.dumps({"sessions": None}), encoding="utf-8"
            )
            self.assertEqual(dt.read_digests(Path(tmp), "2026-12-10", 14), [])

    def test_too_few_band_still_stores_tokens(self):
        rec = dt.rollup_record([twin("2026-12-10", [pr("a", 100)])])
        band = rec["bands"][0]
        self.assertTrue(band["too_few"])
        self.assertEqual(band["tokens"], [1, 2, 3, 4])
        self.assertNotIn("per_line", band)

    def test_empty_rollup_says_so(self):
        rec = dt.rollup_record([])
        self.assertEqual(
            dt.rollup_lines(rec), ["No stored digest holds rebase episodes yet."]
        )


if __name__ == "__main__":
    unittest.main()
