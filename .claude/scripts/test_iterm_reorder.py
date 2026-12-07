#!/usr/bin/env python3
"""Unit tests for iterm-reorder.py's FIFO ordering (stdlib unittest; no pytest).

The module filename has a hyphen (to match the iterm-* family) so it can't be
imported by name; load it by path. Its `iterm2` import is guarded, so the pure
ordering logic imports fine without the package installed.
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "iterm_reorder", Path(__file__).with_name("iterm-reorder.py")
)
ir = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ir)


class LoadPalette(unittest.TestCase):
    """The palette is read from iterm-colors.sh, not copied. The duplication it
    replaced was silent: an unrecognized hex falls through to "neutral", so a
    recolor left the colors right and killed attention ordering outright."""

    def _write(self, body):
        import tempfile

        tmp = tempfile.NamedTemporaryFile(
            "w", suffix=".sh", delete=False, encoding="utf-8"
        )
        tmp.write(body)
        tmp.close()
        self.addCleanup(lambda: Path(tmp.name).unlink(missing_ok=True))
        return Path(tmp.name)

    def test_reads_the_committed_palette(self):
        palette, from_file = ir.load_palette()
        self.assertTrue(from_file, "the committed iterm-colors.sh must be found")
        self.assertEqual(palette["yellow"], {"3a2c08"})
        self.assertEqual(palette["green"], {"080c2a", "082a0c"})

    def test_a_recolored_palette_is_picked_up(self):
        """The whole point: new hexes must classify, not fall through."""
        path = self._write(
            'STATE_NEUTRAL="111111"\n'
            'STATE_REPLY="222222"\n'
            'STATE_PERMISSION="333333"\n'
            'STATE_MARK="444444"\n'
        )
        palette, from_file = ir.load_palette(path)
        self.assertTrue(from_file)
        self.assertEqual(ir._group_for_color("333333", palette), "yellow")
        self.assertEqual(ir._group_for_color("222222", palette), "green")
        self.assertEqual(ir._group_for_color("444444", palette), "green")
        self.assertEqual(ir._group_for_color("111111", palette), "neutral")
        # And the OLD hexes must no longer classify — that is what "read the
        # palette" buys over "keep the copies in sync".
        self.assertEqual(ir._group_for_color("3a2c08", palette), "neutral")

    def test_a_partial_palette_falls_back_whole(self):
        """Half a palette would silently demote the missing state to neutral,
        which is the failure mode being removed — so fall back entirely."""
        path = self._write('STATE_PERMISSION="333333"\n')
        palette, from_file = ir.load_palette(path)
        self.assertFalse(from_file)
        self.assertEqual(palette["yellow"], {"3a2c08"})

    def test_a_missing_palette_file_falls_back(self):
        palette, from_file = ir.load_palette(Path("/nonexistent/iterm-colors.sh"))
        self.assertFalse(from_file)
        self.assertEqual(palette["green"], {"080c2a", "082a0c"})

    def test_group_lookup_is_case_and_whitespace_tolerant(self):
        self.assertEqual(ir._group_for_color(" 3A2C08\n"), "yellow")


class PlanOrder(unittest.TestCase):
    def setUp(self):
        self.seq, self.last_group, self.counter = {}, {}, 0

    def step(self, entries):
        order, self.counter = ir.plan_order(
            entries, self.seq, self.last_group, self.counter
        )
        ordered = [entries[i] for i in order]
        return [t for t, _ in ordered], ordered

    def test_groups_yellow_then_green_fifo(self):
        ids, _ = self.step(
            [("A", "yellow"), ("B", "yellow"), ("C", "green"), ("D", "green")]
        )
        self.assertEqual(ids, ["A", "B", "C", "D"])

    def test_new_yellow_goes_to_back_of_its_group(self):
        _, ordered = self.step(
            [("A", "yellow"), ("B", "yellow"), ("C", "green"), ("D", "green")]
        )
        # A fresh yellow lands after the yellows, before the greens.
        ids, _ = self.step(ordered + [("E", "yellow")])
        self.assertEqual(ids, ["A", "B", "E", "C", "D"])

    def test_cleared_oldest_drops_out_and_next_slides_to_front(self):
        _, ordered = self.step(
            [("A", "yellow"), ("B", "yellow"), ("C", "green"), ("D", "green")]
        )
        ids, _ = self.step([(t, "neutral" if t == "A" else g) for t, g in ordered])
        self.assertEqual(ids, ["B", "C", "D", "A"])

    def test_cleared_tab_sinks_below_all_attention(self):
        # Clearing the front tab must put the next attention tab at position 1.
        _, ordered = self.step([("A", "yellow"), ("C", "green"), ("D", "green")])
        ids, _ = self.step([(t, "neutral" if t == "A" else g) for t, g in ordered])
        self.assertEqual(ids[0], "C")  # next attention item leads
        self.assertEqual(ids[-1], "A")  # cleared tab sank to the back

    def test_reentering_attention_gets_a_fresh_back_slot(self):
        self.step([("A", "yellow"), ("B", "yellow")])
        self.step([("A", "neutral"), ("B", "yellow")])  # A cleared
        # A re-enters yellow: it must queue behind B (which kept its slot).
        ids, _ = self.step([("A", "yellow"), ("B", "yellow")])
        self.assertEqual(ids, ["B", "A"])


class PlanningTab(unittest.TestCase):
    """A resting planning tab sorts last, so Command-9 always reaches it; one
    that needs attention heads the window, ahead of every waiting worker."""

    def setUp(self):
        self.seq, self.last_group, self.counter = {}, {}, 0

    def step(self, tabs, plan_group):
        # `tabs` is the non-planning tabs; P is the planning tab, listed first so
        # every placement below is the reorderer's doing, not the input order.
        entries = [("P", ir.effective_group(plan_group, ir.PLAN_ROLE))] + tabs
        order, self.counter = ir.plan_order(
            entries, self.seq, self.last_group, self.counter
        )
        return [entries[i][0] for i in order]

    def test_resting_planning_tab_is_rightmost_alone(self):
        ids = self.step([("A", "neutral"), ("B", "neutral")], "neutral")
        self.assertEqual(ids, ["A", "B", "P"])

    def test_resting_planning_tab_is_rightmost_behind_attention(self):
        ids = self.step([("A", "neutral"), ("B", "green"), ("C", "yellow")], "neutral")
        self.assertEqual(ids, ["C", "B", "A", "P"])

    def test_a_planning_ask_surfaces_at_position_one(self):
        ids = self.step([("A", "neutral"), ("B", "neutral")], "green")
        self.assertEqual(ids[0], "P")

    def test_a_planning_ask_jumps_older_worker_attention(self):
        self.step([("A", "yellow"), ("B", "neutral")], "neutral")
        ids = self.step([("A", "yellow"), ("B", "neutral")], "green")
        self.assertEqual(ids, ["P", "A", "B"])

    def test_a_cleared_planning_tab_returns_to_the_rightmost_slot(self):
        tabs = [("A", "neutral"), ("B", "yellow")]
        self.step(tabs, "yellow")
        ids = self.step(tabs, "neutral")
        self.assertEqual(ids, ["B", "A", "P"])

    def test_the_role_is_found_on_any_pane_of_a_split_tab(self):
        import asyncio

        def session(role):
            class Session:
                async def async_get_variable(self, name):
                    return role if name == ir.ROLE_VARIABLE else None

            return Session()

        split = type("Tab", (), {})()
        split.sessions = [session(None), session(ir.PLAN_ROLE)]
        plain = type("Tab", (), {})()
        plain.sessions = [session(None), session("task")]
        both = type("Tab", (), {})()
        both.sessions = [session(ir.CURATE_ROLE), session(ir.PLAN_ROLE)]
        self.assertEqual(asyncio.run(ir._tab_role(split)), ir.PLAN_ROLE)
        self.assertIsNone(asyncio.run(ir._tab_role(plain)))
        self.assertEqual(asyncio.run(ir._tab_role(both)), ir.PLAN_ROLE)

    def test_only_the_marked_role_is_special(self):
        self.assertEqual(ir.effective_group("neutral", None), "neutral")
        self.assertEqual(ir.effective_group("neutral", ""), "neutral")
        self.assertEqual(ir.effective_group("neutral", "task"), "neutral")
        self.assertEqual(ir.effective_group("green", "task"), "green")
        self.assertEqual(ir.effective_group("green", ir.PLAN_ROLE), "board")
        self.assertEqual(ir.effective_group("yellow", ir.PLAN_ROLE), "board")
        self.assertEqual(ir.effective_group("green", ir.CURATE_ROLE), "board")
        # The analyst is a daily role but not a board session.
        self.assertEqual(ir.effective_group("green", ir.ANALYZE_ROLE), "green")


class CuratorTab(unittest.TestCase):
    """A resting curator tab sorts just left of the scheduler's, which stays
    outermost; one that needs attention queues in its group like any other."""

    def setUp(self):
        self.seq, self.last_group, self.counter = {}, {}, 0

    def step(self, tabs, plan_group="neutral", curate_group="neutral"):
        # The daily-role tabs are listed first, scheduler before curator, so every
        # placement below is the reorderer's doing, not the input order.
        entries = [
            ("P", ir.effective_group(plan_group, ir.PLAN_ROLE)),
            ("Q", ir.effective_group(curate_group, ir.CURATE_ROLE)),
        ] + tabs
        order, self.counter = ir.plan_order(
            entries, self.seq, self.last_group, self.counter
        )
        return [entries[i][0] for i in order]

    def test_both_daily_role_tabs_rest_at_the_right_scheduler_outermost(self):
        ids = self.step([("A", "neutral"), ("B", "yellow")])
        self.assertEqual(ids, ["B", "A", "Q", "P"])

    def test_a_curator_ask_surfaces_at_position_one(self):
        ids = self.step([("A", "neutral")], curate_group="green")
        self.assertEqual(ids, ["Q", "A", "P"])

    def test_a_lone_curator_tab_rests_rightmost(self):
        entries = [
            ("Q", ir.effective_group("neutral", ir.CURATE_ROLE)),
            ("A", "neutral"),
        ]
        order, _ = ir.plan_order(entries, {}, {}, 0)
        self.assertEqual([entries[i][0] for i in order], ["A", "Q"])

    def test_a_resting_analyst_sorts_left_of_the_curator(self):
        ids = self.step(
            [("L", ir.effective_group("neutral", ir.ANALYZE_ROLE)), ("A", "neutral")]
        )
        self.assertEqual(ids, ["A", "L", "Q", "P"])


class BoardTier(unittest.TestCase):
    """A waiting curator or scheduler tab sits left of every waiting worker;
    the two board tabs, and the workers, each keep FIFO among themselves."""

    def setUp(self):
        self.seq, self.last_group, self.counter = {}, {}, 0

    def step(self, tabs, plan_group="neutral", curate_group="neutral"):
        # Board tabs listed LAST, so every front placement is the reorderer's.
        entries = tabs + [
            ("P", ir.effective_group(plan_group, ir.PLAN_ROLE)),
            ("Q", ir.effective_group(curate_group, ir.CURATE_ROLE)),
        ]
        order, self.counter = ir.plan_order(
            entries, self.seq, self.last_group, self.counter
        )
        return [entries[i][0] for i in order]

    def test_a_waiting_board_tab_leads_every_waiting_worker(self):
        workers = [("A", "yellow"), ("B", "green"), ("C", "neutral")]
        self.step(workers)
        ids = self.step(workers, curate_group="green")
        self.assertEqual(ids, ["Q", "A", "B", "C", "P"])

    def test_the_board_tab_that_waited_first_is_leftmost(self):
        workers = [("A", "green")]
        self.step(workers, plan_group="green")
        ids = self.step(workers, plan_group="green", curate_group="yellow")
        self.assertEqual(ids, ["P", "Q", "A"])

    def test_a_color_change_keeps_a_board_tabs_slot(self):
        self.step([], plan_group="green")
        self.step([], plan_group="green", curate_group="green")
        # P goes yellow: still waiting, so it keeps the older slot.
        ids = self.step([], plan_group="yellow", curate_group="green")
        self.assertEqual(ids, ["P", "Q"])

    def test_workers_keep_fifo_behind_the_board_tier(self):
        self.step([("A", "green")])
        self.step([("A", "green"), ("B", "green")])
        ids = self.step([("A", "green"), ("B", "green")], curate_group="yellow")
        self.assertEqual(ids, ["Q", "A", "B", "P"])

    def test_a_board_tab_that_stops_waiting_leaves_the_queue(self):
        workers = [("A", "green"), ("B", "green")]
        self.step(workers, plan_group="green", curate_group="green")
        ids = self.step(workers, curate_group="green")
        self.assertEqual(ids, ["Q", "A", "B", "P"])

    def test_a_board_tab_waiting_again_queues_behind_the_other(self):
        self.step([], plan_group="green", curate_group="green")
        self.step([], curate_group="green")  # P cleared
        ids = self.step([], plan_group="green", curate_group="green")
        self.assertEqual(ids, ["Q", "P"])


class _FakeSession:
    def __init__(self, tty, role=None):
        self.session_id = f"uuid-{tty}"
        self._vars = {"tty": tty, ir.ROLE_VARIABLE: role}

    async def async_get_variable(self, name):
        return self._vars.get(name)


class _FakeTab:
    def __init__(self, tab_id, tty, role=None):
        self.tab_id = tab_id
        self.current_session = _FakeSession(tty, role)
        self.sessions = [self.current_session]


class _FakeWindow:
    def __init__(self, tabs):
        self.tabs = tabs
        self.set_calls = []

    async def async_set_tabs(self, tabs):
        self.set_calls.append([t.tab_id for t in tabs])
        self.tabs = list(tabs)


class ReorderWindow(unittest.TestCase):
    """`_reorder_window` over a fake window: the role is read on waiting tabs
    too, and the window is set only when the order changes."""

    def run_window(self, window, groups, state):
        import asyncio
        from unittest import mock

        with mock.patch.object(ir, "_read_group", lambda tty, _uuid: groups[tty]):
            state[2], _ = asyncio.run(ir._reorder_window(window, *state))

    def test_a_waiting_curator_tab_moves_to_the_front(self):
        window = _FakeWindow(
            [
                _FakeTab("A", "/dev/ttys1"),
                _FakeTab("B", "/dev/ttys2"),
                _FakeTab("Q", "/dev/ttys3", ir.CURATE_ROLE),
            ]
        )
        state = [{}, {}, 0]
        groups = {"/dev/ttys1": "green", "/dev/ttys2": "yellow"}
        groups["/dev/ttys3"] = "neutral"
        self.run_window(window, groups, state)
        self.assertEqual([t.tab_id for t in window.tabs], ["B", "A", "Q"])
        groups["/dev/ttys3"] = "green"
        self.run_window(window, groups, state)
        self.assertEqual([t.tab_id for t in window.tabs], ["Q", "B", "A"])

    def test_a_settled_window_is_not_set_again(self):
        window = _FakeWindow(
            [_FakeTab("P", "/dev/ttys1", ir.PLAN_ROLE), _FakeTab("A", "/dev/ttys2")]
        )
        state = [{}, {}, 0]
        groups = {"/dev/ttys1": "yellow", "/dev/ttys2": "green"}
        self.run_window(window, groups, state)
        self.run_window(window, groups, state)
        self.assertEqual(window.set_calls, [])


class GroupForColor(unittest.TestCase):
    def test_maps_state_hexes(self):
        self.assertEqual(ir._group_for_color("3a2c08"), "yellow")
        self.assertEqual(ir._group_for_color("080c2a"), "green")
        self.assertEqual(ir._group_for_color("082a0c"), "green")
        self.assertEqual(ir._group_for_color("16191e"), "neutral")
        self.assertEqual(ir._group_for_color(""), "neutral")


class ParkedIsStale(unittest.TestCase):
    UUID = "5A1B2C3D-0000-4000-8000-00000000AAAA"

    def test_a_different_live_session_is_stale(self):
        self.assertTrue(ir.parked_is_stale(f"{self.UUID}\n", "OTHER-UUID"))

    def test_the_parked_tab_itself_is_not(self):
        self.assertFalse(ir.parked_is_stale(f"{self.UUID}\n", self.UUID))

    def test_an_empty_sentinel_is_skipped(self):
        self.assertFalse(ir.parked_is_stale("\n", "OTHER-UUID"))
        self.assertFalse(ir.parked_is_stale("", "OTHER-UUID"))

    def test_no_sentinel_or_no_live_id_proves_nothing(self):
        self.assertFalse(ir.parked_is_stale(None, "OTHER-UUID"))
        self.assertFalse(ir.parked_is_stale(self.UUID, None))


class ReadGroupOnAReusedTty(unittest.TestCase):
    """The read path deletes a stale parked mark and reads the tab neutral."""

    UUID = "5A1B2C3D-0000-4000-8000-00000000AAAA"

    def setUp(self):
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(setattr, ir, "STATE_PREFIX", ir.STATE_PREFIX)
        ir.STATE_PREFIX = str(Path(tmp.name) / "iterm-color-")
        self.state = Path(f"{ir.STATE_PREFIX}ttys042")
        self.parked = Path(f"{ir.STATE_PREFIX}ttys042.parked")
        self.state.write_text("082a0c\n", encoding="utf-8")
        self.parked.write_text(f"{self.UUID}\n", encoding="utf-8")

    def test_a_new_tab_on_the_tty_reads_neutral_and_clears(self):
        self.assertEqual(ir._read_group("/dev/ttys042", "NEW-UUID"), "neutral")
        self.assertFalse(self.parked.exists())
        self.assertFalse(self.state.exists())

    def test_the_parked_tab_stays_green(self):
        self.assertEqual(ir._read_group("/dev/ttys042", self.UUID), "green")
        self.assertTrue(self.parked.exists())


if __name__ == "__main__":
    unittest.main()
