#!/usr/bin/env python3
# cspell:word metacharacter
"""Unit tests for `session_dispatch.py` (stdlib unittest).

Everything here drives the pure half — grammar validation, verb splitting,
command composition, the reported ttys and roll-call, and the fallback text on a
blocked dispatch. The iTerm driving lives in `iterm_api` and is covered by its
own suite; the tab-creating half of THAT needs a live iTerm2 and is deliberately
not faked, since a mock of the API would only assert that the module's idea of
the API is self-consistent, which is the one thing that cannot fail in a useful
way.

What IS faked here is `iterm_api.open_tabs` itself — the seam between this tool
and the automation, not the automation. That is the boundary worth asserting:
that one call carries every verb in order, and that nothing is typed when any
verb fails to validate.
"""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import iterm_api
import machine_load
import session_dispatch

GIB = machine_load.GIB


def reading(
    slots=20,
    reasons=(),
    free_slots=None,
    free_reasons=(),
    building=0,
    longest=0,
    waiting=0,
    total=20,
    free=0,
):
    """A probe's JSON in the shape `machine_load.as_json` prints. The free
    verdict defaults to the total's room, as the probe's does."""
    live = building + free
    if free_slots is None:
        free_slots = 0 if free_reasons else max(0, total - live)
    return {
        "status": "green",
        "exit": 0,
        "verdict": {
            "building": {"slots": slots, "reasons": list(reasons)},
            "free": {"slots": free_slots, "reasons": list(free_reasons)},
        },
        "builds": {
            "building": [],
            "waiting": [{"pid": 9, "step": "clippy", "wait_s": longest}] * waiting,
            "longest_wait_s": longest,
        },
        "sessions": {"live": live, "building": building, "free": free, "records": 0},
        "memory": {"headroom": 3 * GIB, "reserve": 8 * GIB},
        "load": {"load1": 30.0, "cores": 12, "max": 16.0},
        "swap_used": 2 * GIB,
        "pressure": "warn",
        "knobs": {
            "build_wait_s": 120,
            "total": total,
            "reserve": 8 * GIB,
            "cpu_load_max": 16.0,
            "notes": [],
        },
    }


#: The required knobs, as the operator's runtime config sets them.
FLEET = {"DS_FLEET_TOTAL": "16", "DS_FLEET_CPU_LOAD_MAX": "16"}


NO_READING = {"status": "no-reading", "exit": 3, "error": "not Darwin (Linux)"}


class Readings:
    """A stub probe handing out readings in order, the last one repeating."""

    def __init__(self, *readings):
        self.readings = list(readings)
        self.calls = 0
        self.env = None

    def __call__(self, _slots, _directory, env=None):
        self.calls += 1
        self.env = env
        return self.readings[min(self.calls, len(self.readings)) - 1]


def stub_gate(case, *readings, bodies=None, config="", blockers=None):
    """Patch the probe, the state directory, the body fetch, the live blocker
    read (`blockers` its `{number: [ids]}`) and the runtime config (`config`
    its text, `None` for an unreadable one) for `run`."""
    probe = Readings(*(readings or (reading(),)))
    scratch = tempfile.TemporaryDirectory()
    case.addCleanup(scratch.cleanup)
    directory = Path(scratch.name)
    profile = directory / "zshrc"
    if config is not None:
        profile.write_text(config)
    bodies = bodies or {}
    for name, value in (
        ("probe", probe),
        ("state_dir", lambda: directory),
        ("fetch_body", lambda number: bodies.get(number, "")),
        ("open_blockers", lambda _numbers: (dict(blockers or {}), None)),
        ("runtime_config_path", lambda: profile),
    ):
        original = getattr(session_dispatch, name)
        setattr(session_dispatch, name, value)
        case.addCleanup(setattr, session_dispatch, name, original)
    return probe, directory


