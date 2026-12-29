#!/usr/bin/env python3
"""Unit tests for `iterm_api.py` (stdlib unittest).

The pure half: interpreter discovery, the response contract of `_call`, the
positional guarantee `open_tabs` makes to its callers, and `_first_session`'s
handling of a freshly created window. The driver half needs a live iTerm2 and is
deliberately not faked — a mock of the API would only assert that this module's
idea of the API is self-consistent, which is the one thing that cannot fail in a
useful way. The one exception is the focus hand-back, whose contract IS the
order of calls (create, re-select, type), which a recording fake pins exactly.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import iterm_api
from tests import dev_config_fixture


class InterpreterDiscovery(unittest.TestCase):
    def _env(self, root: Path, version: str, *, with_pkg: bool, py="3.14"):
        base = root / version
        (base / "bin").mkdir(parents=True)
        (base / "bin" / "python3").write_text("#!/bin/sh\n", encoding="utf-8")
        site = base / "lib" / f"python{py}" / "site-packages"
        site.mkdir(parents=True)
        if with_pkg:
            (site / "iterm2").mkdir()

    def test_absent_root_is_none(self):
        with TemporaryDirectory() as tmp:
            self.assertIsNone(iterm_api.bundled_interpreter(Path(tmp) / "nope"))

    def test_picks_the_only_env_that_has_the_package(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._env(root, "3.8.19", with_pkg=False, py="3.8")
            self._env(root, "3.14.0", with_pkg=True, py="3.14")
            found = iterm_api.bundled_interpreter(root)
            self.assertIsNotNone(found)
            self.assertIn("3.14.0", str(found))

    def test_versions_sort_numerically_not_lexically(self):
        # The bug this guards: a string sort puts "3.8.19" above "3.14.0", so a
        # lexical pick lands on a years-old interpreter whenever both exist —
        # which is the actual layout on the operator's machine (3.7, 3.8, 3.10
        # and 3.14 side by side).
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._env(root, "3.7.17", with_pkg=True, py="3.7")
            self._env(root, "3.8.19", with_pkg=True, py="3.8")
            self._env(root, "3.10.19", with_pkg=True, py="3.10")
            self._env(root, "3.14.0", with_pkg=True, py="3.14")
            self.assertIn("3.14.0", str(iterm_api.bundled_interpreter(root)))

    def test_env_without_the_package_is_skipped(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._env(root, "3.14.0", with_pkg=False)
            self.assertIsNone(iterm_api.bundled_interpreter(root))

    def test_a_stray_file_in_the_root_is_ignored(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README").write_text("hi\n", encoding="utf-8")
            self._env(root, "3.14.0", with_pkg=True)
            self.assertIsNotNone(iterm_api.bundled_interpreter(root))

    def test_a_non_numeric_version_directory_does_not_crash_the_sort(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._env(root, "wip", with_pkg=False, py="3.9")
            self._env(root, "3.14.0", with_pkg=True, py="3.14")
            self.assertIn("3.14.0", str(iterm_api.bundled_interpreter(root)))


class DriverStub:
    """Fakes the subprocess boundary and RECORDS what crossed it.

    A mixin rather than a base `TestCase`: `OpenTabsPositional` used to derive
    from `CallContract` to reuse this, which made unittest collect and re-run
    every parent case under the subclass too — inflating the suite count and
    reporting any parent failure twice.

    `sent` is the point. An earlier version discarded argv and stdin entirely,
    so nothing asserted WHAT `_call` sends: renaming the request's `op` from
    `session_names` to anything else left all six response-parsing cases green.
    That is a test passing whether or not its subject is right.
    """

    def _stub(self, *, stdout, stderr="", preflight=None, returncode=0, raises=None):
        self.addCleanup(setattr, iterm_api, "preflight", iterm_api.preflight)
        self.addCleanup(
            setattr, iterm_api, "bundled_interpreter", iterm_api.bundled_interpreter
        )
        self.addCleanup(setattr, iterm_api, "subprocess", iterm_api.subprocess)
        self.addCleanup(setattr, iterm_api, "caller_tty", iterm_api.caller_tty)
        iterm_api.preflight = lambda: preflight
        # Otherwise `caller_tty`'s own `ps` call would hit the subprocess stub.
        iterm_api.caller_tty = lambda: "/dev/ttys-caller"
        iterm_api.bundled_interpreter = lambda root=None: Path("/bin/true")

        self.sent = {}
        completed = type("Completed", (), {})()
        completed.stdout = stdout
        completed.stderr = stderr
        completed.returncode = returncode

        real_timeout_expired = iterm_api.subprocess.TimeoutExpired

        def run(argv, **kwargs):
            self.sent["argv"] = argv
            self.sent["input"] = kwargs.get("input")
            self.sent["timeout"] = kwargs.get("timeout")
            if raises is not None:
                raise raises
            return completed

        stub = type("Subprocess", (), {})()
        stub.run = run
        stub.TimeoutExpired = real_timeout_expired
        iterm_api.subprocess = stub

    def sent_request(self):
        return json.loads(self.sent["input"])


class CallContract(DriverStub, unittest.TestCase):
    """`_call` turns every failure into `ItermUnavailable` with a reason."""

    def test_a_failed_preflight_never_spawns_the_driver(self):
        self._stub(stdout="", preflight="the API is off")
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.session_names()
        self.assertIn("the API is off", str(caught.exception))

    def test_an_empty_driver_response_is_a_named_failure(self):
        # The shape a crashed driver produces. Reporting "returned nothing" beats
        # a JSONDecodeError traceback the operator cannot act on.
        self._stub(stdout="", stderr="Traceback...\nboom\n")
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.session_names()
        self.assertIn("returned nothing", str(caught.exception))
        self.assertIn("boom", str(caught.exception))

    def test_unparseable_output_is_a_named_failure(self):
        self._stub(stdout="not json")
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.session_names()
        self.assertIn("unparseable", str(caught.exception))

    def test_an_error_response_carries_the_drivers_own_reason(self):
        self._stub(stdout=json.dumps({"ok": False, "error": "no window"}))
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.session_names()
        self.assertEqual(str(caught.exception), "no window")

    def test_session_names_returns_the_list(self):
        self._stub(stdout=json.dumps({"ok": True, "names": ["◐ eng-914", "Default"]}))
        self.assertEqual(iterm_api.session_names(), ["◐ eng-914", "Default"])

    def test_open_tabs_returns_the_ttys(self):
        self._stub(stdout=json.dumps({"ok": True, "ttys": ["/dev/ttys004"]}))
        self.assertEqual(iterm_api.open_tabs(["issue 1"]), ["/dev/ttys004"])

    # A retired `open_window` op used to need its own defensive tty-reading
    # tests here, because it indexed `ttys[0]` directly. `open_tabs` reads the
    # list positionally and pads it, and `OpenTabsPositional` below covers an
    # empty, a null, a short and an over-long response — so nothing was lost
    # with those cases; the coverage moved rather than going away.

    # --- what _call SENDS, not just what it parses ---------------------------

    def test_the_request_names_the_op_and_rides_stdin(self):
        # stdin, not argv: a request on the command line would be visible in
        # `ps` to every process on the machine.
        self._stub(stdout=json.dumps({"ok": True, "names": []}))
        iterm_api.session_names()
        self.assertEqual(self.sent_request(), {"op": "session_names"})
        self.assertIn("--_driver", self.sent["argv"])
        self.assertNotIn("session_names", " ".join(self.sent["argv"]))

    def test_open_tabs_sends_a_lone_command_verbatim(self):
        # The substrate word has to survive the wire intact: a dispatched
        # `schedule anthropic` that arrived as a bare `schedule` would silently
        # move the session onto Bedrock.
        self._stub(stdout=json.dumps({"ok": True, "ttys": ["/dev/a"]}))
        iterm_api.open_tabs(["schedule anthropic"])
        self.assertEqual(
            self.sent_request(),
            {
                "op": "open_tabs",
                "commands": ["schedule anthropic"],
                "caller_tty": "/dev/ttys-caller",
            },
        )

    def test_open_tabs_sends_every_command_in_order(self):
        self._stub(stdout=json.dumps({"ok": True, "ttys": ["/dev/a", "/dev/b"]}))
        iterm_api.open_tabs(["issue 1", "issue 2"])
        self.assertEqual(
            self.sent_request(),
            {
                "op": "open_tabs",
                "commands": ["issue 1", "issue 2"],
                "caller_tty": "/dev/ttys-caller",
            },
        )

    def test_open_tabs_sends_the_daily_roles_positionally(self):
        self._stub(stdout=json.dumps({"ok": True, "ttys": ["/dev/a", "/dev/b"]}))
        iterm_api.open_tabs(["schedule", "issue 1"], roles=["schedule", None])
        self.assertEqual(self.sent_request()["roles"], ["schedule", None])

    def test_an_explicit_tty_overrides_the_resolved_one(self):
        self._stub(stdout=json.dumps({"ok": True, "ttys": ["/dev/a"]}))
        iterm_api.open_tabs(["issue 1"], tty="/dev/ttys009")
        self.assertEqual(self.sent_request()["caller_tty"], "/dev/ttys009")

    def test_landing_in_the_callers_window_is_silent(self):
        self._stub(
            stdout=json.dumps({"ok": True, "ttys": ["/dev/a"], "window": "caller"})
        )
        with redirect_stderr(io.StringIO()) as err:
            iterm_api.open_tabs(["issue 1"])
        self.assertEqual(err.getvalue(), "")

    def test_a_fallback_window_is_said_out_loud(self):
        # The tabs still open, so the batch succeeds — but somewhere the
        # operator may not be looking, which is the incident this guards.
        self._stub(
            stdout=json.dumps({"ok": True, "ttys": ["/dev/a"], "window": "current"})
        )
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(iterm_api.open_tabs(["issue 1"]), ["/dev/a"])
        self.assertIn("/dev/ttys-caller", err.getvalue())
        self.assertIn("focused window", err.getvalue())

    def test_a_created_window_is_named_as_new_not_focused(self):
        self._stub(
            stdout=json.dumps({"ok": True, "ttys": ["/dev/a"], "window": "created"})
        )
        iterm_api.caller_tty = lambda: None
        with redirect_stderr(io.StringIO()) as err:
            iterm_api.open_tabs(["issue 1"])
        self.assertIn("none resolved", err.getvalue())
        self.assertIn("a new window", err.getvalue())
        self.assertNotIn("focused window", err.getvalue())

    def test_a_refused_batch_still_says_where_its_tabs_landed(self):
        self._stub(
            stdout=json.dumps(
                {"ok": True, "ttys": [None], "untyped": [0], "window": "current"}
            )
        )
        with redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(iterm_api.ItermUnavailable):
                iterm_api.open_tabs(["issue 1"])
        self.assertIn("focused window", err.getvalue())

    def test_the_batch_timeout_scales_with_the_command_count(self):
        # A fixed budget generous for one tab is not generous for twenty, and
        # the failure it produces is the bad kind: the driver is killed
        # mid-batch with tabs already open and typed into.
        self._stub(stdout=json.dumps({"ok": True, "ttys": ["/dev/a"]}))
        iterm_api.open_tabs(["issue 1"])
        one_shot = self.sent["timeout"]

        self._stub(stdout=json.dumps({"ok": True, "ttys": ["/dev/a"] * 5}))
        iterm_api.open_tabs(["a", "b", "c", "d", "e"])
        self.assertGreater(self.sent["timeout"], one_shot)

    # --- failure branches of the subprocess call -----------------------------

    def test_a_timeout_is_a_named_failure(self):
        self._stub(
            stdout="",
            raises=iterm_api.subprocess.TimeoutExpired(cmd="driver", timeout=60),
        )
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.session_names()
        self.assertIn("did not answer", str(caught.exception))

    def test_a_driver_that_cannot_start_is_a_named_failure(self):
        self._stub(stdout="", raises=OSError("no such interpreter"))
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.session_names()
        self.assertIn("cannot run", str(caught.exception))

    def test_a_nonzero_exit_with_parseable_output_is_still_honored(self):
        # The driver reports failure in its JSON, not via exit status, so a
        # non-zero exit carrying a well-formed error must surface that error
        # rather than a generic one.
        self._stub(
            stdout=json.dumps({"ok": False, "error": "iTerm2 refused"}),
            returncode=1,
        )
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.session_names()
        self.assertEqual(str(caught.exception), "iTerm2 refused")


class OpenTabsPositional(DriverStub, unittest.TestCase):
    """`open_tabs` promises one entry per command, in order."""

    def test_no_commands_makes_no_call_at_all(self):
        # Guarded because the driver would otherwise be spawned to do nothing,
        # and on a machine with no iTerm that turns a no-op into a failure.
        self.addCleanup(setattr, iterm_api, "_call", iterm_api._call)
        iterm_api._call = lambda request: self.fail("should not have called")
        self.assertEqual(iterm_api.open_tabs([]), [])

    def test_ttys_come_back_in_order(self):
        self._stub(stdout=json.dumps({"ok": True, "ttys": ["/dev/a", "/dev/b"]}))
        self.assertEqual(iterm_api.open_tabs(["x", "y"]), ["/dev/a", "/dev/b"])

    def test_a_short_response_is_padded_not_shifted(self):
        # The failure this prevents: a caller zips tags against ttys, so a
        # missing entry would silently pair every later tag with the wrong tty —
        # the same class of bug that once let a total mark failure report a
        # clean summary.
        self._stub(stdout=json.dumps({"ok": True, "ttys": ["/dev/a"]}))
        self.assertEqual(iterm_api.open_tabs(["x", "y", "z"]), ["/dev/a", None, None])

    def test_a_null_entry_is_preserved_as_a_gap(self):
        self._stub(stdout=json.dumps({"ok": True, "ttys": ["/dev/a", None]}))
        self.assertEqual(iterm_api.open_tabs(["x", "y"]), ["/dev/a", None])

    def test_an_over_long_response_is_truncated(self):
        self._stub(
            stdout=json.dumps({"ok": True, "ttys": ["/dev/a", "/dev/b", "/dev/c"]})
        )
        self.assertEqual(iterm_api.open_tabs(["x"]), ["/dev/a"])


class PartialBatchRecovery(DriverStub, unittest.TestCase):
    """A batch that fails at tab k still reports the first k tabs.

    The driver publishes its tty list before the per-tab loop specifically so
    this is possible, and `_call` used to discard it on the not-ok branch — so
    the protection the driver's own comment describes never reached a caller.
    Every caller was told the whole batch failed, and a retry re-ran the
    commands that had already been typed.
    """

    def test_a_failure_part_way_through_carries_the_tabs_already_opened(self):
        # The driver got through two of four tabs, then broke.
        self._stub(
            stdout=json.dumps(
                {
                    "ok": False,
                    "error": "iTerm2 API call failed: boom",
                    "ttys": ["/dev/a", "/dev/b"],
                }
            )
        )
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["w", "x", "y", "z"])
        self.assertEqual(caught.exception.ttys, ["/dev/a", "/dev/b"])
        self.assertIn("boom", str(caught.exception))

    def test_the_partial_is_not_padded_to_the_command_count(self):
        """Padding would erase the distinction `unfinished()` depends on.

        The partial's length says how far the driver got. Padding it to
        `len(commands)` would make "the driver reached this position" and "the
        driver never got here" indistinguishable, and those need opposite
        handling. (The retry set itself comes from `unfinished()`, not from this
        length — see `UnfinishedCommands`.)
        """
        self._stub(
            stdout=json.dumps({"ok": False, "error": "boom", "ttys": ["/dev/a"]})
        )
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["x", "y", "z"])
        self.assertEqual(len(caught.exception.ttys), 1)

    def test_a_null_entry_still_counts_as_dispatched(self):
        # "Opened and typed into, but its tty could not be read" — a retry of
        # this command would double-run it, so it occupies a position.
        self._stub(
            stdout=json.dumps({"ok": False, "error": "boom", "ttys": ["/dev/a", None]})
        )
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["x", "y", "z"])
        self.assertEqual(caught.exception.ttys, ["/dev/a", None])

    def test_a_failure_that_opened_nothing_carries_an_empty_partial(self):
        self._stub(stdout=json.dumps({"ok": False, "error": "no window"}))
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["x", "y"])
        self.assertEqual(caught.exception.ttys, [])

    def test_a_killed_driver_carries_no_partial(self):
        """The honest bound: this recovers a driver that ANSWERED.

        A timeout leaves no response to read a partial out of, so tabs may exist
        that no caller can know about. `PER_TAB_TIMEOUT_SECONDS` is what makes
        that unlikely; nothing here can repair it.
        """
        self._stub(
            stdout="",
            raises=iterm_api.subprocess.TimeoutExpired(cmd="driver", timeout=1),
        )
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["x", "y"])
        self.assertEqual(caught.exception.ttys, [])

    def test_a_non_batch_op_failure_carries_an_empty_partial(self):
        self._stub(stdout=json.dumps({"ok": False, "error": "no window"}))
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.session_names()
        self.assertEqual(caught.exception.ttys, [])


class UnfinishedCommands(DriverStub, unittest.TestCase):
    """`unfinished()` — which commands still need running.

    The length of the partial is NOT the answer, and reading it as the answer was
    a real bug: the driver records a position for a tab it created but could not
    type into, so a command that was never sent looked already-done and was
    silently DROPPED from the retry set.
    """

    def test_a_tab_that_was_never_typed_into_is_still_unfinished(self):
        # The driver reached three tabs: A typed, B unreachable (never typed),
        # then it broke before C.
        self._stub(
            stdout=json.dumps(
                {
                    "ok": False,
                    "error": "boom",
                    "ttys": ["/dev/a", None],
                    "untyped": [1],
                }
            )
        )
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["A", "B", "C"])
        exc = caught.exception
        self.assertEqual(exc.untyped, [1])
        # B AND C, not just C. B occupies a recorded position but ran nothing.
        self.assertEqual(exc.unfinished(3), [1, 2])

    def test_a_null_tty_that_WAS_typed_into_is_finished(self):
        # The other side of the same coin: no `untyped` entry, so the None means
        # only "tty unreadable" and re-running it would double-run the command.
        self._stub(
            stdout=json.dumps({"ok": False, "error": "boom", "ttys": ["/dev/a", None]})
        )
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["A", "B", "C"])
        self.assertEqual(caught.exception.unfinished(3), [2])

    def test_every_command_is_unfinished_when_nothing_was_reached(self):
        self._stub(stdout=json.dumps({"ok": False, "error": "no window"}))
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["A", "B"])
        self.assertEqual(caught.exception.unfinished(2), [0, 1])

    def test_an_over_long_partial_cannot_report_negative_work(self):
        self._stub(
            stdout=json.dumps(
                {"ok": False, "error": "boom", "ttys": ["/dev/a", "/dev/b", "/dev/c"]}
            )
        )
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["A"])
        self.assertEqual(caught.exception.unfinished(1), [])

    def test_an_out_of_range_untyped_index_is_ignored(self):
        self._stub(
            stdout=json.dumps(
                {"ok": False, "error": "boom", "ttys": ["/dev/a"], "untyped": [7]}
            )
        )
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["A", "B"])
        self.assertEqual(caught.exception.unfinished(2), [1])


class MalformedPartial(DriverStub, unittest.TestCase):
    """A malformed driver response must not defeat `_call`'s fail-soft contract.

    `_call` converts every other driver problem into `ItermUnavailable`. A bare
    `list(ttys or [])` broke that here: a string became a per-character
    over-count, and an int raised TypeError from inside the `raise` statement, so
    the caller's `except ItermUnavailable` never fired and the operator got a
    traceback instead of the hand-run list.
    """

    def test_a_string_ttys_does_not_become_a_per_character_overcount(self):
        self._stub(stdout=json.dumps({"ok": False, "error": "boom", "ttys": "abc"}))
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["A", "B", "C"])
        self.assertEqual(caught.exception.ttys, [])
        self.assertEqual(caught.exception.unfinished(3), [0, 1, 2])

    def test_a_non_list_ttys_raises_ItermUnavailable_not_TypeError(self):
        self._stub(stdout=json.dumps({"ok": False, "error": "boom", "ttys": 5}))
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["A"])
        self.assertEqual(caught.exception.ttys, [])

    def test_a_tab_that_ran_nothing_is_not_reported_as_success(self):
        """The gap the first version of this fix left wide open.

        `_first_session` returning None does not raise — the loop `continue`s — so
        the batch used to complete with `ok: true`. `open_tabs` returns a flat
        list on that path, so `untyped` was discarded and the never-typed command
        was silently dropped: the very bug the fix was for, still live on the path
        that actually fires. The driver now refuses to call that a success.
        """
        self._stub(
            stdout=json.dumps(
                {
                    "ok": False,
                    "error": "1 of 3 tab(s) opened but could not be typed into",
                    "ttys": ["/dev/a", None, "/dev/c"],
                    "untyped": [1],
                }
            )
        )
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["A", "B", "C"])
        exc = caught.exception
        self.assertIn("could not be typed into", str(exc))
        # B alone — A and C really ran, so re-running them would double them.
        self.assertEqual(exc.unfinished(3), [1])

    def test_a_success_response_carrying_untyped_is_refused(self):
        """The invariant is enforced in the half that can be tested.

        The driver refuses to report success when it could not type into a tab —
        but the driver is `# pragma: no cover` and needs a live iTerm, so that
        promise is untestable. `open_tabs` returns a flat list with nowhere to put
        `untyped`, so an ok response carrying one would discard it and drop a
        command. Refusing here closes the class from the testable side.
        """
        self._stub(
            stdout=json.dumps({"ok": True, "ttys": ["/dev/a", None], "untyped": [1]})
        )
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["A", "B"])
        self.assertIn("reported success", str(caught.exception))
        self.assertEqual(caught.exception.unfinished(2), [1])

    def test_a_success_response_with_an_empty_untyped_is_fine(self):
        # The ordinary path must not be disturbed by the check above.
        self._stub(stdout=json.dumps({"ok": True, "ttys": ["/dev/a"], "untyped": []}))
        self.assertEqual(iterm_api.open_tabs(["A"]), ["/dev/a"])

    def test_a_malformed_untyped_is_ignored(self):
        self._stub(
            stdout=json.dumps(
                {
                    "ok": False,
                    "error": "boom",
                    "ttys": ["/dev/a"],
                    "untyped": ["nope", None],
                }
            )
        )
        with self.assertRaises(iterm_api.ItermUnavailable) as caught:
            iterm_api.open_tabs(["A", "B"])
        self.assertEqual(caught.exception.untyped, [])


class FirstSession(unittest.TestCase):
    """`_first_session` — the fix for a real failure on the first live run.

    `window.current_tab` is None on a window this process only just created, so
    the obvious `window.current_tab.current_session` raises `AttributeError`
    inside the async body. These fakes stand in for the shapes that matter.
    """

    class _Session:
        pass

    def _tab(self, *, sessions=None, current=None):
        tab = type("Tab", (), {})()
        tab.sessions = sessions
        tab.current_session = current
        return tab

    def _window(self, *, tabs=None, current_tab=None):
        window = type("Window", (), {})()
        window.tabs = tabs
        window.current_tab = current_tab
        return window

    def test_prefers_the_first_tabs_first_session(self):
        wanted = self._Session()
        window = self._window(tabs=[self._tab(sessions=[wanted])])
        self.assertIs(iterm_api._first_session(window), wanted)

    def test_handles_a_freshly_created_window_with_no_current_tab(self):
        # The exact shape that broke the first live dispatch.
        wanted = self._Session()
        window = self._window(tabs=[self._tab(sessions=[wanted])], current_tab=None)
        self.assertIs(iterm_api._first_session(window), wanted)

    def test_falls_back_to_current_tab_when_tabs_is_empty(self):
        wanted = self._Session()
        window = self._window(tabs=[], current_tab=self._tab(current=wanted))
        self.assertIs(iterm_api._first_session(window), wanted)

    def test_falls_back_to_a_tabs_current_session(self):
        wanted = self._Session()
        window = self._window(tabs=[self._tab(sessions=[], current=wanted)])
        self.assertIs(iterm_api._first_session(window), wanted)

    def test_no_session_anywhere_is_none_not_an_exception(self):
        # Reported as a failure line, never as a traceback in the operator's
        # face — the whole point of the fallback path.
        window = self._window(tabs=None, current_tab=None)
        self.assertIsNone(iterm_api._first_session(window))

    # --- the Tab-shaped caller: this is the blocking-bug regression guard ----

    def test_a_TAB_resolves_directly(self):
        # THE BUG THIS PINS. `open_tabs` passes a Tab, not a Window. An earlier
        # version inspected only `.tabs` / `.current_tab`, which a Tab has
        # neither of, so this returned None for every tab, the driver appended a
        # null tty and moved on WITHOUT TYPING ANYTHING — `fleet --apply` opened
        # one blank tab per in-flight issue and resumed none of them. Confirmed
        # live: a probe whose typed command would have created a marker file
        # produced the tab and no marker.
        wanted = self._Session()
        tab = self._tab(sessions=[wanted])
        self.assertIs(iterm_api._first_session(tab), wanted)

    def test_a_TAB_with_only_current_session_resolves(self):
        wanted = self._Session()
        tab = self._tab(sessions=[], current=wanted)
        self.assertIs(iterm_api._first_session(tab), wanted)

    def test_a_window_has_no_own_session_and_descends_into_its_tabs(self):
        # The two shapes are disjoint: a Window exposes no `.sessions`, so
        # adding the Tab-shaped block in front must not divert a Window away
        # from the tabs walk that was already working and is live-verified.
        wanted = self._Session()
        window = self._window(tabs=[self._tab(sessions=[wanted])], current_tab=None)
        self.assertIsNone(getattr(window, "sessions", None))
        self.assertIs(iterm_api._first_session(window), wanted)

    def test_a_tab_whose_sessions_is_None_rather_than_empty(self):
        # `or []` guards it, but the fakes only ever handed None to a Window.
        wanted = self._Session()
        tab = self._tab(sessions=None, current=wanted)
        self.assertIs(iterm_api._first_session(tab), wanted)


class FocusIsHandedBack(unittest.TestCase):
    """A dispatch must not move the operator's view.

    `async_create_tab` selects the tab it makes, so the operator lost whatever
    session they were reading mid-read. These fakes record every selection and
    every typed line, which is the whole observable contract.
    """

    def setUp(self):
        self.log = []

    def _session(self, name):
        log = self.log

        class Session:
            async def async_send_text(self, text):
                log.append(("type", name, text))

            async def async_get_variable(self, _name):
                return f"/dev/{name}"

        return Session()

    def _tab(self, name, *, fails=False):
        log = self.log
        tab = type("Tab", (), {})()
        tab.sessions = [self._session(name)]

        async def async_select(order_window_front=True):
            if fails:
                raise RuntimeError("select refused")
            log.append(("select", name, order_window_front))

        tab.async_select = async_select
        return tab

    def _window(self, names):
        log = self.log
        made = iter(names)
        test = self

        class Window:
            async def async_create_tab(self):
                name = next(made)
                log.append(("create", name))
                return test._tab(name)

        return Window()

    def test_the_original_tab_is_reselected_after_every_create(self):
        original = self._tab("home")
        ttys, untyped = [], []
        asyncio.run(
            iterm_api._open_and_type(
                self._window(["a", "b"]), original, ["A", "B"], ttys, untyped
            )
        )
        self.assertEqual(
            self.log,
            [
                ("create", "a"),
                ("select", "home", False),
                ("type", "a", "A\n"),
                ("create", "b"),
                ("select", "home", False),
                ("type", "b", "B\n"),
            ],
        )
        self.assertEqual(ttys, ["/dev/a", "/dev/b"])
        self.assertEqual(untyped, [])

    def test_reselect_never_raises_the_window(self):
        # Raising it would be a second, smaller steal; the window is already
        # where it was.
        self.assertTrue(asyncio.run(iterm_api._reselect(self._tab("home"))))
        self.assertEqual(self.log, [("select", "home", False)])

    def test_a_refused_reselect_is_counted_not_raised(self):
        # The commands were typed. Raising would put them in the retry set and
        # double them, which is far worse than a lost focus.
        self.assertFalse(
            asyncio.run(iterm_api._reselect(self._tab("home", fails=True)))
        )

    def test_nothing_to_restore_is_a_no_op_success(self):
        # A window this process created had no prior selection.
        self.assertTrue(asyncio.run(iterm_api._reselect(None)))

    def test_a_refused_reselect_still_types_every_command(self):
        original = self._tab("home", fails=True)
        ttys, untyped = [], []
        asyncio.run(
            iterm_api._open_and_type(
                self._window(["a", "b"]), original, ["A", "B"], ttys, untyped
            )
        )
        typed = [entry for entry in self.log if entry[0] == "type"]
        self.assertEqual(len(typed), 2)
        self.assertEqual(ttys, ["/dev/a", "/dev/b"])
        # Nothing may land in the retry set, or a caller would double it.
        self.assertEqual(untyped, [])


class DispatchPlacement(unittest.TestCase):
    """A dispatch lands in the background, just before a last scheduler
    tab, and hands focus back to the tab the operator was READING — not to the
    scheduler tab that dispatched."""

    def setUp(self):
        self.log = []

    def _tab(self, name, role=None, *, unreadable=False):
        log = self.log
        tab = type("Tab", (), {})()
        tab.name = name

        class Session:
            async def async_send_text(self, text):
                log.append(("type", name, text))

            async def async_get_variable(self, variable):
                if variable == "tty":
                    return f"/dev/{name}"
                if unreadable:
                    raise RuntimeError("variable unreadable")
                return role if variable == iterm_api.ROLE_VARIABLE else None

        tab.sessions = [Session()]

        async def async_select(order_window_front=True):
            log.append(("select", name, order_window_front))

        tab.async_select = async_select
        return tab

    def _window(self, tabs, current):
        log = self.log
        test = self
        window = type("Window", (), {})()
        window.tabs = tabs
        window.current_tab = current
        made = iter(range(100))

        async def async_create_tab(index=None):
            name = f"new{next(made)}"
            log.append(("create", name, index))
            return test._tab(name)

        window.async_create_tab = async_create_tab
        return window

    def test_focus_returns_to_the_selected_tab_not_the_callers(self):
        sched, reading = self._tab("schedule", "schedule"), self._tab("reading")
        window = self._window([reading, sched], current=reading)
        self.assertIs(iterm_api._focus_to_restore(window, sched), reading)

    def test_focus_falls_back_to_the_callers_tab_with_no_selection(self):
        sched = self._tab("schedule", "schedule")
        window = self._window([sched], current=None)
        self.assertIs(iterm_api._focus_to_restore(window, sched), sched)

    def _worker_index(self, window):
        roles = asyncio.run(iterm_api._tab_roles(window))
        return iterm_api.insert_index(roles, None)

    def test_a_last_scheduler_tab_takes_new_tabs_before_it(self):
        tabs = [self._tab("a"), self._tab("b"), self._tab("schedule", "schedule")]
        window = self._window(tabs, current=tabs[0])
        self.assertEqual(self._worker_index(window), 2)

    def test_the_scheduler_and_curator_tabs_both_stay_right_of_new_tabs(self):
        tabs = [
            self._tab("a"),
            self._tab("schedule", "schedule"),
            self._tab("curate", "curate"),
        ]
        window = self._window(tabs, current=tabs[0])
        self.assertEqual(self._worker_index(window), 1)

    def test_a_worker_kind_is_no_daily_role(self):
        # The `issue` launcher marks a worker's tab with its kind, in the
        # same variable; placement must still read it as a worker's.
        tabs = [self._tab(kind, kind) for kind in ("task", "chore", "architect")]
        roles = asyncio.run(iterm_api._tab_roles(self._window(tabs, tabs[0])))
        self.assertEqual(roles, [None, None, None])

    def test_a_split_tab_with_two_roles_reads_as_the_curators(self):
        tab = self._tab("split", "schedule")
        tab.sessions = tab.sessions + self._tab("other", "curate").sessions
        self.assertEqual(asyncio.run(iterm_api._tab_role(tab)), "curate")

    def test_the_pre_rename_auditor_role_reads_as_the_auditor(self):
        # REMOVE-ALIAS(ENG-2989): a tab opened before the rename still carries
        # `analyze`, which the placement reads as the new role.
        tab = self._tab("old", "analyze")
        self.assertEqual(asyncio.run(iterm_api._tab_role(tab)), iterm_api.AUDIT_ROLE)

    def test_a_lone_last_curator_tab_takes_new_tabs_before_it(self):
        tabs = [self._tab("a"), self._tab("curate", "curate")]
        window = self._window(tabs, current=tabs[0])
        self.assertEqual(self._worker_index(window), 1)

    def test_a_scheduler_tab_not_last_leaves_the_default(self):
        # It is in an attention group first in the window; appending is the resting order.
        tabs = [self._tab("schedule", "schedule"), self._tab("a")]
        window = self._window(tabs, current=tabs[0])
        self.assertIsNone(self._worker_index(window))

    def test_no_scheduler_tab_or_no_tabs_leaves_the_default(self):
        tabs = [self._tab("a"), self._tab("b", "task")]
        self.assertIsNone(self._worker_index(self._window(tabs, tabs[0])))
        self.assertIsNone(self._worker_index(self._window([], None)))

    def test_an_unreadable_role_is_not_a_scheduler_tab(self):
        tabs = [self._tab("a"), self._tab("schedule", "schedule", unreadable=True)]
        window = self._window(tabs, current=tabs[0])
        self.assertIsNone(self._worker_index(window))

    def test_a_curator_tab_opens_last(self):
        self.assertIsNone(
            iterm_api.insert_index([None, "schedule", "curate"], "curate")
        )

    def test_a_scheduler_tab_opens_before_the_last_curator_tab(self):
        # Past an auditor already resting there, and past a worker at the edge.
        self.assertEqual(
            iterm_api.insert_index([None, "audit", "curate"], "schedule"), 2
        )
        self.assertEqual(
            iterm_api.insert_index(["curate", None, "curate", None], "schedule"), 2
        )

    def test_a_daily_role_with_no_curator_tab_takes_a_workers_place(self):
        self.assertEqual(iterm_api.insert_index([None, "schedule"], "audit"), 1)
        self.assertIsNone(iterm_api.insert_index([None], "audit"))

    def test_a_worker_opens_left_of_every_daily_role_at_the_edge(self):
        self.assertEqual(
            iterm_api.insert_index([None, "audit", "schedule", "curate"], None), 1
        )

    def test_a_curate_audit_batch_puts_the_auditor_left_of_the_curator(self):
        # The new curator tab's shell has not set its role yet, so the batch
        # books it — the pre-launch's own dispatch.
        typed = self._tab("typed")
        window = self._window([typed], current=typed)
        tab_roles = asyncio.run(iterm_api._tab_roles(window))
        ttys, untyped = [], []
        asyncio.run(
            iterm_api._open_and_type(
                window,
                typed,
                ["curate", "audit"],
                ttys,
                untyped,
                tab_roles,
                ["curate", "audit"],
            )
        )
        creates = [entry for entry in self.log if entry[0] == "create"]
        self.assertEqual(creates, [("create", "new0", None), ("create", "new1", 1)])
        self.assertEqual(tab_roles, [None, "audit", "curate"])

    def test_a_batch_fills_left_of_the_scheduler_tab_in_order(self):
        reading, sched = self._tab("reading"), self._tab("schedule", "schedule")
        window = self._window([reading, sched], current=reading)
        original = iterm_api._focus_to_restore(window, sched)
        tab_roles = asyncio.run(iterm_api._tab_roles(window))
        ttys, untyped = [], []
        asyncio.run(
            iterm_api._open_and_type(
                window, original, ["A", "B"], ttys, untyped, tab_roles
            )
        )
        # Index 1 then 2: each insert pushes the scheduler tab one later, so
        # A comes before B and both come before the scheduler tab.
        self.assertEqual(
            self.log,
            [
                ("create", "new0", 1),
                ("select", "reading", False),
                ("type", "new0", "A\n"),
                ("create", "new1", 2),
                ("select", "reading", False),
                ("type", "new1", "B\n"),
            ],
        )
        self.assertEqual(untyped, [])


class CallerTty(unittest.TestCase):
    """The caller's tty is found up the process tree, never on its own streams."""

    @staticmethod
    def _ps(rows):
        return lambda pid: rows.get(pid)

    def test_climbs_past_parents_without_a_tty_to_the_first_tty(self):
        # The measured shape: the harness's shell has no tty, `claude` does.
        rows = {100: (64443, "??"), 64443: (45844, "ttys022")}
        self.assertEqual(iterm_api.caller_tty(100, ps=self._ps(rows)), "/dev/ttys022")

    def test_a_direct_terminal_caller_resolves_at_the_first_hop(self):
        rows = {100: (99, "ttys004")}
        self.assertEqual(iterm_api.caller_tty(100, ps=self._ps(rows)), "/dev/ttys004")

    def test_no_tty_anywhere_up_to_launchd_is_none(self):
        rows = {100: (50, "??"), 50: (1, "??")}
        self.assertIsNone(iterm_api.caller_tty(100, ps=self._ps(rows)))

    def test_an_unanswerable_ps_is_none(self):
        self.assertIsNone(iterm_api.caller_tty(100, ps=self._ps({})))

    def test_a_self_parented_row_cannot_loop(self):
        self.assertIsNone(iterm_api.caller_tty(100, ps=self._ps({100: (100, "??")})))

    def test_a_ps_cycle_is_bounded(self):
        rows = {100: (200, "?"), 200: (100, "?")}
        self.assertIsNone(iterm_api.caller_tty(100, ps=self._ps(rows)))

    def test_an_already_full_path_is_not_prefixed_twice(self):
        rows = {100: (99, "/dev/ttys004")}
        self.assertEqual(iterm_api.caller_tty(100, ps=self._ps(rows)), "/dev/ttys004")


