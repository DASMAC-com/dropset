"""Stdlib ``unittest`` tests for ``digest_cycling.py``: the cycling table, its
lowest-cost point, the registered daily questions and the compaction defect
line. Run via ``make tools-tests``."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

import digest_cycling as dc
import digest_questions as dq
import session_digest as sd

# A fixture with a known answer: bootstrap $1.00, 60K after it, 1K growth per
# turn, and $2e-7 per prefix token per turn, so the point is
# 60,000 + sqrt(2 * 1.00 * 1,000 / 2e-7) = 160,000.
RATE = 2e-7
BOOT_COST = 1.0
AFTER = 60_000
GROWTH = 1_000
BOOT_TURNS = 2


def row(prefix):
    return {
        "prefix": prefix,
        "input": 1,
        "output": 1,
        "cache_creation": 0,
        "cache_read": prefix - 1,
        "cost": prefix * RATE,
    }


def session(sid, role="schedule", turns=200, snoozes=0):
    rows = [row(AFTER - 1000), row(AFTER - 500)]
    rows += [row(AFTER + GROWTH * i) for i in range(turns)]
    return {
        "session_id": sid,
        "role": role,
        "turn_rows": rows,
        "snoozes": snoozes,
        "bootstrap": {
            "ended_by": "Edit",
            "all": False,
            "turns": BOOT_TURNS,
            "cost": BOOT_COST,
            "prefix_after": AFTER,
        },
    }


def fleet(n, role="schedule"):
    return [session(f"s{i}", role, snoozes=1 if i == 0 else 0) for i in range(n)]


class FiguresTests(unittest.TestCase):
    def test_lowest_cost_point_matches_the_known_answer(self):
        got = dc.figures(fleet(5))
        self.assertEqual(got["point"], 160_000)
        self.assertEqual(got["bootstrap_cost"], BOOT_COST)
        self.assertEqual(got["prefix_after"], AFTER)
        self.assertEqual(got["growth"], GROWTH)
        self.assertEqual(got["asks_no"], 1)

    def test_bands_split_the_turns_by_prefix(self):
        got = dc.bands(fleet(5))
        self.assertEqual(got[0]["label"], "under 100K")
        self.assertEqual(sum(b["turns"] for b in got), 5 * 202)
        self.assertAlmostEqual(sum(b["share"] for b in got), 1.0)

    def test_a_session_with_no_bootstrap_end_joins_no_bootstrap_figure(self):
        sessions = fleet(5)
        sessions[0]["bootstrap"]["ended_by"] = None
        self.assertEqual(dc.figures(sessions)["point"], 160_000)

    def test_the_bootstrap_skips_its_billable_rows_not_its_turns(self):
        # A zero-usage bootstrap turn counts in `turns` but has no row.
        sessions = fleet(5)
        for s in sessions:
            s["bootstrap"]["turns"] = BOOT_TURNS + 1
            s["bootstrap"]["rows"] = BOOT_TURNS
        self.assertEqual(dc.figures(sessions)["growth"], GROWTH)

    def test_no_point_without_the_figures_it_needs(self):
        flat = fleet(5)
        for s in flat:
            s["turn_rows"] = [row(AFTER)] * 10
        self.assertIsNone(dc.figures(flat)["point"])  # no growth
        unended = fleet(5)
        for s in unended:
            s["bootstrap"]["ended_by"] = None
        got = dc.figures(unended)
        self.assertIsNone(got["point"])
        self.assertIsNone(got["bootstrap_cost"])
        self.assertIn("-", "\n".join(dc.lines("schedule", unended, 14, None)))

    def test_unpriced_rows_join_no_figure(self):
        sessions = fleet(5)
        for s in sessions:
            s["turn_rows"] = [{**r, "cost": None} for r in s["turn_rows"]]
        self.assertIsNone(dc.figures(sessions)["point"])
        self.assertEqual(sum(b["turns"] for b in dc.bands(sessions)), 0)

    def test_another_role_and_a_session_without_rows_are_left_out(self):
        mixed = fleet(5) + [session("x", "curate"), {"role": "schedule"}]
        self.assertEqual(len(dc.sessions_of("schedule", mixed)), 5)


class LinesTests(unittest.TestCase):
    def test_the_table_ends_in_the_point_beside_the_current_value(self):
        out = dc.lines("schedule", fleet(5), 14, 250_000)
        self.assertEqual(out[0], "Cycling, schedule, 14 days, 5 sessions")
        self.assertIn("Prefix", out[1])
        self.assertTrue(any("Bootstrap cost" in ln and "$1.00" in ln for ln in out))
        self.assertTrue(
            any("Growth per turn" in ln and "1K tokens" in ln for ln in out)
        )
        self.assertTrue(
            any("Lowest-cost cycle point" in ln and "160K tokens" in ln for ln in out)
        )
        self.assertTrue(
            any("Current value" in ln and "250K tokens" in ln for ln in out)
        )

    def test_fewer_than_five_sessions_prints_the_count_and_not_enough(self):
        out = dc.lines("curate", fleet(4, "curate"), 14, None)
        self.assertEqual(
            out, ["Cycling, curate, 14 days, 4 sessions", "  not enough data yet"]
        )


class QuestionTests(unittest.TestCase):
    def ctx(self, n, current):
        knobs = {} if current is None else {"cycle.prefix.scheduler": current}
        return dq.Context(fleet(n), knobs)

    def turns_ctx(self, n, current):
        return dq.Context(fleet(n), {"cycle.turns.scheduler": current})

    def test_an_unset_turn_limit_still_gets_a_suggestion(self):
        # 2 bootstrap rows, then (160,000 - 60,000) / 1,000 = 100 turns: 102,
        # rounded to the nearest 10.
        a = dq.scheduler_cycle_turns(self.turns_ctx(5, None))
        self.assertEqual(
            a.suggestion_line(),
            "suggest cycle.turns.scheduler: unset -> 100 (100 turns; 5 sessions)",
        )

    def test_the_curator_turn_limit_in_force_is_compared(self):
        ctx = dq.Context(fleet(5, "curate"), {"cycle.turns.curator": 80})
        got = dq.curator_cycle_turns(ctx).suggestion
        self.assertEqual(
            (got["knob"], got["current"], got["suggested"]),
            ("cycle.turns.curator", 80, 100),
        )

    def test_the_table_shows_both_turn_figures(self):
        out = "\n".join(dc.lines("schedule", fleet(5), 14, 250_000, 80))
        self.assertRegex(out, r"Lowest-cost turn limit +100 turns")
        self.assertRegex(out, r"Current turn limit +80 turns")

    def test_the_turn_limit_in_force_suggests_nothing(self):
        self.assertIsNone(dq.scheduler_cycle_turns(self.turns_ctx(5, 100)).suggestion)

    def test_too_few_sessions_prints_the_count_for_turns(self):
        a = dq.scheduler_cycle_turns(self.turns_ctx(4, None))
        self.assertEqual(a.sample, 4)
        self.assertIsNone(a.suggestion)
        self.assertIn("not enough data yet", a.lines()[0])

    def test_knobs_without_the_turn_key_print_nothing(self):
        self.assertIsNone(dq.scheduler_cycle_turns(self.ctx(5, 250_000)))

    def test_a_point_that_differs_becomes_a_suggestion(self):
        a = dq.scheduler_cycle_point(self.ctx(5, 250_000))
        self.assertEqual(a.suggestion["suggested"], 160_000)
        self.assertEqual(a.suggestion["knob"], "cycle.prefix.scheduler")
        self.assertIn("5 sessions", a.suggestion_line())

    def test_the_value_in_force_suggests_nothing(self):
        self.assertIsNone(dq.scheduler_cycle_point(self.ctx(5, 160_000)).suggestion)

    def test_too_few_sessions_is_not_enough_data(self):
        a = dq.scheduler_cycle_point(self.ctx(4, 250_000))
        self.assertFalse(a.enough)
        self.assertIsNone(a.suggestion)

    def test_the_curator_has_its_own_key(self):
        ctx = dq.Context(fleet(5, "curate"), {"cycle.prefix.curator": 250_000})
        self.assertEqual(
            dq.curator_cycle_point(ctx).suggestion["knob"], "cycle.prefix.curator"
        )


class CompactionTests(unittest.TestCase):
    def stub(self, verb, compactions):
        return SimpleNamespace(
            head=SimpleNamespace(verb=verb, cwd=None, issue=None),
            session_id="abcdef12-0000",
            report={"compactions": compactions},
        )

    def test_an_auto_compaction_prints_a_defect_line_naming_the_session(self):
        out = sd.compaction_lines([self.stub("schedule", 1)])
        self.assertEqual(len(out), 1)
        self.assertIn("auto-compacted 1 time(s)", out[0])
        self.assertIn("abcdef12", out[0])

    def test_none_or_a_non_cycling_role_prints_nothing(self):
        self.assertEqual(sd.compaction_lines([self.stub("schedule", 0)]), [])
        self.assertEqual(sd.compaction_lines([self.stub("task", 2)]), [])

    def test_the_count_is_in_no_table(self):
        # The record's count never reaches the table, even when it is set.
        sessions = fleet(5)
        sessions[0]["compactions"] = 3
        out = dc.lines("schedule", sessions, 14, None)
        self.assertFalse(any("compact" in ln.lower() for ln in out))
        self.assertNotIn("compactions", dc.record("schedule", sessions))


class TurnRecordTests(unittest.TestCase):
    USAGE = {
        "model": "claude-opus-5",
        "prefix": 10,
        "input": 1,
        "output": 2,
        "cache_creation": 3,
        "cache_read": 6,
    }

    def test_each_row_is_priced_and_keeps_the_four_tiers(self):
        with mock.patch.object(sd, "price", return_value=0.25) as priced:
            (got,) = sd.turn_records({"turn_rows": [self.USAGE]})
        self.assertEqual(got["prefix"], 10)
        self.assertEqual(got["cache_read"], 6)
        self.assertEqual(got["cost"], 0.25)
        self.assertNotIn("model", got)
        (by_model,) = priced.call_args.args
        self.assertEqual(list(by_model), ["claude-opus-5"])
        self.assertEqual(by_model["claude-opus-5"].cache_creation, 3)

    def test_an_unpriced_model_gives_no_cost(self):
        with mock.patch.object(sd, "price", return_value=None):
            (got,) = sd.turn_records({"turn_rows": [self.USAGE]})
        self.assertIsNone(got["cost"])

    def test_a_report_without_rows_gives_none(self):
        self.assertEqual(sd.turn_records({}), [])


if __name__ == "__main__":
    unittest.main()
