#!/usr/bin/env python3
"""Unit tests for `verb_check.py` (stdlib unittest, no network).

The rows of the module docstring's outcome table, each over an embedded title
fixture, and the `resolve` library form; the Linear read is replaced at the
`fetch` seam.
"""

from __future__ import annotations

import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import verb_check

#: Embedded fixtures: the issue titles the rows below launch against.
TITLES = {
    "plain": "Add the verb title guard",
    "chore_anthropic": "[Chore/Anthropic] Rotate the deploy key",
    # The retired verb's token: no longer a launch token.
    "explore_bedrock": "[Explore/Bedrock] Audit the feeds runner",
    "plan_bedrock": "[Plan/Bedrock] Claude: Linear orchestration",
    "task_anthropic": "[Task/Anthropic] Survey the DFlow docs",
    "operator": "[Operator] Grind the mainnet keys",
    # A hand-executed item that also carries a launch token ahead of the mark.
    "operator_after_token": "[Chore/Anthropic] [Operator] Rotate the signer",
    # The mark only counts among the leading brackets, never in the prose.
    "operator_in_prose": "[Chore/Anthropic] Fix the [Operator] view",
    "discussion": "[Discussion] node hold, frontend rate limits",
    # A launch token beside the mark: the mark wins wherever it sits.
    "discussion_after_token": "[Task/Bedrock] [Discussion] today",
    "discussion_before_token": "[Discussion] [Chore/Anthropic] today",
    # The operator's template title, held until the close's rename.
    "discussion_plain": "Discussion",
    # The bare word opening a title is prose, not the mark.
    "discussion_in_prose": "Discussion of the fee tiers",
    "half": "[Chore] Rotate the deploy key",
    "foreign": "[WIP] Something",
}


def _run(
    argv, title=None, *, error=None, key="lin_api_test", body="", body_error=False
):
    def fetch(api_key, identifier):
        if error is not None:
            raise verb_check.VerbCheckError(error)
        return title

    def fetch_body(api_key, identifier):
        if body_error:
            raise verb_check.VerbCheckError("body not read")
        return body

    env = {"DROPSET_LINEAR_API_KEY": key} if key else {}
    err = io.StringIO()
    with mock.patch.dict(os.environ, env, clear=True), redirect_stderr(err):
        code = verb_check.run(argv, fetch=fetch, fetch_body=fetch_body)
    return code, err.getvalue()


def _issue(target, title=None, **kwargs):
    out = io.StringIO()
    with redirect_stdout(out):
        code, err = _run(["--plan-word", target], title, **kwargs)
    return code, out.getvalue(), err


