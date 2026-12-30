#!/usr/bin/env python3
"""Unit tests for iterm-reorder.py's FIFO ordering (stdlib unittest; no pytest).

The module filename has a hyphen (to match the iterm-* family) so it can't be
imported by name; load it by path. Its `iterm2` import is guarded, so the pure
ordering logic imports fine without the package installed.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_SPEC = importlib.util.spec_from_file_location(
    "iterm_reorder", Path(__file__).with_name("iterm-reorder.py")
)
ir = importlib.util.module_from_spec(_SPEC)
# Registered before it runs, so its dataclasses can resolve their module.
sys.modules[_SPEC.name] = ir
_SPEC.loader.exec_module(ir)


def view(
    tab_id, color="neutral", role=None, kind=None, closed=False, cap=None, ask=False
):
    return ir.TabView(tab_id, color, role, kind, closed, cap, ask)


class LoadPalette(unittest.TestCase):
    """The palette is read from iterm-colors.sh, not copied. The duplication it
    replaced was silent: an unrecognized hex falls through to "neutral", so a
    recolor left the colors right and killed attention ordering outright."""

    def _write(self, body):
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


class _QueueCase(unittest.TestCase):
    def setUp(self):
        self.queue = ir.Queue()
        self.now = 1000.0

    def step(self, views, advance=1.0):
        self.now += advance
        return [views[i].tab_id for i in self.queue.plan(views, self.now)]

    def answer(self):
        """The operator answers a prompt in some other tab."""
        self.step([view("ZZ", "yellow")])
        self.step([view("ZZ")])


class TheOrder(_QueueCase):
    """The groups, left to right, whatever the input order."""

    def test_every_group_in_place(self):
        tabs = [
            view("curate", role=ir.CURATE_ROLE),
            view("schedule", role=ir.SCHEDULE_ROLE),
            view("audit", role=ir.AUDIT_ROLE),
            view("rest", kind="task"),
            view("design", "green", kind="plan"),
            view("executor", "green", kind="task"),
            view("chore", "green", kind="chore"),
            view("closed", "green", kind="task", closed=True),
            view("board", "green", role=ir.CURATE_ROLE),
            view("yellow", "yellow", kind="plan"),
        ]
        self.assertEqual(
            self.step(tabs),
            [
                "yellow",
                "board",
                "closed",
                "chore",
                "executor",
                "design",
                "rest",
                "audit",
                "schedule",
                "curate",
            ],
        )

    def test_yellow_runs_board_chores_executors_designs(self):
        tabs = [
            view("design", "yellow", kind="plan"),
            view("task", "yellow", kind="task"),
            view("chore", "yellow", kind="chore"),
            view("board", "yellow", role=ir.SCHEDULE_ROLE),
        ]
        self.assertEqual(self.step(tabs), ["board", "chore", "task", "design"])

    def test_a_yellow_design_sits_left_of_a_green_board_tab(self):
        tabs = [view("board", "green", role=ir.SCHEDULE_ROLE)]
        self.step(tabs)
        tabs.append(view("design", "yellow", kind="plan"))
        self.assertEqual(self.step(tabs), ["design", "board"])

    def test_a_waiting_auditor_queues_with_the_chores(self):
        tabs = [
            view("task", "green", kind="task"),
            view("audit", "green", role=ir.AUDIT_ROLE),
        ]
        self.assertEqual(self.step(tabs), ["audit", "task"])

    def test_an_unknown_kind_waits_as_an_executor(self):
        # A tab opened before the marker, a plain client, the startup tab.
        tabs = [
            view("design", "green", kind="plan"),
            view("unknown", "green"),
            view("startup", "green", kind="startup"),
            view("chore", "green", kind="chore"),
        ]
        self.assertEqual(self.step(tabs), ["chore", "unknown", "startup", "design"])

    def test_the_daily_role_switch_off_queues_a_board_tab_as_an_executor(self):
        # With no role marker the scheduler's tab is just a waiting tab.
        tabs = [
            view("scheduler", "green"),
            view("chore", "green", kind="chore"),
        ]
        self.assertEqual(self.step(tabs), ["chore", "scheduler"])

    def test_the_daily_roles_rest_auditor_scheduler_curator(self):
        tabs = [
            view("curate", role=ir.CURATE_ROLE),
            view("audit", role=ir.AUDIT_ROLE),
            view("schedule", role=ir.SCHEDULE_ROLE),
            view("a"),
        ]
        self.assertEqual(self.step(tabs), ["a", "audit", "schedule", "curate"])

    def test_a_closed_board_tab_is_closed(self):
        tabs = [
            view("closed", "green", role=ir.SCHEDULE_ROLE, closed=True),
            view("board", "green", role=ir.CURATE_ROLE),
        ]
        self.assertEqual(self.step(tabs), ["board", "closed"])

    def test_a_closed_tab_without_a_mark_is_still_closed(self):
        # The sentinel, not the color, makes a tab closed.
        tabs = [view("chore", "green", kind="chore"), view("closed", closed=True)]
        self.assertEqual(self.step(tabs), ["closed", "chore"])

    def test_a_yellow_closed_tab_sits_in_yellow(self):
        # A prompt outranks the close: it leads even the green board.
        tabs = [
            view("board", "green", role=ir.CURATE_ROLE),
            view("closed", "green", closed=True),
            view("prompt", "yellow", kind="task", closed=True),
        ]
        self.assertEqual(self.step(tabs), ["prompt", "board", "closed"])


class DoneAsk(_QueueCase):
    """A green tab asking to be marked Done sits after the green board tabs and
    before the closed, promoted and kind groups."""

    def test_a_marked_executor_sorts_between_board_and_closed(self):
        tabs = [
            view("chore", "green", kind="chore"),
            view("promoted", "green", kind="task", cap=1),
            view("closed", "green", kind="task", closed=True),
            view("ask", "green", kind="task", ask=True),
            view("board", "green", role=ir.CURATE_ROLE),
        ]
        self.step(tabs)
        self.answer()
        self.assertEqual(
            self.step(tabs, advance=5.0),
            ["board", "ask", "closed", "promoted", "chore"],
        )

    def test_a_yellow_tab_still_precedes_it(self):
        tabs = [
            view("ask", "green", kind="task", ask=True),
            view("prompt", "yellow", kind="chore"),
        ]
        self.assertEqual(self.step(tabs), ["prompt", "ask"])

    def test_seniority_is_by_when_the_mark_was_written(self):
        tabs = [view("A", "green", kind="task"), view("B", "green", kind="task")]
        self.step(tabs)
        tabs[1] = view("B", "green", kind="task", ask=True)
        self.step(tabs)
        tabs[0] = view("A", "green", kind="task", ask=True)
        self.assertEqual(self.step(tabs), ["B", "A"])

    def test_clearing_the_mark_returns_the_tab_to_its_kind(self):
        tabs = [
            view("chore", "green", kind="chore"),
            view("ask", "green", kind="task", ask=True),
        ]
        self.assertEqual(self.step(tabs), ["ask", "chore"])
        tabs[1] = view("ask", "green", kind="task")
        self.assertEqual(self.step(tabs), ["chore", "ask"])

    def test_a_mark_on_a_non_green_tab_is_inert(self):
        tabs = [
            view("chore", "green", kind="chore"),
            view("ask", "neutral", kind="task", ask=True),
        ]
        self.assertEqual(self.step(tabs), ["chore", "ask"])

    def test_a_closed_mark_wins_over_the_ask(self):
        tabs = [
            view("ask", "green", kind="task", ask=True),
            view("both", "green", kind="task", closed=True, ask=True),
        ]
        self.assertEqual(self.step(tabs), ["ask", "both"])


class Seniority(_QueueCase):
    def test_a_new_waiting_tab_goes_to_the_back_of_its_group(self):
        tabs = [view("A", "green", kind="task"), view("B", "green", kind="task")]
        self.step(tabs)
        tabs.insert(0, view("C", "green", kind="task"))
        self.assertEqual(self.step(tabs), ["A", "B", "C"])

    def test_a_yellow_to_green_change_keeps_the_number(self):
        self.step([view("A", "yellow", kind="task"), view("B", "green", kind="task")])
        ids = self.step(
            [view("B", "green", kind="task"), view("A", "green", kind="task")]
        )
        self.assertEqual(ids, ["A", "B"])

    def test_a_board_tab_keeps_its_slot_across_a_color_change(self):
        schedule, curate = ir.SCHEDULE_ROLE, ir.CURATE_ROLE
        self.step([view("P", "green", role=schedule), view("Q", "green", role=curate)])
        self.step([view("P", "yellow", role=schedule), view("Q", "green", role=curate)])
        ids = self.step(
            [view("Q", "green", role=curate), view("P", "green", role=schedule)]
        )
        self.assertEqual(ids, ["P", "Q"])

    def test_a_cleared_tab_re_entering_queues_behind(self):
        self.step([view("A", "green"), view("B", "green")])
        self.step([view("A"), view("B", "green")])
        self.assertEqual(
            self.step([view("A", "green"), view("B", "green")]), ["B", "A"]
        )

    def test_a_closed_tab_is_numbered_by_when_it_closed(self):
        self.step([view("A", "green"), view("B", "green")])  # A waited first
        self.step([view("A", "green"), view("B", "green", closed=True)])
        ids = self.step(
            [view("A", "green", closed=True), view("B", "green", closed=True)]
        )
        self.assertEqual(ids, ["B", "A"])


class Promotion(_QueueCase):
    def test_a_green_tab_past_its_cap_is_promoted(self):
        tabs = [
            view("A", "green", kind="plan", cap=60),
            view("B", "green", kind="chore"),
        ]
        self.assertEqual(self.step(tabs), ["B", "A"])
        self.answer()
        self.assertEqual(self.step(tabs, advance=61), ["A", "B"])

    def test_no_cap_never_promotes(self):
        tabs = [view("A", "green", kind="plan"), view("B", "green", kind="chore")]
        self.step(tabs)
        self.answer()
        self.assertEqual(self.step(tabs, advance=100), ["B", "A"])

    def test_the_clock_stands_while_the_operator_is_away(self):
        tabs = [
            view("A", "green", kind="plan", cap=60),
            view("B", "green", kind="chore"),
        ]
        self.step(tabs)
        for _ in range(10):  # an hour, and nothing answered
            self.step(tabs, advance=360)
        self.assertEqual(self.step(tabs), ["B", "A"])

    def test_the_clock_stops_two_minutes_after_the_last_answer(self):
        tabs = [
            view("A", "green", kind="plan", cap=180),
            view("B", "green", kind="chore"),
        ]
        self.step(tabs)
        self.answer()
        for _ in range(10):
            ids = self.step(tabs, advance=30)
        # Only the 120 s inside the window counted: still short of 180.
        self.assertEqual(ids, ["B", "A"])
        self.answer()
        self.assertEqual(self.step(tabs, advance=60), ["A", "B"])

    def test_yellow_board_and_closed_tabs_are_never_promoted(self):
        tabs = [
            view("Y", "yellow", kind="task", cap=1),
            view("P", "green", role=ir.SCHEDULE_ROLE, cap=1),
            view("X", "green", kind="task", closed=True, cap=1),
            view("T", "green", kind="task", cap=1),
        ]
        self.step(tabs)
        self.answer()
        ids = self.step(tabs, advance=60)
        self.assertEqual(ids, ["Y", "P", "X", "T"])
        groups = {
            t.tab_id: self.queue.group(t, self.queue.held[t.tab_id])[0] for t in tabs
        }
        self.assertEqual(
            groups, {"Y": "yellow", "P": "board", "X": "closed", "T": "promoted"}
        )

    def test_promoted_tabs_run_oldest_first(self):
        tabs = [view("A", "green", cap=60)]
        self.step(tabs)
        tabs = [view("B", "green", cap=60), view("A", "green", cap=60)]
        self.step(tabs)
        self.answer()
        self.assertEqual(self.step(tabs, advance=61), ["A", "B"])

    def test_closing_a_closed_tab_is_an_answer(self):
        tabs = [view("A", "green", cap=60), view("X", "green", closed=True)]
        self.step(tabs)
        self.assertIsNone(self.queue.last_answer)
        self.queue.forget({"A"}, self.now)
        self.assertEqual(self.queue.last_answer, self.now)
        self.assertEqual(self.step(tabs[:1], advance=61), ["A"])
        self.assertEqual(self.queue.held["A"].waited, 61)

    def test_closing_a_yellow_closed_tab_is_an_answer(self):
        # A parked client at a prompt is still "a closed tab being closed".
        self.step([view("A", "green"), view("X", "yellow", closed=True)])
        self.queue.forget({"A"}, self.now)
        self.assertEqual(self.queue.last_answer, self.now)

    def test_closing_a_waiting_tab_is_no_answer(self):
        self.step([view("A", "green"), view("B", "green")])
        self.queue.forget({"A"}, self.now)
        self.assertIsNone(self.queue.last_answer)

    def test_yellow_time_counts_toward_the_cap(self):
        # Waited time, like seniority, survives a yellow-to-green change, so
        # a tab that waited at a prompt is promoted on turning green.
        self.step(
            [view("A", "yellow", kind="task", cap=60), view("B", "green", kind="chore")]
        )
        self.answer()
        self.step(
            [
                view("A", "yellow", kind="task", cap=60),
                view("B", "green", kind="chore"),
            ],
            advance=61,
        )
        ids = self.step(
            [view("B", "green", kind="chore"), view("A", "green", kind="task", cap=60)]
        )
        self.assertEqual(ids, ["A", "B"])

    def test_a_torn_read_holds_the_color_last_seen(self):
        # An empty state file mid-write must not read as the operator
        # answering, nor reset the tab's place and clock.
        self.step([view("A", "green", cap=60), view("B", "green")])
        self.step([view("A", "green", cap=60), view("B", "green")], advance=30)
        self.queue.held["A"].waited = 30.0
        ids = self.step([view("A", None, cap=60), view("B", "green")])
        self.assertIsNone(self.queue.last_answer)
        self.assertEqual(ids, ["A", "B"])
        self.assertEqual(self.queue.held["A"].color, "green")
        self.assertEqual(self.queue.held["A"].waited, 30.0)

    def test_a_torn_read_on_a_new_tab_reads_neutral(self):
        self.assertEqual(self.step([view("A", None), view("B", "green")]), ["B", "A"])

    def test_a_stopped_wait_resets_the_clock(self):
        self.step([view("A", "green", cap=60)])
        self.answer()
        self.step([view("A", "green", cap=60)], advance=50)
        self.step([view("A", cap=60)])
        self.step([view("A", "green", cap=60)])
        self.assertEqual(self.queue.held["A"].waited, 0.0)

    def test_the_cap_is_read_from_minutes(self):
        self.assertEqual(ir.promote_cap("2"), 120.0)
        self.assertEqual(ir.promote_cap(" 1.5 "), 90.0)
        for raw in (None, "", "0", "-3", "abc", "nan", "inf"):
            self.assertIsNone(ir.promote_cap(raw), raw)


class OperatorPresence(_QueueCase):
    """Only the operator-prompt stamp, a tab leaving yellow or a closed tab
    closed renews presence; a green tab clearing does not, since an automated
    wake-up (a task notification, a cross-session message) clears it too."""

    def test_an_automated_wake_up_does_not_renew_presence(self):
        tabs = [
            view("A", "green", kind="plan", cap=60),
            view("W", "green", kind="task"),
        ]
        self.step(tabs)
        # W is woken by a notification: green to neutral, no stamp written.
        tabs = [tabs[0], view("W", kind="task")]
        self.step(tabs)
        self.assertIsNone(self.queue.last_answer)
        self.step(tabs, advance=61)
        self.assertEqual(self.queue.held["A"].waited, 0.0)
        self.assertEqual(self.step(tabs), ["A", "W"])
        self.assertEqual(self.queue.group(tabs[0], self.queue.held["A"])[0], "designs")

    def test_the_stamp_renews_presence(self):
        tabs = [view("A", "green", kind="plan", cap=60)]
        self.step(tabs)
        self.queue.note_answer(self.now)
        self.step(tabs, advance=61)
        self.assertEqual(self.queue.held["A"].waited, 61)
        self.assertEqual(self.queue.group(tabs[0], self.queue.held["A"])[0], "promoted")

    def test_a_stamp_re_read_never_moves_the_answer_back(self):
        self.queue.note_answer(500.0)
        self.queue.note_answer(400.0)
        self.assertEqual(self.queue.last_answer, 500.0)

    def test_leaving_yellow_is_still_an_answer(self):
        self.step([view("A", "yellow")])
        self.step([view("A", "green")])
        self.assertEqual(self.queue.last_answer, self.now)


class OperatorPromptAge(unittest.TestCase):
    def test_no_stamp_is_none(self):
        self.assertIsNone(ir.operator_prompt_age("/nonexistent/operator-prompt"))

    def test_the_age_is_read_from_the_mtime(self):
        with tempfile.TemporaryDirectory() as root:
            stamp = Path(root) / "operator-prompt"
            stamp.write_text("", encoding="utf-8")
            then = time.time() - 90
            os.utime(stamp, (then, then))
            self.assertAlmostEqual(ir.operator_prompt_age(str(stamp)), 90, delta=5)

    def test_a_stamp_in_the_future_is_none(self):
        # A wall-clock step back must not hold the operator present.
        with tempfile.TemporaryDirectory() as root:
            stamp = Path(root) / "operator-prompt"
            stamp.write_text("", encoding="utf-8")
            later = time.time() + 3600
            os.utime(stamp, (later, later))
            self.assertIsNone(ir.operator_prompt_age(str(stamp)))

    def test_the_poll_feeds_the_stamp_at_its_age(self):
        queue = ir.Queue()
        with tempfile.TemporaryDirectory() as root:
            stamp = Path(root) / "operator-prompt"
            ir.renew_presence(queue, 1000.0, str(stamp))
            self.assertIsNone(queue.last_answer)
            stamp.write_text("", encoding="utf-8")
            then = time.time() - 30
            os.utime(stamp, (then, then))
            ir.renew_presence(queue, 1000.0, str(stamp))
            self.assertAlmostEqual(queue.last_answer, 970.0, delta=5)
            self.assertTrue(queue.present(1000.0))


class _FakeSession:
    def __init__(self, tty, role=None, cap=None):
        self.session_id = f"uuid-{tty}"
        self._vars = {"tty": tty, ir.ROLE_VARIABLE: role, ir.PROMOTE_VARIABLE: cap}

    async def async_get_variable(self, name):
        return self._vars.get(name)


class _FakeTab:
    def __init__(self, tab_id, tty, role=None, cap=None, panes=()):
        self.tab_id = tab_id
        self.current_session = _FakeSession(tty, role, cap)
        self.sessions = [self.current_session, *(_FakeSession(tty, r) for r in panes)]


class _FakeWindow:
    """No select method: a reorder that tried to move focus would raise."""

    def __init__(self, tabs):
        self.tabs = tabs
        self.set_calls = []

    async def async_set_tabs(self, tabs):
        self.set_calls.append([t.tab_id for t in tabs])
        self.tabs = list(tabs)


class TabMarkers(unittest.TestCase):
    def markers(self, tab):
        return asyncio.run(ir._tab_markers(tab))

    def test_a_split_tab_takes_its_first_worker_kind(self):
        tab = _FakeTab("S", "/dev/ttys1", "plan", panes=("task", "chore"))
        self.assertEqual(self.markers(tab), (None, "chore", None))

    def test_a_daily_role_wins_over_a_worker_kind(self):
        tab = _FakeTab("S", "/dev/ttys1", "chore", panes=(ir.SCHEDULE_ROLE,))
        role, kind, _ = self.markers(tab)
        self.assertEqual(ir.worker_kind(role, kind), "board")

    def test_two_daily_roles_read_as_the_curators(self):
        tab = _FakeTab("S", "/dev/ttys1", ir.SCHEDULE_ROLE, panes=(ir.CURATE_ROLE,))
        self.assertEqual(self.markers(tab)[0], ir.CURATE_ROLE)

    def test_the_cap_is_read_from_the_tab(self):
        tab = _FakeTab("S", "/dev/ttys1", "task", cap="2")
        self.assertEqual(self.markers(tab), (None, "task", 120.0))


class ReorderWindow(unittest.TestCase):
    """`_reorder_window` over a fake window: markers and the closed state are
    read on every tab, and the window is set only when the order changes."""

    def run_window(self, window, states, queue, now=1.0):
        with mock.patch.object(ir, "_read_state", lambda tty, _uuid: states[tty]):
            asyncio.run(ir._reorder_window(window, queue, now))

    def test_a_waiting_curator_tab_heads_the_greens(self):
        window = _FakeWindow(
            [
                _FakeTab("A", "/dev/ttys1", "task"),
                _FakeTab("B", "/dev/ttys2", "chore"),
                _FakeTab("Q", "/dev/ttys3", ir.CURATE_ROLE),
            ]
        )
        queue = ir.Queue()
        states = {
            "/dev/ttys1": ("green", False),
            "/dev/ttys2": ("yellow", False),
            "/dev/ttys3": ("neutral", False),
        }
        self.run_window(window, states, queue)
        self.assertEqual([t.tab_id for t in window.tabs], ["B", "A", "Q"])
        states["/dev/ttys3"] = ("green", False)
        self.run_window(window, states, queue, now=2.0)
        self.assertEqual([t.tab_id for t in window.tabs], ["B", "Q", "A"])

    def test_a_parked_tab_takes_the_closed_group(self):
        window = _FakeWindow(
            [_FakeTab("A", "/dev/ttys1", "chore"), _FakeTab("X", "/dev/ttys2", "task")]
        )
        states = {"/dev/ttys1": ("green", False), "/dev/ttys2": ("green", True)}
        self.run_window(window, states, ir.Queue())
        self.assertEqual([t.tab_id for t in window.tabs], ["X", "A"])

    def test_a_settled_window_is_not_set_again(self):
        window = _FakeWindow(
            [_FakeTab("P", "/dev/ttys1", ir.SCHEDULE_ROLE), _FakeTab("A", "/dev/ttys2")]
        )
        queue = ir.Queue()
        states = {"/dev/ttys1": ("yellow", False), "/dev/ttys2": ("green", False)}
        self.run_window(window, states, queue)
        self.run_window(window, states, queue, now=2.0)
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


class ReadStateOnAReusedTty(unittest.TestCase):
    """The read path deletes a stale parked mark, so a new tab on the tty is
    neither green nor closed; the parked tab itself reads closed."""

    UUID = "5A1B2C3D-0000-4000-8000-00000000AAAA"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(setattr, ir, "STATE_PREFIX", ir.STATE_PREFIX)
        ir.STATE_PREFIX = str(Path(tmp.name) / "iterm-color-")
        self.state = Path(f"{ir.STATE_PREFIX}ttys042")
        self.parked = Path(f"{ir.STATE_PREFIX}ttys042.parked")
        self.state.write_text("082a0c\n", encoding="utf-8")
        self.parked.write_text(f"{self.UUID}\n", encoding="utf-8")

    def test_a_new_tab_on_the_tty_reads_neutral_and_clears(self):
        self.assertEqual(ir._read_state("/dev/ttys042", "NEW-UUID"), ("neutral", False))
        self.assertFalse(self.parked.exists())
        self.assertFalse(self.state.exists())

    def test_the_parked_tab_reads_green_and_closed(self):
        self.assertEqual(ir._read_state("/dev/ttys042", self.UUID), ("green", True))
        self.assertTrue(self.parked.exists())

    def test_an_empty_sentinel_reads_closed(self):
        self.parked.write_text("\n", encoding="utf-8")
        self.assertEqual(ir._read_state("/dev/ttys042", "NEW-UUID"), ("green", True))

    def test_no_sentinel_is_not_closed(self):
        self.parked.unlink()
        self.assertEqual(ir._read_state("/dev/ttys042", self.UUID), ("green", False))

    def test_an_empty_state_file_is_a_torn_read(self):
        self.state.write_text("", encoding="utf-8")
        self.assertEqual(ir._read_state("/dev/ttys042", self.UUID), (None, True))

    def test_a_missing_state_file_reads_neutral(self):
        self.state.unlink()
        self.assertEqual(ir._read_state("/dev/ttys042", self.UUID), ("neutral", True))


class ReadDoneAsk(unittest.TestCase):
    """The done-ask sentinel: live for its own tab, deleted when stale."""

    UUID = "5A1B2C3D-0000-4000-8000-00000000BBBB"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(setattr, ir, "STATE_PREFIX", ir.STATE_PREFIX)
        ir.STATE_PREFIX = str(Path(tmp.name) / "iterm-color-")
        self.mark = Path(f"{ir.STATE_PREFIX}ttys042.doneask")
        self.mark.write_text(f"{self.UUID}\n", encoding="utf-8")

    def test_the_asking_tab_reads_marked(self):
        self.assertTrue(ir._read_done_ask("/dev/ttys042", self.UUID))
        self.assertTrue(self.mark.exists())

    def test_a_stale_mark_is_ignored_and_removed(self):
        self.assertFalse(ir._read_done_ask("/dev/ttys042", "NEW-UUID"))
        self.assertFalse(self.mark.exists())

    def test_an_old_mark_expires_and_is_removed(self):
        old = time.time() - ir.DONE_ASK_MAX_SECONDS - 60
        os.utime(self.mark, (old, old))
        self.assertFalse(ir._read_done_ask("/dev/ttys042", self.UUID))
        self.assertFalse(self.mark.exists())

    def test_an_answered_question_leaves_no_mark(self):
        self.mark.unlink()
        self.assertFalse(ir._read_done_ask("/dev/ttys042", self.UUID))


# REMOVE-ALIAS(ENG-2989)
class RetiredTabKind(unittest.TestCase):
    def test_an_older_shells_plan_tab_still_waits_with_the_designs(self):
        self.assertIn("architect", ir.WORKER_KINDS)
        self.assertEqual(
            ir.worker_kind(None, "architect"), ir.worker_kind(None, "plan")
        )


if __name__ == "__main__":
    unittest.main()
