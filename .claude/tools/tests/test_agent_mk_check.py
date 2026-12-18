# cspell:word Cdir
# cspell:word fother
# cspell:word SHELLFLAGS
# cspell:word ONESHELL
# cspell:word NOTPARALLEL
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
        flags = (
            "-C programs",
            "-Cdir",
            "-f other.mk",
            "-fother.mk",
            "--file=o.mk",
            "--directory=d",
            "--eval=x",
        )
        for flag in flags:
            with self.subTest(flag=flag):
                problems = amc.check_agent_mk(f"x:\n\t$(MAKE) {flag} x\n")
                self.assertTrue(any("outside" in p for p in problems), problems)

    def test_make_call_with_an_assignment_passes(self):
        text = "a:\n\techo\nx:\n\t$(MAKE) VERBOSE=1 a\n"
        self.assertEqual(amc.check_agent_mk(text), [])

    def test_bare_make_fails(self):
        for recipe in ("make test", "@make a", "cd x && make a"):
            with self.subTest(recipe=recipe):
                problems = amc.check_agent_mk(f"a:\n\techo\nx:\n\t{recipe}\n")
                self.assertTrue(any("bare `make`" in p for p in problems), problems)

    def test_continued_shell_comment_hides_no_cargo(self):
        text = "x:\n\t# note \\\n\tcargo build\n"
        self.assertTrue(any("`cargo`" in p for p in amc.check_agent_mk(text)))

    def test_variable_assignment_is_not_a_rule(self):
        self.assertEqual(amc.check_agent_mk("A ::= b\nB := c:d\n"), [])


class OverrideTest(unittest.TestCase):
    """agent.mk is included last, so a shared name would override the root."""

    OTHERS = ({"program", "test"}, {"POSTGRES_TEST_CRATES", "DS_CHECKOUT"})

    def problems(self, text):
        return amc.check_agent_mk(text, self.OTHERS)

    def test_clean_file_passes(self):
        self.assertEqual(self.problems(CLEAN), [])

    def test_redefining_a_root_target_fails(self):
        problems = self.problems(".PHONY: program\nprogram:\n\tpython3 x.py\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("`program` is also a target", problems[0])

    def test_adding_a_prerequisite_to_a_root_target_fails(self):
        text = CLEAN + "\ntest: tools-tests\n"
        self.assertTrue(
            any("`test` is also a target" in p for p in self.problems(text))
        )

    def test_overriding_a_root_variable_fails(self):
        problems = self.problems("POSTGRES_TEST_CRATES := none\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("override it", problems[0])

    def test_expanding_a_root_variable_fails(self):
        problems = self.problems("x:\n\tpython3 a.py $(DS_CHECKOUT)\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("$(DS_CHECKOUT)", problems[0])

    def test_special_variables_fail(self):
        for line in ("SHELL := /bin/true", "MAKEFLAGS += -k", ".SHELLFLAGS := -c"):
            with self.subTest(line=line):
                problems = self.problems(line + "\n")
                self.assertTrue(
                    any("special variable" in p for p in problems), problems
                )

    def test_special_targets_fail(self):
        for target in (".ONESHELL", ".NOTPARALLEL", ".DEFAULT"):
            with self.subTest(target=target):
                problems = self.problems(f"{target}:\n")
                self.assertTrue(any("special target" in p for p in problems), problems)

    def test_directives_fail(self):
        lines = (
            "export RUSTFLAGS := -Dx",
            "unexport CI",
            "override X := y",
            "vpath %.rs src",
            "define BODY",
            "include other.mk",
        )
        for line in lines:
            with self.subTest(line=line):
                problems = self.problems(line + "\n")
                self.assertTrue(any("reaches beyond" in p for p in problems), problems)

    def test_eval_fails(self):
        problems = self.problems("$(eval x: ; car$(EMPTY)go build)\n")
        self.assertTrue(any("$(eval" in p for p in problems), problems)

    def test_definitions_read_targets_and_variables(self):
        text = "A := 1\nB ?= 2\n\tC := recipe\n.PHONY: t\nt u: A\n\techo\n"
        self.assertEqual(amc.definitions(text), ({"t", "u"}, {"A", "B"}))


class IncludeTest(unittest.TestCase):
    def test_plain_include_passes(self):
        self.assertEqual(amc.check_include(ROOT_OK), [])

    def test_missing_include_fails(self):
        problems = amc.check_include("all: lint\n")
        self.assertEqual(len(problems), 2)
        self.assertIn("node/node.mk", problems[1])

    def test_soft_include_fails(self):
        for rel in amc.REQUIRED_INCLUDES:
            for prefix in ("-", "s"):
                with self.subTest(rel=rel, prefix=prefix):
                    text = ROOT_OK.replace(f"include {rel}", f"{prefix}include {rel}")
                    problems = amc.check_include(text)
                    self.assertEqual(len(problems), 1)
                    self.assertIn("-include", problems[0])
                    self.assertIn(rel, problems[0])


class CheckTest(unittest.TestCase):
    def test_reads_both_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude/make").mkdir(parents=True)
            (root / amc.AGENT_MK).write_text(CLEAN)
            (root / amc.MAKEFILE).write_text(ROOT_OK)
            (root / "node").mkdir()
            (root / "node/node.mk").write_text(".PHONY: n\nn:\n\techo\n")
            self.assertEqual(amc.check(root), [])
            self.assertEqual(amc.main(["--root", tmp]), 0)
            # A target the node file defines is an outside definition too.
            (root / "node/node.mk").write_text("tools-tests-a:\n\techo\n")
            problems = amc.check(root)
            self.assertTrue(any("`tools-tests-a` is also" in p for p in problems))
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