class PsRow(unittest.TestCase):
    """`_ps_row` parses one `ps -o ppid=,tty=` line, or says it cannot."""

    def _stub(self, *, stdout="", raises=None):
        self.addCleanup(setattr, iterm_api, "subprocess", iterm_api.subprocess)
        real = iterm_api.subprocess
        self.argv = None

        def run(argv, **_kwargs):
            self.argv = argv
            if raises is not None:
                raise raises
            completed = type("Completed", (), {})()
            completed.stdout = stdout
            return completed

        stub = type("Subprocess", (), {})()
        stub.run = run
        stub.TimeoutExpired = real.TimeoutExpired
        iterm_api.subprocess = stub

    def test_parses_the_parent_and_the_tty(self):
        self._stub(stdout=" 64443 ??\n")
        self.assertEqual(iterm_api._ps_row(100), (64443, "??"))
        self.assertEqual(self.argv[-2:], ["-p", "100"])

    def test_a_dead_pid_prints_nothing_and_is_none(self):
        self._stub(stdout="")
        self.assertIsNone(iterm_api._ps_row(100))

    def test_a_non_numeric_parent_is_none(self):
        self._stub(stdout="PPID TT\n")
        self.assertIsNone(iterm_api._ps_row(100))

    def test_a_timeout_is_none_not_raised(self):
        self._stub(raises=iterm_api.subprocess.TimeoutExpired("ps", 5))
        self.assertIsNone(iterm_api._ps_row(100))

    def test_a_missing_ps_is_none_not_raised(self):
        self._stub(raises=OSError("no ps"))
        self.assertIsNone(iterm_api._ps_row(100))


