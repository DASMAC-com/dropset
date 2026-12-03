#!/usr/bin/env python3
"""Unit tests for run_bounded.py.

The properties carried hardest: a command past its bound is killed and the
tool exits 124, and the child's stdout reaches the caller untouched, never
through this process. Each case runs the tool as the launcher does, in a
subprocess, against a tiny ``sh`` command.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import unittest

TOOL = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run_bounded.py"
)

#: A stub secret; no stream but the child's own stdout may carry it.
SECRET = "op_hunter2"


def bounded(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, TOOL, *argv],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


class RunBoundedTest(unittest.TestCase):
    def test_stdout_passes_through_and_the_child_status_stands(self) -> None:
        got = bounded("--timeout", "5", "--", "sh", "-c", f"echo {SECRET}; exit 3")
        self.assertEqual(got.returncode, 3)
        self.assertEqual(got.stdout, f"{SECRET}\n")
        self.assertEqual(got.stderr, "")

    def test_a_command_past_its_bound_is_killed_and_exits_124(self) -> None:
        start = time.monotonic()
        got = bounded("--timeout", "0.5", "--", "sleep", "20")
        self.assertEqual(got.returncode, 124)
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual((got.stdout, got.stderr), ("", ""))

    def test_a_command_killed_by_a_signal_reads_as_128_plus_n(self) -> None:
        got = bounded("--timeout", "5", "--", "sh", "-c", "kill -TERM $$")
        self.assertEqual(got.returncode, 128 + 15)

    def test_an_interrupt_kills_the_child_and_dies_by_sigint(self) -> None:
        # A shell abandons a launch only when its foreground child dies BY
        # SIGINT; a plain exit 130 would read as a failed read.
        proc = subprocess.Popen(
            [sys.executable, TOOL, "--timeout", "20", "--", "sleep", "20"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(1)
        start = time.monotonic()
        proc.send_signal(signal.SIGINT)
        self.assertEqual(proc.wait(timeout=10), -signal.SIGINT)
        self.assertLess(time.monotonic() - start, 5)

    def test_a_missing_command_names_the_class_alone(self) -> None:
        got = bounded("--timeout", "5", "--", "/nonexistent/op", SECRET)
        self.assertEqual(got.returncode, 127)
        self.assertIn("FileNotFoundError", got.stderr)
        self.assertNotIn(SECRET, got.stdout + got.stderr)

    def test_the_separator_is_optional(self) -> None:
        got = bounded("--timeout", "5", "sh", "-c", "echo ok")
        self.assertEqual((got.returncode, got.stdout), (0, "ok\n"))

    def test_usage_errors_exit_2(self) -> None:
        for argv in (
            ("--timeout", "5"),
            ("--timeout", "5", "--"),
            ("--timeout", "soon", "--", "true"),
            ("--timeout", "0", "--", "true"),
            ("--", "true"),
        ):
            with self.subTest(argv=argv):
                self.assertEqual(bounded(*argv).returncode, 2)


if __name__ == "__main__":
    unittest.main()
