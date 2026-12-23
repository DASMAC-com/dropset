"""Stdlib ``unittest`` tests for ``digest_questions.py``: the registry, the
five daily questions and their suggestion lines. Run via ``make tools-tests``."""

from __future__ import annotations

import unittest

import digest_questions as dq
import digest_tables as dt
import session_digest as sd


PRODUCT_KEY = "breakdown.pr_target_lines_product"
CLAUDE_KEY = "breakdown.pr_target_lines_claude"


def pr(
    sid, lines=100, cost=10.0, estimate=None, forced=(), opening=0.0, kind="product"
):
    """``forced`` is one ``(live, cost)`` per forced rebase."""
    episodes = [
        {"kind": "rebase", "phase": "review", "moved": True, "cost": c, "live": lv}
        for lv, c in forced
    ]
    if opening:
        episodes.append(
            {"kind": "rebase", "phase": "opening", "moved": True, "cost": opening}
        )
    return {
        "session_id": sid,
        "role": "task",
        "kind": kind,
        "changed_lines": lines,
        "estimate_lines": estimate,
        "cumulative_dollars": cost,
        "rebase_episodes": episodes,
    }


def ctx(sessions, **knobs):
    return dq.Context(sessions, knobs)


class Registry(unittest.TestCase):
    def test_a_registered_question_is_printed_and_suggests(self):
        def extra(c):
            a = dq.Answer("extra", "An extra question", "x.knob", len(c.prs), "fig")
            return dq._suggest(a, 1, 2)

        dq.QUESTIONS.append(extra)
        try:
            found = dq.answers(ctx([pr(f"s{i}") for i in range(5)]))
            text = "\n".join(dq.lines(found))
        finally:
            dq.QUESTIONS.remove(extra)
        self.assertIn("An extra question", text)
        self.assertIn("suggest x.knob: 1 -> 2 (fig; 5 PRs)", text)

    def test_every_question_prints_not_enough_below_five_prs(self):
        found = dq.answers(ctx([pr(f"s{i}", estimate=100) for i in range(4)]))
        # A question on a knob the stored twin lacks prints nothing.
        self.assertNotIn(dq.AGENTS_KEY, {a.knob for a in found})
        for a in found:
            self.assertIn(dq.NOT_ENOUGH, a.lines()[0])
            self.assertIsNone(a.suggestion)
        self.assertEqual(dq.lines(found)[-1], "No suggestions today.")


