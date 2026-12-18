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
TOOLS_PY := $(if $(shell command -v uv),uv run python,python3)
TOOLS_QUIET = $(if $(CI),,@python3 run_quiet.py \\
\t--label '$@' --)
tools_name = $(basename $(1)).py

.PHONY: tools-tests
tools-tests:
\t# make each tree run, one after another
\t$(MAKE) --no-print-directory -j1 -k \\
\t\ttools-tests-a tools-tests-b

.PHONY: tools-tests-a
tools-tests-a:
\t$(TOOLS_QUIET) $(TOOLS_PY) -m unittest discover -s a $(ARGS)

.PHONY: tools-tests-b
tools-tests-b: tools-tests-a
\t$(TOOLS_QUIET) $(TOOLS_PY) -m unittest discover -s b
"""

ROOT_OK = "all: lint\n\ninclude .claude/make/agent.mk\ninclude node/node.mk\n"


def any_has(problems, text):
    return any(text in p for p in problems)


class AgentMkTest(unittest.TestCase):
    def test_clean_file_passes(self):
        self.assertEqual(amc.check_agent_mk(CLEAN), [])

    def test_cargo_in_a_recipe_fails(self):
        text = CLEAN + "\n.PHONY: x\nx:\n\tcargo nextest run\n"
        problems = amc.check_agent_mk(text)
        self.assertEqual(len(problems), 1)
        self.assertIn("`cargo`", problems[0])

    def test_forbidden_word_in_a_variable_fails(self):
        problems = amc.check_agent_mk("TOOLS_T := $(CARGO_TARGET)/deploy\n")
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
                self.assertTrue(any_has(problems, "outside"), problems)

    def test_make_call_with_an_assignment_passes(self):
        text = "a:\n\techo\nx:\n\t$(MAKE) VERBOSE=1 a\n"
        self.assertEqual(amc.check_agent_mk(text), [])

    def test_bare_make_fails(self):
        for recipe in ("make test", "@make a", "cd x && make a"):
            with self.subTest(recipe=recipe):
                problems = amc.check_agent_mk(f"a:\n\techo\nx:\n\t{recipe}\n")
                self.assertTrue(any_has(problems, "bare `make`"), problems)

    def test_make_in_a_recipe_comment_passes(self):
        text = "x:\n\t# make sure it runs\n\techo\n"
        self.assertEqual(amc.check_agent_mk(text), [])

    def test_continued_shell_comment_hides_no_cargo(self):
        text = "x:\n\t# note \\\n\tcargo build\n"
        self.assertTrue(any_has(amc.check_agent_mk(text), "`cargo`"))

    def test_variable_assignment_is_not_a_rule(self):
        text = "TOOLS_A ::= b\nTOOLS_B := c:d\n"
        self.assertEqual(amc.check_agent_mk(text), [])

    def test_directive_word_inside_a_target_name_passes(self):
        for name in ("export-x", "include-y", "define-z", "override-w"):
            with self.subTest(name=name):
                text = f".PHONY: {name}\n{name}:\n\techo\n"
                self.assertEqual(amc.check_agent_mk(text), [])


class NamespaceTest(unittest.TestCase):
    """A name outside TOOLS_ could be one the root reads or the environment
    supplies, which no collision list can see."""

    def test_names_outside_the_namespace_fail(self):
        for line in (
            "ARGS := --evil",
            "PATH := /x:$(PATH)",
            "RUSTFLAGS := -D",
            "CI :=",
        ):
            with self.subTest(line=line):
                problems = amc.check_agent_mk(line + "\n")
                self.assertTrue(any_has(problems, "namespace"), problems)

    def test_names_inside_the_namespace_pass(self):
        text = "TOOLS_X := 1\ntools_f = $(1)\n"
        self.assertEqual(amc.check_agent_mk(text), [])


class ParseTimeTest(unittest.TestCase):
    """Anything evaluated at parse time runs on every make invocation."""

    def test_parse_time_runs_fail(self):
        allowed = "the only one allowed"
        cases = {
            "TOOLS_X != touch f": "`!=` assignment",
            "TOOLS_X := $(shell touch f)": allowed,
            "$(shell touch f)": allowed,
            "$(file >x.rs,junk)": allowed,
            "TOOLS_Y = $(shell command -v uv; touch f)": allowed,
        }
        for line, want in cases.items():
            with self.subTest(line=line):
                problems = amc.check_agent_mk(line + "\n")
                self.assertTrue(any_has(problems, want), problems)

    def test_unreadable_top_level_lines_fail(self):
        for text in ("ifeq ($(CI),)\nendif\n", "$(info hello)\n", "endif\n"):
            with self.subTest(text=text):
                problems = amc.check_agent_mk(text)
                self.assertTrue(any_has(problems, "neither"), problems)

    def test_the_command_probe_is_allowed(self):
        text = "TOOLS_PY := $(if $(shell command -v uv),a,b)\n"
        self.assertEqual(amc.check_agent_mk(text), [])

    def test_pattern_and_computed_targets_fail(self):
        for target in ("target/%.so", "$(TOOLS_GOAL)"):
            with self.subTest(target=target):
                problems = amc.check_agent_mk(f"{target}:\n\tpython3 x.py\n")
                self.assertTrue(any_has(problems, "pattern or computed"), problems)


class OverrideTest(unittest.TestCase):
    """agent.mk is included last, so a shared name would override the root."""

    OTHERS = (
        {"program", "test"},
        {"POSTGRES_TEST_CRATES", "DROPSET_CHECKOUT", "TOOLS_SHARED"},
        {"ARGS", "TOOLS_READ"},
    )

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
        self.assertTrue(any_has(self.problems(text), "`test` is also a target"))

    def test_assigning_a_name_the_root_assigns_or_reads_fails(self):
        for var in ("TOOLS_SHARED", "TOOLS_READ"):
            with self.subTest(var=var):
                problems = self.problems(f"{var} := none\n")
                self.assertEqual(len(problems), 1)
                self.assertIn("would change it", problems[0])

    def test_expanding_a_root_variable_fails(self):
        problems = self.problems("x:\n\tpython3 a.py $(DROPSET_CHECKOUT)\n")
        self.assertEqual(len(problems), 1)
        self.assertIn("$(DROPSET_CHECKOUT)", problems[0])

    def test_special_variables_fail(self):
        for line in ("SHELL := /bin/true", "MAKEFLAGS += -k", ".SHELLFLAGS := -c"):
            with self.subTest(line=line):
                problems = self.problems(line + "\n")
                self.assertTrue(any_has(problems, "special variable"), problems)

    def test_special_targets_fail(self):
        for target in (".ONESHELL", ".NOTPARALLEL", ".DEFAULT"):
            with self.subTest(target=target):
                problems = self.problems(f"{target}:\n")
                self.assertTrue(any_has(problems, "special target"), problems)

    def test_directives_fail(self):
        lines = (
            "export RUSTFLAGS := -Dx",
            "unexport CI",
            "override TOOLS_X := y",
            "vpath %.rs src",
            "define BODY",
            "include other.mk",
        )
        for line in lines:
            with self.subTest(line=line):
                problems = self.problems(line + "\n")
                self.assertTrue(any_has(problems, "reaches beyond"), problems)

    def test_eval_fails(self):
        problems = self.problems("$(eval x: ; car$(EMPTY)go build)\n")
        self.assertTrue(any_has(problems, "$(eval"), problems)

    def test_call_of_a_builtin_fails(self):
        for line in (
            "TOOLS_A := $(call shell,touch f)",
            "TOOLS_B := $(call file,>x.rs,junk)",
            "TOOLS_C := $(call eval,ARGS := x)",
        ):
            with self.subTest(line=line):
                problems = self.problems(line + "\n")
                self.assertTrue(any_has(problems, "may name only"), problems)

    def test_call_of_an_own_function_passes(self):
        text = "tools_f = $(1).py\nTOOLS_X := $(call tools_f,a)\n"
        self.assertEqual(self.problems(text), [])

    def test_tab_line_outside_a_rule_is_read_as_a_makefile_line(self):
        problems = self.problems("TOOLS_C := 1\n\tARGS := evil\n")
        self.assertTrue(any_has(problems, "`ARGS` lies outside"), problems)

    def test_tab_line_after_a_blank_inside_a_rule_stays_a_recipe(self):
        text = "x:\n\techo a\n\n\techo b\n"
        self.assertEqual(self.problems(text), [])

    def test_phony_of_an_outside_target_fails(self):
        for target in ("test", "target/deploy/dropset.so"):
            with self.subTest(target=target):
                problems = self.problems(f".PHONY: {target}\n")
                self.assertTrue(any_has(problems, "`.PHONY` names"), problems)

    def test_definitions_read_targets_and_variables(self):
        # A tab-led line with no rule open is an assignment; inside one, a recipe.
        text = (
            "A := 1\nB ?= 2\n\tE := real\n.PHONY: t\n"
            "t u: A\n\tC := recipe\n\techo $(B) $(D)\n"
        )
        self.assertEqual(
            amc.definitions(text), ({"t", "u"}, {"A", "B", "E"}, {"B", "D"})
        )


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
            self.assertTrue(any_has(problems, "`tools-tests-a` is also"))
            # So is a name a root recipe expands.
            (root / "node/node.mk").write_text("n:\n\techo $(TOOLS_PY)\n")
            self.assertTrue(any_has(amc.check(root), "`TOOLS_PY` is also"))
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