class CallerWindow(unittest.TestCase):
    """Tabs go to the window holding the caller, not the one with focus."""

    def setUp(self):
        self.log = []

    def _session(self, tty, *, unreadable=False):
        log = self.log

        class Session:
            async def async_send_text(self, text):
                log.append(("type", tty, text))

            async def async_get_variable(self, _name):
                if unreadable:
                    raise RuntimeError("variable unreadable")
                return tty

        return Session()

    def _tab(self, name, ttys, *, unreadable=False):
        log = self.log
        tab = type("Tab", (), {})()
        tab.name = name
        tab.sessions = [self._session(t, unreadable=unreadable) for t in ttys]

        async def async_select(order_window_front=True):
            log.append(("select", name, order_window_front))

        tab.async_select = async_select
        return tab

    def _window(self, name, tabs):
        log = self.log
        test = self
        window = type("Window", (), {})()
        window.name = name
        window.tabs = tabs
        window.current_tab = tabs[0] if tabs else None
        made = iter(range(100))

        async def async_create_tab():
            tab = test._tab(f"{name}-new{next(made)}", [f"/dev/{name}-new"])
            log.append(("create", name))
            return tab

        window.async_create_tab = async_create_tab
        return window

    def _two_windows(self):
        # The incident: the demo window is CURRENT (listed first, as iTerm's
        # focused would be); the caller sits in the other one, in a second tab.
        demo = self._window("demo", [self._tab("demo-1", ["/dev/ttys001"])])
        planning = self._window(
            "planning",
            [
                self._tab("planning-1", ["/dev/ttys010"]),
                self._tab("planning-2", ["/dev/ttys011", "/dev/ttys022"]),
            ],
        )
        return demo, planning

    def test_finds_the_window_and_tab_holding_the_callers_session(self):
        demo, planning = self._two_windows()
        window, tab = asyncio.run(
            iterm_api._caller_window([demo, planning], "/dev/ttys022")
        )
        self.assertIs(window, planning)
        self.assertEqual(tab.name, "planning-2")

    def test_tabs_open_in_the_callers_window_and_focus_returns_to_its_tab(self):
        demo, planning = self._two_windows()
        window, original = asyncio.run(
            iterm_api._caller_window([demo, planning], "/dev/ttys022")
        )
        ttys, untyped = [], []
        asyncio.run(
            iterm_api._open_and_type(window, original, ["A", "B"], ttys, untyped)
        )
        created = [entry[1] for entry in self.log if entry[0] == "create"]
        selected = {entry[1] for entry in self.log if entry[0] == "select"}
        self.assertEqual(created, ["planning", "planning"])
        # The caller's tab — not the window's first, and never the demo's.
        self.assertEqual(selected, {"planning-2"})
        self.assertEqual(untyped, [])

    def test_no_matching_session_is_none_so_the_driver_falls_back(self):
        demo, planning = self._two_windows()
        self.assertEqual(
            asyncio.run(iterm_api._caller_window([demo, planning], "/dev/ttys099")),
            (None, None),
        )

    def test_no_tty_skips_the_walk(self):
        demo, _ = self._two_windows()
        self.assertEqual(
            asyncio.run(iterm_api._caller_window([demo], None)), (None, None)
        )

    def test_an_unreadable_session_is_skipped_not_fatal(self):
        broken = self._window("broken", [self._tab("b", ["x"], unreadable=True)])
        _, planning = self._two_windows()
        window, _ = asyncio.run(
            iterm_api._caller_window([broken, planning], "/dev/ttys010")
        )
        self.assertIs(window, planning)