class Questions(unittest.TestCase):
    def test_best_size_suggests_the_cheapest_bands_top(self):
        cheap = [pr(f"a{i}", lines=200, cost=2.0) for i in range(5)]
        dear = [pr(f"b{i}", lines=50, cost=9.0) for i in range(5)]
        a = dq.best_pr_size(ctx(cheap + dear, **{PRODUCT_KEY: 1000}), "product")
        self.assertEqual(a.suggestion["suggested"], 299)
        self.assertEqual(a.suggestion["current"], 1000)

    def test_best_size_is_silent_when_the_target_sits_in_the_band(self):
        cheap = [pr(f"a{i}", lines=200, cost=2.0) for i in range(5)]
        a = dq.best_pr_size(ctx(cheap, **{PRODUCT_KEY: 250}), "product")
        self.assertIsNone(a.suggestion)
        self.assertTrue(a.enough)

    def test_each_kind_suggests_for_its_own_key_and_prs(self):
        claude = [pr(f"c{i}", lines=200, cost=2.0, kind="claude") for i in range(5)]
        product = [pr(f"p{i}", lines=1200, cost=2.0) for i in range(5)]
        knobs = {CLAUDE_KEY: 1000, PRODUCT_KEY: 500}
        found = dq.answers(ctx(claude + product, **knobs))
        tips = [a.suggestion for a in found if a.knob in knobs and a.suggestion]
        self.assertEqual(
            {(t["knob"], t["current"], t["suggested"]) for t in tips},
            {(CLAUDE_KEY, 1000, 299), (PRODUCT_KEY, 500, 1000)},
        )
        text = "\n".join(dq.lines(found))
        self.assertIn(f"suggest {CLAUDE_KEY}: 1000 -> 299", text)
        self.assertIn(f"suggest {PRODUCT_KEY}: 500 -> 1000", text)

    def test_a_kind_sees_only_its_own_prs(self):
        claude = [pr(f"c{i}", kind="claude") for i in range(5)]
        self.assertFalse(dq.best_pr_size(ctx(claude), "product").enough)
        self.assertEqual(dq.best_pr_size(ctx(claude), "product").sample, 0)
        self.assertTrue(dq.best_pr_size(ctx(claude), "claude").enough)

    def test_a_digest_stored_before_the_split_seeds_both_kinds(self):
        both = [pr(f"c{i}", lines=200, cost=2.0, kind="claude") for i in range(5)]
        both += [pr(f"p{i}", lines=200, cost=2.0) for i in range(5)]
        old = {dt.TARGET_KEY: 1000}
        for kind in dt.KINDS:
            a = dq.best_pr_size(ctx(both, **old), kind)
            self.assertEqual(a.suggestion["current"], 1000)
            self.assertEqual(a.knob, f"breakdown.pr_target_lines_{kind}")

    def test_opening_rebase_off_when_it_costs_more_than_dequeues(self):
        sessions = [pr(f"s{i}", opening=5.0) for i in range(5)]
        a = dq.opening_rebase_pays(ctx(sessions, **{dq.OPENING_KEY: "on"}))
        self.assertEqual(a.suggestion["suggested"], "off")

    def test_opening_rebase_on_when_dequeues_cost_more(self):
        sessions = [pr(f"s{i}", opening=1.0) for i in range(5)]
        sessions[0]["rebase_episodes"].append({"kind": "re-enqueue", "cost": 20.0})
        a = dq.opening_rebase_pays(ctx(sessions, **{dq.OPENING_KEY: "on"}))
        self.assertIsNone(a.suggestion)

    def test_an_unseen_opening_rebase_leaves_its_pr_out_of_the_denominator(self):
        seen = [pr(f"s{i}", opening=5.0) for i in range(5)]
        unseen = [{**pr(f"u{i}"), "opening_rebase_unknown": True} for i in range(5)]
        a = dq.opening_rebase_pays(ctx(seen + unseen, **{dq.OPENING_KEY: "on"}))
        self.assertEqual(a.sample, 5)
        self.assertIn("opening $5.00 per PR over 5 rebases", a.figure)
        self.assertIn("5 PRs left out", a.figure)

    def test_too_few_seen_opening_rebases_say_not_enough(self):
        unseen = [
            {**pr(f"u{i}", opening=5.0), "opening_rebase_unknown": True}
            for i in range(3)
        ]
        seen = [pr(f"s{i}", opening=5.0) for i in range(4)]
        a = dq.opening_rebase_pays(ctx(seen + unseen, **{dq.OPENING_KEY: "on"}))
        self.assertFalse(a.enough)

    def test_estimate_drift_suggests_the_margin(self):
        sessions = [pr(f"s{i}", lines=200, estimate=100) for i in range(5)]
        a = dq.estimate_drift(ctx(sessions, **{PRODUCT_KEY: 800}), "product")
        self.assertEqual(a.suggestion["suggested"], 400)

    def test_open_ended_band_holds_any_larger_target(self):
        big = [pr(f"a{i}", lines=1200, cost=2.0) for i in range(5)]
        a = dq.best_pr_size(ctx(big, **{PRODUCT_KEY: 1500}), "product")
        self.assertIsNone(a.suggestion)

    def test_unset_target_suggests_nothing(self):
        cheap = [pr(f"a{i}", lines=200, cost=2.0) for i in range(5)]
        self.assertIsNone(dq.best_pr_size(ctx(cheap), "product").suggestion)

    def test_drift_margin_never_rounds_below_one_step(self):
        sessions = [pr(f"s{i}", lines=400, estimate=10) for i in range(5)]
        a = dq.estimate_drift(ctx(sessions, **{PRODUCT_KEY: 800}), "product")
        self.assertEqual(a.suggestion["suggested"], dq.ROUND_TO)

    def test_drift_within_one_step_is_silent(self):
        sessions = [pr(f"s{i}", lines=101, estimate=100) for i in range(5)]
        self.assertIsNone(
            dq.estimate_drift(ctx(sessions, **{PRODUCT_KEY: 800}), "product").suggestion
        )

    def test_unforced_prs_count_in_a_levels_denominator(self):
        quiet = [pr(f"q{i}", opening=1.0) for i in range(4)]
        for p in quiet:
            p["rebase_episodes"][0]["live"] = 6
        hit = pr("h", forced=[(6, 2.0)])
        calm = [pr(f"c{i}", forced=[(2, 0.1)]) for i in range(5)]
        level = dq._forced_by_live(ctx(quiet + [hit] + calm))[6]
        self.assertEqual((level["prs"], level["n"]), (5, 1))
        self.assertAlmostEqual(level["cost"] / level["prs"], 0.40)

    def test_a_pr_takes_the_level_of_its_earliest_episode(self):
        moved = pr("m", forced=[(2, 0.1)])
        moved["rebase_episodes"][0]["at"] = "2026-12-16T12:00:00"
        moved["rebase_episodes"].append(
            {"kind": "rebase", "phase": "review", "moved": True, "cost": 1.0,
             "live": 6, "at": "2026-12-16T09:00:00"}
        )  # fmt: skip
        levels = dq._forced_by_live(ctx([moved]))
        self.assertEqual(list(levels), [6])

    def test_below_an_open_ended_band_the_suggestion_is_its_floor(self):
        big = [pr(f"a{i}", lines=1200, cost=2.0) for i in range(5)]
        a = dq.best_pr_size(ctx(big, **{PRODUCT_KEY: 500}), "product")
        self.assertEqual(a.suggestion["suggested"], 1000)

    def test_an_off_knob_with_old_opening_episodes_is_never_turned_on(self):
        sessions = [pr(f"s{i}", opening=1.0) for i in range(5)]
        sessions[0]["rebase_episodes"].append({"kind": "re-enqueue", "cost": 50.0})
        a = dq.opening_rebase_pays(ctx(sessions, **{dq.OPENING_KEY: "off"}))
        self.assertIsNone(a.suggestion)

    def test_the_opening_rebase_is_never_suggested_back_on(self):
        sessions = [pr(f"s{i}") for i in range(5)]
        a = dq.opening_rebase_pays(ctx(sessions, **{dq.OPENING_KEY: "off"}))
        self.assertIsNone(a.suggestion)
        self.assertFalse(a.enough)

    def test_context_keeps_each_sessions_newest_record(self):
        old = {"knobs": {}, "sessions": [pr("s", lines=1)]}
        new = {"knobs": {dt.TARGET_KEY: 5}, "sessions": [pr("s", lines=9)]}
        c = dq.context_of([old, new])
        self.assertEqual([s["changed_lines"] for s in c.sessions], [9])
        self.assertEqual(c.knobs, {dt.TARGET_KEY: 5})


