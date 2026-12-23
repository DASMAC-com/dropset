#!/usr/bin/env python3
"""Unit tests for `secrets_handoff.py` and its two givers (stdlib unittest).

The pipes are real FIFOs under a temporary state directory, and a thread
stands in for the launcher, reading the pipe as `_dropset_handoff_take` does: a
blocking open, then the payload to EOF. The shell side, `_dropset_handoff_take`, is
covered in `test_shell_launcher.py`.

**No value is ever shown.** Every path here — success, timeout, dry run and a
forced exception — captures each output stream and searches it for the stub
values.
"""

from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import threading
import time
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import fleet_resume
import iterm_api
import secrets_handoff
import session_dispatch
import verb_check
from tests import dev_config_fixture
from tests.test_session_dispatch import (
    FLEET,
    Readings,
    fake_resolve,
    reading,
    stub_gate,
)

#: The stub values; no output stream may ever carry one.
LINEAR = "lin_api_STUB_VALUE_1"
GITHUB = "github_pat_STUB_VALUE_2"
BEDROCK = "BEDROCK_STUB_VALUE_3"
STUBS = (LINEAR, GITHUB, BEDROCK)
#: The two keys, with the Bedrock token's slots blanked, so a session running
#: this suite on Bedrock never hands its own token over. The off switch is the
#: run fixture's: unset, so the hand-off is on.
ENV = {
    "DROPSET_LINEAR_API_KEY": LINEAR,
    "DROPSET_GITHUB_MCP_PAT": GITHUB,
    "AWS_BEARER_TOKEN_BEDROCK": "",
    secrets_handoff.HANDOVER: "",
}
TWO_KEYS = f"DROPSET_LINEAR_API_KEY={LINEAR}\nDROPSET_GITHUB_MCP_PAT={GITHUB}\n"