class MoveToFirst(DriverStub, unittest.TestCase):
    """The park move to first: one driver op, every failure a ``False``."""

    def test_the_request_names_the_op_and_the_tty(self):
        self._stub(stdout=json.dumps({"ok": True, "moved": True}))
        self.assertTrue(iterm_api.move_to_first("/dev/ttys007"))
        self.assertEqual(
            self.sent_request(), {"op": "move_to_first", "tty": "/dev/ttys007"}
        )

    def test_a_driver_failure_is_false_not_a_raise(self):
        self._stub(stdout=json.dumps({"ok": False, "error": "no window"}))
        self.assertFalse(iterm_api.move_to_first("/dev/ttys007"))

    def test_an_unavailable_iterm_is_false(self):
        self._stub(stdout="", preflight="disabled")
        self.assertFalse(iterm_api.move_to_first("/dev/ttys007"))


class FirstOrder(unittest.TestCase):
    def test_the_target_moves_to_the_front_in_order(self):
        a, b, c = object(), object(), object()
        self.assertEqual(iterm_api.first_order([a, b, c], c), [c, a, b])

    def test_no_reorder_when_first_or_absent(self):
        a, b = object(), object()
        self.assertIsNone(iterm_api.first_order([a, b], a))
        self.assertIsNone(iterm_api.first_order([a, b], object()))