def gates(n, **fields):
    return [dict(fields) for _ in range(n)]


def caused(sid, wall=1000, forced=(), **causes):
    p = pr(sid, forced=forced)
    p["causes_s"] = {"wall_s": wall, **causes}
    return p


def gate_ctx(sessions=(), gates=(), waits=(), physical=None, **knobs):
    return dq.Context(list(sessions), knobs, list(gates), list(waits), physical)


class CiAndMachineQuestions(unittest.TestCase):
    """Each rule: one case that suggests, one that does not, one under the floor."""

    def test_a_question_whose_key_is_missing_prints_nothing(self):
        found = dq.answers(gate_ctx([caused(f"s{i}") for i in range(5)]))
        keys = {a.knob for a in found}
        for key in (
            dq.SLOTS_KEY, dq.LANES_KEY, dq.START_KEY,
            dq.LOAD_KEY, dq.RESERVE_KEY, dq.AGENTS_KEY,
        ):  # fmt: skip
            self.assertNotIn(key, keys)

    def test_slots_rise_when_waits_are_slow_and_a_slot_more_fits(self):
        slot = {"slot_wait_s": 120, "mean_cores": 2, "peak_cores": 3, "cores": 16}
        a = dq.gate_slots(gate_ctx(gates=gates(5, **slot), **{dq.SLOTS_KEY: 4}))
        self.assertEqual(a.suggestion["suggested"], 5)
        self.assertIn("120s", a.figure)

    def test_slots_hold_when_another_would_oversubscribe_the_machine(self):
        slot = {"slot_wait_s": 120, "mean_cores": 2, "peak_cores": 3, "cores": 12}
        a = dq.gate_slots(gate_ctx(gates=gates(5, **slot), **{dq.SLOTS_KEY: 4}))
        self.assertTrue(a.enough)
        self.assertIsNone(a.suggestion)

    def test_slots_under_the_floor_say_not_enough(self):
        slot = {"slot_wait_s": 120, "peak_cores": 3, "cores": 16}
        a = dq.gate_slots(gate_ctx(gates=gates(4, **slot), **{dq.SLOTS_KEY: 4}))
        self.assertFalse(a.enough)

    def test_lanes_rise_when_lock_waits_pass_the_share(self):
        sessions = [caused(f"s{i}", lane_lock=100) for i in range(5)]
        waits = [{"causes": [{"dimension": "lock", "cause": "cargo", "seconds": 600}]}]
        a = dq.cargo_pool_lanes(gate_ctx(sessions, waits=waits, **{dq.LANES_KEY: 2}))
        self.assertEqual(a.suggestion["suggested"], 3)
        self.assertEqual(a.facts, ["lock wait by build command: cargo 10 min"])

    def test_lanes_hold_when_lock_waits_are_small(self):
        sessions = [caused(f"s{i}", lane_lock=10) for i in range(5)]
        a = dq.cargo_pool_lanes(gate_ctx(sessions, **{dq.LANES_KEY: 2}))
        self.assertTrue(a.enough)
        self.assertIsNone(a.suggestion)

    def test_lanes_under_the_floor_say_not_enough(self):
        sessions = [caused(f"s{i}", lane_lock=500) for i in range(4)]
        self.assertFalse(
            dq.cargo_pool_lanes(gate_ctx(sessions, **{dq.LANES_KEY: 2})).enough
        )

    def test_start_together_goes_off_when_cancelled_runs_outweigh_the_saving(self):
        g = {"order": "together", "outcome": "green", "local_s": 600, "remote_s": 900}
        a = dq.gate_start_together(
            gate_ctx(
                gates=gates(5, cancelled_runner_min=100, **g), **{dq.START_KEY: True}
            )
        )
        self.assertEqual(
            (a.suggestion["current"], a.suggestion["suggested"]), ("on", "off")
        )

    def test_start_together_stays_on_when_the_saving_is_larger(self):
        g = {"order": "together", "outcome": "green", "local_s": 600, "remote_s": 900}
        a = dq.gate_start_together(
            gate_ctx(
                gates=gates(5, cancelled_runner_min=5, **g), **{dq.START_KEY: True}
            )
        )
        self.assertIn("50 min saved", a.figure)
        self.assertIsNone(a.suggestion)

    def test_start_together_under_the_floor_says_not_enough(self):
        g = gates(4, order="together", outcome="green", local_s=60, remote_s=90)
        self.assertFalse(
            dq.gate_start_together(gate_ctx(gates=g, **{dq.START_KEY: True})).enough
        )

    def test_load_limit_rises_to_the_load_green_gates_started_at(self):
        g = gates(5, outcome="green", load1=12, cores=16)
        a = dq.fleet_cpu_load_max(
            gate_ctx(gates=g, waits=[{"load_holds": 6}], **{dq.LOAD_KEY: 8})
        )
        self.assertEqual(a.suggestion["suggested"], 12)

    def test_load_limit_holds_when_gates_started_under_it(self):
        g = gates(5, outcome="green", load1=6, cores=16)
        a = dq.fleet_cpu_load_max(
            gate_ctx(gates=g, waits=[{"load_holds": 6}], **{dq.LOAD_KEY: 8})
        )
        self.assertTrue(a.enough)
        self.assertIsNone(a.suggestion)

    def test_load_limit_under_the_floor_says_not_enough(self):
        g = gates(5, outcome="green", load1=12, cores=16)
        a = dq.fleet_cpu_load_max(
            gate_ctx(gates=g, waits=[{"load_holds": 4}], **{dq.LOAD_KEY: 8})
        )
        self.assertFalse(a.enough)

    def test_reserve_drops_to_what_admits_the_peak(self):
        waits = [{"memory_refusals": 6, "peak_in_use_gib": 60}]
        a = dq.fleet_reserve_gb(
            gate_ctx(waits=waits, physical=64, **{dq.RESERVE_KEY: 8})
        )
        self.assertEqual(a.suggestion["suggested"], 4)

    def test_reserve_holds_when_the_peak_needs_it(self):
        waits = [{"memory_refusals": 6, "peak_in_use_gib": 50}]
        a = dq.fleet_reserve_gb(
            gate_ctx(waits=waits, physical=64, **{dq.RESERVE_KEY: 8})
        )
        self.assertTrue(a.enough)
        self.assertIsNone(a.suggestion)

    def test_reserve_under_the_floor_says_not_enough(self):
        waits = [{"memory_refusals": 4, "peak_in_use_gib": 60}]
        a = dq.fleet_reserve_gb(
            gate_ctx(waits=waits, physical=64, **{dq.RESERVE_KEY: 8})
        )
        self.assertFalse(a.enough)

    def test_task_agents_rise_when_waiting_dominates_and_the_top_level_is_calm(self):
        sessions = [
            caused(f"{lv}-{i}", remote_checks=400, forced=[(lv, 0.1)])
            for lv in (14, 15)
            for i in range(5)
        ]
        a = dq.task_agents(gate_ctx(sessions, **{dq.AGENTS_KEY: 16}))
        self.assertEqual(a.suggestion["suggested"], 17)
        self.assertIn("waiting 40%", a.figure)

    def test_task_agents_fall_to_the_calm_level_when_rebases_pile_up(self):
        calm = [caused(f"c{i}", forced=[(2, 0.1)]) for i in range(5)]
        busy = [caused(f"b{i}", forced=[(6, 2.0), (6, 2.0)]) for i in range(5)]
        a = dq.task_agents(gate_ctx(calm + busy, **{dq.AGENTS_KEY: 6}))
        self.assertEqual(a.suggestion["suggested"], 2)

    def test_task_agents_hold_when_agents_are_not_waiting(self):
        sessions = [
            caused(f"{lv}-{i}", remote_checks=100, merge_queue=60, forced=[(lv, 0.1)])
            for lv in (14, 15)
            for i in range(5)
        ]
        a = dq.task_agents(gate_ctx(sessions, **{dq.AGENTS_KEY: 16}))
        self.assertTrue(a.enough)
        self.assertIsNone(a.suggestion)
        self.assertEqual(a.facts, ["merge queue: median 1 min per PR, longest 1 min"])

    def test_task_agents_under_the_floor_say_not_enough(self):
        sessions = [caused(f"s{i}", remote_checks=900) for i in range(4)]
        self.assertFalse(
            dq.task_agents(gate_ctx(sessions, **{dq.AGENTS_KEY: 16})).enough
        )

    def test_task_agents_never_rise_into_a_hot_level(self):
        calm = [
            caused(f"c{i}", remote_checks=400, forced=[(15, 0.1)]) for i in range(5)
        ]
        hot = [
            caused(f"h{i}", remote_checks=400, forced=[(17, 1.0), (17, 1.0)])
            for i in range(5)
        ]
        a = dq.task_agents(gate_ctx(calm + hot, **{dq.AGENTS_KEY: 16}))
        self.assertIsNone(a.suggestion)

    def test_a_key_with_no_value_prints_nothing_but_an_unset_reserve_answers(self):
        sessions = [caused(f"s{i}") for i in range(5)]
        found = dq.answers(gate_ctx(sessions, **{dq.SLOTS_KEY: None}))
        self.assertNotIn(dq.SLOTS_KEY, {a.knob for a in found})
        waits = [{"memory_refusals": 6, "peak_in_use_gib": 60}]
        a = dq.fleet_reserve_gb(
            gate_ctx(waits=waits, physical=64, **{dq.RESERVE_KEY: None})
        )
        self.assertEqual(
            (a.suggestion["current"], a.suggestion["suggested"]), ("unset", 4)
        )

    def test_the_load_limit_needs_five_green_gates_as_well_as_holds(self):
        g = gates(4, outcome="green", load1=12, cores=16)
        a = dq.fleet_cpu_load_max(
            gate_ctx(gates=g, waits=[{"load_holds": 6}], **{dq.LOAD_KEY: 8})
        )
        self.assertFalse(a.enough)

    def test_the_reserve_needs_a_measured_peak(self):
        a = dq.fleet_reserve_gb(
            gate_ctx(waits=[{"memory_refusals": 6}], physical=64, **{dq.RESERVE_KEY: 8})
        )
        self.assertFalse(a.enough)

    def test_facts_print_under_the_answer_and_are_recorded(self):
        sessions = [caused(f"s{i}", lane_lock=100) for i in range(5)]
        waits = [{"causes": [{"dimension": "lock", "cause": "cargo", "seconds": 600}]}]
        a = dq.cargo_pool_lanes(gate_ctx(sessions, waits=waits, **{dq.LANES_KEY: 2}))
        self.assertEqual(a.lines()[1], "  - lock wait by build command: cargo 10 min")
        self.assertEqual(dq.record([a])[0]["facts"], a.facts)


class Wiring(unittest.TestCase):
    def test_render_prints_the_section_and_the_twin_keeps_the_record(self):
        found = dq.answers(ctx([pr(f"s{i}") for i in range(5)]))
        text, _ = sd.render(
            "2026-12-15",
            "2026-12-14T00:00:00",
            [],
            sd.header_figures([]),
            [],
            None,
            questions=dq.lines(found),
        )
        self.assertIn("## Daily questions", text)
        self.assertIn("No suggestions today.", text)
        twin = sd.to_twin(
            "2026-12-15",
            "2026-12-14T00:00:00",
            [],
            {},
            [],
            questions=dq.record(found),
        )
        self.assertEqual([q["key"] for q in twin["questions"]], [a.key for a in found])


if __name__ == "__main__":
    unittest.main()
