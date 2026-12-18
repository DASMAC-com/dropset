"""Tests for the bootstrap and plan session tables (`digest_boot.py`) and the
three daily questions that read them (`digest_questions.py`)."""

from __future__ import annotations

import unittest

import digest_boot as db
import digest_questions as dq


def contents(**kinds) -> dict:
    base = dict.fromkeys(db.KINDS, 0)
    return base | kinds


def session(sid: str, role: str = "architect", model: str = "claude-fable-5", **kw):
    return {
        "session_id": sid,
        "role": role,
        "model": model,
        "bootstrap": {
            "ended_by": "edit",
            "turns": 5,
            "cost": 1.0,
            "prefix_after": 60000,
        },
        "bootstrap_contents": contents(instructions=34000, planning=4000),
        "planning_reads_after": 1,
        **kw,
    }


def rounds(*costs: float, ticks: int = 10) -> dict:
    return {
        "rounds": [
            {"turns": 10, "cost": c, "questions": 2, "ticks": ticks, "lines": 300}
            for c in costs
        ],
        "tasks": 4,
    }


def twin(date: str, *sessions: dict) -> dict:
    return {"date": date, "sessions": list(sessions), "knobs": {}}


class Tables(unittest.TestCase):
    def test_bootstrap_rows_group_by_role_and_model(self):
        rows = db.bootstrap_rows(
            [session("a"), session("b"), session("c", role="task")]
        )
        self.assertEqual(
            [(r["role"], r["sessions"]) for r in rows], [("Architect", 2), ("Task", 1)]
        )
        self.assertEqual(rows[0]["prefix_after"], 60000)

    def test_an_all_bootstrap_session_is_left_out(self):
        boot = {"ended_by": None, "all": True, "turns": 3, "cost": 1.0}
        text = "\n".join(db.lines([twin("2026-12-15", session("a", bootstrap=boot))]))
        self.assertIn("1 session(s) (the bootstrap never ended)", text)

    def test_contents_are_thousands_of_tokens_by_role(self):
        text = "\n".join(db.lines([twin("2026-12-15", session("a"))]))
        self.assertIn("Instructions", text)
        self.assertRegex(text, r"Architect\s+34\s+0\s+4\s+0\s+0\s+0")

    def test_rates_come_from_sessions_with_rounds_only(self):
        a = session("a", architect=rounds(2.0, 4.0))
        b = session("b", architect=None)
        arch = db.architect_rows([a, b])
        self.assertEqual((arch["sessions"], arch["without"]), (1, 1))
        self.assertAlmostEqual(arch["per_round"], 3.0)
        self.assertAlmostEqual(arch["per_tick"], 0.3)
        self.assertAlmostEqual(arch["per_task"], 1.5)
        self.assertEqual(arch["rows"][0]["rounds"], 2)

    def test_questions_and_ticks_sum_over_the_rounds_not_the_last(self):
        # Three rounds with 4, 7 and 20 ticks standing: 31 summed, never 20.
        multi = {
            "rounds": [
                {"turns": 5, "cost": 1.0, "questions": q, "ticks": t, "lines": 100}
                for q, t in ((3, 4), (2, 7), (1, 20))
            ],
            "tasks": 2,
        }
        arch = db.architect_rows([session("a", architect=multi)])
        row = arch["rows"][0]
        self.assertEqual((row["rounds"], row["questions"], row["ticks"]), (3, 6, 31))
        self.assertAlmostEqual(arch["per_tick"], 3.0 / 31)

    def test_the_plan_session_table_says_sum_in_its_headers(self):
        a = session("a", architect=rounds(2.0, 4.0))
        text = "\n".join(db.lines([twin("2026-12-15", a)]))
        self.assertIn("Plan sessions, ", text)
        self.assertNotIn("Architect sessions", text)
        self.assertIn("Questions (sum)", text)
        self.assertIn("Ticks (sum)", text)

    def test_no_rounds_means_no_rates(self):
        arch = db.architect_rows([session("b", architect=None)])
        self.assertIsNone(arch["per_round"])


class Questions(unittest.TestCase):
    def ctx(self, sessions, knobs=None):
        twins = [twin(s.pop("date"), s) for s in sessions]
        return dq.context_of(twins, knobs or {})

    def planning(self, reads: list[int], knobs=None):
        sessions = [
            session(
                f"s{i}",
                role="schedule",
                date=f"2026-12-{10 + i:02d}",
                planning_reads_after=n,
                bootstrap_contents=contents(planning=3000),
                bootstrap_bytes=contents(planning=12500),
            )
            for i, n in enumerate(reads)
        ]
        return dq.planning_read_size(
            self.ctx(sessions, knobs or {"planning.total_max_bytes": "40000"})
        )

    def test_the_suggestion_always_carries_the_caveat(self):
        a = self.planning([1, 1, 1, 1, 1, 1])
        line = a.suggestion_line()
        # The largest read's raw bytes, 12,500, rounded up; no token conversion.
        self.assertIn("planning.total_max_bytes: 40000 -> 13000", line)
        self.assertIn("what a shorter document costs in later research is not", line)
        self.assertIn("the later-reads count is the only sign of it", line)

    def test_one_old_record_in_a_mixed_window_gives_no_suggestion(self):
        sessions = [
            session(f"s{i}", role="schedule", date=f"2026-12-{10 + i:02d}")
            for i in range(6)
        ]
        for s in sessions:
            s["bootstrap_bytes"] = contents(planning=12500)
        sessions[0].pop("bootstrap_bytes")
        a = dq.planning_read_size(
            self.ctx(sessions, {"planning.total_max_bytes": "40000"})
        )
        self.assertIsNone(a.suggestion)

    def test_a_record_without_raw_bytes_gives_no_suggestion(self):
        sessions = [
            session(f"s{i}", role="schedule", date=f"2026-12-{10 + i:02d}")
            for i in range(6)
        ]
        for s in sessions:
            s.pop("bootstrap_bytes", None)
        a = dq.planning_read_size(
            self.ctx(sessions, {"planning.total_max_bytes": "40000"})
        )
        self.assertIsNone(a.suggestion)

    def test_no_suggestion_while_later_reads_rise(self):
        a = self.planning([0, 0, 0, 2, 2, 2])
        self.assertIsNone(a.suggestion)
        self.assertIn("later reads", a.figure)

    def test_too_few_sessions_say_so(self):
        a = self.planning([1, 1])
        self.assertFalse(a.enough)

    def test_the_largest_kind_is_named(self):
        sessions = [session(f"s{i}", date="2026-12-15") for i in range(5)]
        a = dq.bootstrap_load(self.ctx(sessions))
        self.assertEqual(a.figure, "Architect instructions 34K of 38K")

    def test_plan_session_rounds_report_cost_per_round_and_tick(self):
        sessions = [
            session(f"s{i}", date="2026-12-15", architect=rounds(2.0, 4.0))
            for i in range(5)
        ]
        a = dq.architect_rounds(self.ctx(sessions))
        self.assertEqual(a.figure, "$3.00 per round, $0.300 per tick")
        self.assertIsNone(a.suggestion)


if __name__ == "__main__":
    unittest.main()
