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
import threading
import time
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import iterm_api
import machine_load
import secrets_handoff
import session_dispatch
import verb_check
from tests import dev_config_fixture, issue_grammar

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


#: The required knobs, as the operator's dev config sets them.
FLEET = {"fleet.total": 16, "fleet.cpu_load_max": 16}


NO_READING = {"status": "no-reading", "exit": 3, "error": "not Darwin (Linux)"}


#: The role each fixture issue's title token names; any other number is a
#: task. Read through the patched title guard below, so no test reaches
#: Linear or the real marker directory.
ROLES = {
    **dict.fromkeys(("9", "11", "56", "1572", "2230"), "architect"),
    **dict.fromkeys(("4", "5", "6", "7", "34", "1843", "2240", "2241"), "chore"),
}


def fake_resolve(number):
    return (ROLES.get(number, "task"), "bedrock")


#: The real guard, taken before `setUpModule` swaps in `fake_resolve`.
REAL_RESOLVE = verb_check.resolve


#: The real marker reader, kept before `setUpModule` stubs it out.
REAL_RECORDED_ROLE = session_dispatch.recorded_role


def setUpModule():
    for target, name, value in (
        (verb_check, "resolve", fake_resolve),
        (session_dispatch, "recorded_role", lambda _directory, _number: None),
    ):
        patcher = unittest.mock.patch.object(target, name, value)
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)
    # No hand-off unless a case asks for one (`test_secrets_handoff`): a
    # session running this suite holds real keys, and a pipe nobody reads
    # would wait out its bound in every dispatch case. The off switch is the
    # lever. The run fixture sets no architects' cap, so no case reads the
    # real process table unless it sets one.
    patcher = unittest.mock.patch.object(secrets_handoff, "switched_off", lambda: True)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


class Readings:
    """A stub probe handing out readings in order, the last one repeating."""

    def __init__(self, *readings):
        self.readings = list(readings)
        self.calls = 0

    def __call__(self, _slots, _directory):
        self.calls += 1
        return self.readings[min(self.calls, len(self.readings)) - 1]


def stub_gate(case, *readings, bodies=None, blockers=None):
    """Patch the probe, the state directory, the body fetch and the live
    blocker read (`blockers` its `{number: [ids]}`) for `run`. The knobs are
    the case's dev config fixture, else the run's."""
    probe = Readings(*(readings or (reading(),)))
    scratch = tempfile.TemporaryDirectory()
    case.addCleanup(scratch.cleanup)
    directory = Path(scratch.name)
    bodies = bodies or {}
    for name, value in (
        ("STAGGER_S", 0),
        ("probe", probe),
        ("state_dir", lambda: directory),
        ("fetch_body", lambda number: bodies.get(number, "")),
        ("open_blockers", lambda _numbers: (dict(blockers or {}), None)),
    ):
        original = getattr(session_dispatch, name)
        setattr(session_dispatch, name, value)
        case.addCleanup(setattr, session_dispatch, name, original)
    return probe, directory


