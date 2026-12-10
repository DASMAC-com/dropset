# cspell:word stackprobe
"""Tests for sbf_build's stack-overflow scan and exit status.

The overflow line is the one the pinned toolchain printed for a scratch
build with an 8 KiB local array, verbatim.
"""

import sys
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import sbf_build  # noqa: E402

CAPTURED = (
    "Error: Function _RNvCsk0LLOfK1XEB_10stackprobe9oversized overflows the "
    "maximum allowed frame space by accessing an offset 4160 bytes greater "
    "than the maximum of 4096. Please, minimize large stack variables. "
    "Estimated function frame size: 8256 bytes. Exceeding the maximum stack "
    "offset may cause undefined behavior during execution.\n"
)
SYMBOL = "_RNvCsk0LLOfK1XEB_10stackprobe9oversized"


def py(code: str) -> list[str]:
    """A command running ``code`` under this interpreter."""
    return [sys.executable, "-c", code]


class OverflowingFunctions(unittest.TestCase):
    def test_matches_the_captured_line(self):
        lines = ["   Compiling stackprobe v0.1.0\n", CAPTURED, "Finished\n"]
        self.assertEqual(sbf_build.overflowing_functions(lines), [SYMBOL])

    def test_clean_log_has_none(self):
        lines = ["   Compiling dropset v0.1.0\n", "Finished `release`\n"]
        self.assertEqual(sbf_build.overflowing_functions(lines), [])

    def test_ignores_other_error_lines(self):
        lines = ["Error: something else entirely\n"]
        self.assertEqual(sbf_build.overflowing_functions(lines), [])

    def test_matches_a_colored_rendering(self):
        colored = "\x1b[1m\x1b[91mError\x1b[0m" + CAPTURED[len("Error") :]
        self.assertEqual(sbf_build.overflowing_functions([colored]), [SYMBOL])

    def test_undecodable_output_does_not_fail_a_clean_build(self):
        code = "import sys; sys.stdout.buffer.write(b'\\xff ok\\n')"
        self.assertEqual(sbf_build.run(py(code)), 0)


class Run(unittest.TestCase):
    def test_clean_build_exits_zero(self):
        self.assertEqual(sbf_build.run(py("print('ok')")), 0)

    def test_overflow_line_on_stderr_fails_a_zero_exit(self):
        code = f"import sys; sys.stderr.write({CAPTURED!r})"
        self.assertEqual(sbf_build.run(py(code)), 1)

    def test_build_failure_status_passes_through(self):
        self.assertEqual(sbf_build.run(py("raise SystemExit(7)")), 7)

    def test_usage_without_separator(self):
        self.assertEqual(sbf_build.main(["anchor", "build"]), 2)

    def test_usage_with_separator_but_no_command(self):
        self.assertEqual(sbf_build.main(["--"]), 2)

    def test_the_build_never_sees_the_pool_hash_switch(self):
        # Exits 3 if the child inherited the switch, so a leak fails the run.
        code = f"import os, sys; sys.exit(3 if {sbf_build.POOL_HASH_SWITCH!r} in os.environ else 0)"
        with unittest.mock.patch.dict(
            sbf_build.os.environ, {sbf_build.POOL_HASH_SWITCH: "dropset-pool"}
        ):
            self.assertEqual(sbf_build.run(py(code)), 0)

    def test_build_env_keeps_every_other_variable(self):
        env = {"PATH": "/bin", sbf_build.POOL_HASH_SWITCH: "dropset-pool"}
        self.assertEqual(sbf_build.build_env(env), {"PATH": "/bin"})


if __name__ == "__main__":
    unittest.main()