class IssueMode(unittest.TestCase):
    """The verb-less read: the role and substrate both come from the token."""

    # REMOVE-ALIAS(ENG-2989)
    def test_an_older_shell_still_reads_the_retired_role_word(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code, _ = _run(["eng-1234"], TITLES["plan_bedrock"])
        self.assertEqual((code, out.getvalue()), (0, "architect bedrock claude\n"))

    # REMOVE-ALIAS(ENG-2989)
    def test_a_retired_token_launches_the_plan_role(self):
        title = "[Architect/Anthropic] Design the thing"
        self.assertEqual(_issue("eng-1234", title), (0, "plan anthropic\n", ""))

    def test_each_token_prints_its_line(self):
        for title, line in (
            ("chore_anthropic", "chore anthropic\n"),
            # A `Claude:` title adds the third word the launcher records.
            ("plan_bedrock", "plan bedrock claude\n"),
            ("task_anthropic", "task anthropic\n"),
            ("operator_in_prose", "chore anthropic\n"),
        ):
            with self.subTest(title=title):
                self.assertEqual(_issue("eng-1234", TITLES[title]), (0, line, ""))

    def test_claude_in_the_subject_adds_no_word(self):
        self.assertEqual(
            _issue("1234", "[Task/Bedrock] Teach Claude: a trick"),
            (0, "task bedrock\n", ""),
        )

    def test_an_explicit_task_on_bedrock_prints_its_line(self):
        self.assertEqual(
            _issue("1234", "[Task/Bedrock] Do x"), (0, "task bedrock\n", "")
        )

    def test_a_task_tier_part_prints_its_word_after_the_claude_word(self):
        for title, line in (
            ("[Task/Bedrock/Helper] Do x", "task bedrock tier=helper\n"),
            (
                "[Task/Anthropic/Executor] Claude: x",
                "task anthropic claude tier=executor\n",
            ),
        ):
            with self.subTest(title=title):
                self.assertEqual(_issue("1234", title), (0, line, ""))

    def test_a_tier_part_off_a_task_or_unknown_refuses(self):
        for title in (
            "[Chore/Bedrock/Helper] x",
            "[Plan/Anthropic/Executor] x",
            "[Task/Bedrock/Advisor] x",
        ):
            with self.subTest(title=title):
                code, out, err = _issue("1234", title)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("only a Task token takes", err)

    def test_no_token_refuses_naming_the_fix(self):
        code, out, err = _issue("1234", TITLES["plain"])
        self.assertEqual((code, out), (1, ""))
        self.assertIn("issue: refusing ENG-1234", err)
        self.assertIn("no issue token; add one, e.g. `[Task/Bedrock]`", err)

    def test_operator_and_malformed_brackets_refuse(self):
        for title, why in (
            ("operator", "no agent"),
            ("operator_after_token", "no agent"),
            ("discussion", "a discussion has no agent; reply on the issue"),
            ("discussion_after_token", "a discussion has no agent"),
            ("discussion_before_token", "a discussion has no agent"),
            ("discussion_plain", "a discussion has no agent"),
            ("discussion_in_prose", "no issue token"),
            ("half", "not a launch token"),
            ("foreign", "not a launch token"),
            ("explore_bedrock", "not a launch token"),
        ):
            with self.subTest(title=title):
                code, out, err = _issue("1234", TITLES[title])
                self.assertEqual((code, out), (1, ""))
                self.assertIn(why, err)

    def test_an_unreadable_title_refuses(self):
        for kwargs, why in (
            ({"error": "timed out"}, "title not read (timed out)"),
            ({"key": ""}, "DROPSET_LINEAR_API_KEY is unset"),
        ):
            with self.subTest(why=why):
                code, out, err = _issue("1234", **kwargs)
                self.assertEqual((code, out), (1, ""))
                self.assertIn(why, err)
                self.assertIn("launch again once Linear answers", err)

    def test_a_server_supplied_reason_reaches_the_terminal_printable_only(self):
        code, _, err = _issue("1234", error="HTTP 502: \x1b[2J gone")
        self.assertEqual(code, 1)
        self.assertNotIn("\x1b", err)
        self.assertIn("[2J gone", err)

    def test_a_padded_number_names_the_issue(self):
        seen = []

        def fetch(api_key, identifier):
            seen.append(identifier)
            return "[Task/Bedrock] x"

        with (
            mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}, clear=True),
            redirect_stdout(io.StringIO()),
        ):
            verb_check.run(["eng-0123"], fetch=fetch, fetch_body=lambda *_: "")
        self.assertEqual(seen, ["ENG-123"])

    def test_a_task_prints_its_filed_estimate_last(self):
        body = "Spec.\n\n**Estimate**: \\~450 changed lines\n\n**Fingerprint**: a:b"
        for title, line in (
            ("[Task/Bedrock] Do x", "task bedrock est=450\n"),
            ("[Task/Bedrock] Claude: Do x", "task bedrock claude est=450\n"),
            # Only a task carries an estimate to record.
            ("[Chore/Anthropic] Do x", "chore anthropic\n"),
        ):
            with self.subTest(title=title):
                self.assertEqual(_issue("1234", title, body=body), (0, line, ""))

    def test_an_estimate_is_a_whole_line_and_a_thousands_comma_reads(self):
        for body, line in (
            ("**Estimate**: ~1,200 changed lines", "task bedrock est=1200\n"),
            ("see **Estimate**: ~9 changed lines here", "task bedrock\n"),
            ("**Estimate**: about 40 lines", "task bedrock\n"),
            ("", "task bedrock\n"),
        ):
            with self.subTest(body=body):
                self.assertEqual(
                    _issue("1234", "[Task/Bedrock] x", body=body), (0, line, "")
                )

    def test_a_servers_line_prints_a_last_word(self):
        body = "## Why\n\n**Servers**: aws-docs, kraken-docs\n\n**Fingerprint**: x:y"
        for title, line in (
            ("[Task/Bedrock] Do x", "task bedrock servers=aws-docs,kraken-docs\n"),
            (
                "[Task/Bedrock] Claude: do x",
                "task bedrock claude servers=aws-docs,kraken-docs\n",
            ),
            (
                "[Chore/Anthropic] Do x",
                "chore anthropic servers=aws-docs,kraken-docs\n",
            ),
        ):
            with self.subTest(title=title):
                self.assertEqual(_issue("1234", title, body=body), (0, line, ""))

    def test_the_servers_word_follows_the_estimate(self):
        body = "**Estimate**: ~40 changed lines\n**Servers**: aws-docs"
        self.assertEqual(
            _issue("1234", "[Task/Bedrock] Do x", body=body),
            (0, "task bedrock est=40 servers=aws-docs\n", ""),
        )

    def test_a_body_without_the_line_adds_no_word(self):
        self.assertEqual(
            _issue("1234", "[Task/Bedrock] Do x", body="No servers here"),
            (0, "task bedrock\n", ""),
        )

    def test_an_unreadable_body_refuses_rather_than_drop_the_servers_line(self):
        code, out, err = _issue("1234", "[Task/Bedrock] x", body_error=True)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("body not read", err)

    def test_usage(self):
        # The removed check and print modes are usage errors now, a name too.
        for argv in (
            [],
            ["feeds"],
            ["task", "bedrock", "1"],
            ["--print", "chore", "1"],
            ["1", "2"],
        ):
            with self.subTest(argv=argv):
                self.assertEqual(_run(argv, TITLES["plain"])[0], 2)


class Resolve(unittest.TestCase):
    """The library form the dispatcher classes an `issue <n>` with."""

    def _resolve(self, title=None, *, error=None, key="k"):
        def fetch(api_key, identifier):
            if error is not None:
                raise verb_check.VerbCheckError(error)
            return title

        env = {"DROPSET_LINEAR_API_KEY": key} if key else {}
        with mock.patch.dict(os.environ, env, clear=True):
            return verb_check.resolve("1234", fetch)

    def test_a_token_resolves(self):
        self.assertEqual(self._resolve(TITLES["plan_bedrock"]), ("plan", "bedrock"))

    def test_every_refusal_raises_its_reason(self):
        for kwargs, why in (
            ({"title": TITLES["plain"]}, "no issue token"),
            ({"title": TITLES["operator"]}, "no agent"),
            ({"title": TITLES["discussion_after_token"]}, "reply on the issue"),
            ({"error": "timed out"}, "title not read (timed out)"),
            ({"key": ""}, "DROPSET_LINEAR_API_KEY is unset"),
        ):
            with self.subTest(why=why):
                with self.assertRaises(verb_check.VerbCheckError) as caught:
                    self._resolve(**kwargs)
                self.assertIn(why, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
