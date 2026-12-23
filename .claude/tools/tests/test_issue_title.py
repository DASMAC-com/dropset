"""Tests for ``issue_title.py``, the one title-token parser."""

from __future__ import annotations

import ast
import pathlib
import re
import unittest
from unittest import mock

import issue_title as it


class ParseTest(unittest.TestCase):
    #: title -> (brackets, claude)
    CASES = {
        "[Task/Bedrock] Claude: Give the tool a read": (("[Task/Bedrock]",), True),
        "[Chore/Anthropic] [Operator] Claude: Hand it over": (
            ("[Chore/Anthropic]", "[Operator]"),
            True,
        ),
        "  [Task/Bedrock]   Claude:Tight": (("[Task/Bedrock]",), True),
        "Claude: No token": ((), True),
        "[Task/Bedrock] Add a market": (("[Task/Bedrock]",), False),
        "[Task/Bedrock] Fix Claude: in the subject": (("[Task/Bedrock]",), False),
        "[SDK] Add y": (("[SDK]",), False),
        "claude: lower case": ((), False),
        "": ((), False),
    }

    def test_brackets_and_the_claude_mark(self) -> None:
        for title, (brackets, claude) in self.CASES.items():
            with self.subTest(title=title):
                head = it.parse(title)
                self.assertEqual(head.brackets, brackets)
                self.assertEqual(head.claude, claude)
                self.assertEqual(it.is_claude(title), claude)

    def test_token_run_lists_claude_last(self) -> None:
        self.assertEqual(
            it.token_run("[Task/Bedrock] [Operator] Claude: x"),
            ("[Task/Bedrock]", "[Operator]", "Claude:"),
        )
        self.assertEqual(it.token_run("Plain subject"), ())

    def test_offsets_bound_the_run(self) -> None:
        title = "[Task/Bedrock] Claude: Subject"
        head = it.parse(title)
        self.assertEqual(title[: head.brackets_end], "[Task/Bedrock] ")
        self.assertEqual(title[head.end :], " Subject")

    def test_none_is_not_claude(self) -> None:
        self.assertFalse(it.is_claude(None))


class SplitLaunchTokenTest(unittest.TestCase):
    def test_closed_set_only(self) -> None:
        self.assertEqual(
            it.split_launch_token("[Task/Bedrock] Claude: x"),
            ("[Task/Bedrock]", "Claude: x"),
        )
        self.assertEqual(it.split_launch_token("[Operator] y"), ("[Operator]", "y"))
        # A product bracket stays in the subject.
        self.assertEqual(it.split_launch_token("[SDK] Add y"), ("", "[SDK] Add y"))


class LeadTest(unittest.TestCase):
    def test_first_bracket(self) -> None:
        found = it.lead("  [Task/Bedrock] x")
        self.assertEqual((found.verb, found.substrate), ("task", "bedrock"))
        self.assertEqual((found.text, found.offset), ("[Task/Bedrock]", 2))
        self.assertTrue(found.is_launch)
        self.assertIsNone(it.lead("Plain"))
        self.assertIsNone(it.lead("[SDK-x] y"))

    def test_launch_needs_both_halves_and_no_operator(self) -> None:
        self.assertFalse(it.lead("[Task] x").is_launch)
        self.assertFalse(it.lead("[Operator/Bedrock] x").is_launch)
        self.assertFalse(it.lead("[Bogus/Bedrock] x").is_launch)

    def test_bracket_halves_keep_a_half_the_parser_would_drop(self) -> None:
        self.assertEqual(it.bracket_halves("[Task/Bedrock2]"), ("task", "bedrock2"))
        self.assertEqual(it.bracket_halves("[Task2/Bedrock]"), ("task2", "bedrock"))
        self.assertEqual(it.bracket_halves("[a/b/c]"), ("a", "b/c"))
        self.assertEqual(it.bracket_halves("[Task]"), ("task", ""))

    def test_build_token(self) -> None:
        self.assertEqual(it.build_token("task", "bedrock"), "[Task/Bedrock]")
        self.assertEqual(it.build_token("Operator"), "[Operator]")

    def test_the_tier_part_is_the_task_verbs_only(self) -> None:
        found = it.lead("[Task/Bedrock/helper] x")
        self.assertEqual((found.tier, found.is_launch), ("helper", True))
        for title in ("[Chore/Bedrock/Helper] x", "[Task/Bedrock/Advisor] x"):
            with self.subTest(title=title):
                self.assertFalse(it.lead(title).is_launch)
        self.assertEqual(
            it.build_token("task", "anthropic", "helper"), "[Task/Anthropic/Helper]"
        )
        with self.assertRaises(ValueError):
            it.build_token("chore", "bedrock", "helper")
        # A writer's closed set keeps the part on a Task token only.
        self.assertEqual(
            it.split_launch_token("[Task/Bedrock/Helper] Claude: x"),
            ("[Task/Bedrock/Helper]", "Claude: x"),
        )
        self.assertEqual(
            it.split_launch_token("[Chore/Bedrock/Helper] x"),
            ("", "[Chore/Bedrock/Helper] x"),
        )

    def test_the_tier_rationale_line(self) -> None:
        body = (
            "**Estimate**: ~20 changed lines\n\n**Tier**: helper — one manifest entry\n"
        )
        self.assertEqual(it.tier_line(body), "helper")
        self.assertEqual(
            it.tier_rationale(body), "**Tier**: helper — one manifest entry"
        )
        self.assertIsNone(it.tier_line("Tier: helper"))
        self.assertIsNone(it.tier_line(None))

    def test_leads_with_token(self) -> None:
        self.assertTrue(it.leads_with_token("[chore/anthropic] x"))
        self.assertTrue(it.leads_with_token("[Operator] x"))
        self.assertTrue(it.leads_with_token("[Discussion] x"))
        self.assertFalse(it.leads_with_token("[Task] x"))
        self.assertFalse(it.leads_with_token("[Operator/Bedrock] x"))
        self.assertFalse(it.leads_with_token("[Discussion/Bedrock] x"))

    def test_design_is_canonical_at_column_zero(self) -> None:
        self.assertTrue(it.is_design("[Architect/Bedrock] x"))
        self.assertFalse(it.is_design(" [Architect/Bedrock] x"))
        self.assertFalse(it.is_design("[architect/bedrock] x"))
        self.assertFalse(it.is_design("[Architect] x"))
        self.assertFalse(it.is_design("[Task/Bedrock] x"))

    def test_chore_and_operator_reads(self) -> None:
        self.assertTrue(it.is_chore(" [CHORE/anything"))
        self.assertFalse(it.is_chore("[Task/Bedrock] [Chore/Bedrock]"))
        self.assertTrue(it.has_chore_token("[Operator] [Chore/Bedrock] x"))
        self.assertTrue(it.has_operator("[Chore/Anthropic] [OPERATOR] x"))
        self.assertFalse(it.has_operator("[Task/Bedrock] x [Operator]"))
        self.assertTrue(it.mentions_operator("x [operator]"))
        self.assertEqual(
            it.swap_operator("[x] [OPERATOR] ", "[Chore/Bedrock]"),
            "[x] [Chore/Bedrock] ",
        )

    def test_swap_operator_without_one_keeps_the_run(self) -> None:
        self.assertEqual(it.swap_operator("[SDK] ", "[Chore/Bedrock]"), "[SDK] ")

    def test_discussion(self) -> None:
        self.assertTrue(it.is_discussion(" Discussion "))
        self.assertTrue(it.is_discussion("[Task/Bedrock] [Discussion] x"))
        self.assertFalse(it.is_discussion("Discussion of x"))
        self.assertFalse(it.is_discussion(None))


