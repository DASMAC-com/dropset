"""Tests for ``gate_tuning.py`` — the digest's gate tuning block."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

import gate_tuning as gt
from tests import dev_config_fixture

NOW = datetime(2026, 12, 8, 6, tzinfo=timezone.utc)
STAMP = "2026-12-07T10:00:00"


def gate(queued=0, wait=10, outcome="green", fallback=False, **extra) -> dict:
    return {
        "at": STAMP, "tree": "t", "tool": "gate", "queued": queued,
        "runner_wait_s": wait, "outcome": outcome, "fallback": fallback,
        "order": "local-first" if fallback else "together",
        "local_s": 600, "remote_s": 300, "wall_s": 700, **extra,
    }  # fmt: skip


def race(tree: str, local: str | None, stamp: str = STAMP) -> dict:
    return {"at": stamp, "tree": tree, "tool": "race", "local": local}


def text(case, records, config=None) -> str:
    """The block over ``records``, with ``config`` as the dev config."""
    dev_config_fixture.use(case, config)
    return "\n".join(gt.block(records, NOW))


class Block(unittest.TestCase):
    def test_a_list_with_no_line_over_80_columns(self):
        records = [
            *(gate(2, 75) for _ in range(5)),
            *(gate(15, 90, fallback=True) for _ in range(3)),
            gate(0, 5, "red-local", cancelled_runner_min=4.0, cold=True),
            race("t", "red"),
            race("t", "green"),
        ]
        lines = gt.block(records, NOW)
        for line in lines:
            self.assertLessEqual(len(line), gt.WIDTH, line)
            self.assertTrue(line.startswith(("- ", "  ")), line)
        self.assertIn("  - 2 queued: 5 gate(s), 75s", lines)
        self.assertIn("  - fallback: 3 gate(s), 90s", lines)
        # A suggestion wraps under its item rather than running past 80.
        self.assertTrue(any(line.startswith("- Suggest") for line in lines))

    def test_the_values_in_force_are_the_dev_configs(self):
        body = text(self, [], {gt.START_KEY: False, gt.QUEUED_KEY: 4})
        self.assertIn(f"- In force: {gt.START_KEY}=0", body)
        self.assertIn(f"- In force: {gt.QUEUED_KEY}=4", body)
        self.assertIn(f"{gt.QUEUED_KEY}=12", text(self, []))  # the gate's default
        bad = text(self, [], {gt.QUEUED_KEY: -1})
        self.assertIn(f"- In force: {gt.START_KEY}=1", bad)
        self.assertIn(f"- In force: {gt.QUEUED_KEY}=refused by the gate", bad)
        # A value the reader refuses makes the whole file unreadable.
        bad = text(self, [], {gt.START_KEY: "yes"})
        self.assertIn(f"- In force: {gt.START_KEY}=refused by the gate", bad)
        self.assertIn(f"- In force: {gt.QUEUED_KEY}=refused by the gate", bad)

    def test_the_start_flags_two_facts(self):
        records = [
            gate(local_s=120, remote_s=600),  # 2 min, local finished first
            gate(local_s=900, remote_s=480),  # 8 min
            gate(outcome="red-remote"),  # not green: saves nothing
            gate(fallback=True),  # local first: the order added it, saved none
            gate(order="local-first", queued=None),  # flag 0, the same
            gate(outcome="red-local", cancelled_runner_min=3.5),
            gate(outcome="red-local", cancelled_runner_min=1.5),
        ]
        body = text(self, records)
        self.assertIn("- Start flag: 10 min saved over 2 green together gate(s)", body)
        self.assertIn("- Start flag: 5.0 runner-min on 2 run(s)", body)

    def test_the_window_is_the_trailing_seven_days(self):
        old = {**gate(), "at": "2026-11-30T00:00:00"}
        body = text(self, [old, gate()])
        self.assertIn("- Gates over 7 days: 1 (1 together", body)

    def test_cold_runs_and_a_threshold_of_0(self):
        body = text(
            self, [gate(cold=True), gate(cold=False), gate()], {gt.QUEUED_KEY: 0}
        )
        self.assertIn("- Cold remote runs: 1 of 2 read", body)
        self.assertIn("is 0 or refused, no queue read", body)
        self.assertNotIn("Queued at the trigger", body)


class LowerRule(unittest.TestCase):
    def test_fires_on_the_smallest_slow_count_with_five_gates(self):
        records = [*(gate(1, 20) for _ in range(5)),
                   *(gate(2, 75) for _ in range(5)),
                   *(gate(3, 90) for _ in range(5))]  # fmt: skip
        body = text(self, records)
        self.assertIn(f"Suggest {gt.QUEUED_KEY} 12 -> 2, row 2", body)
        self.assertIn(
            "gates that saw 2 queued then waited 75 seconds", " ".join(body.split())
        )

    def test_silent_under_five_gates(self):
        body = text(self, [gate(2, 75) for _ in range(4)])
        self.assertNotIn("Suggest", body)
        self.assertIn("- Threshold: no suggestion", body)

    def test_silent_when_the_wait_is_under_a_minute(self):
        self.assertNotIn("Suggest", text(self, [gate(2, 59) for _ in range(9)]))

    def test_never_suggests_0(self):
        self.assertNotIn("Suggest", text(self, [gate(0, 300) for _ in range(9)]))

    def test_a_gate_is_bucketed_by_its_own_fallback_flag(self):
        # The threshold was 2 when this gate fell back, 12 today: it is
        # still a fallback gate, and a together gate that read 15 under a
        # higher threshold is in no row.
        records = [gate(2, 75, fallback=True), gate(15, 40), gate(3, 20)]
        self.assertEqual(
            gt.rows(records, 12), [("3 queued", 3, 1, 20), ("fallback", 12, 1, 75)]
        )

    def test_the_no_suggestion_line_names_both_reasons(self):
        self.assertIn(
            "neither rule held with 5 or more gates", text(self, [gate(2, 59)] * 9)
        )


class RaiseRule(unittest.TestCase):
    def fallback(self, green, red, cancelled=(4.0,)):
        return [
            *(gate(13, outcome="green", fallback=True) for _ in range(green)),
            *(gate(13, outcome="red-local", fallback=True) for _ in range(red)),
            *(gate(0, outcome="red-local", cancelled_runner_min=c) for c in cancelled),
        ]

    def test_fires_when_the_fallback_cost_more_than_it_spared(self):
        # Cost: 4 green gates x 5 min (the 300 s remote side). Spared: 1 x 4.
        body = text(self, self.fallback(4, 1))
        self.assertIn(f"Suggest {gt.QUEUED_KEY} 12 -> 13", body)
        self.assertIn(
            "added 20 min to green gates and spared 4", " ".join(body.split())
        )

    def test_silent_when_it_spared_as_much(self):
        self.assertNotIn("Suggest", text(self, self.fallback(1, 4)))

    def test_silent_under_five_fallback_gates(self):
        self.assertNotIn("Suggest", text(self, self.fallback(4, 0)))

    def test_silent_with_no_cancelled_run_to_price_by(self):
        self.assertIsNone(gt.raise_rule(self.fallback(5, 0, cancelled=())))


class Flakes(unittest.TestCase):
    def test_same_tree_red_then_green(self):
        self.assertEqual(gt.flake_count([race("t", "red"), race("t", "green")]), 1)

    def test_another_tree_or_a_green_first_is_no_flake(self):
        self.assertEqual(gt.flake_count([race("t", "red"), race("u", "green")]), 0)
        self.assertEqual(gt.flake_count([race("t", "green"), race("t", "red")]), 0)

    def test_each_red_counts_once_and_an_unpaired_race_is_skipped(self):
        races = [race("t", "red"), race("t", None), race("t", "green"),
                 race("t", "green"), race("t", "red"), race("t", "green")]  # fmt: skip
        self.assertEqual(gt.flake_count(races), 2)
        self.assertIn("local red then local green): 2", text(self, races))


if __name__ == "__main__":
    unittest.main()