class Grammar(unittest.TestCase):
    def test_task_by_number(self):
        self.assertEqual(session_dispatch.validate(["task", "1234"]), ["task", "1234"])

    def test_task_by_tag(self):
        self.assertEqual(
            session_dispatch.validate(["task", "eng-1234"]), ["task", "eng-1234"]
        )

    def test_a_task_substrate_word_passes_through(self):
        # The substrate choice stays at the call site; the dispatcher adds no
        # policy of its own, which is exactly what this asserts.
        for word in ("anthropic", "bedrock"):
            with self.subTest(word=word):
                self.assertEqual(
                    session_dispatch.validate(["task", word, "1234"]),
                    ["task", word, "1234"],
                )

    def test_the_retired_task_local_is_refused_with_its_replacement(self):
        with self.assertRaisesRegex(ValueError, "task anthropic"):
            session_dispatch.validate(["task", "local", "1234"])

    def test_schedule_and_architect_take_the_pinch_override(self):
        self.assertEqual(
            session_dispatch.validate(["schedule", "bedrock"]), ["schedule", "bedrock"]
        )
        for word in ("anthropic", "bedrock"):
            with self.subTest(word=word):
                self.assertEqual(
                    session_dispatch.validate(["architect", word, "1572"]),
                    ["architect", word, "1572"],
                )
        for argv in (
            ["schedule", "local"],
            ["architect", "local", "1572"],
            ["architect", "bedrock"],
            ["architect", "bedrock", "0"],
            ["architect", "bedrock", "1572", "anthropic"],
        ):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                session_dispatch.validate(argv)

    def test_architect_s_retired_order_names_the_new_one(self):
        """The word moved before the number, as on every issue verb; the old
        order is refused with the line to type instead."""
        with self.assertRaisesRegex(ValueError, "architect bedrock 1572"):
            session_dispatch.validate(["architect", "1572", "bedrock"])

    def test_task_resume_with_a_number(self):
        self.assertEqual(
            session_dispatch.validate(["task", "resume", "88"]),
            ["task", "resume", "88"],
        )

    def test_task_resume_alone_is_the_picker(self):
        self.assertEqual(
            session_dispatch.validate(["task", "resume"]), ["task", "resume"]
        )

    def test_task_anthropic_alone_is_refused(self):
        # No worktree to open, and the shell says the same.
        with self.assertRaises(ValueError):
            session_dispatch.validate(["task", "anthropic"])

    def test_task_needs_an_argument(self):
        with self.assertRaises(ValueError):
            session_dispatch.validate(["task"])

    def test_task_refuses_a_non_numeric_tag(self):
        with self.assertRaises(ValueError):
            session_dispatch.validate(["task", "main"])

    def test_task_rejects_zero_like_the_shell_does(self):
        """The shell refuses `task 0` at launch, so a dispatch typing it would
        open a tab onto that refusal."""
        for argv in (["task", "0"], ["task", "eng-0"], ["task", "anthropic", "00"]):
            with self.subTest(argv=argv):
                with self.assertRaises(ValueError):
                    session_dispatch.validate(argv)

    def test_explore_is_no_verb(self):
        """Retired into `architect` with no alias: every form is an unknown
        verb, so a dispatch typing one would only open a tab onto zsh's
        `command not found`."""
        for argv in (["explore", "1196"], ["explore", "bedrock", "1196"]):
            with self.subTest(argv=argv):
                with self.assertRaises(ValueError) as caught:
                    session_dispatch.validate(argv)
                self.assertIn("unknown verb", str(caught.exception))

    def test_architect_takes_the_governing_issue_number(self):
        self.assertEqual(
            session_dispatch.validate(["architect", "1572"]), ["architect", "1572"]
        )
        # There is no topic form any more, and 0 is not an issue.
        for argv in (["architect"], ["architect", "volatility"], ["architect", "0"]):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                session_dispatch.validate(argv)

    def test_chore_takes_task_s_shapes_without_resume(self):
        for argv in (
            ["chore", "1843"],
            ["chore", "eng-1843"],
            ["chore", "anthropic", "1843"],
            ["chore", "bedrock", "1843"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(session_dispatch.validate(argv), argv)
        for argv in (
            ["chore"],
            ["chore", "anthropic"],
            ["chore", "0"],
            ["chore", "keygen"],
            ["chore", "resume", "1843"],
            ["chore", "local", "1843"],
            ["chore", "1843", "bedrock"],
        ):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                session_dispatch.validate(argv)

    def test_schedule_takes_no_other_argument(self):
        self.assertEqual(session_dispatch.validate(["schedule"]), ["schedule"])
        with self.assertRaises(ValueError):
            session_dispatch.validate(["schedule", "extra"])

    def test_curate_validates_beside_schedule(self):
        self.assertEqual(session_dispatch.validate(["curate"]), ["curate"])
        self.assertEqual(
            session_dispatch.validate(["curate", "anthropic"]), ["curate", "anthropic"]
        )
        for argv in (["curate", "1234"], ["curate", "bedrock", "1234"]):
            with self.assertRaises(ValueError, msg=argv):
                session_dispatch.validate(argv)

    def test_curate_is_a_free_daily_role(self):
        self.assertEqual(
            session_dispatch.classify(["curate"]).cls, session_dispatch.FREE
        )

    def test_analyze_validates_as_a_free_daily_role(self):
        self.assertEqual(session_dispatch.validate(["analyze"]), ["analyze"])
        self.assertEqual(
            session_dispatch.validate(["analyze", "anthropic"]),
            ["analyze", "anthropic"],
        )
        with self.assertRaises(ValueError):
            session_dispatch.validate(["analyze", "1234"])
        self.assertEqual(
            session_dispatch.classify(["analyze"]).cls, session_dispatch.FREE
        )

    def test_the_retired_housekeeping_verb_is_unknown(self):
        with self.assertRaises(ValueError):
            session_dispatch.validate(["housekeeping"])

    def test_the_renamed_plan_verb_is_unknown(self):
        # Renamed `schedule` with no alias, so the old word is refused.
        for argv in (["plan"], ["plan", "anthropic"]):
            with self.subTest(argv=argv), self.assertRaises(ValueError) as caught:
                session_dispatch.validate(argv)
            self.assertIn("unknown verb", str(caught.exception))

    def test_fleet_and_fleet_go(self):
        self.assertEqual(session_dispatch.validate(["fleet"]), ["fleet"])
        self.assertEqual(session_dispatch.validate(["fleet", "go"]), ["fleet", "go"])
        with self.assertRaises(ValueError):
            session_dispatch.validate(["fleet", "stop"])

    def test_unknown_verb(self):
        with self.assertRaises(ValueError):
            session_dispatch.validate(["deploy", "prod"])

    def test_nothing_at_all(self):
        with self.assertRaises(ValueError):
            session_dispatch.validate([])

    def test_shell_metacharacters_are_refused_not_quoted(self):
        # The real assertion of this suite. The tool types its argument into an
        # interactive shell, so a smuggled command must never reach
        # `command_line` in the first place — quoting it would be a weaker
        # answer than refusing it, because the operator would then watch a
        # nonsense verb get typed into a brand-new window.
        # The canaries are deliberately INERT strings — an echo, a `whoami`, a
        # path traversal. The property under test is that the grammar refuses a
        # shell metacharacter at all, which any separator demonstrates equally
        # well; picking a destructive one would only put a scary literal in the
        # tree for a future reader or a grep to trip over.
        for hostile in (
            ["task", "1234; echo pwned"],
            ["task", "$(whoami)"],
            ["chore", "a`id`"],
            ["architect", "x && echo pwned"],
            ["task", "anthropic", "1|sh"],
            ["chore", "../../etc/passwd"],
        ):
            with self.subTest(argv=hostile):
                with self.assertRaises(ValueError):
                    session_dispatch.validate(hostile)


class CommandLine(unittest.TestCase):
    def test_plain_words_are_not_mangled(self):
        self.assertEqual(
            session_dispatch.command_line(["task", "anthropic", "1234"]),
            "task anthropic 1234",
        )

    def test_quoting_is_a_property_of_the_function(self):
        # `validate` already rules these inputs out; the quoting is asserted
        # anyway because a future caller composing words itself must not be able
        # to emit an unquoted metacharacter.
        self.assertEqual(session_dispatch.command_line(["task", "a b"]), "task 'a b'")
        self.assertEqual(
            session_dispatch.command_line(["task", "a; echo pwned"]),
            "task 'a; echo pwned'",
        )


class DryRun(unittest.TestCase):
    def test_dry_run_prints_the_line_and_touches_nothing(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = session_dispatch.run(["--dry-run", "task", "anthropic", "1234"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "task anthropic 1234")

    def test_dry_run_prints_one_line_per_verb(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = session_dispatch.run(
                ["--dry-run", "task", "1234", "+", "schedule", "+", "fleet", "go"]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(
            out.getvalue().splitlines(), ["task 1234", "schedule", "fleet go"]
        )

    def test_a_bad_verb_exits_two_before_any_dispatch(self):
        err = io.StringIO()
        with redirect_stderr(err):
            rc = session_dispatch.run(["--dry-run", "task", "not-a-tag"])
        self.assertEqual(rc, 2)
        self.assertIn("eng-### tag", err.getvalue())


class SplitVerbs(unittest.TestCase):
    def test_one_verb_needs_no_separator(self):
        self.assertEqual(
            session_dispatch.split_verbs(["task", "1234"]), [["task", "1234"]]
        )

    def test_several_verbs_split_on_the_separator(self):
        self.assertEqual(
            session_dispatch.split_verbs(
                ["task", "anthropic", "1234", "+", "schedule", "+", "fleet"]
            ),
            [["task", "anthropic", "1234"], ["schedule"], ["fleet"]],
        )

    def test_nothing_at_all_is_one_empty_group(self):
        # Not an error here — `validate` is what rejects an empty verb, and it
        # already has the message for it. Splitting has no opinion on emptiness
        # until a separator implies a verb that is not there.
        self.assertEqual(session_dispatch.split_verbs([]), [[]])

    def test_a_dangling_separator_is_refused(self):
        # A typo, not a request. Dropping the empty group instead would dispatch
        # a batch of a different size than the caller wrote.
        for argv in (
            ["schedule", "+"],
            ["+", "schedule"],
            ["schedule", "+", "+", "fleet"],
        ):
            with self.subTest(argv=argv):
                with self.assertRaises(ValueError):
                    session_dispatch.split_verbs(argv)

    def test_the_separator_is_not_a_legal_verb_or_argument(self):
        # What makes `+` safe as a separator: the grammar cannot produce it, so
        # splitting can never eat a real word.
        with self.assertRaises(ValueError):
            session_dispatch.validate([session_dispatch.VERB_SEPARATOR])
        with self.assertRaises(ValueError):
            session_dispatch.validate(["architect", session_dispatch.VERB_SEPARATOR])


class Dispatch(unittest.TestCase):
    def setUp(self):
        # A green machine, so these cases test the tab driving alone.
        stub_gate(self)
        # Always stubbed: the real mark writes a state file and paints a live
        # tty, and a fake tty like /dev/ttys005 may well be a real one here.
        self.marked = []
        self.mark_ok = True

        def mark(tty):
            self.marked.append(tty)
            return self.mark_ok

        original = iterm_api.mark_attention
        iterm_api.mark_attention = mark
        self.addCleanup(setattr, iterm_api, "mark_attention", original)

    def _stub_tabs(self, result):
        """Replace `open_tabs`, recording its argument. `result` is a list or an
        exception to raise."""
        seen = []
        self.roles = []

        def fake(commands, roles=None):
            seen.append(list(commands))
            self.roles.append(roles)
            if isinstance(result, Exception):
                raise result
            return result

        original = iterm_api.open_tabs
        iterm_api.open_tabs = fake
        self.addCleanup(setattr, iterm_api, "open_tabs", original)
        return seen

    def _stub_names(self, names):
        original = iterm_api.session_names
        iterm_api.session_names = lambda: names
        self.addCleanup(setattr, iterm_api, "session_names", original)

    def test_a_dispatch_opens_a_tab_and_reports_its_tty(self):
        seen = self._stub_tabs(["/dev/ttys005"])
        self._stub_names(["schedule-10", "eng-1194"])

        out = io.StringIO()
        with redirect_stdout(out):
            rc = session_dispatch.run(["task", "1194"])

        self.assertEqual(rc, 0)
        self.assertEqual(seen, [["task 1194"]])
        text = out.getvalue()
        self.assertIn("task 1194 -> /dev/ttys005", text)
        # The roll-call is the independent confirmation: the tty above comes
        # from the call that created the tab, so it cannot disprove its own
        # success, whereas a fresh listing can.
        self.assertIn("eng-1194", text)

    def test_a_batch_is_one_call_with_every_verb_in_order(self):
        # The whole point of taking several verbs: one driver round trip.
        seen = self._stub_tabs(["/dev/a", "/dev/b", "/dev/c"])
        self._stub_names([])

        out = io.StringIO()
        with redirect_stdout(out):
            rc = session_dispatch.run(
                ["task", "anthropic", "1234", "+", "schedule", "+", "architect", "56"]
            )

        self.assertEqual(rc, 0)
        self.assertEqual(seen, [["task anthropic 1234", "schedule", "architect 56"]])
        text = out.getvalue()
        self.assertIn("task anthropic 1234 -> /dev/a", text)
        self.assertIn("schedule (free) -> /dev/b", text)
        self.assertIn("architect 56 (free) -> /dev/c", text)
        # Only the daily-role verb's tab carries a role; it alone is placed as one.
        self.assertEqual(self.roles, [[None, "plan", None]])

    def test_a_curate_tab_is_placed_as_a_daily_role_beside_the_scheduler(self):
        self._stub_tabs(["/dev/a", "/dev/b"])
        self._stub_names([])
        with redirect_stdout(io.StringIO()):
            rc = session_dispatch.run(["curate", "+", "analyze"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.roles, [["curate", "analyze"]])

    def test_one_bad_verb_in_a_batch_dispatches_nothing(self):
        # A partial batch is the bad outcome: the caller cannot tell which tabs
        # it got, and re-running to fix the typo would double the ones that
        # worked.
        seen = self._stub_tabs(["/dev/a"])
        err = io.StringIO()
        with redirect_stderr(err):
            rc = session_dispatch.run(["schedule", "+", "task", "not-a-tag"])
        self.assertEqual(rc, 2)
        self.assertEqual(seen, [])
        self.assertIn("eng-### tag", err.getvalue())

    def test_an_unreadable_tty_is_named_not_dropped(self):
        self._stub_tabs([None])
        self._stub_names([])
        out = io.StringIO()
        with redirect_stdout(out):
            rc = session_dispatch.run(["schedule"])
        self.assertEqual(rc, 0)
        self.assertIn("tty unknown", out.getvalue())

    def test_a_lost_roll_call_does_not_fail_a_dispatch_that_worked(self):
        # The tabs are already open and typed into by then, so a non-zero exit
        # would misreport a launch that happened.
        self._stub_tabs(["/dev/a"])
        original = iterm_api.session_names

        def boom():
            raise iterm_api.ItermUnavailable("API went away")

        iterm_api.session_names = boom
        self.addCleanup(setattr, iterm_api, "session_names", original)

        out = io.StringIO()
        with redirect_stdout(out):
            rc = session_dispatch.run(["schedule"])
        self.assertEqual(rc, 0)
        self.assertIn("roll-call unavailable", out.getvalue())

    def test_every_dispatched_tab_gets_the_attend_mark(self):
        self._stub_tabs(["/dev/a", "/dev/b"])
        self._stub_names([])
        with redirect_stdout(io.StringIO()):
            rc = session_dispatch.run(["task", "resume", "12", "+", "chore", "34"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.marked, ["/dev/a", "/dev/b"])

    def _stub_fleet(self, rc=0):
        ran = []

        def fake(words):
            ran.append(list(words))
            return rc

        original = session_dispatch.run_fleet
        session_dispatch.run_fleet = fake
        self.addCleanup(setattr, session_dispatch, "run_fleet", original)
        return ran

    def test_a_dispatched_fleet_go_runs_in_process_and_opens_no_tab(self):
        seen = self._stub_tabs(["/dev/a"])
        ran = self._stub_fleet()
        with redirect_stdout(io.StringIO()):
            rc = session_dispatch.run(["fleet", "go"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [])
        self.assertEqual(ran, [["fleet", "go"]])

    def test_a_batch_tabs_the_rest_then_runs_the_fleet(self):
        seen = self._stub_tabs(["/dev/a"])
        self._stub_names([])
        ran = self._stub_fleet(rc=3)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rc = session_dispatch.run(["schedule", "+", "fleet", "go"])
        self.assertEqual(seen, [["schedule"]])
        self.assertEqual(ran, [["fleet", "go"]])
        self.assertEqual(rc, 3)

    def test_the_fleet_runner_passes_apply_only_for_go(self):
        calls = []

        def fake_run(cmd, check):
            calls.append(cmd[1:])
            return subprocess.CompletedProcess(cmd, 0)

        with unittest.mock.patch.object(session_dispatch.subprocess, "run", fake_run):
            session_dispatch.run_fleet(["fleet", "go"])
            session_dispatch.run_fleet(["fleet"])
        resume = str(session_dispatch.FLEET_RESUME)
        self.assertEqual(calls, [[resume, "--apply"], [resume]])

    def test_a_lost_mark_is_named_and_does_not_fail_the_dispatch(self):
        self._stub_tabs(["/dev/a", None])
        self._stub_names([])
        self.mark_ok = False
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            rc = session_dispatch.run(["task", "12", "+", "schedule"])
        self.assertEqual(rc, 0)
        # A tab with no tty cannot be marked, and is never handed to the script.
        self.assertEqual(self.marked, ["/dev/a"])
        self.assertIn("could not mark green: task 12, schedule", err.getvalue())


class BlockedDispatch(unittest.TestCase):
    def setUp(self):
        stub_gate(self)

    def _fail_with(self, message, ttys=None, untyped=None):
        def boom(_commands, roles=None):
            raise iterm_api.ItermUnavailable(message, ttys=ttys, untyped=untyped)

        original = iterm_api.open_tabs
        iterm_api.open_tabs = boom
        self.addCleanup(setattr, iterm_api, "open_tabs", original)

    def test_a_blocked_dispatch_still_prints_the_verb(self):
        # Best-effort is the ratified bar, and this is what makes it acceptable:
        # the operator loses the convenience, never the launch.
        self._fail_with("iTerm2 is not running")
        err = io.StringIO()
        with redirect_stderr(err):
            rc = session_dispatch.run(["task", "1234"])
        text = err.getvalue()
        self.assertEqual(rc, 1)
        self.assertIn("iTerm2 is not running", text)
        self.assertIn("run this by hand", text)
        self.assertIn("task 1234", text)

    def test_the_printed_verb_is_the_full_line_including_the_substrate(self):
        # A `task anthropic` dispatch that falls back must hand over the SUBSTRATE
        # too — printing a bare `task 1234` would send the operator to Bedrock
        # for work that was deliberately routed to the Claude subscription.
        self._fail_with("nope")
        err = io.StringIO()
        with redirect_stderr(err):
            session_dispatch.run(["task", "anthropic", "1234"])
        self.assertIn("task anthropic 1234", err.getvalue())

    def test_a_blocked_batch_names_every_verb_not_just_the_first(self):
        # The operator has to hand-run the whole batch, so naming only the head
        # of it would silently drop the rest.
        self._fail_with("nope")
        err = io.StringIO()
        with redirect_stderr(err):
            rc = session_dispatch.run(
                ["schedule", "+", "task", "1234", "+", "fleet", "go"]
            )
        text = err.getvalue()
        self.assertEqual(rc, 1)
        self.assertIn("run these by hand", text)
        for command in ("schedule", "task 1234", "fleet go"):
            self.assertIn(command, text)

    def test_a_failure_part_way_through_does_not_offer_sent_verbs_for_rerun(self):
        """The double-type this exists to prevent.

        A driver failure after k tabs were opened and typed left those k running,
        and naming the whole batch told the operator to type a second copy of
        each into a new tab. Only the tail that was never sent may appear under
        "run these by hand".
        """
        self._fail_with("driver broke", ttys=["/dev/a"])
        err = io.StringIO()
        with redirect_stderr(err):
            rc = session_dispatch.run(
                ["schedule", "+", "task", "1234", "+", "fleet", "go"]
            )
        text = err.getvalue()
        self.assertEqual(rc, 1)

        # The already-typed verb is reported as such, and NOT as a hand-run.
        self.assertIn("already opened", text)
        self.assertIn("/dev/a", text)
        hand_run = text.split("run these by hand")[1]
        # Anchored on the whole listing line, not the bare word: a substring
        # test for "schedule" silently stops testing anything the moment this block
        # gains a word that contains it ("scheduler").
        self.assertNotIn("\n  schedule\n", hand_run)
        for command in ("task 1234", "fleet go"):
            self.assertIn(command, hand_run)

    def test_a_tab_that_could_not_be_typed_into_is_offered_for_rerun(self):
        """The silent DROP, which is the opposite failure to the double-type.

        The driver records a position for a tab it created but could not reach a
        session in, so that command never ran. Reading the partial's length as
        the dispatch count reported it as already done and it was never offered
        for a hand-run at all — for `fleet_resume`, an issue that silently never
        got an agent.

        The mutation this pins: deriving the retry set from `len(exc.ttys)`, or
        filtering the falsy entries out of the partial, leaves every other test
        in this file green and re-breaks exactly this case.
        """
        self._fail_with("driver broke", ttys=["/dev/a", None], untyped=[1])
        err = io.StringIO()
        with redirect_stderr(err):
            rc = session_dispatch.run(
                ["schedule", "+", "task", "1234", "+", "fleet", "go"]
            )
        text = err.getvalue()
        self.assertEqual(rc, 1)

        # Only `schedule` really ran, so only it may be in the do-not-re-run block.
        self.assertIn("1 tab(s) were already opened", text)
        hand_run = text.split("run these by hand")[1]
        for command in ("task 1234", "fleet go"):
            self.assertIn(command, hand_run)
        self.assertNotIn("\n  schedule\n", hand_run)

    def test_a_failure_that_opened_nothing_still_offers_the_whole_batch(self):
        # The exemption must not swallow the common case: an iTerm that was never
        # reachable dispatched nothing, so every verb is still a hand-run.
        self._fail_with("iTerm2 is not running")
        err = io.StringIO()
        with redirect_stderr(err):
            rc = session_dispatch.run(["schedule", "+", "task", "1234"])
        text = err.getvalue()
        self.assertEqual(rc, 1)
        self.assertNotIn("already opened", text)
        for command in ("schedule", "task 1234"):
            self.assertIn(command, text.split("run these by hand")[1])


def slot(words, **bodies):
    return session_dispatch.classify(words, fetch=lambda n: bodies.get(f"b{n}"))


class VerbClass(unittest.TestCase):
    def test_the_advisor_verbs_are_free_and_task_builds(self):
        for words in (
            ["architect", "1"],
            ["schedule"],
            ["fleet", "go"],
        ):
            with self.subTest(words=words):
                self.assertEqual(slot(words).cls, session_dispatch.FREE)
                self.assertTrue(slot(words).shown.endswith("(free)"))
        task = slot(["task", "anthropic", "12"])
        self.assertEqual((task.cls, task.shown), ("building", "task anthropic 12"))

    def test_a_verb_the_table_does_not_name_builds(self):
        # Errs toward refusing: a new verb is building until the table says so.
        unknown = session_dispatch.classify(["deploy"], fetch=lambda n: "")
        self.assertEqual(unknown.cls, session_dispatch.BUILDING)

    def test_a_chore_naming_a_build_command_in_code_builds(self):
        chore = slot(["chore", "2241"], b2241="Run `make demo` and check it.")
        self.assertEqual(chore.cls, "building")
        self.assertEqual(chore.shown, "chore 2241 (builds: make demo)")
        fenced = slot(["chore", "7"], b7="Then:\n\n```sh\ncargo nextest run\n```\n")
        self.assertEqual(fenced.label, "(builds: cargo nextest)")

    def test_a_chore_with_only_prose_and_tools_is_free(self):
        body = (
            "Make sure the doc says so; anchor on the heading. Run "
            "`python3 .claude/tools/make_x.py` and query `anchor-v2`."
        )
        chore = slot(["chore", "eng-2240"], b2240=body)
        self.assertEqual((chore.cls, chore.shown), ("free", "chore eng-2240 (free)"))
        self.assertEqual(chore.record, "2240")

    def test_a_localnet_anywhere_builds(self):
        self.assertEqual(
            slot(["chore", "3"], b3="Bring up the Localnet.").cls, "building"
        )

    def test_an_unreadable_body_builds(self):
        chore = slot(["chore", "bedrock", "9"])
        self.assertEqual(chore.shown, "chore bedrock 9 (builds: body unreadable)")

    def test_the_override_skips_the_fetch(self):
        def boom(_n):
            raise AssertionError("fetched despite --class")

        free = session_dispatch.classify(["chore", "4"], "free", fetch=boom)
        self.assertEqual(free.shown, "chore 4 (free, --class)")
        built = session_dispatch.classify(["chore", "4"], "building", fetch=boom)
        self.assertEqual(built.shown, "chore 4 (builds: --class)")

    def test_a_shell_without_the_key_reads_as_unreadable(self):
        with unittest.mock.patch.dict("os.environ", {"LINEAR_API_KEY": ""}):
            self.assertIsNone(session_dispatch.fetch_body("1"))

    def test_a_failed_fetch_reads_as_unreadable(self):
        with (
            unittest.mock.patch.dict("os.environ", {"LINEAR_API_KEY": "k"}),
            unittest.mock.patch.object(
                session_dispatch.linear_issue,
                "fetch_issue_body",
                side_effect=session_dispatch.linear_issue.LinearIssueError("no issue"),
            ),
        ):
            self.assertIsNone(session_dispatch.fetch_body("1"))

    def test_compose_and_tilde_fences_build(self):
        self.assertEqual(
            slot(["chore", "5"], b5="`docker-compose up`").label,
            "(builds: docker-compose up)",
        )
        tilde = slot(["chore", "6"], b6="~~~\nanchor build\n~~~\n")
        self.assertEqual(tilde.label, "(builds: anchor build)")


class Records(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)

    def test_a_chore_class_round_trips_and_others_write_nothing(self):
        slots = [slot(["chore", "5"], b5="prose"), slot(["task", "6"])]
        session_dispatch.write_records(slots, self.dir)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["5.class"])
        self.assertEqual(session_dispatch.recorded_class(self.dir, "5"), "free")

    def test_a_live_stamped_record_of_the_same_class_keeps_its_pid(self):
        (self.dir / "5.class").write_text("free 4242\n")
        (self.dir / "6.class").write_text("free 4343\n")
        session_dispatch.write_records(
            [slot(["chore", "5"], b5="prose"), slot(["chore", "6"], b6="`make demo`")],
            self.dir,
        )
        self.assertEqual((self.dir / "5.class").read_text(), "free 4242\n")
        self.assertEqual((self.dir / "6.class").read_text(), "building\n")

    def test_the_launcher_s_stamped_form_and_the_old_key_read_back(self):
        (self.dir / "eng-8.class").write_text("free 12345\n")
        self.assertEqual(session_dispatch.recorded_class(self.dir, "8"), "free")

    def test_no_record_or_a_bad_one_reads_as_building(self):
        (self.dir / "2.class").write_text("\n")
        (self.dir / "3.class").write_text("sideways 1\n")
        for number in ("1", "2", "3"):
            self.assertEqual(
                session_dispatch.recorded_class(self.dir, number), "building"
            )


def gate(slots, *readings, over_budget=False, env=None):
    probe = Readings(*readings)
    result = session_dispatch.gate(
        slots,
        Path("/nonexistent"),
        over_budget=over_budget,
        env=FLEET if env is None else env,
        reader=probe,
    )
    return result, probe


def names(slots):
    return [s.command for s in slots]


BATCH = [
    ["task", "2163"],
    ["architect", "2230"],
    ["chore", "2240"],
    ["task", "2160"],
    ["chore", "2241"],
]


def batch():
    return [slot(words, b2240="prose", b2241="`make demo`") for words in BATCH]


class Admission(unittest.TestCase):
    def test_a_slot_admits_the_first_builder_and_free_verbs_regardless(self):
        result, _ = gate(batch(), reading(slots=1, waiting=1, longest=30))
        self.assertEqual(
            names(result.admitted), ["task 2163", "architect 2230", "chore 2240"]
        )
        self.assertEqual(
            session_dispatch.held_lines(result),
            [
                "held  task 2160: the reading admits 1 more building session(s) "
                "(builds are waiting on the pool lock)",
                "held  chore 2241 (builds: make demo): same",
                "would free a slot: any builder closing",
            ],
        )

    def test_a_wait_refusal_is_re_probed_once_and_stands(self):
        refused = reading(slots=0, reasons=["wait"], longest=465, waiting=2)
        result, probe = gate(batch(), refused)
        self.assertEqual(probe.calls, 2)
        self.assertEqual(names(result.admitted), ["architect 2230", "chore 2240"])
        lines = session_dispatch.held_lines(result)
        self.assertEqual(
            lines[0],
            "held  task 2163: longest build wait 7m45s on the pool lock (limit 2m00s)",
        )
        self.assertEqual(
            lines[1:3],
            ["held  task 2160: same", "held  chore 2241 (builds: make demo): same"],
        )
        self.assertEqual(
            lines[3],
            "would free a slot: the longest wait falling under 2m00s; any builder closing",
        )

    def test_a_re_probe_that_heals_admits_the_batch(self):
        refused = reading(slots=0, reasons=["wait"], longest=130, waiting=1)
        result, probe = gate(batch(), refused, reading())
        self.assertEqual(probe.calls, 2)
        self.assertEqual(len(result.admitted), 5)
        self.assertEqual(result.held, [])

    def test_a_re_probe_with_no_reading_keeps_the_first(self):
        # A missing probe never halts the fleet, the second call included:
        # the first reading's holds stand, rendered from that reading.
        refused = reading(slots=0, reasons=["wait"], longest=465, waiting=1)
        result, probe = gate(batch(), refused, NO_READING)
        self.assertEqual(probe.calls, 2)
        self.assertEqual(names(result.admitted), ["architect 2230", "chore 2240"])
        self.assertIn("longest build wait 7m45s", result.held[0][1])

    def test_memory_and_pressure_refusals_name_their_numbers(self):
        red = reading(
            slots=0,
            reasons=["memory", "pressure"],
            free_slots=0,
            free_reasons=["memory", "pressure"],
        )
        result, _ = gate([slot(["schedule"])], red)
        self.assertEqual(
            session_dispatch.held_lines(result),
            [
                "held  schedule (free): memory headroom 3.0 GiB (reserve 8.0); "
                "kernel pressure warn",
                "would free a slot: memory headroom over the reserve; "
                "kernel pressure back to normal",
            ],
        )

    def test_a_refusal_with_no_wait_is_not_re_probed(self):
        full = reading(slots=0, reasons=["total"], free_reasons=["total"], building=20)
        result, probe = gate(batch(), full)
        self.assertEqual(probe.calls, 1)
        self.assertIn(
            "20 clients of the total 20", session_dispatch.held_lines(result)[0]
        )

    def test_free_verbs_spend_the_same_total(self):
        result, _ = gate(batch(), reading(total=4, building=2))
        self.assertEqual(names(result.admitted), ["task 2163", "architect 2230"])
        self.assertEqual(
            session_dispatch.held_lines(result),
            [
                "held  chore 2240 (free): 2 clients of the total 4",
                "held  task 2160: same",
                "held  chore 2241 (builds: make demo): same",
                "would free a slot: any session closing",
            ],
        )
        self.assertEqual(result.clients, "clients 4 of 4 (builders 3, free 1)")

    def test_machine_checks_hold_free_verbs_too(self):
        red = reading(
            slots=0,
            reasons=["load"],
            free_slots=0,
            free_reasons=["load"],
        )
        result, _ = gate([slot(["schedule"])], red)
        self.assertEqual(result.admitted, [])
        self.assertEqual(
            session_dispatch.held_lines(result),
            [
                "held  schedule (free): load 30.0 (limit 16)",
                "would free a slot: load falling under 16",
            ],
        )

    def test_a_builder_the_total_holds_is_held_on_the_total(self):
        # No build waits, so the building slots equal the room: the third
        # builder is out of total, not out of building slots.
        builders = [slot(["task", n]) for n in ("1", "2", "3")]
        result, _ = gate(builders, reading(slots=2, total=4, building=2))
        self.assertEqual(names(result.admitted), ["task 1", "task 2"])
        self.assertEqual(
            session_dispatch.held_lines(result),
            [
                "held  task 3: 2 clients of the total 4",
                "would free a slot: any session closing",
            ],
        )

    def test_over_budget_admits_past_the_machine_and_says_what_it_overrode(self):
        refused = reading(slots=0, reasons=["wait"], longest=465, waiting=1)
        result, probe = gate(batch(), refused, over_budget=True)
        self.assertEqual(probe.calls, 1)
        self.assertEqual(len(result.admitted), 5)
        lines = session_dispatch.held_lines(result)
        self.assertIn(
            "over budget, admitted anyway: task 2163: longest build wait 7m45s",
            lines[0],
        )
        self.assertEqual(len(lines), 3)

    def test_over_budget_does_not_lift_the_total(self):
        full = reading(slots=0, reasons=["wait"], longest=465, building=19)
        result, _ = gate(batch(), full, over_budget=True)
        self.assertEqual(names(result.admitted), ["task 2163"])
        self.assertEqual(
            session_dispatch.held_lines(result)[0],
            "held  architect 2230 (free): 19 clients of the total 20",
        )

    def test_no_reading_admits_under_the_total_alone_and_says_why(self):
        env = {**FLEET, "DS_FLEET_TOTAL": "1"}
        result, _ = gate(batch(), NO_READING, env=env)
        self.assertEqual(names(result.admitted), ["task 2163"])
        self.assertEqual(
            result.notes,
            [
                "no machine reading (not Darwin (Linux)); admitting under the total 1 alone"
            ],
        )
        self.assertIn("the total 1 (no reading counted", result.held[0][1])
        self.assertEqual(result.clients, "")

    def test_no_reading_and_an_unset_total_holds_the_batch_naming_it(self):
        result, _ = gate(batch(), NO_READING, env={})
        self.assertEqual(result.admitted, [])
        self.assertEqual(len(result.held), 5)
        self.assertIn("DS_FLEET_TOTAL is unset", result.held[0][1])


class Probe(unittest.TestCase):
    def _probe(self, stdout):
        original = session_dispatch.subprocess.run
        session_dispatch.subprocess.run = lambda *a, **k: unittest.mock.Mock(
            stdout=stdout
        )
        self.addCleanup(setattr, session_dispatch.subprocess, "run", original)
        return session_dispatch.probe([slot(["task", "1"])], Path("/x"))

    def test_the_probe_s_own_no_reading_passes_through(self):
        got = self._probe('{"status": "no-reading", "exit": 3, "error": "boom"}')
        self.assertEqual(got["error"], "boom")

    def test_output_that_is_no_reading_shape_becomes_one(self):
        for stdout in ("", "not json", "[1]", '{"status": "green"}'):
            with self.subTest(stdout=stdout):
                got = self._probe(stdout)
                self.assertNotIn("verdict", got)
                self.assertEqual(got["exit"], 3)

    def test_a_probe_that_cannot_run_or_hangs_is_no_reading(self):
        for exc in (
            OSError("no python"),
            session_dispatch.subprocess.TimeoutExpired("probe", 60),
        ):
            with self.subTest(exc=type(exc).__name__):
                with unittest.mock.patch.object(
                    session_dispatch.subprocess, "run", side_effect=exc
                ):
                    got = session_dispatch.probe([slot(["task", "1"])], Path("/x"))
                self.assertEqual(got["exit"], 3)
                self.assertIn(type(exc).__name__, got["error"])

    def test_the_probe_is_asked_for_the_batch_s_builders_in_its_directory(self):
        with unittest.mock.patch.object(
            session_dispatch.subprocess,
            "run",
            return_value=unittest.mock.Mock(stdout=""),
        ) as run:
            session_dispatch.probe(
                [slot(["task", "1"]), slot(["schedule"]), slot(["task", "2"])],
                Path("/s"),
            )
        argv = run.call_args.args[0]
        self.assertTrue(argv[1].endswith("machine_load.py"))
        self.assertEqual(argv[2:], ["--json", "--sessions", "2", "--state-dir", "/s"])

    def test_the_probe_runs_under_the_env_it_is_handed(self):
        # The stale-tab fix on the real-reading path: the merged knobs must
        # reach the probe's own process, not only the in-process fallback.
        env = {**FLEET, "DS_FLEET_TOTAL": "20"}
        with unittest.mock.patch.object(
            session_dispatch.subprocess,
            "run",
            return_value=unittest.mock.Mock(stdout=""),
        ) as run:
            session_dispatch.probe([slot(["task", "1"])], Path("/s"), env=env)
        self.assertEqual(run.call_args.kwargs["env"]["DS_FLEET_TOTAL"], "20")

    def test_the_wait_re_probe_runs_under_the_same_env(self):
        waiting = reading(slots=0, reasons=["wait"], longest=465, waiting=1)
        seen = []

        def reader(_slots, _directory, env=None):
            seen.append(env)
            return waiting

        env = {**FLEET, "DS_FLEET_TOTAL": "20"}
        session_dispatch.gate([slot(["task", "1"])], Path("/s"), env=env, reader=reader)
        self.assertEqual(seen, [env, env])


class GatedRun(unittest.TestCase):
    def _run(
        self, *argv, readings=(), bodies=None, ttys=None, config="", blockers=None
    ):
        self.probe, directory = stub_gate(
            self, *readings, bodies=bodies, config=config, blockers=blockers
        )
        seen = []

        def fake(commands, roles=None):
            seen.append(list(commands))
            return ttys or [f"/dev/t{n}" for n in range(len(commands))]

        for name, value in (
            ("open_tabs", fake),
            ("mark_attention", lambda tty: True),
            ("session_names", lambda: []),
        ):
            original = getattr(iterm_api, name)
            setattr(iterm_api, name, value)
            self.addCleanup(setattr, iterm_api, name, original)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = session_dispatch.run(list(argv))
        return rc, seen, out.getvalue(), err.getvalue(), directory

    def test_only_the_admitted_open_and_the_held_are_printed(self):
        refused = reading(slots=0, reasons=["wait"], longest=465, waiting=1)
        rc, seen, out, _, directory = self._run(
            "task",
            "2163",
            "+",
            "chore",
            "2240",
            readings=(refused,),
            bodies={"2240": "prose"},
        )
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [["chore 2240"]])
        self.assertIn("chore 2240 (free) -> /dev/t0", out)
        self.assertIn("held  task 2163: longest build wait", out)
        self.assertEqual((directory / "2240.class").read_text(), "free\n")

    def test_a_blocked_issue_is_held_and_the_rest_dispatch(self):
        rc, seen, out, _, _ = self._run(
            "task", "2626", "+", "task", "2627", blockers={"2626": ["ENG-2620"]}
        )
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [["task 2627"]])
        self.assertIn("held  task 2626: blocked by ENG-2620", out)

    def test_over_budget_does_not_lift_a_blocker(self):
        rc, seen, out, _, _ = self._run(
            "--over-budget", "task", "2626", blockers={"2626": ["ENG-1", "ENG-2"]}
        )
        self.assertEqual((rc, seen), (0, []))
        self.assertIn("held  task 2626: blocked by ENG-1, ENG-2", out)
        self.assertEqual(self.probe.calls, 0)

    def test_an_all_held_batch_opens_nothing(self):
        refused = reading(slots=0, reasons=["total"], building=20)
        rc, seen, out, _, _ = self._run("task", "1", readings=(refused,))
        self.assertEqual((rc, seen), (0, []))
        self.assertIn("held  task 1: 20 clients of the total 20", out)

    def test_the_roll_call_prints_the_clients_line(self):
        rc, _, out, _, _ = self._run("task", "1", readings=(reading(building=3),))
        self.assertEqual(rc, 0)
        self.assertIn("clients 4 of 20 (builders 4, free 0)", out)

    def test_the_class_flag_reaches_the_chore(self):
        rc, seen, out, _, directory = self._run(
            "--class", "building", "chore", "3", bodies={"3": "prose"}
        )
        self.assertEqual(rc, 0)
        self.assertIn("chore 3 (builds: --class) -> /dev/t0", out)
        self.assertEqual((directory / "3.class").read_text(), "building\n")

    def _kickoff_file(self, text: str) -> str:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "kickoff.md"
        path.write_text(text)
        return str(path)

    def test_a_kickoff_is_written_for_the_launcher_beside_the_class_record(self):
        path = self._kickoff_file("\n2563 kick-off: rebase first.\n\n")
        rc, seen, out, _, directory = self._run(
            "--kickoff", f"eng-2563={path}", "task", "2563", "+", "architect", "9"
        )
        self.assertEqual((rc, seen), (0, [["task 2563", "architect 9"]]))
        self.assertIn("task 2563 +kick-off -> /dev/t0", out)
        self.assertIn("architect 9 (free) -> /dev/t1", out)
        written = session_dispatch.kickoff_path(directory, "2563")
        self.assertEqual(written.read_text(), "2563 kick-off: rebase first.\n")
        self.assertFalse(session_dispatch.kickoff_path(directory, "9").exists())

    def test_a_failed_kickoff_write_still_dispatches_and_says_to_message(self):
        path = self._kickoff_file("go")
        # Under a regular file, so the write fails as a real OSError would.
        blocked = Path(path) / "4.kickoff.md"
        with unittest.mock.patch.object(
            session_dispatch, "kickoff_path", lambda directory, number: blocked
        ):
            rc, seen, out, err, _ = self._run(
                "--kickoff", f"4={path}", "chore", "4", bodies={"4": "prose"}
            )
        self.assertEqual((rc, seen), (0, [["chore 4"]]))
        self.assertIn("kick-off for 4 not written (", err)
        self.assertIn("message it to the session instead", err)
        self.assertNotIn("+kick-off", out)

    def test_a_held_verb_gets_no_kickoff(self):
        path = self._kickoff_file("go")
        refused = reading(slots=0, reasons=["total"], building=20)
        rc, seen, _, _, directory = self._run(
            "--kickoff", f"1={path}", "task", "1", readings=(refused,)
        )
        self.assertEqual((rc, seen), (0, []))
        self.assertFalse(session_dispatch.kickoff_path(directory, "1").exists())

    def test_a_bad_kickoff_dispatches_nothing(self):
        path = self._kickoff_file("go")
        empty = self._kickoff_file("  \n")
        cases = (
            ((f"7={path}", "task", "1"), "no task, chore, architect 7"),
            (("1", "task", "1"), "takes <n>=<file>"),
            ((f"1={path}", "task", "resume", "1"), "no task, chore, architect 1"),
            ((f"1={path}", "schedule"), "no task, chore, architect 1"),
            ((f"1={empty}", "task", "1"), "is empty"),
            (("1=/no/such/file", "task", "1"), "cannot read /no/such/file"),
        )
        for (spec, *verb), message in cases:
            with self.subTest(spec=spec, verb=verb):
                rc, seen, _, err, _ = self._run("--kickoff", spec, *verb)
                self.assertEqual((rc, seen), (2, []))
                self.assertIn(message, err)

    def test_a_kickoff_given_twice_is_refused(self):
        path = self._kickoff_file("go")
        rc, seen, _, err, _ = self._run(
            "--kickoff", f"1={path}", "--kickoff", f"eng-1={path}", "chore", "1"
        )
        self.assertEqual((rc, seen), (2, []))
        self.assertIn("--kickoff 1 is given twice", err)

    def test_a_dry_run_names_the_kickoff_and_writes_nothing(self):
        path = self._kickoff_file("go")
        rc, seen, out, err, directory = self._run(
            "--dry-run", "--kickoff", f"5={path}", "chore", "anthropic", "5"
        )
        self.assertEqual((rc, seen, out), (0, [], "chore anthropic 5\n"))
        self.assertIn("5 would boot with its kick-off (3 bytes)", err)
        self.assertFalse(session_dispatch.kickoff_path(directory, "5").exists())

    def test_a_trailing_gate_flag_is_refused(self):
        for flag in ("--over-budget", "--class=free", "--kickoff=1=f"):
            with self.subTest(flag=flag):
                rc, seen, _, err, _ = self._run("task", "1", flag)
                self.assertEqual((rc, seen), (2, []))
                self.assertIn("must come BEFORE the verb", err)

    def test_no_reading_still_dispatches_and_says_why(self):
        with unittest.mock.patch.dict(os.environ, FLEET):
            rc, seen, _, err, _ = self._run("task", "1", readings=(NO_READING,))
        self.assertEqual((rc, seen), (0, [["task 1"]]))
        self.assertIn("no machine reading (not Darwin (Linux))", err)

    def test_a_stale_shell_total_yields_to_the_runtime_config_and_says_so(self):
        # The tab was launched at 12; the profile has since been raised to 20.
        config = "export DS_FLEET_TOTAL=20  # raised\nDS_FLEET_CPU_LOAD_MAX='16'\n"
        stale = {**FLEET, "DS_FLEET_TOTAL": "12"}
        with unittest.mock.patch.dict(os.environ, stale):
            rc, seen, _, err, _ = self._run(
                "task", "1", readings=(NO_READING,), config=config
            )
        self.assertEqual((rc, seen), (0, [["task 1"]]))
        self.assertEqual(self.probe.env["DS_FLEET_TOTAL"], "20")
        self.assertIn("DS_FLEET_TOTAL: this shell holds 12, the runtime config 20", err)
        self.assertIn("admitting under the total 20 alone", err)
        self.assertNotIn("DS_FLEET_CPU_LOAD_MAX:", err)

    def test_an_unreadable_runtime_config_falls_back_to_the_environment(self):
        stale = {**FLEET, "DS_FLEET_TOTAL": "12"}
        with unittest.mock.patch.dict(os.environ, stale):
            rc, _, _, err, _ = self._run(
                "task", "1", readings=(NO_READING,), config=None
            )
        self.assertEqual(rc, 0)
        self.assertEqual(self.probe.env["DS_FLEET_TOTAL"], "12")
        self.assertIn("unreadable; fleet knobs from the environment", err)
        self.assertIn("admitting under the total 12 alone", err)

    def test_a_total_hold_names_the_finished_sessions(self):
        refused = reading(slots=0, reasons=["total"], building=20)
        with unittest.mock.patch.object(
            session_dispatch, "finished_sessions", return_value=["914 (In Review)"]
        ):
            _, _, out, _, _ = self._run("task", "1", readings=(refused,))
        self.assertIn("finished (idle tab, issue handed off): 914 (In Review)", out)

    def test_the_wait_flag_routes_through_wait_for_room(self):
        seen = {}

        def fake_wait(slots, directory, *, minutes, over_budget=False):
            seen.update(minutes=minutes, verbs=[s.command for s in slots])
            return _gated(False)

        with unittest.mock.patch.object(session_dispatch, "wait_for_room", fake_wait):
            rc, opened, _, _, _ = self._run("--wait", "5", "task", "1")
        self.assertEqual(rc, 0)
        self.assertEqual(seen, {"minutes": 5.0, "verbs": ["task 1"]})
        self.assertEqual(opened, [["task 1"]])
        rc, opened, _, err, _ = self._run("--wait", "-1", "task", "1")
        self.assertEqual((rc, opened), (2, []))
        self.assertIn("non-negative", err)

    def test_a_trailing_wait_flag_is_refused(self):
        rc, seen, _, err, _ = self._run("task", "1", "--wait", "5")
        self.assertEqual((rc, seen), (2, []))
        self.assertIn("must come BEFORE the verb", err)


def _gated(held: bool, remedies=("any session closing",)):
    return session_dispatch.Gate(
        admitted=[] if held else [slot(["task", "1"])],
        held=[(slot(["task", "1"]), "20 clients of the total 20")] if held else [],
        remedies=list(remedies) if held else [],
        notes=[],
        overridden=[],
    )


class WaitForRoom(unittest.TestCase):
    def _wait(self, results, minutes=5):
        now = [0.0]
        calls = []

        def gater(_slots, _directory, over_budget=False):
            calls.append(now[0])
            return results[min(len(calls), len(results)) - 1]

        def sleep(seconds):
            now[0] += seconds

        err = io.StringIO()
        with redirect_stderr(err):
            got = session_dispatch.wait_for_room(
                [slot(["task", "1"])],
                Path("/s"),
                minutes=minutes,
                gater=gater,
                clock=lambda: now[0],
                sleep=sleep,
            )
        return got, calls, err.getvalue()

    def test_it_blocks_until_a_slot_frees_then_returns_the_admitting_gate(self):
        got, calls, err = self._wait([_gated(True), _gated(True), _gated(False)])
        self.assertEqual(got.held, [])
        self.assertEqual(calls, [0.0, 30.0, 60.0])
        self.assertIn("waiting up to 5 min for a slot (1 held)", err)

    def test_it_returns_the_held_gate_at_the_deadline(self):
        got, calls, _ = self._wait([_gated(True)], minutes=1)
        self.assertTrue(got.held)
        self.assertEqual(calls, [0.0, 30.0, 60.0])

    def test_an_unset_total_returns_at_once(self):
        unset = _gated(True, remedies=["the knob set in the runtime config"])
        got, calls, err = self._wait([unset])
        self.assertTrue(got.held)
        self.assertEqual((calls, err), ([0.0], ""))


class LiveBlockers(unittest.TestCase):
    def test_only_an_open_blocker_holds(self):
        seen = {}

        def post(_key, query, variables):
            seen.update(variables)
            self.assertIn("inverseRelations", query)
            edge = {"type": "blocks", "issue": {"identifier": "ENG-9"}}
            done = {
                "type": "blocks",
                "issue": {"identifier": "ENG-8", "state": {"type": "completed"}},
            }
            return {
                "i0": {"inverseRelations": {"nodes": [edge, done]}},
                "i1": {"inverseRelations": {"nodes": [done]}},
            }

        got, note = session_dispatch.open_blockers(
            ["2626", None, "2627", "2626"], api_key="k", post=post
        )
        self.assertEqual((got, note), ({"2626": ["ENG-9"]}, None))
        self.assertEqual(seen, {"i0": "ENG-2626", "i1": "ENG-2627"})

    def test_an_unread_check_admits_with_a_note(self):
        def post(*_args):
            raise session_dispatch.linear_issue.LinearIssueError("down")

        got, note = session_dispatch.open_blockers(["1"], api_key="k", post=post)
        self.assertEqual(got, {})
        self.assertIn("Linear unread: down", note)
        got, note = session_dispatch.open_blockers(["1"], api_key="")
        self.assertIn("no LINEAR_API_KEY", note)
        self.assertEqual(session_dispatch.open_blockers([None], api_key=""), ({}, None))

    # An issue whose first edge page overflowed: no blocker on it, more to read.
    _OVERFLOWED = {
        "id": "uuid-1",
        "identifier": "ENG-1",
        "inverseRelations": {"pageInfo": {"hasNextPage": True}, "nodes": []},
    }

    def test_the_read_is_bounded_and_paged(self):
        query = session_dispatch._blocker_query(1)
        # `id` is what the completion pages by: without it every overflow
        # raises and is admitted, failing open on the rows this read guards.
        self.assertIn("{ id relations(", query)
        first = session_dispatch.board_batch.NESTED_RELATIONS_FIRST
        for key in ("relations", "inverseRelations"):
            self.assertIn(f"{key}(first: {first}) {{ pageInfo {{ hasNextPage }}", query)

    def test_an_overflowed_page_is_read_to_the_end(self):
        later = {"type": "blocks", "issue": {"identifier": "ENG-9"}}
        rest = {
            "issue": {
                "inverseRelations": {
                    "pageInfo": {"hasNextPage": False},
                    "nodes": [later],
                }
            }
        }
        with unittest.mock.patch.object(
            session_dispatch.board_batch, "_post", return_value=rest
        ) as page:
            got, note = session_dispatch.open_blockers(
                ["1"], api_key="k", post=lambda *_a: {"i0": dict(self._OVERFLOWED)}
            )
        self.assertEqual((got, note), ({"1": ["ENG-9"]}, None))
        self.assertEqual(page.call_args.args[2]["id"], "uuid-1")

    def test_an_overflowed_forward_page_is_read_to_the_end(self):
        later = {"type": "blocked_by", "relatedIssue": {"identifier": "ENG-7"}}
        rest = {
            "issue": {
                "relations": {"pageInfo": {"hasNextPage": False}, "nodes": [later]}
            }
        }
        issue = {
            "id": "uuid-2",
            "relations": {"pageInfo": {"hasNextPage": True}, "nodes": []},
        }
        with unittest.mock.patch.object(
            session_dispatch.board_batch, "_post", return_value=rest
        ):
            got, note = session_dispatch.open_blockers(
                ["2"], api_key="k", post=lambda *_a: {"i0": issue}
            )
        self.assertEqual((got, note), ({"2": ["ENG-7"]}, None))

    def test_a_failed_completion_admits_with_a_note(self):
        err = session_dispatch.board_batch.BoardBatchError("rest down")
        with unittest.mock.patch.object(
            session_dispatch.board_batch, "_post", side_effect=err
        ):
            got, note = session_dispatch.open_blockers(
                ["1"], api_key="k", post=lambda *_a: {"i0": dict(self._OVERFLOWED)}
            )
        self.assertEqual(got, {})
        self.assertIn("Linear unread: rest down", note)

    def test_a_partial_read_is_refused_not_judged(self):
        # A read that skipped completion: blockers_of refuses rather than clears.
        with unittest.mock.patch.object(
            session_dispatch.board_batch,
            "_complete_relations",
            side_effect=lambda _k, issues: issues,
        ):
            got, note = session_dispatch.open_blockers(
                ["1"], api_key="k", post=lambda *_a: {"i0": dict(self._OVERFLOWED)}
            )
        self.assertEqual(got, {})
        self.assertIn("partial", note)

    def test_a_verb_with_no_issue_is_never_held(self):
        kept, held = session_dispatch.hold_blocked(
            [["plan"], ["task", "resume", "5"], ["task", "6"]],
            reader=lambda numbers: ({"6": ["ENG-1"]}, None),
        )
        self.assertEqual(kept, [["plan"], ["task", "resume", "5"]])
        self.assertEqual(held, ["held  task 6: blocked by ENG-1"])


class Finished(unittest.TestCase):
    def test_only_idle_issue_keyed_tabs_are_read(self):
        names = ["✳ 914", "◐ 915", "916", "⠂ 917", "schedule-24", "✳ claude 2.1.5"]
        self.assertEqual(session_dispatch.idle_tags(names), ["914", "916"])

    def test_a_handed_off_issue_is_finished_and_in_progress_is_not(self):
        seen = {}

        def post(_key, _query, variables):
            seen.update(variables)
            return {
                "i0": {"state": {"name": "In Review"}},
                "i1": {"state": {"name": "In Progress"}},
                "i2": {"state": {"name": "Done"}},
            }

        got = session_dispatch.finished_sessions(
            ["✳ 914", "✳ 915", "916"], api_key="k", post=post
        )
        self.assertEqual(got, ["914 (In Review)", "916 (Done)"])
        self.assertEqual(seen, {"i0": "ENG-914", "i1": "ENG-915", "i2": "ENG-916"})

    def test_a_failed_lookup_names_nothing(self):
        def post(*_args):
            raise session_dispatch.linear_issue.LinearIssueError("down")

        self.assertEqual(
            session_dispatch.finished_sessions(["✳ 914"], api_key="k", post=post), []
        )
        self.assertEqual(session_dispatch.finished_sessions(["✳ 914"], api_key=""), [])
        malformed = session_dispatch.finished_sessions(
            ["✳ 914"], api_key="k", post=lambda *_args: None
        )
        self.assertEqual(malformed, [])


class RuntimeConfig(unittest.TestCase):
    def _read(self, text):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "zshrc"
            path.write_text(text)
            return session_dispatch.read_runtime_config(path)

    def test_literal_assignments_parse_and_the_last_wins(self):
        got = self._read(
            "DS_FLEET_TOTAL=8\n"
            'export DS_FLEET_TOTAL="16"\n'
            "typeset -x DS_FLEET_RESERVE_GB=6 # comment\n"
            "# DS_FLEET_BUILD_WAIT_S=99\n"
            "NOT_OURS=1\n"
        )
        self.assertEqual(got, {"DS_FLEET_TOTAL": "16", "DS_FLEET_RESERVE_GB": "6"})

    def test_an_expansion_is_not_a_literal(self):
        got = self._read('DS_FLEET_TOTAL=$(nproc)\nDS_FLEET_CPU_LOAD_MAX="$X"\n')
        self.assertEqual(got, {})

    def test_an_indented_assignment_in_a_body_is_left_to_the_environment(self):
        # A line scan cannot evaluate a branch or a function, so the textually
        # last assignment would win on every host or call; it is not read.
        got = self._read(
            "DS_FLEET_TOTAL=16\n"
            "if [[ $HOST == mini ]]; then\n"
            "  export DS_FLEET_TOTAL=8\n"
            "fi\n"
            "ds_low() {\n"
            "  export DS_FLEET_TOTAL=4\n"
            "}\n"
        )
        self.assertEqual(got, {"DS_FLEET_TOTAL": "16"})

    def test_only_the_first_command_is_read_and_unset_clears(self):
        got = self._read(
            "DS_FLEET_TOTAL=20; echo hi\n"
            "export DS_FLEET_CPU_LOAD_MAX=8 DS_FLEET_RESERVE_GB=6\n"
            "DS_FLEET_BUILD_WAIT_S=30 some_command\n"
            "unset DS_FLEET_RESERVE_GB\n"
        )
        self.assertEqual(got, {"DS_FLEET_TOTAL": "20", "DS_FLEET_CPU_LOAD_MAX": "8"})

    def test_a_missing_file_is_unreadable(self):
        self.assertIsNone(session_dispatch.read_runtime_config(Path("/nonexistent/z")))

    def test_a_knob_the_config_leaves_unset_keeps_the_environment_s(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "zshrc"
            path.write_text("DS_FLEET_TOTAL=16\n")
            env, notes = session_dispatch.fleet_env(
                {"DS_FLEET_TOTAL": "16", "DS_FLEET_BUILD_WAIT_S": "30"}, path
            )
        self.assertEqual(env["DS_FLEET_BUILD_WAIT_S"], "30")
        self.assertEqual(notes, [])


if __name__ == "__main__":
    unittest.main()
