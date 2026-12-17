"""Tests for agent_mk_check.py."""

import tempfile
import unittest
from pathlib import Path

import agent_mk_check as amc

CLEAN = """\
# A comment may say cargo, anchor or nextest.
TOOLS_PY := python3
QUIET = $(if $(CI),,@python3 run_quiet.py \\
\t--label '$@' --)

.PHONY: tools-tests
tools-tests:
\t$(MAKE) --no-print-directory -j1 -k \\
\t\ttools-tests-a tools-tests-b

.PHONY: tools-tests-a
tools-tests-a:
\t$(QUIET) $(TOOLS_PY) -m unittest discover -s a

.PHONY: tools-tests-b
tools-tests-b: tools-tests-a
\t$(QUIET) $(TOOLS_PY) -m unittest discover -s b
"""

ROOT_OK = "all: lint\n\ninclude .claude/make/agent.mk\ninclude node/node.mk\n"


class AgentMkTest(unittest.TestCase):
    def test_clean_file_passes(self):
        self.assertEqual(amc.check_agent_mk(CLEAN), [])

    def test_cargo_in_a_recipe_fails(self):
        text = CLEAN + "\n.PHONY: x\nx:\n\tcargo nextest run\n"
        problems = amc.check_agent_mk(text)
        self.assertEqual(len(problems), 1)
        self.assertIn("`cargo`", problems[0])

    def test_forbidden_word_in_a_variable_fails(self):
        problems = amc.check_agent_mk("T := $(CARGO_TARGET)/deploy\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("CARGO", problems[0])

    def test_anchor_on_a_continuation_fails(self):
        text = ".PHONY: x\nx:\n\tpython3 a.py \\\n\t\t&& anchor build\n"
        self.assertEqual(len(amc.check_agent_mk(text)), 1)

    def test_outside_prerequisite_fails(self):
        problems = amc.check_agent_mk(".PHONY: x\nx: program\n\tpython3 a.py\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("`program`", problems[0])

    def test_order_only_prerequisite_is_checked(self):
        problems = amc.check_agent_mk("x: | test\n\techo\n")
        self.assertEqual(len(problems), 1)

    def test_outside_make_call_fails(self):
        problems = amc.check_agent_mk("x:\n\t$(MAKE) -k test\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("$(MAKE) test", problems[0])

    def test_make_call_with_a_variable_target_fails(self):
        self.assertEqual(len(amc.check_agent_mk("x:\n\t$(MAKE) $(GOAL)\n")), 1)

    def test_make_call_elsewhere_fails(self):
        for flag in ("-C programs", "-f other.mk", "--file=o.mk"):
            with self.subTest(flag=flag):
                problems = amc.check_agent_mk(f"x:\n\t$(MAKE) {flag} x\n")
                self.assertTrue(any("outside" in p for p in problems), problems)

    def test_variable_assignment_is_not_a_rule(self):
        self.assertEqual(amc.check_agent_mk("A ::= b\nB := c:d\n"), [])


class IncludeTest(unittest.TestCase):
    def test_plain_include_passes(self):
        self.assertEqual(amc.check_include(ROOT_OK), [])

    def test_missing_include_fails(self):
        self.assertEqual(len(amc.check_include("all: lint\n")), 1)

    def test_soft_include_fails(self):
        for prefix in ("-", "s"):
            with self.subTest(prefix=prefix):
                text = f"{prefix}include .claude/make/agent.mk\n"
                problems = amc.check_include(text)
                self.assertEqual(len(problems), 1)
                self.assertIn("-include", problems[0])


class CheckTest(unittest.TestCase):
    def test_reads_both_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude/make").mkdir(parents=True)
            (root / amc.AGENT_MK).write_text(CLEAN)
            (root / amc.MAKEFILE).write_text(ROOT_OK)
            self.assertEqual(amc.check(root), [])
            self.assertEqual(amc.main(["--root", tmp]), 0)
            (root / amc.MAKEFILE).write_text("-include .claude/make/agent.mk\n")
            self.assertEqual(amc.main(["--root", tmp]), 1)

    def test_missing_file_is_a_problem(self):
        with tempfile.TemporaryDirectory() as tmp:
            problems = amc.check(Path(tmp))
            self.assertEqual(len(problems), 2)
            self.assertTrue(all("cannot read" in p for p in problems))

    def test_the_committed_tree_passes(self):
        root = Path(__file__).resolve().parents[3]
        self.assertEqual(amc.check(root), [])


if __name__ == "__main__":
    unittest.main()