class OneParserTest(unittest.TestCase):
    """No tool but ``issue_title`` writes a token pattern of its own."""

    #: A regex literal for a bracket (``\\[``) that names a token word.
    _BRACKET = re.compile(r"\\\[")
    _WORDS = re.compile(
        r"task|chore|architect|operator|discussion|bedrock|anthropic|claude:"
        r"|\[A-Za-z\]\+\)",
        re.IGNORECASE,
    )

    def token_patterns(self, source: str) -> list[int]:
        """The lines of ``source``'s string constants (not its doc blocks) that
        spell a token pattern: a regex bracket beside a token word."""
        tree = ast.parse(source)
        doc_nodes = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(
                node,
                (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef),
            )
            and node.body
            and isinstance(node.body[0], ast.Expr)
        }
        return [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in doc_nodes
            and self._BRACKET.search(node.value)
            and self._WORDS.search(node.value)
        ]

    def test_scanner_fires_on_the_old_shapes(self) -> None:
        for pattern in (
            r"\A\s*\[([A-Za-z]+)(?:/([A-Za-z]+))?\]",
            r"\[Architect/(?:Bedrock|Anthropic)\]",
            r"^\s*\[Chore/",
            r"\[operator\]",
            r"(?:\[[^\]]*\])*?\s*\[discussion\]",
            r"^(\[[^\]]*\]\s*)*(Claude:)?",
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(
                    self.token_patterns(f"import re\nX = re.compile({pattern!r})\n"),
                    [2],
                )
        # A docstring and an unrelated regex stay quiet.
        self.assertEqual(self.token_patterns('"""\\[Task/Bedrock]"""\n'), [])
        self.assertEqual(self.token_patterns("X = r'#\\[ignore\\b'\n"), [])

    def test_no_token_pattern_elsewhere(self) -> None:
        tools = pathlib.Path(__file__).resolve().parent.parent
        found = []
        for path in sorted(tools.glob("*.py")):
            if path.name == "issue_title.py":
                continue
            for line in self.token_patterns(path.read_text(encoding="utf-8")):
                found.append(f"{path.name}:{line}")
        self.assertEqual(found, [], "token patterns belong in issue_title.py")


class FetchTitlesTest(unittest.TestCase):
    def test_chunks_and_dedups(self) -> None:
        seen = []

        def post(api_key, query, variables, error):
            seen.append(variables)
            numbers = variables["filter"]["number"]["in"]
            return {
                "issues": {"nodes": [{"number": n, "title": f"t{n}"} for n in numbers]}
            }

        with (
            mock.patch.object(it, "TITLES_CHUNK", 2),
            mock.patch.object(it.linear_api, "post", post),
        ):
            got = it.fetch_titles("key", "team", [3, 1, 2, 1])
        self.assertEqual(got, {1: "t1", 2: "t2", 3: "t3"})
        self.assertEqual([v["filter"]["number"]["in"] for v in seen], [[1, 2], [3]])
        self.assertEqual(seen[0]["filter"]["team"], {"id": {"eq": "team"}})


if __name__ == "__main__":
    unittest.main()
