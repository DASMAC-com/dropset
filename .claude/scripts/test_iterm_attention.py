#!/usr/bin/env python3
"""Behavior tests for the iTerm attention signal (stdlib unittest).

Three operator-facing rules, all driven against the real shell, for the reason
`test_iterm_heal.py` gives: the painter and the monitor stay bash, so the tests
run them in a subprocess rather than porting the logic to have something
importable to test.

* **The trigger and the debounce.** A yellow is armed only by a
  `PermissionRequest` (a dialog actually shown) or its `permission_prompt`,
  never by a tool's PreToolUse, so an auto-approved call never arms one. The
  monitor promotes an arm once it has outlived `PERM_DEBOUNCE_SECONDS`, so a
  dialog answered at once never flashes the tab or moves it.
* **Self-waiting is quiet.** A `Stop` with a background task or a scheduled
  wake-up in flight paints the slate rather than green, and the notifications
  this integration owns go out only for the needs-operator class.
* **Only the operator stamps presence.** A prompt opening a wrapper tag, or
  whose transcript row is a scheduled fire's or a meta row, writes no
  presence stamp; an answered selector does.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
COLORS = SCRIPTS / "iterm-colors.sh"
PAINT = SCRIPTS / "iterm-paint.sh"

# The promotion reads the arm's mtime with BSD `stat -f %m`; see
# test_iterm_heal.py for why that is gated rather than ported.
_DARWIN_ONLY = "iTerm2 tab coloring is macOS-only (BSD `stat -f %m`)"

# Kept in step with iterm-colors.sh deliberately: a test that read the palette
# out of the file under test could not catch the palette changing.
STATE_PERMISSION = "3a2c08"
STATE_NEUTRAL = "16191e"
STATE_REPLY = "080c2a"
STATE_WAITING = "141c26"
STATE_MARK = "082a0c"

OSC9 = "\x1b]9;"


class Harness(unittest.TestCase):
    """A temp STATE_PREFIX, a plain file standing in for the tty, and an env
    stripped of the operator's own overrides."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.prefix = str(root / "iterm-color-")
        self.tty_base = "ttys999"
        self.tty = root / self.tty_base
        self.tty.write_text("", encoding="utf-8")
        self.state = Path(f"{self.prefix}{self.tty_base}")
        self.pending = Path(f"{self.prefix}{self.tty_base}.permpending")
        self.askq = Path(f"{self.prefix}{self.tty_base}.askq")
        self.permwait = Path(f"{self.prefix}{self.tty_base}.permwait")
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("ITERM_")
            and k not in ("CLAUDE_CONFIG_FILE", "DS_DAILY_KIND")
        }
        self.env["ITERM_TTY_PATH"] = str(self.tty)
        # Never a live session's state or pid files, nor the real ~/.claude.json.
        self.env["ITERM_STATE_PREFIX"] = self.prefix
        self.pid_prefix = str(root / "iterm-monitor-")
        self.env["ITERM_MONITOR_PID_PREFIX"] = self.pid_prefix
        self.env["CLAUDE_CONFIG_FILE"] = str(root / "claude.json")
        # Never the live operator-prompt stamp the reorderer reads.
        self.stamp = root / "operator-prompt"
        self.env["ITERM_OPERATOR_PROMPT_STAMP"] = str(self.stamp)

    def _prefixed(self, body: str) -> str:
        return f'source "{COLORS}"; {body}'

    def paint(self, payload: dict, *, notify: bool = False):
        """Run the real painter in hook mode on `payload`."""
        env = {**self.env, "ITERM_PAINTER_NOTIFY": "1" if notify else "0"}
        return subprocess.run(
            ["bash", str(PAINT)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )

    def shell(self, body: str, **extra):
        return subprocess.run(
            ["bash", "-c", self._prefixed(body)],
            capture_output=True,
            text=True,
            check=False,
            env={**self.env, **extra},
        )

    def read(self, path: Path) -> str:
        return path.read_text(encoding="utf-8").strip() if path.exists() else ""

    def tty_output(self) -> str:
        return self.tty.read_text(encoding="utf-8")

    def age(self, path: Path, seconds: float):
        stamp = time.time() - seconds
        os.utime(path, (stamp, stamp))


def _permission(message="Claude needs your permission to use Bash"):
    return {
        "hook_event_name": "Notification",
        "notification_type": "permission_prompt",
        "message": message,
    }


def _request(tool: str):
    """A PermissionRequest, which carries the tool but no message."""
    return {"hook_event_name": "PermissionRequest", "tool_name": tool}


class TheDebounceArms(Harness):
    def setUp(self):
        super().setUp()
        self.state.write_text(STATE_NEUTRAL, encoding="utf-8")

    def test_a_permission_prompt_arms_without_painting(self):
        """The flicker fix: nothing the reorderer reads changes yet."""
        result = self.paint(_permission("go approve"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read(self.state), STATE_NEUTRAL)
        self.assertEqual(self.pending.read_text(encoding="utf-8"), "go approve")
        self.assertEqual(self.tty_output(), "", "no SetColors may be emitted")

    def test_a_permission_request_arms_the_yellow(self):
        """The trigger: the harness fires it the moment a dialog is shown."""
        result = self.paint(_request("Bash"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read(self.state), STATE_NEUTRAL)
        self.assertTrue(self.pending.exists())
        self.assertTrue(self.permwait.exists(), "the heal must cover the dialog")

    def test_an_edit_tool_alone_arms_nothing(self):
        """The residual flicker: an auto-approved edit fires only Pre/Post, and
        many outlive the debounce, so its PreToolUse must not arm."""
        for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            with self.subTest(tool=tool):
                self.paint({"hook_event_name": "PreToolUse", "tool_name": tool})
                self.assertFalse(self.pending.exists())
                self.assertEqual(self.read(self.state), STATE_NEUTRAL)

    def test_a_selector_request_keeps_its_green(self):
        self.paint({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion"})
        self.paint(_request("AskUserQuestion"))
        self.assertEqual(self.read(self.state), STATE_REPLY)
        self.assertFalse(self.pending.exists())
        # The request must leave the sticky-green sentinel alone, so the
        # selector's companion prompt six seconds on is still suppressed.
        self.assertTrue(self.askq.exists())
        self.paint(_permission("pick one"))
        self.assertEqual(self.read(self.state), STATE_REPLY)
        self.assertFalse(self.pending.exists())

    def test_any_other_paint_cancels_the_arm(self):
        """The classifier approved: the tool ran and its PostToolUse fires."""
        self.paint(_permission())
        self.paint({"hook_event_name": "PostToolUse", "tool_name": "Bash"})
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.read(self.state), STATE_NEUTRAL)

    def test_a_re_fire_keeps_the_original_timestamp(self):
        """Otherwise the harness's periodic re-fire would restart the debounce
        for ever and a genuine prompt would never surface."""
        self.paint(_permission())
        self.age(self.pending, 30)
        before = self.pending.stat().st_mtime
        self.paint(_permission())
        self.assertEqual(self.pending.stat().st_mtime, before)

    def test_a_request_then_its_prompt_gains_the_message_but_keeps_the_time(self):
        """The measured order: PermissionRequest, then the prompt 6s on."""
        self.paint(_request("Edit"))
        self.age(self.pending, 3)
        before = self.pending.stat().st_mtime
        self.paint(_permission("approve the edit"))
        self.assertEqual(self.pending.read_text(encoding="utf-8"), "approve the edit")
        self.assertEqual(self.pending.stat().st_mtime, before)

    def test_a_yellow_already_shown_is_not_re_armed(self):
        self.state.write_text(STATE_PERMISSION, encoding="utf-8")
        self.paint(_permission())
        self.assertFalse(self.pending.exists())

    def test_a_prompt_after_promotion_notifies_once(self):
        """The debounce (5s) beats the harness's 6s, so the message usually
        lands on a yellow already shown; a re-fire must not notify again."""
        self.state.write_text(STATE_PERMISSION, encoding="utf-8")
        self.paint(_permission("go approve"), notify=True)
        self.paint(_permission("go approve"), notify=True)
        self.assertEqual(self.tty_output(), f"{OSC9}go approve\a")
        self.assertEqual(self.read(self.state), STATE_PERMISSION)

    def test_a_back_to_back_dialog_notifies_with_no_paint_between(self):
        """A denial fires no PostToolUse, so the next call's dialog can land on
        the first one's yellow; its PermissionRequest is still a new dialog."""
        # Each write truncates the stand-in tty, so assert each as it lands.
        self.state.write_text(STATE_PERMISSION, encoding="utf-8")
        self.paint(_permission("first"), notify=True)
        self.assertEqual(self.tty_output(), f"{OSC9}first\a")
        self.paint(_request("Bash"), notify=True)
        self.paint(_permission("second"), notify=True)
        self.assertEqual(self.tty_output(), f"{OSC9}second\a")

    def test_the_next_dialog_notifies_again(self):
        self.state.write_text(STATE_PERMISSION, encoding="utf-8")
        self.paint(_permission("first"), notify=True)
        self.paint({"hook_event_name": "PostToolUse", "tool_name": "Bash"})
        self.tty.write_text("", encoding="utf-8")  # drop the neutral SetColors
        self.state.write_text(STATE_PERMISSION, encoding="utf-8")
        self.paint(_permission("second"), notify=True)
        self.assertEqual(self.tty_output(), f"{OSC9}second\a")


@unittest.skipUnless(sys.platform == "darwin", _DARWIN_ONLY)
class TheMonitorPromotes(Harness):
    def setUp(self):
        super().setUp()
        self.state.write_text(STATE_NEUTRAL, encoding="utf-8")

    def promote(self, *, debounce="5", notify="0", now: int | None = None):
        # `now` pins the clock by shadowing `date`, so a boundary test measures
        # exactly the age it sets rather than whatever second it lands in.
        clock = f"date() {{ echo {now}; }}; " if now is not None else ""
        return self.shell(
            f'{clock}PERM_DEBOUNCE_SECONDS="{debounce}"; '
            f'promote_pending_permission "{self.tty_base}" "{self.tty}"',
            ITERM_PAINTER_NOTIFY=notify,
        )

    def _arm_at(self, stamp: int, message=""):
        self.pending.write_text(message, encoding="utf-8")
        os.utime(self.pending, (stamp, stamp))

    def test_an_arm_that_outlived_the_debounce_turns_yellow(self):
        self.pending.write_text("", encoding="utf-8")
        self.age(self.pending, 6)
        result = self.promote()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read(self.state), STATE_PERMISSION)
        self.assertFalse(self.pending.exists())

    def test_the_boundary_promotes_at_exactly_the_debounce(self):
        """`-ge`, not `-gt`, pinned on a fixed clock."""
        stamp = int(time.time()) - 100
        self._arm_at(stamp)
        result = self.promote(debounce="5", now=stamp + 5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read(self.state), STATE_PERMISSION)

    def test_one_second_short_of_the_debounce_waits(self):
        stamp = int(time.time()) - 100
        self._arm_at(stamp)
        self.promote(debounce="5", now=stamp + 4)
        self.assertEqual(self.read(self.state), STATE_NEUTRAL)
        self.assertTrue(self.pending.exists())

    def test_a_fresh_arm_waits(self):
        self.pending.write_text("", encoding="utf-8")
        self.promote()
        self.assertEqual(self.read(self.state), STATE_NEUTRAL)
        self.assertTrue(self.pending.exists())

    def test_promotion_delivers_the_armed_notification(self):
        self.pending.write_text("go approve", encoding="utf-8")
        self.age(self.pending, 6)
        self.promote(notify="1")
        self.assertEqual(self.tty_output(), f"{OSC9}go approve\a")
        self.assertEqual(self.read(self.state), STATE_PERMISSION)
        self.assertFalse(self.pending.exists())
        notified = Path(f"{self.prefix}{self.tty_base}.permnotified")
        self.assertTrue(notified.exists(), "a re-fire must not notify again")

    def test_an_arm_with_no_message_yet_promotes_silently(self):
        # A PermissionRequest arm carries no text until the prompt adds it. The
        # state assertion is what stops a promotion that did nothing passing.
        self.pending.write_text("", encoding="utf-8")
        self.age(self.pending, 6)
        self.promote(notify="1")
        self.assertEqual(self.tty_output(), "")
        self.assertEqual(self.read(self.state), STATE_PERMISSION)


class StopIsQuietWhileSelfWaiting(Harness):
    def _stop(self, **fields):
        self.paint({"hook_event_name": "Stop", "last_assistant_message": "", **fields})
        return self.read(self.state)

    def test_a_background_task_paints_the_slate(self):
        self.assertEqual(self._stop(background_tasks=[{"id": "b1"}]), STATE_WAITING)

    def test_a_scheduled_wake_up_paints_the_slate(self):
        self.assertEqual(self._stop(session_crons=[{"id": "c1"}]), STATE_WAITING)

    def test_nothing_in_flight_is_green(self):
        self.assertEqual(self._stop(background_tasks=[], session_crons=[]), STATE_REPLY)

    def test_an_older_harness_without_the_fields_is_green(self):
        """The failure direction: silencing a session that needed a reply is
        worse than a green that did not."""
        self.assertEqual(self._stop(), STATE_REPLY)

    def test_the_field_name_quoted_inside_the_message_does_not_count(self):
        message = 'see "background_tasks": ["x"] in the payload'
        self.assertEqual(
            self._stop(last_assistant_message=message, background_tasks=[]),
            STATE_REPLY,
        )


class OnlyTheNeedsOperatorClassNotifies(Harness):
    def _idle(self):
        return {
            "hook_event_name": "Notification",
            "notification_type": "idle_prompt",
            "message": "Claude is waiting for your input",
        }

    def test_idle_on_a_self_waiting_tab_is_silent(self):
        self.state.write_text(STATE_WAITING, encoding="utf-8")
        self.paint(self._idle(), notify=True)
        self.assertEqual(self.tty_output(), "")

    def test_idle_on_a_reply_tab_notifies(self):
        self.state.write_text(STATE_REPLY, encoding="utf-8")
        self.paint(self._idle(), notify=True)
        self.assertEqual(self.tty_output(), f"{OSC9}Claude is waiting for your input\a")

    def test_idle_does_not_repaint(self):
        self.state.write_text(STATE_WAITING, encoding="utf-8")
        self.paint(self._idle(), notify=True)
        self.assertEqual(self.read(self.state), STATE_WAITING)

    def test_a_non_operator_type_is_silent(self):
        self.paint(
            {
                "hook_event_name": "Notification",
                "notification_type": "agent_completed",
                "message": "done",
            },
            notify=True,
        )
        self.assertEqual(self.tty_output(), "")

    def test_nothing_is_sent_while_the_harness_owns_notifications(self):
        self.state.write_text(STATE_REPLY, encoding="utf-8")
        self.paint(self._idle(), notify=False)
        self.assertEqual(self.tty_output(), "")

    def test_an_askq_selector_notifies_once_across_re_fires(self):
        self.paint({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion"})
        self.tty.write_text("", encoding="utf-8")  # drop the green's SetColors
        self.paint(_permission("pick one"), notify=True)
        self.paint(_permission("pick one"), notify=True)
        self.assertEqual(self.tty_output(), f"{OSC9}pick one\a")
        self.assertEqual(self.read(self.state), STATE_REPLY)
        self.assertFalse(self.pending.exists(), "the companion must not arm a yellow")


class NotificationOwnership(Harness):
    def owns(self, config: str | None, **extra) -> bool:
        if config is not None:
            Path(self.env["CLAUDE_CONFIG_FILE"]).write_text(config, encoding="utf-8")
        return self.shell("painter_owns_notifications", **extra).returncode == 0

    def test_the_harness_channel_switched_off_hands_it_over(self):
        self.assertTrue(
            self.owns('{"preferredNotifChannel": "notifications_disabled"}')
        )

    def test_any_other_channel_leaves_it_with_the_harness(self):
        self.assertFalse(self.owns('{"preferredNotifChannel": "iterm2"}'))

    def test_no_config_leaves_it_with_the_harness(self):
        self.assertFalse(self.owns(None))

    def test_the_override_wins_both_ways(self):
        disabled = '{"preferredNotifChannel": "notifications_disabled"}'
        self.assertFalse(self.owns(disabled, ITERM_PAINTER_NOTIFY="0"))
        self.assertTrue(self.owns(None, ITERM_PAINTER_NOTIFY="1"))

    def test_control_characters_cannot_end_the_sequence_early(self):
        result = self.shell(
            "notify_operator \"$(printf 'a\\033b\\007c')\"", ITERM_PAINTER_NOTIFY="1"
        )
        self.assertEqual(result.stdout, f"{OSC9}abc\a")


class AMissingMonitorIsRestarted(Harness):
    """Only a monitor promotes an armed yellow, so a session without one would
    never surface a genuine prompt — which is why the painter, not just
    SessionStart, makes sure one is running. `/dev/null` stands in for the tty
    because the guard admits only a character device."""

    def setUp(self):
        super().setUp()
        self.fake_dir = Path(self._tmp.name) / "fake-scripts"
        self.fake_dir.mkdir()
        self.marker = Path(self._tmp.name) / "monitor-started"
        fake = self.fake_dir / "iterm-monitor.sh"
        fake.write_text(f'#!/bin/bash\necho "$1" >>"{self.marker}"\n', encoding="utf-8")
        fake.chmod(0o755)
        self.pid_file = Path(f"{self.pid_prefix}null.pid")

    def ensure(self, tty="/dev/null"):
        result = self.shell(f'SCRIPT_DIR="{self.fake_dir}"; ensure_monitor "{tty}"')
        self.assertEqual(result.returncode, 0, result.stderr)

    # How long an assert that a monitor DOES start waits for the backgrounded
    # spawn. A busy machine overran the old fixed 2s and read a slow spawn as a
    # missing one; the asserts that NONE starts keep the short default window.
    STARTS_WITHIN = 30.0

    def started(self, within: float = 2.0) -> bool:
        deadline = time.monotonic() + within
        while True:
            if self.marker.exists():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def test_none_running_starts_one_and_records_its_pid(self):
        self.ensure()
        self.assertTrue(self.started(self.STARTS_WITHIN))
        self.assertTrue(self.read(self.pid_file).isdigit())

    def test_a_live_monitor_is_left_alone(self):
        self.pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")
        self.ensure()
        self.assertFalse(self.started())

    def test_a_dead_pid_is_replaced(self):
        dead = subprocess.run(["bash", "-c", "echo $$"], capture_output=True, text=True)
        self.pid_file.write_text(dead.stdout, encoding="utf-8")
        self.ensure()
        self.assertTrue(self.started(self.STARTS_WITHIN))

    def test_a_non_tty_gets_no_monitor(self):
        self.ensure(tty=str(self.tty))
        self.assertFalse(self.started())
        self.assertFalse(self.pid_file.exists())


class SessionStartReseeds(Harness):
    """SessionStart fires on `compact` too, which is the same session carrying
    on — so a reseed there would turn a green tab neutral mid-session."""

    def start(self, source: str):
        result = subprocess.run(
            ["bash", str(SCRIPTS / "iterm-start.sh")],
            input=json.dumps({"hook_event_name": "SessionStart", "source": source}),
            capture_output=True,
            text=True,
            check=False,
            env=self.env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def setUp(self):
        super().setUp()
        self.state.write_text(STATE_REPLY, encoding="utf-8")
        self.pending.write_text("live arm", encoding="utf-8")

    def test_a_compact_keeps_the_state_and_the_arm(self):
        self.start("compact")
        self.assertEqual(self.read(self.state), STATE_REPLY)
        self.assertTrue(self.pending.exists())

    def test_a_resume_reseeds_and_drops_the_arm(self):
        self.start("resume")
        self.assertEqual(self.read(self.state), STATE_NEUTRAL)
        self.assertFalse(self.pending.exists())

    def test_a_launch_marks_its_boot_prompt(self):
        boot = Path(f"{self.prefix}{self.tty_base}.boot")
        for source in ("startup", "resume"):
            with self.subTest(source=source):
                boot.unlink(missing_ok=True)
                self.start(source)
                self.assertTrue(boot.exists())

    def test_a_clear_drops_the_boot_marker(self):
        boot = Path(f"{self.prefix}{self.tty_base}.boot")
        boot.write_text("", encoding="utf-8")
        self.start("clear")
        self.assertFalse(boot.exists())


class AParkedMarkOutlivesTheSession(Harness):
    """A park marks its tab green and then ends its client, whose SessionEnd
    hook used to clear that mark a second later. The parked sentinel makes
    the hook re-assert it instead, until the operator clears or reuses the tab.

    The attend script only acts on a character device, so these drive the
    per-tty files under `/dev/null`'s base name rather than the plain-file tty
    the other cases use; the escapes land in `/dev/null`.
    """

    UUID = "5A1B2C3D-0000-4000-8000-00000000AAAA"

    def setUp(self):
        super().setUp()
        self.env["ITERM_TTY_PATH"] = "/dev/null"
        self.state = Path(f"{self.prefix}null")
        self.parked = Path(f"{self.prefix}null.parked")

    def _run(self, script: str, *args: str, payload: str = "", **extra):
        result = subprocess.run(
            ["bash", str(SCRIPTS / script), *args],
            input=payload,
            capture_output=True,
            text=True,
            check=False,
            env={**self.env, **extra},
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def attend(self, *flags: str, **extra):
        self._run("iterm-attend.sh", "--tty", "/dev/null", *flags, **extra)

    def stop(self):
        self._run("iterm-stop.sh")

    def start(self, source: str):
        # A live pid (this test's own) in the pid file, so `ensure_monitor`
        # leaves it alone rather than spawning a real monitor on /dev/null.
        Path(f"{self.pid_prefix}null.pid").write_text(
            f"{os.getpid()}\n", encoding="utf-8"
        )
        self._run("iterm-start.sh", payload=json.dumps({"source": source}))

    def test_the_stop_hook_keeps_a_parked_mark(self):
        self.attend("--mark", "--parked", ITERM_SESSION_ID=f"w0t1p0:{self.UUID}")
        self.stop()
        self.assertEqual(self.read(self.state), STATE_MARK)
        self.assertEqual(self.read(self.parked), self.UUID)

    def test_the_stop_hook_keeps_a_parked_mark_with_the_tree_gone(self):
        # A Done close removes the ending session's tree before its client's
        # SessionEnd hook fires. The deployed hook is a symlink into the main
        # checkout, so only its working directory is gone: it must still mark.
        self.attend("--mark", "--parked", ITERM_SESSION_ID=f"w0t1p0:{self.UUID}")
        root = Path(self._tmp.name)
        deployed = root / "deployed"
        deployed.mkdir()
        for name in ("iterm-stop.sh", "iterm-colors.sh"):
            (deployed / name).symlink_to(SCRIPTS / name)
        gone = root / "gone"
        gone.mkdir()
        result = subprocess.run(
            [
                "bash",
                "-c",
                'cd "$1" && rmdir "$1" && exec bash "$2"',
                "_",
                str(gone),
                str(deployed / "iterm-stop.sh"),
            ],
            capture_output=True,
            text=True,
            check=False,
            env=self.env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(gone.exists())
        self.assertEqual(self.read(self.state), STATE_MARK)
        self.assertEqual(self.read(self.parked), self.UUID)

    def test_the_stop_hook_re_asserts_over_a_later_paint(self):
        self.attend("--mark", "--parked")
        self.state.write_text(STATE_NEUTRAL, encoding="utf-8")
        self.stop()
        self.assertEqual(self.read(self.state), STATE_MARK)

    def test_a_killed_stop_hook_still_leaves_the_mark(self):
        """The park's attend call writes the state before the client ends, so
        a stop hook killed before it acts leaves the mark standing."""
        self.attend("--mark", "--parked")
        self.assertEqual(self.read(self.state), STATE_MARK)

    def test_an_unset_session_id_writes_an_empty_sentinel(self):
        self.attend("--mark", "--parked")
        self.assertTrue(self.parked.exists())
        self.assertEqual(self.read(self.parked), "")

    def test_a_plain_mark_is_cleared_at_stop(self):
        self.attend("--mark")
        self.stop()
        self.assertFalse(self.state.exists())
        self.assertFalse(self.parked.exists())

    def test_the_stop_hook_still_drops_the_other_sentinels(self):
        self.attend("--mark", "--parked")
        askq = Path(f"{self.prefix}null.askq")
        permwait = Path(f"{self.prefix}null.permwait")
        for path in (askq, permwait):
            path.write_text("", encoding="utf-8")
        self.stop()
        self.assertFalse(askq.exists())
        self.assertFalse(permwait.exists())

    def test_parked_needs_mark(self):
        result = subprocess.run(
            [
                "bash",
                str(SCRIPTS / "iterm-attend.sh"),
                "--tty",
                "/dev/null",
                "--parked",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=self.env,
        )
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.parked.exists())

    def test_the_attend_shortcut_clears_a_parked_tab(self):
        self.attend("--mark", "--parked")
        self.attend()  # the toggle: green -> neutral
        self.assertEqual(self.read(self.state), STATE_NEUTRAL)
        self.assertFalse(self.parked.exists())
        self.stop()
        self.assertFalse(self.state.exists())

    def test_a_plain_mark_clears_the_sentinel(self):
        self.attend("--mark", "--parked")
        self.attend("--mark")
        self.assertFalse(self.parked.exists())

    def test_a_new_session_clears_the_sentinel(self):
        self.attend("--mark", "--parked")
        self.start("startup")
        self.assertFalse(self.parked.exists())
        self.assertEqual(self.read(self.state), STATE_NEUTRAL)

    def test_a_compact_keeps_the_sentinel(self):
        self.attend("--mark", "--parked")
        self.start("compact")
        self.assertTrue(self.parked.exists())

    def test_the_window_reset_clears_the_sentinel(self):
        self.attend("--mark", "--parked")
        self._run("iterm-reset-windows.sh")
        self.assertFalse(self.parked.exists())
        self.assertFalse(self.state.exists())


class AnOrphanedMonitorExits(Harness):
    def test_a_monitor_the_pid_file_does_not_name_exits(self):
        """Two hooks racing through `ensure_monitor` can each start one; the
        loser, which no restart could find, must not poll for ever."""
        Path(f"{self.pid_prefix}null.pid").write_text("1\n", encoding="utf-8")
        result = subprocess.run(
            ["bash", str(SCRIPTS / "iterm-monitor.sh"), "/dev/null"],
            capture_output=True,
            text=True,
            check=False,
            env=self.env,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class OnlyTheOperatorStampsPresence(Harness):
    """UserPromptSubmit fires for automated wake-ups too; only an operator's
    prompt, or an answered selector, writes the stamp the reorderer reads."""

    def prompt(self, text: str):
        return self.paint({"hook_event_name": "UserPromptSubmit", "prompt": text})

    def test_a_typed_prompt_stamps(self):
        self.prompt("please carry on")
        self.assertTrue(self.stamp.exists())

    def test_a_task_notification_does_not_stamp(self):
        self.prompt("<task-notification>\n<task-id>b1</task-id>")
        self.assertFalse(self.stamp.exists())

    def test_a_cross_session_message_does_not_stamp(self):
        self.prompt('<cross-session-message from="uds:/tmp/x.sock" from-name="7">')
        self.assertFalse(self.stamp.exists())

    def test_a_wake_up_still_paints_neutral(self):
        self.prompt("<task-notification>")
        self.assertEqual(self.read(self.state), STATE_NEUTRAL)

    def test_an_answered_selector_stamps(self):
        self.paint({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion"})
        self.assertTrue(self.stamp.exists())

    def test_any_other_tool_does_not_stamp(self):
        self.paint({"hook_event_name": "PostToolUse", "tool_name": "Bash"})
        self.assertFalse(self.stamp.exists())

    def test_the_boot_prompt_of_a_launch_only_consumes_its_marker(self):
        boot = Path(f"{self.prefix}{self.tty_base}.boot")
        boot.write_text("", encoding="utf-8")
        self.prompt("/init-pr Kick-off from the dispatcher")
        self.assertFalse(self.stamp.exists())
        self.assertFalse(boot.exists())
        self.prompt("a typed reply")
        self.assertTrue(self.stamp.exists())

    def test_an_empty_prompt_counts_as_the_operators(self):
        # No wrapper tag to name an automated source, so it stamps.
        self.paint({"hook_event_name": "UserPromptSubmit"})
        self.assertTrue(self.stamp.exists())

    def test_a_typed_prompt_refreshes_an_old_stamp(self):
        self.stamp.write_text("", encoding="utf-8")
        self.age(self.stamp, 600)
        self.prompt("next")
        self.assertLess(time.time() - self.stamp.stat().st_mtime, 60)


MESSAGE_PROMPT = '<cross-session-message from="uds:/tmp/x.sock" from-name="7">'


class QuietMessageTurns(Harness):
    """A daily tab's message-started turn ends neutral unless it needs the
    operator: a selector open, or the `need` flag raised. Every other turn,
    and every non-daily tab, ends as before."""

    def setUp(self):
        super().setUp()
        self.env["DS_DAILY_KIND"] = "plan"
        self.trigger = Path(f"{self.prefix}{self.tty_base}.trigger")
        self.need = Path(f"{self.prefix}{self.tty_base}.need")

    def prompt(self, text: str, prompt_id: str = ""):
        payload = {"hook_event_name": "UserPromptSubmit", "prompt": text}
        if prompt_id:
            payload["prompt_id"] = prompt_id
        self.paint(payload)

    def stop(self) -> str:
        self.paint({"hook_event_name": "Stop"})
        return self.read(self.state)

    def test_a_message_turn_ends_neutral(self):
        self.prompt(MESSAGE_PROMPT)
        self.assertEqual(self.stop(), STATE_NEUTRAL)

    def test_every_daily_kind_is_quiet(self):
        for kind in ("plan", "curate", "analyze"):
            with self.subTest(kind=kind):
                self.env["DS_DAILY_KIND"] = kind
                self.prompt(MESSAGE_PROMPT)
                self.assertEqual(self.stop(), STATE_NEUTRAL)

    def test_the_flag_keeps_it_green(self):
        self.prompt(MESSAGE_PROMPT)
        self.need.write_text("", encoding="utf-8")
        self.assertEqual(self.stop(), STATE_REPLY)

    def test_an_open_selector_keeps_it_green(self):
        self.prompt(MESSAGE_PROMPT)
        self.askq.write_text("", encoding="utf-8")
        self.assertEqual(self.stop(), STATE_REPLY)

    def test_an_answered_selector_keeps_it_green(self):
        self.prompt(MESSAGE_PROMPT)
        self.paint({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion"})
        self.paint({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion"})
        self.assertEqual(self.stop(), STATE_REPLY)

    def test_a_flag_outlives_the_next_message_turn(self):
        self.prompt(MESSAGE_PROMPT)
        self.need.write_text("", encoding="utf-8")
        self.stop()
        self.prompt(MESSAGE_PROMPT)
        self.assertEqual(self.stop(), STATE_REPLY)

    def test_the_operators_prompt_clears_both_records(self):
        self.prompt(MESSAGE_PROMPT)
        self.need.write_text("", encoding="utf-8")
        self.prompt("what did you hear?")
        self.assertFalse(self.trigger.exists())
        self.assertFalse(self.need.exists())
        self.stop()
        self.prompt(MESSAGE_PROMPT)
        self.assertTrue(self.trigger.exists())

    def test_an_operator_turn_ends_green(self):
        self.prompt(MESSAGE_PROMPT)
        self.stop()
        self.prompt("a typed request")
        self.assertEqual(self.stop(), STATE_REPLY)

    def test_a_message_joining_an_operator_turn_ends_green(self):
        # The harness gives a prompt joining a turn that turn's prompt id.
        self.prompt("a typed request", prompt_id="p1")
        self.prompt(MESSAGE_PROMPT, prompt_id="p1")
        self.assertFalse(self.trigger.exists())
        self.assertEqual(self.stop(), STATE_REPLY)

    def test_a_message_joining_with_no_prompt_id_ends_green(self):
        self.prompt("a typed request")
        self.prompt(MESSAGE_PROMPT)
        self.assertEqual(self.stop(), STATE_REPLY)

    def test_a_second_message_keeps_the_first_ones_prior(self):
        self.prompt("a typed request")
        self.stop()
        self.prompt(MESSAGE_PROMPT, prompt_id="p1")
        self.paint({"hook_event_name": "PostToolUse", "tool_name": "Bash"})
        self.prompt(MESSAGE_PROMPT, prompt_id="p1")
        self.assertEqual(self.stop(), STATE_REPLY)

    def test_a_message_after_the_stop_starts_a_quiet_turn(self):
        self.prompt(MESSAGE_PROMPT, prompt_id="p1")
        self.assertEqual(self.stop(), STATE_NEUTRAL)
        self.prompt(MESSAGE_PROMPT, prompt_id="p2")
        self.prompt(MESSAGE_PROMPT, prompt_id="p2")
        self.assertEqual(self.stop(), STATE_NEUTRAL)

    def test_a_stale_open_turn_with_another_id_is_ignored(self):
        # A turn that ended with no Stop (an interrupt) leaves its record.
        self.prompt("a typed request", prompt_id="p1")
        self.prompt(MESSAGE_PROMPT, prompt_id="p2")
        self.assertEqual(self.stop(), STATE_NEUTRAL)

    def test_a_task_notification_turn_ends_green(self):
        # The answer to an operator's own request often lands on one.
        self.prompt(MESSAGE_PROMPT)
        self.stop()
        self.prompt("<task-notification>\n<task-id>b1</task-id>")
        self.assertEqual(self.stop(), STATE_REPLY)

    def test_a_launch_turn_ends_green(self):
        Path(f"{self.prefix}{self.tty_base}.boot").write_text("", encoding="utf-8")
        self.prompt("/schedule")
        self.assertEqual(self.stop(), STATE_REPLY)

    def test_a_self_waiting_message_turn_stays_slate(self):
        self.prompt(MESSAGE_PROMPT)
        self.paint({"hook_event_name": "Stop", "background_tasks": [{"id": "b1"}]})
        self.assertEqual(self.read(self.state), STATE_WAITING)

    def test_an_unread_reply_survives_a_message_turn(self):
        self.prompt("a typed request")
        self.stop()
        self.prompt(MESSAGE_PROMPT)
        self.assertEqual(self.stop(), STATE_REPLY)
        # And the next message turn still finds the reply unread.
        self.prompt(MESSAGE_PROMPT)
        self.assertEqual(self.stop(), STATE_REPLY)

    def test_an_attend_mark_survives_a_message_turn(self):
        self.state.write_text(STATE_MARK, encoding="utf-8")
        self.prompt(MESSAGE_PROMPT)
        self.assertEqual(self.stop(), STATE_MARK)

    def test_the_idle_nudge_after_a_quiet_turn_is_silent(self):
        self.prompt(MESSAGE_PROMPT)
        self.stop()
        self.tty.write_text("", encoding="utf-8")
        self.paint(
            {
                "hook_event_name": "Notification",
                "notification_type": "idle_prompt",
                "message": "Claude is waiting for your input",
            },
            notify=True,
        )
        self.assertNotIn(OSC9, self.tty_output())

    def test_the_idle_nudge_after_a_flagged_turn_notifies(self):
        self.prompt(MESSAGE_PROMPT)
        self.need.write_text("", encoding="utf-8")
        self.stop()
        self.tty.write_text("", encoding="utf-8")
        self.paint(
            {
                "hook_event_name": "Notification",
                "notification_type": "idle_prompt",
                "message": "Claude is waiting for your input",
            },
            notify=True,
        )
        self.assertIn(OSC9, self.tty_output())

    def test_a_worker_tab_is_untouched(self):
        del self.env["DS_DAILY_KIND"]
        self.prompt(MESSAGE_PROMPT)
        self.assertFalse(self.trigger.exists())
        self.assertEqual(self.stop(), STATE_REPLY)

    def test_a_new_session_drops_both_records(self):
        self.trigger.write_text("message\n", encoding="utf-8")
        self.need.write_text("", encoding="utf-8")
        turn = Path(f"{self.prefix}{self.tty_base}.turn")
        turn.write_text("p1", encoding="utf-8")
        subprocess.run(
            ["bash", str(SCRIPTS / "iterm-start.sh")],
            input=json.dumps({"source": "startup"}),
            capture_output=True,
            text=True,
            check=False,
            env=self.env,
        )
        self.assertFalse(self.trigger.exists())
        self.assertFalse(self.need.exists())
        self.assertFalse(turn.exists())


PROMPT_ID = "0dc090d3-586a-4e69-bd3c-93849231e775"


def _row(prompt_id: str, **fields) -> str:
    """One compact transcript row, the harness's own serialization."""
    row = {"type": "user", "promptId": prompt_id, **fields}
    return json.dumps(row, separators=(",", ":"))


class AScheduledFireIsKnownByItsTranscriptRow(Harness):
    """A cron, loop or wake-up fire arrives unwrapped, so only the prompt's
    transcript row, found by the hook's prompt_id, tells it from a typed one."""

    def setUp(self):
        super().setUp()
        self.transcript = Path(self._tmp.name) / "session.jsonl"
        # A missing row fails open; one tick keeps that case quick.
        self.env["ITERM_TRANSCRIPT_ROW_WAIT_TICKS"] = "1"

    def write(self, *rows: str):
        # An earlier turn's typed row, so a match must key on the prompt_id.
        earlier = _row("an-earlier-prompt", turnOrigin="human")
        # Atomic, so a poll mid-write never reads a torn row.
        staged = self.transcript.with_suffix(".tmp")
        staged.write_text("\n".join([earlier, *rows]) + "\n", encoding="utf-8")
        os.replace(staged, self.transcript)

    def is_operator(self, prompt="carry on", prompt_id=PROMPT_ID) -> bool:
        run = self.shell(
            f'prompt_is_operator "{prompt}" "{self.transcript}" "{prompt_id}"'
        )
        return run.returncode == 0

    def test_a_typed_row_is_the_operators(self):
        self.write(_row(PROMPT_ID, turnOrigin="human"))
        self.assertTrue(self.is_operator())

    def test_a_scheduled_row_sharing_the_prompt_id_is_not(self):
        self.write(_row(PROMPT_ID, turnOrigin="scheduled"))
        self.assertFalse(self.is_operator())

    def test_a_meta_row_is_not(self):
        self.write(_row(PROMPT_ID, isMeta=True))
        self.assertFalse(self.is_operator())

    def test_a_missing_row_is_the_operators(self):
        self.write(_row("another-prompt", turnOrigin="scheduled"))
        self.assertTrue(self.is_operator())

    def test_an_unreadable_transcript_is_the_operators(self):
        self.assertTrue(self.is_operator())

    def test_a_typed_slash_commands_meta_expansion_is_not_judged(self):
        # The skill body follows the typed row under the same prompt_id.
        self.write(_row(PROMPT_ID, turnOrigin="human"), _row(PROMPT_ID, isMeta=True))
        self.assertTrue(self.is_operator())

    def test_a_wrapper_tag_wins_over_a_typed_row(self):
        self.write(_row(PROMPT_ID, turnOrigin="human"))
        self.assertFalse(self.is_operator(prompt="<task-notification>"))

    def test_the_row_written_after_the_hook_is_waited_for(self):
        # The harness writes the row only once the hook returns.
        self.env["ITERM_TRANSCRIPT_ROW_WAIT_TICKS"] = "30"
        self.write()
        late = threading.Timer(
            0.5,
            lambda: self.write(_row(PROMPT_ID, turnOrigin="scheduled")),
        )
        late.start()
        self.addCleanup(late.cancel)
        self.assertFalse(self.is_operator())

    def fire(self):
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "prompt": "the loop's prompt",
            "prompt_id": PROMPT_ID,
            "transcript_path": str(self.transcript),
        }
        self.assertEqual(self.paint(payload).returncode, 0)

    def test_the_painter_stamps_a_typed_prompt_in_the_background(self):
        self.write(_row(PROMPT_ID, turnOrigin="human"))
        self.fire()
        deadline = time.time() + 5
        while not self.stamp.exists() and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(self.stamp.exists())

    def test_the_painter_does_not_stamp_a_scheduled_fire(self):
        self.write(_row(PROMPT_ID, turnOrigin="scheduled"))
        self.fire()
        # A prompt_id the painter dropped would fail open and stamp at once.
        time.sleep(0.5)
        self.assertFalse(self.stamp.exists())

    def test_the_painter_returns_before_the_row_is_written(self):
        # The row lands only once the hook returns, so a check run inline
        # would wait out its budget, fail open and stamp a scheduled fire.
        self.env["ITERM_TRANSCRIPT_ROW_WAIT_TICKS"] = "30"
        self.write()
        started = time.monotonic()
        self.fire()
        self.assertLess(time.monotonic() - started, 2)
        self.write(_row(PROMPT_ID, turnOrigin="scheduled"))
        time.sleep(1)
        self.assertFalse(self.stamp.exists())


class DebounceDefault(unittest.TestCase):
    def test_the_default_is_5_and_is_overridable(self):
        override = "ITERM_PERM_DEBOUNCE_SECONDS"
        for env, want in (({}, "5"), ({override: "2"}, "2")):
            with self.subTest(env=env):
                child = {**os.environ}
                child.pop(override, None)
                child.update(env)
                result = subprocess.run(
                    [
                        "bash",
                        "-c",
                        f'source "{COLORS}"; printf "%s" "$PERM_DEBOUNCE_SECONDS"',
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    env=child,
                )
                self.assertEqual(result.stdout.strip(), want)


if __name__ == "__main__":
    unittest.main()