class MarkAttention(unittest.TestCase):
    """The argv handed to the attend script, read back from a stand-in script
    that records it, so the real subprocess path runs."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.argv_file = Path(tmp.name) / "argv"
        fake = Path(tmp.name) / "iterm-attend.sh"
        fake.write_text(
            f'#!/bin/bash\necho "$*" >"{self.argv_file}"\n', encoding="utf-8"
        )
        fake.chmod(0o755)
        self.addCleanup(setattr, iterm_api, "ATTEND_SCRIPT", iterm_api.ATTEND_SCRIPT)
        iterm_api.ATTEND_SCRIPT = fake
        # The fake script stands in for the real one, so the switch can
        # be off here.
        dev_config_fixture.use(self, {iterm_api.DISABLED_KEY: False})

    def argv(self) -> str:
        return self.argv_file.read_text(encoding="utf-8").strip()

    def test_a_launched_tab_gets_a_plain_mark(self):
        self.assertTrue(iterm_api.mark_attention("/dev/ttys009"))
        self.assertEqual(self.argv(), "--tty /dev/ttys009 --mark")

    def test_a_parked_tab_adds_the_flag(self):
        self.assertTrue(iterm_api.mark_attention("/dev/ttys009", parked=True))
        self.assertEqual(self.argv(), "--tty /dev/ttys009 --mark --parked")

    def test_the_disable_switch_marks_nothing(self):
        dev_config_fixture.use(self, {iterm_api.DISABLED_KEY: True})
        self.assertFalse(iterm_api.mark_attention("/dev/ttys009", parked=True))
        self.assertFalse(self.argv_file.exists())
        self.assertIn(iterm_api.DISABLED_KEY, iterm_api.preflight())

    def test_an_unreadable_dev_config_fails_closed(self):
        dev_config_fixture.use(self).write_text("[iterm\n", encoding="utf-8")
        self.assertFalse(iterm_api.mark_attention("/dev/ttys009"))
        self.assertFalse(self.argv_file.exists())
        self.assertIn("unreadable", iterm_api.preflight())

    def test_the_run_fixture_keeps_automation_off(self):
        dev_config_fixture.use(self)  # a case's file holds the switch too
        self.assertIsNotNone(iterm_api.disabled_reason())


class SignalParked(unittest.TestCase):
    def _patch(self, mark, move):
        for name in ("mark_attention", "move_to_first", "caller_tty"):
            self.addCleanup(setattr, iterm_api, name, getattr(iterm_api, name))
        self.marks = []

        def fake_mark(tty, parked=False):
            self.marks.append((tty, parked))
            return mark

        iterm_api.mark_attention = fake_mark
        iterm_api.move_to_first = lambda tty: move
        iterm_api.caller_tty = lambda: "/dev/ttys-caller"

    def test_full_success_reports_nothing(self):
        self._patch(True, True)
        self.assertEqual(iterm_api.signal_parked(), [])

    def test_the_mark_is_a_parked_one(self):
        self._patch(True, True)
        iterm_api.signal_parked()
        self.assertEqual(self.marks, [("/dev/ttys-caller", True)])

    def test_each_miss_is_one_line(self):
        self._patch(False, False)
        misses = iterm_api.signal_parked("/dev/ttys009")
        self.assertEqual(len(misses), 2)
        self.assertIn("mark", misses[0])
        self.assertEqual(misses[1], "could not move /dev/ttys009")

    def test_no_tty_leaves_the_tab(self):
        self._patch(True, True)
        iterm_api.caller_tty = lambda: None
        self.assertEqual(len(iterm_api.signal_parked()), 1)


class RaiseNeed(unittest.TestCase):
    """`need` writes the per-tty flag the tab painter reads at a Stop."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.prefix = os.path.join(tmp.name, "iterm-color-")
        old = os.environ.get(iterm_api.STATE_PREFIX_ENV)
        os.environ[iterm_api.STATE_PREFIX_ENV] = self.prefix
        if old is None:
            self.addCleanup(os.environ.pop, iterm_api.STATE_PREFIX_ENV, None)
        else:
            self.addCleanup(os.environ.__setitem__, iterm_api.STATE_PREFIX_ENV, old)
        self.addCleanup(setattr, iterm_api, "caller_tty", iterm_api.caller_tty)
        iterm_api.caller_tty = lambda: "/dev/ttys042"

    def test_the_flag_lands_where_the_painter_reads_it(self):
        line = iterm_api.raise_need()
        self.assertTrue(Path(f"{self.prefix}ttys042.need").exists())
        self.assertIn("/dev/ttys042", line)

    def test_raising_it_twice_is_harmless(self):
        iterm_api.raise_need()
        iterm_api.raise_need()
        self.assertTrue(Path(f"{self.prefix}ttys042.need").exists())

    def test_no_tty_writes_nothing(self):
        iterm_api.caller_tty = lambda: None
        self.assertIn("not raised", iterm_api.raise_need())
        self.assertEqual(os.listdir(os.path.dirname(self.prefix)), [])

    def test_the_cli_verb_reports_and_exits_zero(self):
        # The exact command the convention names; with no tty in a test run it
        # reports rather than raising, and still exits 0.
        script = Path(iterm_api.__file__).resolve()
        need = subprocess.run(
            [sys.executable, str(script), "need"],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, iterm_api.STATE_PREFIX_ENV: self.prefix},
        )
        self.assertEqual(need.returncode, 0, need.stderr)
        self.assertTrue(need.stdout.startswith("need: "), need.stdout)
        bare = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(bare.returncode, 2)