class Reader:
    """A launcher stand-in: open ``path`` (blocking, as `head` does) once it
    exists, and read to EOF."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: bytes | None = None
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self) -> None:
        for _ in range(200):
            if self.path.exists():
                break
            threading.Event().wait(0.01)
        else:
            return
        with open(self.path, "rb") as pipe:
            self.data = pipe.read()

    def join(self) -> bytes | None:
        self.thread.join(5)
        return self.data


class Base(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.state = Path(scratch.name)

    def assert_shows_no_value(self, *streams: str) -> None:
        for text in streams:
            for value in STUBS:
                self.assertNotIn(value, text)
            # Nor a fragment a formatter could leave behind.
            self.assertNotIn("STUB_VALUE", text)


class Payload(unittest.TestCase):
    def test_carries_what_the_process_holds(self):
        data, names = secrets_handoff.payload(ENV)
        self.assertEqual(names, ["DROPSET_LINEAR_API_KEY", "DROPSET_GITHUB_MCP_PAT"])
        self.assertEqual(data, TWO_KEYS.encode())

    def test_a_bedrock_session_hands_its_token_over(self):
        data, names = secrets_handoff.payload(
            {**ENV, "AWS_BEARER_TOKEN_BEDROCK": BEDROCK}
        )
        self.assertEqual(names, list(secrets_handoff.NAMES))
        self.assertEqual(
            data, f"{TWO_KEYS}AWS_BEARER_TOKEN_BEDROCK={BEDROCK}\n".encode()
        )

    def test_a_subscription_session_hands_on_the_token_it_only_carries(self):
        data, names = secrets_handoff.payload(
            {**ENV, secrets_handoff.HANDOVER: BEDROCK}
        )
        self.assertIn("AWS_BEARER_TOKEN_BEDROCK", names)
        # Under the token's own name, never the hand-over name.
        self.assertIn(f"AWS_BEARER_TOKEN_BEDROCK={BEDROCK}\n".encode(), data)
        self.assertNotIn(secrets_handoff.HANDOVER.encode(), data)

    def test_the_exported_token_wins_over_the_carried_one(self):
        data, _ = secrets_handoff.payload(
            {
                **ENV,
                "AWS_BEARER_TOKEN_BEDROCK": BEDROCK,
                secrets_handoff.HANDOVER: "other_STUB_VALUE_4",
            }
        )
        self.assertIn(BEDROCK.encode(), data)
        self.assertNotIn(b"other_STUB_VALUE_4", data)

    def test_the_off_switch_hands_nothing_over(self):
        env = {**ENV, "AWS_BEARER_TOKEN_BEDROCK": BEDROCK}
        for off in (0, "0"):
            with self.subTest(off=off):
                with dev_config_fixture.applied({"fleet.secrets_handoff": off}):
                    self.assertEqual(secrets_handoff.payload(env), (b"", []))
        # Any other value leaves it on, default on.
        for on in (None, 1, "1", "on"):
            with self.subTest(on=on):
                values = {} if on is None else {"fleet.secrets_handoff": on}
                with dev_config_fixture.applied(values):
                    _, names = secrets_handoff.payload(env)
                self.assertEqual(names, list(secrets_handoff.NAMES))

    def test_an_unreadable_dev_config_hands_nothing_over(self):
        # Off is the safe side: the launcher reads 1Password itself.
        with dev_config_fixture.applied() as path:
            path.write_text("[fleet\n", encoding="utf-8")
            self.assertEqual(secrets_handoff.payload(ENV), (b"", []))

    def test_a_secret_the_process_lacks_is_left_to_the_launcher(self):
        data, names = secrets_handoff.payload({"DROPSET_GITHUB_MCP_PAT": GITHUB})
        self.assertEqual(names, ["DROPSET_GITHUB_MCP_PAT"])
        self.assertNotIn(b"LINEAR", data)

    def test_a_value_that_is_not_one_printable_token_is_not_sent(self):
        for bad in ("", "two words", "line\nbreak", "café"):
            with self.subTest(bad=bad):
                _, names = secrets_handoff.payload({"DROPSET_LINEAR_API_KEY": bad})
                self.assertEqual(names, [])

    def test_an_oversized_payload_sends_nothing(self):
        huge = "x" * (secrets_handoff.MAX_BYTES + 1)
        self.assertEqual(
            secrets_handoff.payload({"DROPSET_LINEAR_API_KEY": huge}), (b"", [])
        )

    def test_the_bedrock_token_is_on_the_fixed_list(self):
        self.assertIn(secrets_handoff.BEDROCK, secrets_handoff.NAMES)
        self.assertNotIn(secrets_handoff.HANDOVER, secrets_handoff.NAMES)


class HandoffTest(Base):
    def handoff(self, keys, env=ENV, timeout=0.3):
        return secrets_handoff.Handoff(
            self.state, keys, env=env, timeout=timeout, poll=0.01
        )

    def test_each_launch_reads_its_own_pipe_once_and_the_pipe_goes(self):
        handoff = self.handoff(["1234", "schedule"])
        self.assertEqual(handoff.open(), [])
        directory = secrets_handoff.handoff_dir(self.state)
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        for key in ("1234", "schedule"):
            info = secrets_handoff.fifo_path(self.state, key).stat()
            self.assertTrue(stat.S_ISFIFO(info.st_mode))
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        readers = [
            Reader(secrets_handoff.fifo_path(self.state, key))
            for key in ("1234", "schedule")
        ]
        notes = handoff.finish()
        expected = f"DROPSET_LINEAR_API_KEY={LINEAR}\nDROPSET_GITHUB_MCP_PAT={GITHUB}\n".encode()
        self.assertEqual([r.join() for r in readers], [expected, expected])
        self.assertEqual(list(directory.iterdir()), [])
        self.assertEqual(
            notes,
            [
                "secrets handed to 1234, schedule (DROPSET_LINEAR_API_KEY, DROPSET_GITHUB_MCP_PAT)"
            ],
        )
        self.assert_shows_no_value(*notes)

    def test_the_note_names_keys_in_dispatch_order_whoever_reads_first(self):
        handoff = self.handoff(["1234", "schedule"])
        handoff.open()
        # The second tab's launcher drains its pipe before the first starts.
        Reader(secrets_handoff.fifo_path(self.state, "schedule")).join()
        first = Reader(secrets_handoff.fifo_path(self.state, "1234"))
        notes = handoff.finish()
        first.join()
        self.assertEqual(handoff.taken, ["schedule", "1234"])
        self.assertEqual(
            notes,
            [
                "secrets handed to 1234, schedule (DROPSET_LINEAR_API_KEY, DROPSET_GITHUB_MCP_PAT)"
            ],
        )

    def test_no_reader_times_out_and_removes_the_pipe(self):
        handoff = self.handoff(["1234"])
        handoff.open()
        notes = handoff.finish()
        self.assertFalse(secrets_handoff.fifo_path(self.state, "1234").exists())
        self.assertEqual(len(notes), 1)
        self.assertIn(
            "1234 (DROPSET_LINEAR_API_KEY, DROPSET_GITHUB_MCP_PAT) not taken within 0.3s; pipe removed",
            notes[0],
        )
        self.assert_shows_no_value(*notes)

    def test_a_carried_bedrock_token_is_handed_and_never_shown(self):
        # A subscription dispatcher: the token in flight from `HANDOVER`.
        carried = {**ENV, secrets_handoff.HANDOVER: BEDROCK}
        handoff = self.handoff(["1234", "56"], env=carried)
        handoff.open()
        reader = Reader(secrets_handoff.fifo_path(self.state, "1234"))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            notes = handoff.finish()
        self.assertEqual(
            reader.join(), f"{TWO_KEYS}AWS_BEARER_TOKEN_BEDROCK={BEDROCK}\n".encode()
        )
        # The taken note and the timed-out one both name the token, never it.
        self.assertEqual(len(notes), 2)
        self.assertTrue(all("AWS_BEARER_TOKEN_BEDROCK" in note for note in notes))
        self.assert_shows_no_value(*notes, out.getvalue(), err.getvalue())

    def test_a_stale_pipe_from_a_dead_giver_is_replaced(self):
        directory = secrets_handoff.handoff_dir(self.state)
        directory.mkdir(mode=0o700)
        stale = secrets_handoff.fifo_path(self.state, "1234")
        os.mkfifo(stale)
        handoff = self.handoff(["1234"])
        handoff.open()
        reader = Reader(stale)
        handoff.finish()
        self.assertIn(b"DROPSET_GITHUB_MCP_PAT=", reader.join())

    def test_nothing_to_hand_over_makes_no_pipe(self):
        handoff = self.handoff(["1234"], env={})
        self.assertEqual(handoff.open(), [])
        self.assertEqual(handoff.finish(), [])
        self.assertFalse(secrets_handoff.handoff_dir(self.state).exists())

    def test_a_directory_others_can_enter_is_tightened(self):
        directory = secrets_handoff.handoff_dir(self.state)
        directory.mkdir(mode=0o755)
        directory.chmod(0o755)
        handoff = self.handoff(["1234"])
        handoff.open()
        handoff.finish()
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)

    def test_a_symlinked_directory_turns_the_hand_off_off(self):
        elsewhere = self.state / "elsewhere"
        elsewhere.mkdir()
        secrets_handoff.handoff_dir(self.state).symlink_to(elsewhere)
        handoff = self.handoff(["1234"])
        notes = handoff.open() + handoff.finish()
        self.assertIn("secrets hand-off off", notes[0])
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_a_forced_exception_is_named_by_class_alone(self):
        def boom(*_args):
            raise RuntimeError(f"leak {LINEAR}")

        handoff = self.handoff(["1234"])
        handoff.open()
        reader = Reader(secrets_handoff.fifo_path(self.state, "1234"))
        with unittest.mock.patch.object(secrets_handoff.os, "write", boom):
            notes = handoff.finish()
        reader.join()
        self.assertIn("secrets hand-off failed (RuntimeError)", notes[0])
        self.assertFalse(secrets_handoff.fifo_path(self.state, "1234").exists())
        self.assert_shows_no_value(*notes)

    def test_a_vanished_pipe_drops_its_key_alone(self):
        # One pipe removed under the writer (a later giver, or a launcher's
        # timeout); the other launch is still served.
        handoff = self.handoff(["1234", "56"], timeout=1.0)
        handoff.open()
        secrets_handoff.fifo_path(self.state, "1234").unlink()
        reader = Reader(secrets_handoff.fifo_path(self.state, "56"))
        notes = handoff.finish()
        self.assertIn(b"DROPSET_LINEAR_API_KEY=", reader.join())
        self.assertEqual(handoff.taken, ["56"])
        self.assertIn(
            "for 1234 (DROPSET_LINEAR_API_KEY, DROPSET_GITHUB_MCP_PAT) lost", notes[0]
        )
        self.assertFalse(any("failed" in note for note in notes))
        self.assert_shows_no_value(*notes)

    def test_an_aborted_finish_stops_waiting_at_once(self):
        handoff = self.handoff(["1234"], timeout=30.0)
        handoff.open()
        started = time.monotonic()
        notes = handoff.finish(abort=True)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertFalse(secrets_handoff.fifo_path(self.state, "1234").exists())
        self.assertIn("not taken within 0s", notes[0])


class Givers(Base):
    """Both givers end to end, every output stream captured."""

    def setUp(self) -> None:
        super().setUp()
        for target, name, value in (
            (verb_check, "resolve", fake_resolve),
            (session_dispatch, "recorded_role", lambda _d, _n: None),
            (secrets_handoff, "WRITE_TIMEOUT_S", 0.3),
            (secrets_handoff, "POLL_S", 0.01),
            (iterm_api, "mark_attention", lambda _tty: True),
            (iterm_api, "session_names", lambda: []),
        ):
            patcher = unittest.mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = unittest.mock.patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.readers: list[Reader] = []

    def tabs(self, state: Path, *, launch=True, error=None):
        """A stand-in for `iterm_api.open_tabs` whose tabs run the launcher
        (a reader on each typed verb's own pipe) unless ``launch`` is false."""

        def fake(commands, roles=None):
            if launch:
                self.readers += [
                    Reader(
                        secrets_handoff.fifo_path(
                            state, session_dispatch.handoff_key(command.split())
                        )
                    )
                    for command in commands
                ]
            if error:
                raise error
            return [f"/dev/ttys{n}" for n, _ in enumerate(commands)]

        patcher = unittest.mock.patch.object(iterm_api, "open_tabs", fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def dispatch(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = session_dispatch.run(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_a_dispatch_hands_each_tab_its_own_pipe(self):
        _, state = stub_gate(self)
        self.tabs(state)
        rc, out, err = self.dispatch(["issue", "1234", "+", "schedule"])
        self.assertEqual(rc, 0, err)
        got = [reader.join() for reader in self.readers]
        self.assertEqual(len(got), 2)
        self.assertTrue(all(data and LINEAR.encode() in data for data in got))
        self.assertIn("secrets handed to 1234 (", err)
        self.assertIn("secrets handed to schedule (", err)
        self.assertFalse(any(secrets_handoff.handoff_dir(state).iterdir()))
        self.assert_shows_no_value(out, err)

    def test_a_dispatch_whose_tab_never_launches_removes_the_pipe(self):
        _, state = stub_gate(self)
        self.tabs(state, launch=False)
        rc, out, err = self.dispatch(["issue", "1234"])
        self.assertEqual(rc, 0, err)
        self.assertIn(
            "1234 (DROPSET_LINEAR_API_KEY, DROPSET_GITHUB_MCP_PAT) not taken within 0.3s; pipe removed",
            err,
        )
        self.assertFalse(secrets_handoff.fifo_path(state, "1234").exists())
        self.assert_shows_no_value(out, err)

    def test_a_dry_run_names_the_secrets_and_makes_no_pipe(self):
        _, state = stub_gate(self)
        rc, out, err = self.dispatch(["--dry-run", "issue", "1234"])
        self.assertEqual(rc, 0, err)
        self.assertIn("handed DROPSET_LINEAR_API_KEY, DROPSET_GITHUB_MCP_PAT", err)
        self.assertFalse(secrets_handoff.handoff_dir(state).exists())
        self.assert_shows_no_value(out, err)

    def test_a_driver_failure_still_removes_every_pipe(self):
        _, state = stub_gate(self)
        self.tabs(state, launch=False, error=iterm_api.ItermUnavailable("x"))
        rc, out, err = self.dispatch(["issue", "1234"])
        self.assertEqual(rc, 1)
        self.assertFalse(secrets_handoff.fifo_path(state, "1234").exists())
        self.assert_shows_no_value(out, err)

    def test_a_driver_failure_after_typing_still_serves_the_tab(self):
        # The driver typed the verb, then failed: that tab still runs its
        # launcher, so its pipe keeps the usual bound rather than going at once.
        _, state = stub_gate(self)
        self.tabs(state, error=iterm_api.ItermUnavailable("x", ttys=["/dev/a"]))
        rc, out, err = self.dispatch(["issue", "1234"])
        self.assertEqual(rc, 1)
        self.assertIn(LINEAR.encode(), self.readers[0].join())
        self.assertIn("secrets handed to 1234", err)
        self.assert_shows_no_value(out, err)

    def test_a_forced_exception_in_the_writer_shows_no_value(self):
        _, state = stub_gate(self)
        self.tabs(state)

        def boom(*_args):
            raise ValueError(f"{GITHUB} {os.environ}")

        with unittest.mock.patch.object(secrets_handoff.os, "write", boom):
            rc, out, err = self.dispatch(["issue", "1234"])
        self.assertEqual(rc, 0, err)
        self.assertIn("secrets hand-off failed (ValueError)", err)
        self.assert_shows_no_value(out, err)

    def test_the_picker_is_handed_nothing(self):
        self.assertIsNone(session_dispatch.handoff_key(["issue", "resume"]))
        self.assertEqual(session_dispatch.handoff_key(["issue", "eng-56"]), "56")
        self.assertEqual(session_dispatch.handoff_key(["curate"]), "curate")

    def fleet(self, state: Path, apply: bool = True):
        """Run `fleet_resume.py` over one in-flight issue. As in
        `test_fleet_resume.Cli`, the dev config holds the fixture's knobs and
        the machine reads green."""
        out, err = io.StringIO(), io.StringIO()
        with (
            dev_config_fixture.applied({**dev_config_fixture.LINEAR, **FLEET}),
            unittest.mock.patch.object(session_dispatch, "probe", Readings(reading())),
            unittest.mock.patch.object(
                fleet_resume,
                "_post",
                return_value={
                    "issues": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "identifier": "ENG-889",
                                "title": "A task",
                                "state": {"name": "In Progress", "type": "started"},
                            }
                        ],
                    }
                },
            ),
            unittest.mock.patch.object(fleet_resume, "live_tags", return_value=set()),
            unittest.mock.patch.object(
                fleet_resume, "annotate_merged", return_value=None
            ),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            rc = fleet_resume.run(
                ["fleet_resume.py", *(["--apply"] if apply else [])]
                + ["--state-dir", str(state)]
            )
        return rc, out.getvalue(), err.getvalue()

    def test_a_fleet_resume_dry_run_makes_no_pipe_and_shows_no_value(self):
        self.tabs(self.state)
        rc, out, err = self.fleet(self.state, apply=False)
        self.assertEqual(rc, 0, err)
        self.assertIn("read-only", err)
        self.assertFalse(secrets_handoff.handoff_dir(self.state).exists())
        self.assert_shows_no_value(out, err)

    def test_a_forced_exception_in_fleet_resume_shows_no_value(self):
        self.tabs(self.state)

        def boom(*_args):
            raise ValueError(f"{LINEAR} {os.environ}")

        with unittest.mock.patch.object(secrets_handoff.os, "write", boom):
            rc, out, err = self.fleet(self.state)
        self.assertEqual(rc, 0, err)
        self.assertIn("fleet-resume: secrets hand-off failed (ValueError)", err)
        self.assert_shows_no_value(out, err)

    def test_fleet_resume_hands_each_resumed_tab_its_pipe(self):
        self.tabs(self.state)
        rc, out, err = self.fleet(self.state)
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["opened"], 1)
        self.assertIn(GITHUB.encode(), self.readers[0].join())
        self.assertIn("secrets handed to 889", err)
        self.assert_shows_no_value(out, err)

    def test_fleet_resume_with_no_launcher_times_out_quietly(self):
        self.tabs(self.state, launch=False)
        rc, out, err = self.fleet(self.state)
        self.assertEqual(rc, 0, err)
        self.assertIn(
            "889 (DROPSET_LINEAR_API_KEY, DROPSET_GITHUB_MCP_PAT) not taken", err
        )
        self.assertFalse(secrets_handoff.fifo_path(self.state, "889").exists())
        self.assert_shows_no_value(out, err)


if __name__ == "__main__":
    unittest.main()
