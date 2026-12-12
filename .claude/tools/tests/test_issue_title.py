"""Tests for ``issue_title.py``, the one title-token parser."""

from __future__ import annotations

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