class DoneAskMark(unittest.TestCase):
    """`done-ask` writes the sentinel the reorderer reads; `done-clear`
    removes it."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.prefix = os.path.join(tmp.name, "iterm-color-")
        patcher = mock.patch.dict(os.environ, {iterm_api.STATE_PREFIX_ENV: self.prefix})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(setattr, iterm_api, "caller_tty", iterm_api.caller_tty)
        iterm_api.caller_tty = lambda: "/dev/ttys042"

    def test_the_mark_holds_the_session_uuid(self):
        with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "w0t1p0:ABC-123"}):
            line = iterm_api.mark_done_ask()
        path = Path(f"{self.prefix}ttys042.doneask")
        self.assertEqual(path.read_text(encoding="utf-8"), "ABC-123\n")
        self.assertIn("/dev/ttys042", line)

    def test_clearing_removes_it_and_is_harmless_twice(self):
        iterm_api.mark_done_ask()
        iterm_api.clear_done_ask()
        iterm_api.clear_done_ask()
        self.assertFalse(Path(f"{self.prefix}ttys042.doneask").exists())

    def test_no_tty_writes_nothing(self):
        iterm_api.caller_tty = lambda: None
        self.assertIn("not written", iterm_api.mark_done_ask())
        self.assertEqual(os.listdir(os.path.dirname(self.prefix)), [])


if __name__ == "__main__":
    unittest.main()