class Grammar(unittest.TestCase):
    def test_issue_follows_the_shared_grammar_table(self):
        """The dispatcher's column of the table the shell's test reads too."""
        for case in issue_grammar.CASES:
            argv = ["issue", *case.words]
            servers = list(issue_grammar.SERVERS)
            with self.subTest(words=case.words):
                if case.dispatch:
                    self.assertEqual(session_dispatch.validate(argv, servers), argv)
                else:
                    with self.assertRaises(ValueError):
                        session_dispatch.validate(argv, servers)

    def test_the_daily_verbs_take_the_same_trailing_words(self):
        servers = ["aws-docs", "linear"]
        for argv in (
            ["schedule", "+linear"],
            ["schedule", "bedrock", "+linear", "-aws-docs"],
            ["curate", "anthropic", "+aws-docs"],
            ["audit", "+aws-docs"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(session_dispatch.validate(argv, servers), argv)
        for argv in (
            ["schedule", "+nope"],
            ["curate", "+aws.docs"],
            ["audit", "+linear", "bedrock"],
            ["fleet", "+linear"],
            ["fleet", "go", "+linear"],
        ):
            with self.subTest(argv=argv):
                with self.assertRaises(ValueError):
                    session_dispatch.validate(argv, servers)

    def test_dev_and_a_role_default_removal_refuse(self):
        servers = ["aws-docs", "linear"]
        with self.assertRaises(ValueError):
            session_dispatch.validate(["dev", "+linear"], servers)
        with unittest.mock.patch.object(
            session_dispatch.mcp_server_set, "role_default", return_value=["linear"]
        ):
            for argv in (["issue", "1", "-linear"], ["schedule", "-linear"]):
                with self.subTest(argv=argv):
                    with self.assertRaises(ValueError) as caught:
                        session_dispatch.validate(argv, servers)
                    self.assertIn("default set", str(caught.exception))
            self.assertEqual(
                session_dispatch.validate(["issue", "1", "-aws-docs"], servers),
                ["issue", "1", "-aws-docs"],
            )

    def test_an_unknown_server_refusal_lists_the_configured_names(self):
        with self.assertRaises(ValueError) as caught:
            session_dispatch.validate(["issue", "1", "+nope"], ["linear", "aws-docs"])
        self.assertIn("no configured MCP server named nope", str(caught.exception))
        self.assertIn("configured: aws-docs linear", str(caught.exception))

    def test_a_server_word_is_not_the_batch_separator(self):
        groups = session_dispatch.split_verbs(
            ["issue", "1", "+linear", "+", "schedule"]
        )
        self.assertEqual(groups, [["issue", "1", "+linear"], ["schedule"]])

    def test_a_kickoff_keys_on_the_number_before_the_server_words(self):
        self.assertEqual(
            session_dispatch.kickoff_number(["issue", "1234", "+linear"]), "1234"
        )

    def test_no_issue_form_is_dispatch_only(self):
        """A form typed into a tab the shell would refuse opens onto an error."""
        for case in issue_grammar.CASES:
            with self.subTest(words=case.words):
                self.assertTrue(case.shell or not case.dispatch)

    def test_the_removed_verbs_are_unknown(self):
        """`task`, `chore` and `architect` are gone from the shell with no
        alias, as `explore` before them: a dispatch typing one would only open
        a tab onto zsh's `command not found`."""
        for argv in (
            ["task", "1234"],
            ["task", "resume"],
            ["chore", "bedrock", "1843"],
            ["architect", "1572"],
            ["explore", "1196"],
        ):
            with self.subTest(argv=argv):
                with self.assertRaises(ValueError) as caught:
                    session_dispatch.validate(argv)
                self.assertIn("unknown verb", str(caught.exception))
                self.assertIn("issue", str(caught.exception))

    def test_schedule_takes_the_pinch_override_and_nothing_else(self):
        self.assertEqual(session_dispatch.validate(["schedule"]), ["schedule"])
        self.assertEqual(
            session_dispatch.validate(["schedule", "bedrock"]), ["schedule", "bedrock"]
        )
        for argv in (["schedule", "local"], ["schedule", "extra"]):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                session_dispatch.validate(argv)

    def test_dev_validates_beside_schedule(self):
        self.assertEqual(session_dispatch.validate(["dev"]), ["dev"])
        self.assertEqual(
            session_dispatch.validate(["dev", "anthropic"]), ["dev", "anthropic"]
        )
        for argv in (["dev", "1234"], ["dev", "bedrock", "extra"]):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                session_dispatch.validate(argv)
        self.assertEqual(session_dispatch.handoff_key(["dev"]), "dev")
        self.assertEqual(session_dispatch.VERB_CLASS["dev"], session_dispatch.FREE)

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

    def test_audit_validates_as_a_free_daily_role(self):
        self.assertEqual(session_dispatch.validate(["audit"]), ["audit"])
        self.assertEqual(
            session_dispatch.validate(["audit", "anthropic"]),
            ["audit", "anthropic"],
        )
        with self.assertRaises(ValueError):
            session_dispatch.validate(["audit", "1234"])
        self.assertEqual(
            session_dispatch.classify(["audit"]).cls, session_dispatch.FREE
        )

    def test_the_retired_housekeeping_verb_is_unknown(self):
        with self.assertRaises(ValueError):
            session_dispatch.validate(["housekeeping"])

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
            ["issue", "1234; echo pwned"],
            ["issue", "$(whoami)"],
            ["issue", "a`id`"],
            ["issue", "x && echo pwned"],
            ["issue", "1|sh"],
            ["issue", "../../etc/passwd"],
        ):
            with self.subTest(argv=hostile):
                with self.assertRaises(ValueError):
                    session_dispatch.validate(hostile)


class CommandLine(unittest.TestCase):
    def test_plain_words_are_not_mangled(self):
        self.assertEqual(
            session_dispatch.command_line(["issue", "1234"]),
            "issue 1234",
        )

    def test_quoting_is_a_property_of_the_function(self):
        # `validate` already rules these inputs out; the quoting is asserted
        # anyway because a future caller composing words itself must not be able
        # to emit an unquoted metacharacter.
        self.assertEqual(session_dispatch.command_line(["issue", "a b"]), "issue 'a b'")
        self.assertEqual(
            session_dispatch.command_line(["issue", "a; echo pwned"]),
            "issue 'a; echo pwned'",
        )


class DryRun(unittest.TestCase):
    def test_dry_run_prints_the_line_and_touches_nothing(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = session_dispatch.run(["--dry-run", "issue", "1234"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "issue 1234")

    def test_dry_run_prints_one_line_per_verb(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = session_dispatch.run(
                ["--dry-run", "issue", "1234", "+", "schedule", "+", "fleet", "go"]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(
            out.getvalue().splitlines(), ["issue 1234", "schedule", "fleet go"]
        )

    def test_a_bad_verb_exits_two_before_any_dispatch(self):
        err = io.StringIO()
        with redirect_stderr(err):
            rc = session_dispatch.run(["--dry-run", "issue", "not-a-tag"])
        self.assertEqual(rc, 2)
        self.assertIn("eng-### tag", err.getvalue())


class SplitVerbs(unittest.TestCase):
    def test_one_verb_needs_no_separator(self):
        self.assertEqual(
            session_dispatch.split_verbs(["issue", "1234"]), [["issue", "1234"]]
        )

    def test_several_verbs_split_on_the_separator(self):
        self.assertEqual(
            session_dispatch.split_verbs(
                ["issue", "1234", "+", "schedule", "+", "fleet"]
            ),
            [["issue", "1234"], ["schedule"], ["fleet"]],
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
            session_dispatch.validate(["issue", session_dispatch.VERB_SEPARATOR])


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
        """Replace `open_tabs`, recording its argument. `result` is an
        exception to raise, or the ttys the staggered launches get, one per
        call in order."""
        seen = []
        self.roles = []

        def fake(commands, roles=None):
            seen.append(list(commands))
            self.roles.append(roles)
            if isinstance(result, Exception):
                raise result
            return [result[len(seen) - 1]]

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
            rc = session_dispatch.run(["issue", "1194"])

        self.assertEqual(rc, 0)
        self.assertEqual(seen, [["issue 1194"]])
        text = out.getvalue()
        # A task boots with the standing lines even with no --kickoff.
        self.assertIn("issue 1194 (task) +kick-off -> /dev/ttys005", text)
        # The roll-call is the independent confirmation: the tty above comes
        # from the call that created the tab, so it cannot disprove its own
        # success, whereas a fresh listing can.
        self.assertIn("eng-1194", text)

    def test_a_batch_opens_one_tab_per_reading_in_order(self):
        # Staggered: one launch, a fresh reading, then the next — never a
        # whole batch on one reading.
        seen = self._stub_tabs(["/dev/a", "/dev/b", "/dev/c"])
        self._stub_names([])

        out = io.StringIO()
        with redirect_stdout(out):
            rc = session_dispatch.run(
                ["issue", "1234", "+", "schedule", "+", "issue", "56"]
            )

        self.assertEqual(rc, 0)
        self.assertEqual(seen, [["issue 1234"], ["schedule"], ["issue 56"]])
        text = out.getvalue()
        self.assertIn("issue 1234 (task) +kick-off -> /dev/a", text)
        self.assertIn("schedule (free) -> /dev/b", text)
        self.assertIn("issue 56 (architect, free) -> /dev/c", text)
        # Only the daily-role verb's tab carries a role; it alone is placed as one.
        self.assertEqual(self.roles, [[None], ["schedule"], [None]])

    def test_a_curate_tab_is_placed_as_a_daily_role_beside_the_scheduler(self):
        self._stub_tabs(["/dev/a", "/dev/b"])
        self._stub_names([])
        with redirect_stdout(io.StringIO()):
            rc = session_dispatch.run(["curate", "+", "audit"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.roles, [["curate"], ["audit"]])

    def test_one_bad_verb_in_a_batch_dispatches_nothing(self):
        # A partial batch is the bad outcome: the caller cannot tell which tabs
        # it got, and re-running to fix the typo would double the ones that
        # worked.
        seen = self._stub_tabs(["/dev/a"])
        err = io.StringIO()
        with redirect_stderr(err):
            rc = session_dispatch.run(["schedule", "+", "issue", "not-a-tag"])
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
            rc = session_dispatch.run(["issue", "resume", "+", "issue", "34"])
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
            rc = session_dispatch.run(["issue", "12", "+", "schedule"])
        self.assertEqual(rc, 0)
        # A tab with no tty cannot be marked, and is never handed to the script.
        self.assertEqual(self.marked, ["/dev/a"])
        self.assertIn("could not mark green: issue 12, schedule", err.getvalue())


class BlockedDispatch(unittest.TestCase):
    def setUp(self):
        stub_gate(self)

    def _fail_with(self, message, ttys=None, untyped=None, after=0):
        """Fail the staggered launch past the first `after`, which open."""
        calls = []

        def boom(_commands, roles=None):
            calls.append(1)
            if len(calls) <= after:
                return [f"/dev/ok{len(calls)}"]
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
            rc = session_dispatch.run(["issue", "1234"])
        text = err.getvalue()
        self.assertEqual(rc, 1)
        self.assertIn("iTerm2 is not running", text)
        self.assertIn("run this by hand", text)
        self.assertIn("issue 1234", text)

    def test_the_printed_verb_is_the_full_line(self):
        # A dispatch that falls back hands over the verb as dispatched, so the
        # operator types the same `issue <n>` the tab would have, and the
        # token, not a typed word, still names the substrate.
        self._fail_with("nope")
        err = io.StringIO()
        with redirect_stderr(err):
            session_dispatch.run(["issue", "1234"])
        self.assertIn("issue 1234", err.getvalue())

    def test_a_blocked_batch_names_every_verb_not_just_the_first(self):
        # Naming only the head of the batch would silently drop the rest: the
        # failing verb and the in-process ones are hand-runs, and the verbs
        # never gated are named for a re-dispatch.
        self._fail_with("nope")
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            rc = session_dispatch.run(
                ["schedule", "+", "issue", "1234", "+", "fleet", "go"]
            )
        text = err.getvalue()
        self.assertEqual(rc, 1)
        hand_run, not_admitted = text.split("run these by hand")[1].split(
            "not yet admitted"
        )
        for command in ("schedule", "fleet go"):
            self.assertIn(command, hand_run)
        self.assertIn("issue 1234", not_admitted)

    def test_a_failure_part_way_through_does_not_offer_sent_verbs_for_rerun(self):
        """The double-type this exists to prevent.

        A driver failure after k tabs were opened and typed left those k running,
        and naming the whole batch told the operator to type a second copy of
        each into a new tab. Only the verb that was never sent may appear under
        "run these by hand".
        """
        self._fail_with("driver broke", after=1)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = session_dispatch.run(
                ["schedule", "+", "issue", "1234", "+", "fleet", "go"]
            )
        text = err.getvalue()
        self.assertEqual(rc, 1)

        # The already-typed verb was printed as it opened, and is reported as
        # sent, NOT as a hand-run.
        self.assertIn("schedule (free) -> /dev/ok1", out.getvalue())
        self.assertIn("1 tab(s) were already opened", text)
        hand_run = text.split("run these by hand")[1]
        # Anchored on the whole listing line, not the bare word: a substring
        # test for "schedule" silently stops testing anything the moment this block
        # gains a word that contains it ("scheduler").
        self.assertNotIn("\n  schedule\n", hand_run)
        for command in ("issue 1234", "fleet go"):
            self.assertIn(command, hand_run)

    def test_a_tab_that_could_not_be_typed_into_is_offered_for_rerun(self):
        """The silent DROP, which is the opposite failure to the double-type.

        The driver records a position for a tab it created but could not reach a
        session in, so that command never ran. Reading the partial's length as
        the dispatch count reported it as already done and it was never offered
        for a hand-run at all — for `fleet_resume`, an issue that silently never
        got an agent.
        """
        self._fail_with("driver broke", ttys=["/dev/a"], untyped=[0], after=1)
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            rc = session_dispatch.run(["schedule", "+", "issue", "1234"])
        text = err.getvalue()
        self.assertEqual(rc, 1)
        # Only `schedule` really ran, so only it is in the do-not-re-run block.
        self.assertIn("1 tab(s) were already opened", text)
        self.assertIn("run this by hand instead:\n\n  issue 1234\n", text)

    def test_a_tab_typed_before_the_driver_failed_counts_as_sent(self):
        self._fail_with("driver broke", ttys=["/dev/a"], untyped=[])
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            rc = session_dispatch.run(["issue", "1234"])
        text = err.getvalue()
        self.assertEqual(rc, 1)
        self.assertIn("1 tab(s) were already opened", text)
        self.assertNotIn("by hand", text)

    def test_a_failure_that_opened_nothing_still_offers_every_verb(self):
        # The exemption must not swallow the common case: an iTerm that was never
        # reachable dispatched nothing, so no verb is reported as sent.
        self._fail_with("iTerm2 is not running")
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            rc = session_dispatch.run(["schedule", "+", "issue", "1234"])
        text = err.getvalue()
        self.assertEqual(rc, 1)
        self.assertNotIn("already opened", text)
        self.assertIn("run this by hand instead:\n\n  schedule\n", text)
        self.assertIn("not yet admitted, dispatch again", text)
        self.assertIn("issue 1234", text.split("not yet admitted")[1])


def slot(words, **bodies):
    return session_dispatch.classify(words, fetch=lambda n: bodies.get(f"b{n}"))


class VerbClass(unittest.TestCase):
    def test_an_architect_and_the_free_verbs_are_free_and_a_task_builds(self):
        for words in (
            ["issue", "11"],
            ["schedule"],
            ["fleet", "go"],
        ):
            with self.subTest(words=words):
                self.assertEqual(slot(words).cls, session_dispatch.FREE)
                self.assertTrue(slot(words).shown.endswith("free)"))
        task = slot(["issue", "12"])
        self.assertEqual((task.cls, task.shown), ("building", "issue 12 (task)"))

    def test_a_verb_the_table_does_not_name_builds(self):
        # Errs toward refusing: a new verb is building until the table says so.
        unknown = session_dispatch.classify(["deploy"], fetch=lambda n: "")
        self.assertEqual(unknown.cls, session_dispatch.BUILDING)

    def test_a_chore_naming_a_build_command_in_code_builds(self):
        chore = slot(["issue", "2241"], b2241="Run `make demo` and check it.")
        self.assertEqual(chore.cls, "building")
        self.assertEqual(chore.shown, "issue 2241 (chore, builds: make demo)")
        fenced = slot(["issue", "7"], b7="Then:\n\n```sh\ncargo nextest run\n```\n")
        self.assertEqual(fenced.label, "(chore, builds: cargo nextest)")

    def test_a_chore_with_only_prose_and_tools_is_free(self):
        body = (
            "Make sure the doc says so; anchor on the heading. Run "
            "`python3 .claude/tools/make_x.py` and query `anchor-v2`."
        )
        chore = slot(["issue", "eng-2240"], b2240=body)
        self.assertEqual(
            (chore.cls, chore.shown), ("free", "issue eng-2240 (chore, free)")
        )
        self.assertEqual(chore.record, "2240")

    def test_a_localnet_anywhere_builds(self):
        self.assertEqual(
            slot(["issue", "7"], b7="Bring up the Localnet.").cls, "building"
        )

    def test_an_unreadable_body_builds(self):
        chore = slot(["issue", "34"])
        self.assertEqual(chore.shown, "issue 34 (chore, builds: body unreadable)")

    def test_the_override_skips_the_fetch(self):
        def boom(_n):
            raise AssertionError("fetched despite --class")

        free = session_dispatch.classify(["issue", "4"], "free", fetch=boom)
        self.assertEqual(free.shown, "issue 4 (chore, free, --class)")
        built = session_dispatch.classify(["issue", "4"], "building", fetch=boom)
        self.assertEqual(built.shown, "issue 4 (chore, builds: --class)")

    def test_a_shell_without_the_key_reads_as_unreadable(self):
        with unittest.mock.patch.dict("os.environ", {"DROPSET_LINEAR_API_KEY": ""}):
            self.assertIsNone(session_dispatch.fetch_body("1"))

    def test_a_failed_fetch_reads_as_unreadable(self):
        with (
            unittest.mock.patch.dict("os.environ", {"DROPSET_LINEAR_API_KEY": "k"}),
            unittest.mock.patch.object(
                session_dispatch.linear_issue,
                "fetch_issue_body",
                side_effect=session_dispatch.linear_issue.LinearIssueError("no issue"),
            ),
        ):
            self.assertIsNone(session_dispatch.fetch_body("1"))

    def test_compose_and_tilde_fences_build(self):
        self.assertEqual(
            slot(["issue", "5"], b5="`docker-compose up`").label,
            "(chore, builds: docker-compose up)",
        )
        tilde = slot(["issue", "6"], b6="~~~\nanchor build\n~~~\n")
        self.assertEqual(tilde.label, "(chore, builds: anchor build)")


class LiveCurator(unittest.TestCase):
    def skip(self, groups, names):
        return session_dispatch.skip_live_curator(groups, "23", lambda: names)

    def test_a_live_curator_drops_the_curate_verb_alone(self):
        groups = [["curate"], ["audit"]]
        kept, notes = self.skip(groups, ["audit-23", "curate-23"])
        self.assertEqual(kept, [["audit"]])
        self.assertEqual(len(notes), 1)
        self.assertIn("curate-23 is already open", notes[0])

    def test_no_curator_keeps_every_verb(self):
        groups = [["curate"], ["audit"]]
        self.assertEqual(self.skip(groups, ["audit-23"]), (groups, []))

    def test_another_days_curator_is_not_this_ones(self):
        groups = [["curate"]]
        self.assertEqual(self.skip(groups, ["curate-2", "curate-230"]), (groups, []))

    def test_an_unreadable_session_list_drops_nothing(self):
        def down():
            raise iterm_api.ItermUnavailable("no iTerm")

        groups = [["curate"]]
        self.assertEqual(
            session_dispatch.skip_live_curator(groups, "23", down), (groups, [])
        )

    def test_a_suffixed_name_is_the_same_curator(self):
        groups = [["curate"]]
        kept, notes = self.skip(groups, ["curate-23 (base)"])
        self.assertEqual((kept, len(notes)), ([], 1))

    def test_a_title_with_a_leading_status_glyph_is_the_same_curator(self):
        for title in ("✳ curate-23", "◐ curate-23", "⠋ curate-23 (base)"):
            kept, notes = self.skip([["curate"]], [title])
            self.assertEqual((kept, len(notes)), ([], 1), title)
        self.assertEqual(self.skip([["curate"]], ["✳ curate-2"])[1], [])

    def test_a_dispatch_of_a_lone_curate_opens_no_tab_when_one_is_live(self):
        stub_gate(self)
        day = time.strftime("%-d")
        opened = []
        patches = (
            unittest.mock.patch.object(
                iterm_api, "session_names", return_value=[f"curate-{day}"]
            ),
            unittest.mock.patch.object(
                iterm_api, "open_tabs", side_effect=lambda *a, **k: opened.append(a)
            ),
        )
        out = io.StringIO()
        with patches[0], patches[1], redirect_stdout(out):
            rc = session_dispatch.run(["curate"])
        self.assertEqual((rc, opened), (0, []))
        self.assertIn(f"present curate: curate-{day} is already open", out.getvalue())

    def test_a_batch_with_no_curate_never_lists_sessions(self):
        def boom():
            raise AssertionError("listed sessions")

        groups = [["audit"]]
        self.assertEqual(
            session_dispatch.skip_live_curator(groups, "23", boom), (groups, [])
        )


class Records(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)

    def test_a_chore_class_round_trips_and_others_write_nothing(self):
        slots = [slot(["issue", "5"], b5="prose"), slot(["issue", "8"])]
        session_dispatch.write_records(slots, self.dir)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["5.class"])
        self.assertEqual(session_dispatch.recorded_class(self.dir, "5"), "free")

    def test_a_live_stamped_record_of_the_same_class_keeps_its_pid(self):
        (self.dir / "5.class").write_text("free 4242\n")
        (self.dir / "6.class").write_text("free 4343\n")
        session_dispatch.write_records(
            [slot(["issue", "5"], b5="prose"), slot(["issue", "6"], b6="`make demo`")],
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


class IssueRole(unittest.TestCase):
    """An `issue <n>` is classed by the role its launch will take."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)

    def test_a_recorded_marker_names_the_role_by_its_tier(self):
        (self.dir / "5").write_text("bedrock\n")
        (self.dir / "6").write_text("anthropic\n")
        (self.dir / "6.tier").write_text("advisor\n")
        (self.dir / "eng-7").write_text("bedrock\n")
        (self.dir / "eng-7.tier").write_text("helper\n")
        for number, role in (("5", "task"), ("6", "architect"), ("7", "chore")):
            with self.subTest(number=number):
                self.assertEqual(REAL_RECORDED_ROLE(self.dir, number), role)
        self.assertIsNone(REAL_RECORDED_ROLE(self.dir, "8"))

    def test_a_reopen_reads_no_title(self):
        # Linear unreachable must never block a reopen.
        def boom(_number):
            raise AssertionError("a recorded launch reached the title guard")

        with unittest.mock.patch.object(
            session_dispatch, "recorded_role", lambda _d, _n: "architect"
        ):
            self.assertEqual(
                session_dispatch.issue_role("5", self.dir, boom), "architect"
            )

    def test_a_new_launch_takes_the_token_s_role(self):
        self.assertEqual(
            session_dispatch.issue_role("5", self.dir, lambda _n: ("chore", "bedrock")),
            "chore",
        )

    def test_a_refused_title_raises_naming_the_issue(self):
        def refuse(_number):
            raise verb_check.VerbCheckError("title not read (timed out)")

        with self.assertRaises(verb_check.VerbCheckError) as caught:
            session_dispatch.issue_role("12", self.dir, refuse)
        self.assertEqual(str(caught.exception), "ENG-12: title not read (timed out)")

    def test_a_discussion_title_refuses_through_the_launcher_s_guard(self):
        # The real guard, its title read faked: a discussion in Todo with a
        # launch token beside the mark is still no launch.
        def resolve(number):
            return REAL_RESOLVE(
                number, lambda _key, _ident: "[Task/Bedrock] [Discussion] today"
            )

        with (
            unittest.mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}),
            self.assertRaises(verb_check.VerbCheckError) as caught,
        ):
            session_dispatch.issue_role("14", self.dir, resolve)
        self.assertEqual(
            str(caught.exception),
            "ENG-14: a discussion has no agent; reply on the issue",
        )

    def test_the_picker_is_building_and_names_no_issue(self):
        picker = slot(["issue", "resume"])
        self.assertEqual(
            (picker.cls, picker.shown, picker.issue), ("building", "issue resume", None)
        )

    def test_a_refused_title_dispatches_nothing(self):
        stub_gate(self)
        opened = []
        original = iterm_api.open_tabs
        iterm_api.open_tabs = lambda commands, roles=None: opened.append(commands)
        self.addCleanup(setattr, iterm_api, "open_tabs", original)

        def resolve(number):
            if number == "13":
                raise verb_check.VerbCheckError("the title carries no issue token")
            return ("task", "bedrock")

        err = io.StringIO()
        with (
            unittest.mock.patch.object(verb_check, "resolve", resolve),
            redirect_stdout(io.StringIO()),
            redirect_stderr(err),
        ):
            rc = session_dispatch.run(["issue", "12", "+", "issue", "13"])
        self.assertEqual((rc, opened), (2, []))
        self.assertIn(
            "refusing the batch — ENG-13: the title carries no", err.getvalue()
        )


def gate(slots, *readings, over_budget=False, config=None):
    """The gate over stub readings, the dev config holding `config` (FLEET
    when `None`)."""
    probe = Readings(*readings)
    with dev_config_fixture.applied(FLEET if config is None else config):
        result = session_dispatch.gate(
            slots, Path("/nonexistent"), over_budget=over_budget, reader=probe
        )
    return result, probe


def names(slots):
    return [s.command for s in slots]


BATCH = [
    ["issue", "2163"],
    ["issue", "2230"],
    ["issue", "2240"],
    ["issue", "2160"],
    ["issue", "2241"],
]


def batch():
    return [slot(words, b2240="prose", b2241="`make demo`") for words in BATCH]


class Admission(unittest.TestCase):
    def test_a_slot_admits_the_first_builder_and_free_verbs_regardless(self):
        result, _ = gate(batch(), reading(slots=1, waiting=1, longest=30))
        self.assertEqual(
            names(result.admitted), ["issue 2163", "issue 2230", "issue 2240"]
        )
        self.assertEqual(
            session_dispatch.held_lines(result),
            [
                "held  issue 2160 (task): the reading admits 1 more building session(s) "
                "(builds are waiting on the pool lock)",
                "held  issue 2241 (chore, builds: make demo): same",
                "would free a slot: any builder closing",
            ],
        )

    def test_a_wait_refusal_is_re_probed_once_and_stands(self):
        refused = reading(slots=0, reasons=["wait"], longest=465, waiting=2)
        result, probe = gate(batch(), refused)
        self.assertEqual(probe.calls, 2)
        self.assertEqual(names(result.admitted), ["issue 2230", "issue 2240"])
        lines = session_dispatch.held_lines(result)
        self.assertEqual(
            lines[0],
            "held  issue 2163 (task): longest build wait 7m45s on the pool lock (limit 2m00s)",
        )
        self.assertEqual(
            lines[1:3],
            [
                "held  issue 2160 (task): same",
                "held  issue 2241 (chore, builds: make demo): same",
            ],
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
        self.assertEqual(names(result.admitted), ["issue 2230", "issue 2240"])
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
        self.assertEqual(names(result.admitted), ["issue 2163", "issue 2230"])
        self.assertEqual(
            session_dispatch.held_lines(result),
            [
                "held  issue 2240 (chore, free): 2 clients of the total 4",
                "held  issue 2160 (task): same",
                "held  issue 2241 (chore, builds: make demo): same",
                "would free a slot: any session closing",
            ],
        )
        self.assertEqual(
            result.clients,
            "clients 4 of 4 (builders 3, free 1, architects 1 of 4, tasks 1 of 16)",
        )

    def test_machine_checks_hold_free_verbs_too(self):
        red = reading(
            slots=0,
            reasons=["pressure"],
            free_slots=0,
            free_reasons=["pressure"],
        )
        result, _ = gate([slot(["schedule"])], red)
        self.assertEqual(result.admitted, [])
        self.assertEqual(
            session_dispatch.held_lines(result),
            [
                "held  schedule (free): kernel pressure warn",
                "would free a slot: kernel pressure back to normal",
            ],
        )

    def test_a_batch_held_on_load_admits_its_free_slots(self):
        # The probe refuses only the building class on load.
        loaded = reading(slots=0, reasons=["load"])
        result, probe = gate(batch(), loaded)
        self.assertEqual(probe.calls, 1)
        self.assertEqual(names(result.admitted), ["issue 2230", "issue 2240"])
        self.assertEqual(
            session_dispatch.held_lines(result),
            [
                "held  issue 2163 (task): load 30.0 (limit 16)",
                "held  issue 2160 (task): same",
                "held  issue 2241 (chore, builds: make demo): same",
                "would free a slot: load falling under 16; any builder closing",
            ],
        )

    def test_a_builder_the_total_holds_is_held_on_the_total(self):
        # No build waits, so the building slots equal the room: the third
        # builder is out of total, not out of building slots.
        builders = [slot(["issue", n]) for n in ("1", "2", "3")]
        result, _ = gate(builders, reading(slots=2, total=4, building=2))
        self.assertEqual(names(result.admitted), ["issue 1", "issue 2"])
        self.assertEqual(
            session_dispatch.held_lines(result),
            [
                "held  issue 3 (task): 2 clients of the total 4",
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
            "over budget, admitted anyway: issue 2163 (task): longest build wait 7m45s",
            lines[0],
        )
        self.assertEqual(len(lines), 3)

    def test_over_budget_does_not_lift_the_total(self):
        full = reading(slots=0, reasons=["wait"], longest=465, building=19)
        result, _ = gate(batch(), full, over_budget=True)
        self.assertEqual(names(result.admitted), ["issue 2163"])
        self.assertEqual(
            session_dispatch.held_lines(result)[0],
            "held  issue 2230 (architect, free): 19 clients of the total 20",
        )

    def test_no_reading_admits_under_the_total_alone_and_says_why(self):
        result, _ = gate(batch(), NO_READING, config={**FLEET, "fleet.total": 1})
        self.assertEqual(names(result.admitted), ["issue 2163"])
        self.assertEqual(
            result.notes,
            [
                "no machine reading (not Darwin (Linux)); admitting under the total 1 alone"
            ],
        )
        self.assertIn("the total 1 (no reading counted", result.held[0][1])
        self.assertEqual(result.clients, "")

    def test_no_reading_and_an_unset_total_holds_the_batch_naming_it(self):
        result, _ = gate(batch(), NO_READING, config={})
        self.assertEqual(result.admitted, [])
        self.assertEqual(len(result.held), 5)
        self.assertIn("fleet.total is unset", result.held[0][1])
        self.assertEqual(result.remedies, [session_dispatch.KNOB_REMEDY])

    def test_a_raised_total_reaches_the_next_gate_with_no_reopen(self):
        # A long-lived tab's gate reads the file each call, never its shell.
        for total in (12, 20):
            with self.subTest(total=total):
                result, _ = gate(
                    batch(), NO_READING, config={**FLEET, "fleet.total": total}
                )
                self.assertIn(
                    f"admitting under the total {total} alone", result.notes[0]
                )

    def test_no_reading_and_an_unreadable_dev_config_holds_the_batch(self):
        with dev_config_fixture.applied(FLEET) as path:
            path.write_text("[fleet\n", encoding="utf-8")
            result = session_dispatch.gate(
                batch(), Path("/nonexistent"), reader=Readings(NO_READING)
            )
        self.assertEqual(result.admitted, [])
        self.assertIn("the dev config is unreadable", result.held[0][1])


class Probe(unittest.TestCase):
    def _probe(self, stdout):
        original = session_dispatch.subprocess.run
        session_dispatch.subprocess.run = lambda *a, **k: unittest.mock.Mock(
            stdout=stdout
        )
        self.addCleanup(setattr, session_dispatch.subprocess, "run", original)
        return session_dispatch.probe([slot(["issue", "1"])], Path("/x"))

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
                    got = session_dispatch.probe([slot(["issue", "1"])], Path("/x"))
                self.assertEqual(got["exit"], 3)
                self.assertIn(type(exc).__name__, got["error"])

    def test_the_probe_is_asked_for_the_batch_s_builders_in_its_directory(self):
        with unittest.mock.patch.object(
            session_dispatch.subprocess,
            "run",
            return_value=unittest.mock.Mock(stdout=""),
        ) as run:
            session_dispatch.probe(
                [slot(["issue", "1"]), slot(["schedule"]), slot(["issue", "2"])],
                Path("/s"),
            )
        argv = run.call_args.args[0]
        self.assertTrue(argv[1].endswith("machine_load.py"))
        self.assertEqual(argv[2:], ["--json", "--sessions", "2", "--state-dir", "/s"])

    def test_the_probe_inherits_this_process_s_environment(self):
        # No knob rides the environment: the child reads the dev config
        # itself, the same file this process resolves.
        with unittest.mock.patch.object(
            session_dispatch.subprocess,
            "run",
            return_value=unittest.mock.Mock(stdout=""),
        ) as run:
            session_dispatch.probe([slot(["issue", "1"])], Path("/s"))
        self.assertNotIn("env", run.call_args.kwargs)

    def test_the_probe_child_reads_the_case_s_dev_config(self):
        # The real probe, as a subprocess: off Darwin it is a no reading, and
        # on Darwin an unset total is one, so either way it names no knob it
        # did not read from the case's file.
        with dev_config_fixture.applied({"fleet.cpu_load_max": 16}):
            got = session_dispatch.probe([slot(["issue", "1"])], Path("/nonexistent"))
        self.assertNotIn("verdict", got)
        if session_dispatch.machine_load.platform.system() == "Darwin":
            self.assertIn("fleet.total is unset", got["error"])

    def test_the_wait_re_probe_reads_again(self):
        waiting = reading(slots=0, reasons=["wait"], longest=465, waiting=1)
        probe = Readings(waiting)
        with dev_config_fixture.applied(FLEET):
            session_dispatch.gate([slot(["issue", "1"])], Path("/s"), reader=probe)
        self.assertEqual(probe.calls, 2)


class GatedRun(unittest.TestCase):
    def _run(self, *argv, readings=(), bodies=None, ttys=None, blockers=None):
        self.probe, directory = stub_gate(
            self, *readings, bodies=bodies, blockers=blockers
        )
        seen = []

        def fake(commands, roles=None):
            seen.append(list(commands))
            # One tab per staggered launch, numbered by the launch.
            return [ttys[len(seen) - 1] if ttys else f"/dev/t{len(seen) - 1}"]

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
            "issue",
            "2163",
            "+",
            "issue",
            "2240",
            readings=(refused,),
            bodies={"2240": "prose"},
        )
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [["issue 2240"]])
        self.assertIn("issue 2240 (chore, free) -> /dev/t0", out)
        self.assertIn("held  issue 2163 (task): longest build wait", out)
        self.assertEqual((directory / "2240.class").read_text(), "free\n")

    def test_a_blocked_issue_is_held_and_the_rest_dispatch(self):
        rc, seen, out, _, _ = self._run(
            "issue", "2626", "+", "issue", "2627", blockers={"2626": ["ENG-2620"]}
        )
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [["issue 2627"]])
        self.assertIn("held  issue 2626: blocked by ENG-2620", out)

    def test_over_budget_does_not_lift_a_blocker(self):
        rc, seen, out, _, _ = self._run(
            "--over-budget", "issue", "2626", blockers={"2626": ["ENG-1", "ENG-2"]}
        )
        self.assertEqual((rc, seen), (0, []))
        self.assertIn("held  issue 2626: blocked by ENG-1, ENG-2", out)
        self.assertEqual(self.probe.calls, 0)

    def test_an_all_held_batch_opens_nothing(self):
        refused = reading(slots=0, reasons=["total"], building=20)
        rc, seen, out, _, _ = self._run("issue", "1", readings=(refused,))
        self.assertEqual((rc, seen), (0, []))
        self.assertIn("held  issue 1 (task): 20 clients of the total 20", out)

    def test_the_roll_call_prints_the_clients_line(self):
        rc, _, out, _, _ = self._run("issue", "1", readings=(reading(building=3),))
        self.assertEqual(rc, 0)
        self.assertIn(
            "clients 4 of 20 (builders 4, free 0, architects 0 of 4, tasks 1 of 16)",
            out,
        )

    def test_the_class_flag_reaches_the_chore(self):
        rc, seen, out, _, directory = self._run(
            "--class", "building", "issue", "34", bodies={"34": "prose"}
        )
        self.assertEqual(rc, 0)
        self.assertIn("issue 34 (chore, builds: --class) -> /dev/t0", out)
        self.assertEqual((directory / "34.class").read_text(), "building\n")

    def _kickoff_file(self, text: str) -> str:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "kickoff.md"
        path.write_text(text)
        return str(path)

    def test_a_kickoff_is_written_for_the_launcher_beside_the_class_record(self):
        path = self._kickoff_file("\n2563 kick-off: rebase first.\n\n")
        rc, seen, out, _, directory = self._run(
            "--kickoff", f"eng-2563={path}", "issue", "2563", "+", "issue", "9"
        )
        self.assertEqual((rc, seen), (0, [["issue 2563"], ["issue 9"]]))
        self.assertIn("issue 2563 (task) +kick-off -> /dev/t0", out)
        self.assertIn("issue 9 (architect, free) -> /dev/t1", out)
        written = session_dispatch.kickoff_path(directory, "2563").read_text()
        standing = session_dispatch.STANDING.read_text().strip()
        self.assertEqual(written, f"2563 kick-off: rebase first.\n\n{standing}\n")
        # An architect's kick-off is fixed text: it gets no standing lines.
        self.assertFalse(session_dispatch.kickoff_path(directory, "9").exists())

    def test_the_notes_follow_the_standing_lines_on_every_task(self):
        notes = self._kickoff_file("PR 916 merged today.\n")
        own = self._kickoff_file("Fix the feed.\n")
        rc, _, out, _, directory = self._run(
            "--notes",
            notes,
            "--kickoff",
            f"2563={own}",
            "issue",
            "2563",
            "+",
            "issue",
            "77",
            "+",
            "issue",
            "9",
        )
        self.assertEqual(rc, 0)
        standing = session_dispatch.STANDING.read_text().strip()
        first = session_dispatch.kickoff_path(directory, "2563").read_text()
        self.assertEqual(
            first, f"Fix the feed.\n\n{standing}\n\nPR 916 merged today.\n"
        )
        second = session_dispatch.kickoff_path(directory, "77").read_text()
        self.assertEqual(second, f"{standing}\n\nPR 916 merged today.\n")
        self.assertFalse(session_dispatch.kickoff_path(directory, "9").exists())

    def test_an_empty_notes_file_refuses_the_batch(self):
        notes = self._kickoff_file("  \n")
        rc, seen, _, err, _ = self._run("--notes", notes, "issue", "2563")
        self.assertEqual((rc, seen), (2, []))
        self.assertIn("--notes", err)

    def test_an_unreadable_standing_file_warns_and_keeps_the_kickoff(self):
        slots = [session_dispatch.Slot("issue 5", "building", issue="5", role="task")]
        missing = Path(tempfile.gettempdir()) / "no-such-standing-file.md"
        out, warnings = session_dispatch.compose_kickoffs(
            slots, {"5": "own\n"}, "", standing=missing, directory=Path("/nonexistent")
        )
        self.assertEqual(out, {"5": "own\n"})
        self.assertIn("standing lines not added", warnings[0])

    def test_a_reopen_gets_its_own_lines_and_the_notes_only(self):
        """A reopened live task gets the kick-off as its next message, so
        the boot-time standing lines are never typed into it again — but the
        day's notes are news to it."""
        slots = [
            session_dispatch.Slot("issue 5", "building", issue="5", role="task"),
            session_dispatch.Slot("issue 6", "building", issue="6", role="task"),
        ]
        with unittest.mock.patch.object(
            session_dispatch, "recorded_role", lambda _d, _n: "task"
        ):
            out, _ = session_dispatch.compose_kickoffs(
                slots, {"5": "own\n"}, "notes\n", directory=Path("/nonexistent")
            )
        self.assertEqual(out, {"5": "own\n\nnotes\n", "6": "notes\n"})

    def test_notes_after_the_verb_is_refused(self):
        rc, seen, _, err, _ = self._run("issue", "2563", "--notes", "x.md")
        self.assertEqual((rc, seen), (2, []))
        self.assertIn("--notes must come BEFORE the verb", err)

    def test_a_failed_kickoff_write_still_dispatches_and_says_to_message(self):
        path = self._kickoff_file("go")
        # Under a regular file, so the write fails as a real OSError would.
        blocked = Path(path) / "4.kickoff.md"
        with unittest.mock.patch.object(
            session_dispatch, "kickoff_path", lambda directory, number: blocked
        ):
            rc, seen, out, err, _ = self._run(
                "--kickoff", f"4={path}", "issue", "4", bodies={"4": "prose"}
            )
        self.assertEqual((rc, seen), (0, [["issue 4"]]))
        self.assertIn("kick-off for 4 not written (", err)
        self.assertIn("message it to the session instead", err)
        self.assertNotIn("+kick-off", out)

    def test_a_held_verb_gets_no_kickoff(self):
        path = self._kickoff_file("go")
        refused = reading(slots=0, reasons=["total"], building=20)
        rc, seen, _, _, directory = self._run(
            "--kickoff", f"1={path}", "issue", "1", readings=(refused,)
        )
        self.assertEqual((rc, seen), (0, []))
        self.assertFalse(session_dispatch.kickoff_path(directory, "1").exists())

    def test_a_bad_kickoff_dispatches_nothing(self):
        path = self._kickoff_file("go")
        empty = self._kickoff_file("  \n")
        cases = (
            ((f"7={path}", "issue", "1"), "no issue 7"),
            (("1", "issue", "1"), "takes <n>=<file>"),
            ((f"1={path}", "issue", "resume"), "no issue 1"),
            ((f"1={path}", "schedule"), "no issue 1"),
            ((f"1={empty}", "issue", "1"), "is empty"),
            (("1=/no/such/file", "issue", "1"), "cannot read /no/such/file"),
        )
        for (spec, *verb), message in cases:
            with self.subTest(spec=spec, verb=verb):
                rc, seen, _, err, _ = self._run("--kickoff", spec, *verb)
                self.assertEqual((rc, seen), (2, []))
                self.assertIn(message, err)

    def test_a_kickoff_given_twice_is_refused(self):
        path = self._kickoff_file("go")
        rc, seen, _, err, _ = self._run(
            "--kickoff", f"1={path}", "--kickoff", f"eng-1={path}", "issue", "1"
        )
        self.assertEqual((rc, seen), (2, []))
        self.assertIn("--kickoff 1 is given twice", err)

    def test_a_dry_run_names_the_kickoff_and_writes_nothing(self):
        path = self._kickoff_file("go")
        rc, seen, out, err, directory = self._run(
            "--dry-run", "--kickoff", f"5={path}", "issue", "5"
        )
        self.assertEqual((rc, seen, out), (0, [], "issue 5\n"))
        self.assertIn("5 would boot with its kick-off (3 bytes)", err)
        self.assertFalse(session_dispatch.kickoff_path(directory, "5").exists())

    def test_a_trailing_gate_flag_is_refused(self):
        for flag in ("--over-budget", "--class=free", "--kickoff=1=f"):
            with self.subTest(flag=flag):
                rc, seen, _, err, _ = self._run("issue", "1", flag)
                self.assertEqual((rc, seen), (2, []))
                self.assertIn("must come BEFORE the verb", err)

    def test_no_reading_still_dispatches_and_says_why(self):
        dev_config_fixture.use(self, FLEET)
        rc, seen, _, err, _ = self._run("issue", "1", readings=(NO_READING,))
        self.assertEqual((rc, seen), (0, [["issue 1"]]))
        self.assertIn("no machine reading (not Darwin (Linux))", err)

    def test_the_total_is_the_dev_config_s_at_dispatch_time(self):
        # Raised in the file since the tab opened: this dispatch reads 20.
        dev_config_fixture.use(self, {**FLEET, "fleet.total": 20})
        rc, seen, _, err, _ = self._run("issue", "1", readings=(NO_READING,))
        self.assertEqual((rc, seen), (0, [["issue 1"]]))
        self.assertIn("admitting under the total 20 alone", err)

    def test_a_total_hold_names_the_finished_sessions(self):
        refused = reading(slots=0, reasons=["total"], building=20)
        with unittest.mock.patch.object(
            session_dispatch, "finished_sessions", return_value=["914 (In Review)"]
        ):
            _, _, out, _, _ = self._run("issue", "1", readings=(refused,))
        self.assertIn("finished (idle tab, issue handed off): 914 (In Review)", out)

    def test_the_wait_flag_routes_through_place(self):
        seen = {}

        def fake_place(slots, directory, launch, *, minutes, over_budget=False):
            seen.update(minutes=minutes, verbs=[s.command for s in slots])
            launch(slots[0])
            return [slots[0]], _gated(False), []

        with unittest.mock.patch.object(session_dispatch, "place", fake_place):
            rc, opened, _, _, _ = self._run("--wait", "5", "issue", "1")
        self.assertEqual(rc, 0)
        self.assertEqual(seen, {"minutes": 5.0, "verbs": ["issue 1"]})
        self.assertEqual(opened, [["issue 1"]])
        rc, opened, _, err, _ = self._run("--wait", "-1", "issue", "1")
        self.assertEqual((rc, opened), (2, []))
        self.assertIn("non-negative", err)

    def test_a_second_wait_form_is_refused_while_one_is_open(self):
        self.probe, directory = stub_gate(self)
        with session_dispatch.wait_form(directory, ["task 7"]) as first:
            self.assertIsNone(first)
            rc, seen, _, err, _ = self._run_in(directory, "--wait", "5", "issue", "1")
        self.assertEqual((rc, seen), (2, []))
        self.assertIn("refusing a second --wait form", err)
        self.assertIn(f"pid {os.getpid()}: task 7", err)
        # Closed, the lock frees: the next wait form runs.
        rc, seen, _, _, _ = self._run_in(directory, "--wait", "5", "issue", "1")
        self.assertEqual((rc, seen), (0, [["issue 1"]]))

    def _run_in(self, directory, *argv):
        """`run` with `--state-dir`, tabs faked, the gate already stubbed."""
        seen = []

        def fake(commands, roles=None):
            seen.append(list(commands))
            return ["/dev/t0"]

        out, err = io.StringIO(), io.StringIO()
        with (
            unittest.mock.patch.object(iterm_api, "open_tabs", fake),
            unittest.mock.patch.object(iterm_api, "mark_attention", lambda t: True),
            unittest.mock.patch.object(iterm_api, "session_names", lambda: []),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            rc = session_dispatch.run(["--state-dir", str(directory), *argv])
        return rc, seen, out.getvalue(), err.getvalue(), directory

    def test_a_trailing_wait_flag_is_refused(self):
        rc, seen, _, err, _ = self._run("issue", "1", "--wait", "5")
        self.assertEqual((rc, seen), (2, []))
        self.assertIn("must come BEFORE the verb", err)


def _gated(held: bool, remedies=("any session closing",)):
    return session_dispatch.Gate(
        admitted=[] if held else [slot(["issue", "1"])],
        held=[(slot(["issue", "1"]), "20 clients of the total 20")] if held else [],
        remedies=list(remedies) if held else [],
        notes=[],
        overridden=[],
    )


class Place(unittest.TestCase):
    def _place(self, results, minutes=5, slots=None):
        now = [0.0]
        calls, events = [], []
        self.placed_seen = []
        slots = slots or [slot(["task", "1"])]

        def gater(
            remaining,
            _directory,
            over_budget=False,
            reserve=False,
            limit=None,
            placed=(),
        ):
            self.assertEqual((reserve, limit), (True, 1))
            calls.append(now[0])
            events.append(("read", [s.command for s in remaining]))
            self.placed_seen.append([s.command for s in placed])
            got = results[min(len(calls), len(results)) - 1]
            if got is None:  # admit the first remaining
                return session_dispatch.Gate(remaining[:1], [], [], [], [])
            return got

        def sleep(seconds):
            events.append(("sleep", seconds))
            now[0] += seconds

        err = io.StringIO()
        with redirect_stderr(err):
            placed, last, _ = session_dispatch.place(
                slots,
                Path("/s"),
                lambda s: events.append(("launch", s.command)),
                minutes=minutes,
                gater=gater,
                clock=lambda: now[0],
                sleep=sleep,
            )
        return placed, last, calls, events, err.getvalue()

    def test_it_blocks_until_a_slot_frees_then_places(self):
        placed, last, calls, _, err = self._place([_gated(True), _gated(True), None])
        self.assertEqual([s.command for s in placed], ["task 1"])
        self.assertEqual(last.held, [])
        self.assertEqual(calls, [0.0, 30.0, 60.0])
        self.assertIn("waiting up to 5 min for a slot (1 held)", err)

    def test_it_returns_the_held_gate_at_the_deadline(self):
        placed, last, calls, _, _ = self._place([_gated(True)], minutes=1)
        self.assertEqual(placed, [])
        self.assertTrue(last.held)
        self.assertEqual(calls, [0.0, 30.0, 60.0])

    def test_no_wait_reads_once(self):
        placed, _, calls, _, err = self._place([_gated(True)], minutes=0)
        self.assertEqual((placed, calls, err), ([], [0.0], ""))

    def test_an_unset_total_returns_at_once(self):
        unset = _gated(True, remedies=[session_dispatch.KNOB_REMEDY])
        placed, last, calls, _, err = self._place([unset])
        self.assertTrue(last.held)
        self.assertEqual((calls, err), ([0.0], ""))

    def test_each_launch_gets_a_fresh_reading_after_the_stagger(self):
        slots = [slot(["task", "1"]), slot(["task", "2"])]
        _, _, _, events, _ = self._place([None], slots=slots)
        self.assertEqual(
            events,
            [
                ("read", ["task 1", "task 2"]),
                ("launch", "task 1"),
                ("sleep", session_dispatch.STAGGER_S),
                ("read", ["task 2"]),
                ("launch", "task 2"),
            ],
        )
        # Each reading is handed what the batch already placed, so the
        # architects' cap counts a launch whose client is not yet live.
        self.assertEqual(self.placed_seen, [[], ["task 1"]])


class Reservations(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name)
        # The total binds only a no-reading gate; a reading carries its own.
        dev_config_fixture.use(self, {**FLEET, "fleet.total": 3})

    def test_a_reservation_is_pending_until_live_or_expired(self):
        session_dispatch.reserve(self.directory, 20, 0, now=1000)
        pending = session_dispatch.pending
        self.assertEqual(pending(self.directory, 17, now=1001), 3)
        self.assertEqual(pending(self.directory, 20, now=1001), 0)
        expired = 1000 + session_dispatch.RESERVATION_TTL_S
        self.assertEqual(pending(self.directory, 17, now=expired), 0)

    def test_a_missing_or_garbled_ledger_reserves_nothing(self):
        self.assertEqual(session_dispatch.pending(self.directory, 5, now=0), 0)
        (self.directory / session_dispatch.LEDGER).write_text("junk\n1 x\n")
        self.assertEqual(session_dispatch.pending(self.directory, 5, now=0), 0)

    def test_pending_launches_spend_the_total_and_hold_on_it(self):
        spent = session_dispatch.with_pending(reading(total=20, building=17), 3)
        self.assertEqual(spent["sessions"]["live"], 20)
        for row in spent["verdict"].values():
            self.assertEqual(row, {"slots": 0, "reasons": ["total"]})

    def test_two_forms_racing_three_free_slots_place_three(self):
        """The 2026-12-03 surge: forms of 5 and 8 verbs read the same lagging
        live count and between them placed far more than the three free slots.
        The probe here never sees a launch — the lag at its worst — so only
        the ledger and the lock stand between the two forms and an overrun."""
        live = reading(total=20, building=17, slots=3)
        launched: list[str] = []

        def lagging(_slots, _directory):
            time.sleep(0.01)  # widen the read-to-admit window
            return live

        def gater(remaining, directory, **kw):
            return session_dispatch.gate(remaining, directory, reader=lagging, **kw)

        def form(name, count):
            slots = [slot(["task", f"{name}{n}"]) for n in range(count)]
            start.wait(timeout=10)
            session_dispatch.place(
                slots,
                self.directory,
                lambda s: launched.append(s.command),
                gater=gater,
                sleep=lambda _s: None,
            )

        def batch():
            # Fleet resume's shape: one reserving reading for its whole list.
            slots = [slot(["task", f"3{n}"]) for n in range(4)]
            start.wait(timeout=10)
            got = gater(slots, self.directory, reserve=True)
            launched.extend(s.command for s in got.admitted)

        start = threading.Barrier(3)
        threads = [
            threading.Thread(target=form, args=("1", 5)),
            threading.Thread(target=form, args=("2", 8)),
            threading.Thread(target=batch),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(len(launched), 3, launched)

    def _no_reading_place(self):
        launched: list[str] = []
        session_dispatch.place(
            [slot(["task", str(n)]) for n in range(5)],
            self.directory,
            lambda s: launched.append(s.command),
            gater=lambda remaining, directory, **kw: session_dispatch.gate(
                remaining, directory, reader=Readings(NO_READING), **kw
            ),
            sleep=lambda _s: None,
        )
        return launched

    def test_with_no_reading_a_staggered_batch_still_stops_at_the_total(self):
        # Nothing counted the live clients, so the ledger stands in for them.
        self.assertEqual(len(self._no_reading_place()), 3)
        # And a second form in the same blind spot sees the first's launches.
        self.assertEqual(self._no_reading_place(), [])

    def test_a_blind_wait_places_to_the_total_and_never_polls(self):
        """Waiting blind past the TTL would let the floor lapse and admit to
        the total again: 8 verbs against a total of 3 placed 3, then 3 more."""
        now = [0.0]
        sleeps: list[float] = []
        launched: list[str] = []

        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        session_dispatch.place(
            [slot(["task", str(n)]) for n in range(8)],
            self.directory,
            lambda s: launched.append(s.command),
            minutes=30,
            gater=lambda remaining, directory, **kw: session_dispatch.gate(
                remaining,
                directory,
                reader=Readings(NO_READING),
                clock=lambda: now[0],
                **kw,
            ),
            clock=lambda: now[0],
            sleep=sleep,
        )
        self.assertEqual(len(launched), 3)
        self.assertNotIn(session_dispatch.WAIT_POLL_S, sleeps)

    def test_while_builds_wait_staggered_builders_take_one_slot_per_ttl(self):
        # Each fresh reading offers the one building slot again, before the
        # builder just launched has joined the queue: the ledger spends it.
        queued = reading(slots=1, waiting=1, longest=5)
        launched: list[str] = []
        session_dispatch.place(
            [slot(["task", str(n)]) for n in range(3)],
            self.directory,
            lambda s: launched.append(s.command),
            gater=lambda remaining, directory, **kw: session_dispatch.gate(
                remaining, directory, reader=Readings(queued), **kw
            ),
            sleep=lambda _s: None,
        )
        self.assertEqual(launched, ["task 0"])

    def test_recent_builders_spend_only_the_building_slots(self):
        queued = reading(slots=1, waiting=1, longest=5)
        spent = session_dispatch.with_pending(queued, 0, builders=1)
        self.assertEqual(spent["verdict"]["building"]["slots"], 0)
        self.assertEqual(spent["verdict"]["free"], queued["verdict"]["free"])

    def test_the_ledger_is_replaced_whole(self):
        session_dispatch.reserve(self.directory, 4, 1, now=10)
        session_dispatch.reserve(self.directory, 5, 0, now=11)
        self.assertEqual(
            sorted(p.name for p in self.directory.iterdir()), [session_dispatch.LEDGER]
        )
        self.assertEqual(session_dispatch.recent_builders(self.directory, now=12), 1)

    def test_architects_round_trip_and_a_three_field_line_names_none(self):
        (self.directory / session_dispatch.LEDGER).write_text("10 4 1\n")
        session_dispatch.reserve(self.directory, 5, 0, now=11, architects={"56", "9"})
        ledger = (self.directory / session_dispatch.LEDGER).read_text()
        self.assertEqual(ledger, "10 4 1\n11 5 0 9,56\n")
        recent = session_dispatch.recent_architects
        self.assertEqual(recent(self.directory, now=12), {"9", "56"})
        self.assertEqual(session_dispatch.recent_builders(self.directory, now=12), 1)
        expired = 11 + session_dispatch.RESERVATION_TTL_S
        self.assertEqual(recent(self.directory, now=expired), set())

    def test_a_garbled_architects_column_drops_only_its_line(self):
        (self.directory / session_dispatch.LEDGER).write_text(
            "10 4 1 9,x\n10 4 2 5 6 7\n10 4 0 007\n10 4 0 - y\n"
        )
        recent = session_dispatch.recent_architects(self.directory, now=11)
        self.assertEqual(recent, {"7"})
        self.assertEqual(session_dispatch.recent_builders(self.directory, now=11), 0)

    def test_over_budget_names_only_the_slot_each_reading_admitted(self):
        refused = reading(slots=0, reasons=["wait"], longest=465, waiting=1)
        slots = [slot(["task", "1"]), slot(["task", "2"]), slot(["task", "3"])]
        placed, _, overridden = session_dispatch.place(
            slots,
            self.directory,
            lambda s: None,
            over_budget=True,
            gater=lambda remaining, directory, **kw: session_dispatch.gate(
                remaining, directory, reader=Readings(refused), **kw
            ),
            sleep=lambda _s: None,
        )
        self.assertEqual(len(placed), 3)
        self.assertEqual(
            [s.command for s, _ in overridden], ["task 1", "task 2", "task 3"]
        )

    def test_a_read_only_gate_neither_locks_nor_writes(self):
        session_dispatch.gate(
            [slot(["task", "1"])],
            self.directory,
            reader=Readings(reading()),
        )
        self.assertEqual(list(self.directory.iterdir()), [])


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
        self.assertIn("no DROPSET_LINEAR_API_KEY", note)
        self.assertEqual(session_dispatch.open_blockers([None], api_key=""), ({}, None))

    def test_a_null_alias_is_a_skipped_check_never_unblocked(self):
        edge = {"type": "blocks", "issue": {"identifier": "ENG-9"}}

        def post(*_args):
            return {"i0": {"inverseRelations": {"nodes": [edge]}}, "i1": None}

        got, note = session_dispatch.open_blockers(
            ["2626", "2627"], api_key="k", post=post
        )
        self.assertEqual(got, {})
        self.assertIn("Linear unread: ENG-2627 returned no issue", note)
        # An alias missing from the reply is refused the same way.
        got, note = session_dispatch.open_blockers(
            ["2626", "2627"],
            api_key="k",
            post=lambda *_a: {"i0": {"inverseRelations": {"nodes": [edge]}}},
        )
        self.assertEqual(got, {})
        self.assertIn("Linear unread: ENG-2627 returned no issue", note)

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
        self.assertIn("{ id ", query)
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
            [["schedule"], ["issue", "resume"], ["issue", "6"]],
            reader=lambda numbers: ({"6": ["ENG-1"]}, None),
        )
        self.assertEqual(kept, [["schedule"], ["issue", "resume"]])
        self.assertEqual(held, ["held  issue 6: blocked by ENG-1"])


class TaskAgents(unittest.TestCase):
    """The task agents' cap (`fleet.n_agents.task`)."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)
        self.pids: set[int] = set()

    def record(self, key, pid, tier=None, live=True):
        (self.dir / f"{key}.class").write_text(f"building {pid}\n")
        if tier is not None:
            (self.dir / f"{key}.tier").write_text(f"{tier}\n")
        if live:
            self.pids.add(pid)

    def gate(self, slots, cap=2, **kw):
        config = (
            dict(FLEET) if cap is None else {**FLEET, session_dispatch.TASK_KNOB: cap}
        )
        with dev_config_fixture.applied(config):
            return session_dispatch.gate(
                slots,
                self.dir,
                reader=Readings(reading()),
                **{"processes": lambda: self.pids, **kw},
            )

    def test_only_live_issue_keyed_records_with_no_tier_count(self):
        self.record("2163", 101)
        self.record("eng-2160", 102)
        self.record("56", 103, live=False)
        self.record("9", 104, tier="advisor")
        self.record("34", 105, tier="helper")
        self.record("schedule-6", 106, tier="advisor")
        self.assertEqual(
            session_dispatch.live_sessions(self.dir, self.pids, "task"),
            {"2163", "2160"},
        )

    def test_the_cap_holds_a_task_and_names_its_remedy(self):
        self.record("1", 101)
        self.record("2", 102)
        result = self.gate([slot(["issue", "2163"]), slot(["issue", "2230"])])
        self.assertEqual(names(result.admitted), ["issue 2230"])
        self.assertEqual(
            session_dispatch.held_lines(result),
            [
                "held  issue 2163 (task): tasks (2 of 2)",
                "would free a slot: a task session closing; any builder closing",
            ],
        )

    def test_a_cap_below_the_live_count_holds_only_new_launches(self):
        for n in range(1, 4):
            self.record(str(n), 100 + n)
        result = self.gate([slot(["issue", "2163"])], cap=1)
        self.assertEqual(result.held[0][1], "tasks (3 of 1)")

    def test_tasks_admitted_earlier_in_the_batch_count(self):
        result = self.gate([slot(["issue", "2163"]), slot(["issue", "2160"])], cap=1)
        self.assertEqual(names(result.admitted), ["issue 2163"])
        self.assertEqual(result.held[0][1], "tasks (1 of 1)")

    def test_a_second_process_counts_a_task_another_reserved(self):
        first = self.gate([slot(["issue", "2163"])], reserve=True, clock=lambda: 1000)
        self.assertEqual(names(first.admitted), ["issue 2163"])
        second = self.gate([slot(["issue", "2160"])], cap=1, clock=lambda: 1001)
        self.assertEqual(second.admitted, [])
        expired = 1000 + session_dispatch.RESERVATION_TTL_S
        late = self.gate([slot(["issue", "2160"])], cap=1, clock=lambda: expired + 2)
        self.assertEqual(names(late.admitted), ["issue 2160"])

    def test_the_default_is_sixteen_and_a_missing_key_refuses_nothing(self):
        result = self.gate([slot(["issue", "2163"])], cap=None)
        self.assertEqual(names(result.admitted), ["issue 2163"])
        self.assertIn("tasks 1 of 16", result.clients)

    def test_chores_and_architects_are_never_held_by_the_task_cap(self):
        self.record("1", 101)
        result = self.gate([slot(["issue", "2230"]), slot(["issue", "2240"])], cap=0)
        self.assertEqual(names(result.admitted), ["issue 2230", "issue 2240"])

    def test_a_malformed_value_holds_every_task_naming_it(self):
        result = self.gate([slot(["issue", "2163"]), slot(["issue", "2230"])], cap="x")
        self.assertEqual(names(result.admitted), ["issue 2230"])
        self.assertEqual(
            result.held[0][1],
            "fleet.n_agents.task='x' is not a non-negative whole number",
        )

    def test_an_unreadable_process_table_leaves_the_total_alone_binding(self):
        def broken():
            raise machine_load.NoReading("ps exited 1")

        result = self.gate(
            [slot(["issue", "2163"]), slot(["issue", "2160"])], cap=1, processes=broken
        )
        # Only the batch's own placements count: the second is held by them.
        self.assertEqual(names(result.admitted), ["issue 2163"])
        self.assertEqual(result.held[0][1], "tasks (1 of 1)")

    def test_over_budget_lifts_the_task_cap(self):
        self.record("1", 101)
        result = self.gate([slot(["issue", "2163"])], cap=1, over_budget=True)
        self.assertEqual(names(result.admitted), ["issue 2163"])

    def test_the_ledger_columns_round_trip(self):
        d = self.dir
        session_dispatch.reserve(d, 3, 1, 10, architects=(), tasks={"5"})
        session_dispatch.reserve(d, 4, 0, 11, architects={"9"}, tasks=())
        session_dispatch.reserve(d, 5, 1, 12, architects={"9"}, tasks={"6", "7"})
        text = (d / session_dispatch.LEDGER).read_text()
        self.assertEqual(text, "10 3 1 - 5\n11 4 0 9\n12 5 1 9 6,7\n")
        self.assertEqual(session_dispatch.recent_tasks(d, now=13), {"5", "6", "7"})
        self.assertEqual(session_dispatch.recent_architects(d, now=13), {"9"})


#: Architect issue numbers in `ROLES`, beyond the ones the batch fixture uses.
ARCHITECTS = ("9", "11", "56", "1572")

#: The architects' cap's dev config key.
ARCHITECT_CAP = session_dispatch.ARCHITECT_KNOB


class Architects(unittest.TestCase):
    """The architects' cap (`fleet.n_agents.plan`)."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)
        self.pids: set[int] = set()

    def record(self, key, pid, tier="advisor", cls="free", live=True):
        (self.dir / f"{key}.class").write_text(f"{cls} {pid}\n")
        if tier is not None:
            (self.dir / f"{key}.tier").write_text(f"{tier}\n")
        if live:
            self.pids.add(pid)

    def gate(self, slots, *readings, cap=2, over_budget=False, **kw):
        config = dict(FLEET) if cap is None else {**FLEET, ARCHITECT_CAP: cap}
        with dev_config_fixture.applied(config):
            return session_dispatch.gate(
                slots,
                self.dir,
                over_budget=over_budget,
                reader=Readings(*(readings or (reading(),))),
                **{"processes": lambda: self.pids, **kw},
            )

    def architects(self, *numbers):
        return [slot(["issue", n]) for n in numbers]

    def test_only_live_issue_keyed_advisor_records_count(self):
        self.record("9", 101)
        self.record("eng-11", 102)
        self.record("56", 103, live=False)  # a dead record
        self.record("schedule-6", 104)  # day-keyed, advisor tier
        self.record("curate-6", 105)
        self.record("2163", 106, tier=None, cls="building")  # a task
        self.record("34", 107, tier="helper")  # a chore
        self.assertEqual(
            session_dispatch.live_architects(self.dir, self.pids), {"9", "11"}
        )

    def test_live_issue_numbers_spans_every_role(self):
        self.record("9", 101)  # an architect
        self.record("34", 102, tier="helper")  # a chore
        self.record("2163", 103, tier=None, cls="building")  # a task
        self.record("56", 104, live=False)
        with (
            unittest.mock.patch.object(session_dispatch, "state_dir", lambda: self.dir),
            unittest.mock.patch.object(
                session_dispatch, "live_claude_pids", lambda: self.pids
            ),
        ):
            self.assertEqual(session_dispatch.live_issue_numbers(), {"9", "34", "2163"})

    def test_the_cap_holds_an_architect_and_names_its_remedy(self):
        self.record("9", 101)
        self.record("11", 102)
        result = self.gate(self.architects("2230") + [slot(["issue", "2163"])])
        self.assertEqual(names(result.admitted), ["issue 2163"])
        self.assertEqual(
            session_dispatch.held_lines(result),
            [
                "held  issue 2230 (architect, free): architects (2 of 2)",
                "would free a slot: an architect session closing",
            ],
        )
        self.assertEqual(result.architects, {"9", "11"})
        self.assertTrue(session_dispatch._architects_bind(result))

    def test_architects_admitted_earlier_in_the_batch_count(self):
        self.record("9", 101)
        result = self.gate(self.architects("2230", "56", "1572"))
        self.assertEqual(names(result.admitted), ["issue 2230"])
        self.assertEqual(
            [why for _, why in result.held],
            ["architects (2 of 2)", "architects (2 of 2)"],
        )

    def test_a_placed_architect_counts_before_its_client_is_live(self):
        placed = self.architects("2230")
        result = self.gate(self.architects("56", "1572"), placed=placed)
        self.assertEqual(names(result.admitted), ["issue 56"])
        self.assertEqual(result.held[0][1], "architects (2 of 2)")

    def test_a_second_process_counts_an_architect_another_reserved(self):
        """Two gates, neither seeing the other's architect live: the first
        reserves its admission, and the second spends the cap's last slot on
        it. The re-admitted issue itself is deduped, not counted twice."""
        self.record("9", 101)
        first = self.gate(self.architects("2230"), reserve=True, clock=lambda: 1000)
        self.assertEqual(names(first.admitted), ["issue 2230"])
        second = self.gate(self.architects("56"), reserve=True, clock=lambda: 1001)
        self.assertEqual(second.admitted, [])
        self.assertEqual(second.held[0][1], "architects (2 of 2)")
        again = self.gate(self.architects("2230"), reserve=True, clock=lambda: 1002)
        self.assertEqual(names(again.admitted), ["issue 2230"])
        expired = 1000 + session_dispatch.RESERVATION_TTL_S
        late = self.gate(self.architects("56"), clock=lambda: expired + 2)
        self.assertEqual(names(late.admitted), ["issue 56"])

    def test_the_picker_is_exempt_from_a_full_cap(self):
        self.record("9", 101)
        self.record("11", 102)
        result = self.gate([slot(["issue", "resume"])])
        self.assertEqual(names(result.admitted), ["issue resume"])

    def test_a_cap_below_the_live_count_closes_nothing_and_holds_new_ones(self):
        for n, key in enumerate(ARCHITECTS):
            self.record(key, 200 + n)
        result = self.gate(self.architects("2230"), cap="2")
        self.assertEqual(result.admitted, [])
        self.assertEqual(result.held[0][1], "architects (4 of 2)")

    def test_unset_reads_the_manifest_default_of_four(self):
        for n, key in enumerate(ARCHITECTS):
            self.record(key, 200 + n)
        result = self.gate(self.architects("2230"), reading(free=4), cap=None)
        self.assertEqual(result.admitted, [])
        self.assertEqual(result.held[0][1], "architects (4 of 4)")

    def test_the_retired_alias_is_still_read(self):
        self.record("9", 101)
        config = {**FLEET, "fleet.architect_total": 1}
        with dev_config_fixture.applied(config):
            cap = session_dispatch.architect_cap(self.dir, processes=lambda: self.pids)
        self.assertEqual(cap.limit, 1)

    def test_the_clients_line_gains_the_count(self):
        self.record("9", 101)
        result = self.gate(
            self.architects("2230") + [slot(["issue", "2163"])],
            reading(building=6, free=2),
            cap="4",
        )
        self.assertEqual(
            result.clients,
            "clients 10 of 20 (builders 7, free 3, architects 2 of 4, tasks 1 of 16)",
        )

    def test_an_architect_still_spends_the_total(self):
        result = self.gate(
            self.architects("2230", "56"), reading(total=1, building=0), cap="4"
        )
        self.assertEqual(names(result.admitted), ["issue 2230"])
        self.assertIn("clients of the total 1", result.held[0][1])

    def test_a_malformed_value_holds_every_architect_naming_it(self):
        result = self.gate(
            self.architects("2230") + [slot(["issue", "2163"])], cap="four"
        )
        self.assertEqual(names(result.admitted), ["issue 2163"])
        self.assertEqual(
            result.held[0][1],
            "fleet.n_agents.plan='four' is not a non-negative whole number",
        )
        self.assertEqual(result.remedies, [session_dispatch.KNOB_REMEDY])
        # A non-ASCII digit passes `str.isdigit` but not `int`: still refused.
        held = self.gate(self.architects("2230"), cap="²").held
        self.assertIn("is not a non-negative whole number", held[0][1])

    def test_the_cap_is_read_from_the_dev_config_at_call_time(self):
        self.record("9", 101)
        for cap, admitted in ((1, []), (3, ["issue 2230"]), ("3", ["issue 2230"])):
            with self.subTest(cap=cap):
                result = self.gate(self.architects("2230"), cap=cap)
                self.assertEqual(names(result.admitted), admitted)

    def test_an_unreadable_dev_config_holds_every_architect(self):
        with dev_config_fixture.applied(FLEET) as path:
            path.write_text("[fleet\n", encoding="utf-8")
            cap = session_dispatch.architect_cap(self.dir, processes=lambda: set())
        self.assertIn("the dev config is unreadable", cap.error)
        self.assertTrue(cap.holds(self.architects("2230")[0], []))
        self.assertEqual(cap.remedy, session_dispatch.KNOB_REMEDY)

    def test_an_unreadable_process_table_holds_architects_and_says_why(self):
        def broken():
            raise machine_load.NoReading("ps exited 1")

        result = self.gate(self.architects("2230"), processes=broken)
        self.assertEqual(result.admitted, [])
        self.assertIn("could not be counted (ps exited 1)", result.held[0][1])

    def test_no_machine_reading_still_applies_the_cap(self):
        self.record("9", 101)
        self.record("11", 102)
        result = self.gate(self.architects("2230"), NO_READING)
        self.assertEqual(result.admitted, [])
        self.assertEqual(result.held[0][1], "architects (2 of 2)")

    def test_over_budget_lifts_the_cap_and_says_so(self):
        self.record("9", 101)
        self.record("11", 102)
        result = self.gate(self.architects("2230"), over_budget=True)
        self.assertEqual(names(result.admitted), ["issue 2230"])
        self.assertEqual(
            session_dispatch.held_lines(result),
            [
                "over budget, admitted anyway: issue 2230 (architect, free): "
                "architects (2 of 2)"
            ],
        )

    def test_over_budget_with_no_reading_still_reports_the_lift(self):
        self.record("9", 101)
        self.record("11", 102)
        result = self.gate(self.architects("2230"), NO_READING, over_budget=True)
        self.assertEqual(names(result.admitted), ["issue 2230"])
        self.assertEqual(len(result.overridden), 1)

    def test_a_run_names_the_finished_architects(self):
        stub_gate(self, reading())
        directory = session_dispatch.state_dir()
        (directory / "9.class").write_text("free 101\n")
        (directory / "9.tier").write_text("advisor\n")
        asked = []

        def finished(only=None):
            asked.append(only)
            return ["9 (In Review)"]

        for target, name, value in (
            (session_dispatch, "live_claude_pids", lambda: {101}),
            (session_dispatch, "finished_sessions", finished),
            (iterm_api, "session_names", lambda: []),
        ):
            patcher = unittest.mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        dev_config_fixture.use(self, {**FLEET, ARCHITECT_CAP: 1})
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            rc = session_dispatch.run(["issue", "2230"])
        self.assertEqual(rc, 0)
        self.assertIn(
            "held  issue 2230 (architect, free): architects (1 of 1)", out.getvalue()
        )
        self.assertIn(
            "finished architects (idle tab, issue handed off): 9 (In Review)",
            out.getvalue(),
        )
        self.assertEqual(asked, [{"9"}])


class Finished(unittest.TestCase):
    def test_only_architects_are_named_when_narrowed(self):
        def post(_key, _query, variables):
            return {k: {"state": {"name": "Done"}} for k in variables}

        got = session_dispatch.finished_sessions(
            ["✳ 914", "✳ 915"], api_key="k", post=post, only={"915"}
        )
        self.assertEqual(got, ["915 (Done)"])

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


class KickoffRecord(unittest.TestCase):
    """A kick-off is appended to its issue's body under one heading."""

    HEAD = session_dispatch.KICKOFF_HEADING

    def test_first_write_adds_the_heading_and_date(self):
        got = session_dispatch.add_kickoff_input("Body", "Do X.", "2026-12-16")
        self.assertEqual(got, f"Body\n\n{self.HEAD}\n\n**2026-12-16**\n\nDo X.\n")

    def test_heading_reused_at_the_section_end(self):
        stored = f"Body\n\n{self.HEAD}\n\n**2026-12-15**\n\nOld.\n\n## After\n\nTail"
        got = session_dispatch.add_kickoff_input(stored, "New.", "2026-12-16")
        self.assertEqual(got.count(self.HEAD), 1)
        self.assertLess(got.index("New."), got.index("## After"))
        self.assertTrue(got.endswith("Tail\n"))

    def test_no_duplicate_when_dispatched_again(self):
        once = session_dispatch.add_kickoff_input("Body", "Do X.", "2026-12-16")
        self.assertIsNone(
            session_dispatch.add_kickoff_input(once, "Do X.", "2026-12-17")
        )

    def _slot(self):
        return session_dispatch.Slot(command="issue 7", cls="task", issue="7")

    def test_record_writes_once(self):
        calls = []

        def post(key, query, variables):
            calls.append((query, variables))
            if "description" in variables:
                return {"issueUpdate": {"success": True}}
            return {"issue": {"id": "u1", "description": "Body"}}

        with unittest.mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            with unittest.mock.patch("linear_issue._post", post):
                failed = session_dispatch.record_kickoffs(
                    [self._slot()], {"7": "Do X.\n"}, "2026-12-16"
                )
        self.assertEqual(failed, [])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][0], session_dispatch.linear_issue._BODY_MUTATION)
        self.assertEqual(calls[1][1]["id"], "u1")
        self.assertIn(self.HEAD, calls[1][1]["description"])

    def test_present_text_and_other_issue_write_nothing(self):
        calls = []

        def post(key, query, variables):
            calls.append(query)
            return {"issue": {"id": "u1", "description": stored}}

        stored = session_dispatch.add_kickoff_input("Body", "Do X.", "2026-12-15")
        with unittest.mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            with unittest.mock.patch("linear_issue._post", post):
                failed = session_dispatch.record_kickoffs(
                    [self._slot()], {"7": "Do X.\n"}, "2026-12-16"
                )
                failed += session_dispatch.record_kickoffs(
                    [self._slot()], {"8": "Other.\n"}, "2026-12-16"
                )
        self.assertEqual(failed, [])
        self.assertEqual(len(calls), 1)

    def test_failed_write_is_reported(self):
        def post(key, query, variables):
            if "description" in variables:
                return {"issueUpdate": {"success": False}}
            return {"issue": {"id": "u1", "description": "Body"}}

        with unittest.mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            with unittest.mock.patch("linear_issue._post", post):
                failed = session_dispatch.record_kickoffs(
                    [self._slot()], {"7": "Do X.\n"}, "2026-12-16"
                )
        self.assertEqual(len(failed), 1)

    def test_fenced_heading_line_does_not_end_the_section(self):
        text = "Run:\n\n```sh\n# comment\nmake\n```"
        once = session_dispatch.add_kickoff_input("Body", text, "2026-12-16")
        self.assertIsNone(session_dispatch.add_kickoff_input(once, text, "2026-12-17"))

    def test_heading_inside_the_text_still_dedups(self):
        text = "Plan:\n\n## Steps\n\nGo."
        once = session_dispatch.add_kickoff_input("Body", text, "2026-12-16")
        self.assertIsNone(session_dispatch.add_kickoff_input(once, text, "2026-12-17"))

    def test_a_shorter_text_inside_an_older_entry_is_still_added(self):
        once = session_dispatch.add_kickoff_input("Body", "Rebase onto main.", "d")
        self.assertIsNotNone(session_dispatch.add_kickoff_input(once, "Rebase", "d"))

    def test_empty_text_adds_nothing(self):
        self.assertIsNone(session_dispatch.add_kickoff_input("Body", "  \n", "d"))

    def test_failed_append_is_reported_not_raised(self):
        with unittest.mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": ""}):
            failed = session_dispatch.record_kickoffs(
                [self._slot()], {"7": "Do X.\n"}, "2026-12-16"
            )
        self.assertEqual(len(failed), 1)
        self.assertIn("not recorded on ENG-7", failed[0])


if __name__ == "__main__":
    unittest.main()
