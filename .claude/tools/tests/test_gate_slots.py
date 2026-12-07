"""Stdlib ``unittest`` tests for the machine-wide gate slots.

The count parse and the wait line run in-process; the lock itself is proved
across real processes (``gate_slots.py run`` children on a temp state
directory with one slot): a second run waits and starts when the first ends,
a killed holder frees its slot, and a run nested in a holder never waits on
the holder's slot. Run via ``make tools-tests``.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import gate_slots as gs

TOOL = Path(gs.__file__).resolve()


class SlotCount(unittest.TestCase):
    def test_unset_is_the_default(self):
        self.assertEqual(gs.slot_count({}), 4)

    def test_a_whole_number_is_the_count(self):
        self.assertEqual(gs.slot_count({gs.SLOTS_ENV: "2"}), 2)

    def test_off_turns_slots_off(self):
        self.assertIsNone(gs.slot_count({gs.SLOTS_ENV: "off"}))

    def test_zero_empty_and_junk_are_refused_by_name(self):
        for raw in ("0", "", "-1", "two", "1.5"):
            with self.subTest(raw=raw), self.assertRaises(gs.SlotConfigError) as cm:
                gs.slot_count({gs.SLOTS_ENV: raw})
            self.assertIn("DROPSET_GATE_SLOTS", str(cm.exception))


class InProcess(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)

    def test_the_holder_exports_its_slot_and_writes_its_name(self):
        env = {gs.SLOTS_ENV: "1"}
        with gs.hold(env, self.state, name="2723") as path:
            self.assertEqual(env[gs.HELD_ENV], str(path))
            self.assertTrue(path.read_text().startswith("2723 (pid "))
        self.assertNotIn(gs.HELD_ENV, env)

    def test_a_nested_hold_takes_no_slot(self):
        env = {gs.SLOTS_ENV: "1"}
        with gs.hold(env, self.state), gs.hold(env, self.state) as inner:
            self.assertIsNone(inner)

    def test_off_takes_no_slot(self):
        with gs.hold({gs.SLOTS_ENV: "off"}, self.state) as path:
            self.assertIsNone(path)
        self.assertFalse((self.state / gs.SUBDIR).exists())

    def test_the_wait_line_names_the_holders(self):
        line = gs.wait_line(75.4, ["2701 (pid 9)", "2702 (pid 8)"], 2)
        self.assertEqual(
            line,
            "gate-slots: waiting 75s for one of 2 slot(s); "
            "held by 2701 (pid 9), 2702 (pid 8)",
        )


class Measure(unittest.TestCase):
    def test_tree_cores_sums_the_descendants_alone(self):
        table = "\n".join(
            [
                "  10     1  50.0",  # the root: not counted
                "  11    10 100.0",
                "  12    11 150.0",
                "  13     1 300.0",  # not a descendant
                "garbage",
            ]
        )
        self.assertEqual(gs.tree_cores(table, 10), 2.5)

    def test_measured_reports_the_status_and_the_cores(self):
        status, line = gs.measured(["sh", "-c", "exit 3"], interval=0.01)
        self.assertEqual(status, 3)
        self.assertRegex(
            line,
            r"^gate-slots: measured exit=3 wall=\d+s cpu=\d+s "
            r"mean=\d+\.\d cores peak=\d+\.\d cores samples=\d+$",
        )


class AcrossProcesses(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.state = self.tmp / "state"
        self.env = {k: v for k, v in os.environ.items() if k != gs.HELD_ENV}
        self.env[gs.SLOTS_ENV] = "1"

    def run_slot(self, *cmd: str, out: Path | None = None) -> subprocess.Popen:
        sink = open(out, "w") if out else subprocess.DEVNULL
        if out:
            self.addCleanup(sink.close)
        proc = subprocess.Popen(
            [
                sys.executable,
                str(TOOL),
                "--state-dir",
                str(self.state),
                "run",
                "--",
                *cmd,
            ],
            env=self.env,
            stdout=sink,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        self.addCleanup(self.reap, proc)
        return proc

    def reap(self, proc: subprocess.Popen) -> None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait()

    def wait_held(self) -> None:
        deadline = time.monotonic() + 20
        while not gs.holders(self.state / gs.SUBDIR, 1):
            self.assertLess(
                time.monotonic(), deadline, "the holder never took the slot"
            )
            time.sleep(0.05)

    def test_a_second_run_waits_and_starts_when_the_first_ends(self):
        gate = self.tmp / "release"
        first = self.run_slot("sh", "-c", f"while [ ! -e {gate} ]; do sleep 0.05; done")
        self.wait_held()
        log = self.tmp / "second.log"
        second = self.run_slot("true", out=log)
        time.sleep(1.0)
        self.assertIsNone(second.poll(), "the second run did not wait")
        self.assertIn("gate-slots: waiting", log.read_text())
        self.assertIn("held by", log.read_text())
        gate.touch()
        self.assertEqual(first.wait(timeout=20), 0)
        self.assertEqual(second.wait(timeout=20), 0)

    def test_killing_the_holder_frees_the_slot(self):
        holder = self.run_slot("sleep", "60")
        self.wait_held()
        # Kill the holding process alone; its `sleep` child holds no lock.
        os.kill(holder.pid, signal.SIGKILL)
        holder.wait()
        second = self.run_slot("true")
        self.assertEqual(second.wait(timeout=20), 0)

    def test_a_run_nested_in_a_holder_does_not_wait_on_its_slot(self):
        nested = [
            sys.executable,
            str(TOOL),
            "--state-dir",
            str(self.state),
            "run",
            "--",
            "true",
        ]
        outer = self.run_slot(*nested)
        self.assertEqual(outer.wait(timeout=20), 0)

    def test_status_names_the_holder(self):
        self.run_slot("sleep", "60")
        self.wait_held()
        out = subprocess.run(
            [sys.executable, str(TOOL), "--state-dir", str(self.state), "status"],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(out.returncode, 0)
        self.assertRegex(out.stdout, r"^gate-slots: 1/1 held by \S+ \(pid \d+\)")

    def test_a_refused_count_exits_2_without_running(self):
        self.env[gs.SLOTS_ENV] = "0"
        marker = self.tmp / "ran"
        out = subprocess.run(
            [
                sys.executable,
                str(TOOL),
                "--state-dir",
                str(self.state),
                "run",
                "--",
                "touch",
                str(marker),
            ],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(out.returncode, 2)
        self.assertIn("DROPSET_GATE_SLOTS='0' is refused", out.stderr)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
