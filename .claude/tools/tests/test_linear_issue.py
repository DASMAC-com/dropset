#!/usr/bin/env python3
"""Unit tests for ``linear_issue.py`` (stdlib ``unittest``; no pytest).

The GraphQL transport is replaced with a recorder, so these assert the thing
that cannot be checked by eye and is the entire reason the tool exists: that
the stored issue body never reaches stdout, and that what does reach the wire
is the grown body rather than a replacement.
"""

from __future__ import annotations

import io
import os
import shlex
import shutil
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import linear_issue as li


class _Recorder:
    """Stands in for the GraphQL transport, recording what was sent."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, api_key, query, variables):
        self.calls.append((query, variables))
        if not self.responses:
            raise AssertionError("unexpected extra GraphQL call")
        return self.responses.pop(0)


class _Stubbed(unittest.TestCase):
    def setUp(self):
        real = li._post
        self.addCleanup(lambda: setattr(li, "_post", real))

    def install(self, responses):
        recorder = _Recorder(responses)
        li._post = recorder
        return recorder


class AppendBody(_Stubbed):
    @staticmethod
    def body(description):
        return {
            "issue": {
                "id": "u1",
                "identifier": "ENG-1",
                "url": "https://example.invalid/ENG-1",
                "description": description,
            }
        }

    @staticmethod
    def ok():
        return {"issueUpdate": {"success": True, "issue": {"identifier": "ENG-1"}}}

    def test_the_stored_body_never_reaches_the_returned_line(self):
        # The whole point of the tool. The body is read into this process,
        # grown, and sent back; what comes out is accounting.
        secret = "STORED BODY THAT MUST NOT BE ECHOED"
        self.install([self.body(secret), self.ok()])
        line = li.append_body("k", "ENG-1", "fresh evidence", dry_run=False)
        self.assertNotIn(secret, line)
        self.assertIn("APPENDED to ENG-1", line)

    def test_a_malformed_grows_line_refuses_before_any_call(self):
        rec = self.install([self.body("b"), self.ok()])
        with self.assertRaisesRegex(li.LinearIssueError, "no directory"):
            li.append_body("k", "ENG-1", "x\n\n**Grows**: SKILL.md +~1", dry_run=False)
        self.assertEqual(rec.calls, [])

    def test_the_addition_is_separated_by_exactly_one_blank_line(self):
        recorder = self.install([self.body("first\n"), self.ok()])
        li.append_body("k", "ENG-1", "second", dry_run=False)
        self.assertEqual(recorder.calls[-1][1]["description"], "first\n\nsecond\n")

    def test_the_stored_body_is_preserved_not_replaced(self):
        # An append that dropped the prior body would still print a plausible
        # success line, so the retained prefix is asserted directly.
        recorder = self.install([self.body("keep me"), self.ok()])
        li.append_body("k", "ENG-1", "added", dry_run=False)
        self.assertTrue(recorder.calls[-1][1]["description"].startswith("keep me"))

    def test_an_empty_body_does_not_gain_leading_blank_lines(self):
        recorder = self.install([self.body(""), self.ok()])
        li.append_body("k", "ENG-1", "only", dry_run=False)
        self.assertEqual(recorder.calls[-1][1]["description"], "only\n")

    def test_a_null_description_is_treated_as_empty(self):
        # Linear returns null, not "", for an issue filed with no body.
        recorder = self.install([self.body(None), self.ok()])
        li.append_body("k", "ENG-1", "only", dry_run=False)
        self.assertEqual(recorder.calls[-1][1]["description"], "only\n")

    def test_empty_text_is_refused_rather_than_written(self):
        recorder = self.install([])
        with self.assertRaises(li.LinearIssueError):
            li.append_body("k", "ENG-1", "   \n  ", dry_run=False)
        self.assertEqual(recorder.calls, [])

    def test_dry_run_does_not_even_read_the_body(self):
        recorder = self.install([])
        line = li.append_body("k", "ENG-1", "text", dry_run=True)
        self.assertTrue(line.startswith("WOULD APPEND"))
        self.assertEqual(recorder.calls, [])

    def test_a_reported_failure_raises_rather_than_claiming_success(self):
        self.install([self.body("x"), {"issueUpdate": {"success": False}}])
        with self.assertRaises(li.LinearIssueError):
            li.append_body("k", "ENG-1", "text", dry_run=False)

    def test_a_missing_issue_is_an_error_not_a_silent_skip(self):
        self.install([{"issue": None}])
        with self.assertRaises(li.LinearIssueError):
            li.append_body("k", "ENG-404", "text", dry_run=False)


class SpecSection(_Stubbed):
    BODY = "# Part 1\n\nthe brief\n"

    def test_the_first_write_appends_one_marked_section(self):
        body, action = li.replace_spec_section(self.BODY, "draft one\n")
        self.assertEqual(action, "APPENDED")
        self.assertEqual(
            body,
            "# Part 1\n\nthe brief\n\n# Design spec\n\ndraft one\n\n"
            "End of design spec.\n",
        )

    def test_a_later_round_replaces_the_section_whole_and_keeps_the_rest(self):
        first, _ = li.replace_spec_section(self.BODY, "draft one")
        stored = first + "\n# After\n\nkept\n"
        body, action = li.replace_spec_section(stored, "agreed spec")
        self.assertEqual(action, "REPLACED")
        self.assertNotIn("draft one", body)
        self.assertEqual(body.count(li.SPEC_HEADING), 1)
        self.assertTrue(body.startswith("# Part 1\n\nthe brief\n"))
        self.assertIn("agreed spec\n\nEnd of design spec.\n\n# After\n\nkept\n", body)

    def test_markers_quoted_in_a_fence_are_not_the_section(self):
        stored = (
            self.BODY + "\n```md\n# Design spec\n\nexample\n\n"
            "End of design spec.\n```\n"
        )
        body, action = li.replace_spec_section(stored, "real spec")
        self.assertEqual(action, "APPENDED")
        self.assertIn("```md\n# Design spec\n\nexample\n", body)
        self.assertTrue(body.endswith("real spec\n\nEnd of design spec.\n"))

    def test_an_unclosed_fence_in_the_body_is_refused_not_appended(self):
        first, _ = li.replace_spec_section(self.BODY, "draft one")
        with self.assertRaisesRegex(li.LinearIssueError, "stored body has an unclosed"):
            li.replace_spec_section("```\n" + first, "draft two")

    def test_an_unclosed_fence_in_the_spec_is_refused(self):
        with self.assertRaisesRegex(li.LinearIssueError, "spec file has an unclosed"):
            li.replace_spec_section(self.BODY, "```sh\nmake x\n")

    def test_an_empty_spec_is_refused(self):
        with self.assertRaisesRegex(li.LinearIssueError, "empty spec"):
            li.replace_spec_section(self.BODY, "\n\n")

    def test_a_second_spec_heading_is_refused(self):
        stored = self.BODY + "\n# Design spec\n\na\n\n# Design spec\n\nb\n"
        with self.assertRaisesRegex(li.LinearIssueError, "2 '# Design spec'"):
            li.replace_spec_section(stored, "c")

    def test_a_heading_without_its_end_line_is_refused(self):
        with self.assertRaisesRegex(li.LinearIssueError, "no 'End of design spec.'"):
            li.replace_spec_section(self.BODY + "\n# Design spec\n\na\n", "b")

    def test_spec_text_carrying_a_marker_is_refused(self):
        with self.assertRaisesRegex(li.LinearIssueError, "remove them"):
            li.replace_spec_section(self.BODY, "# Design spec\n\nx")

    def test_the_write_never_echoes_the_body(self):
        secret = "STORED BODY THAT MUST NOT BE ECHOED"
        recorder = self.install([AppendBody.body(secret), AppendBody.ok()])
        line = li.write_spec("k", "ENG-1", "the spec", dry_run=False)
        self.assertNotIn(secret, line)
        self.assertNotIn("the spec", line)
        self.assertIn("SPEC APPENDED in ENG-1", line)
        self.assertIn("End of design spec.", recorder.calls[-1][1]["description"])

    def test_dry_run_writes_nothing(self):
        recorder = self.install([AppendBody.body(self.BODY)])
        line = li.write_spec("k", "ENG-1", "the spec", dry_run=True)
        self.assertIn("WOULD SPEC APPENDED", line)
        self.assertEqual(len(recorder.calls), 1)

    @staticmethod
    def stated(description, state_type):
        reply = AppendBody.body(description)
        reply["issue"]["state"] = {"type": state_type}
        return reply

    def test_a_findings_block_after_the_end_line_survives_a_replace(self):
        first, _ = li.replace_spec_section(self.BODY, "draft one")
        findings = (
            "\n# Findings from child design 12, 2026-12-02\n\n"
            "- Part 2 changes: x, touching 13.\n"
        )
        body, action = li.replace_spec_section(first + findings, "agreed spec")
        self.assertEqual(action, "REPLACED")
        self.assertTrue(body.endswith("End of design spec.\n" + findings))

    def test_a_closed_issue_is_refused_first_write_included(self):
        first, _ = li.replace_spec_section(self.BODY, "draft one")
        for state_type in ("completed", "canceled"):
            for stored in (self.BODY, first):
                with self.subTest(state=state_type, written=stored is first):
                    recorder = self.install([self.stated(stored, state_type)])
                    with self.assertRaisesRegex(li.LinearIssueError, "not rewritten"):
                        li.write_spec("k", "ENG-1", "the spec", dry_run=False)
                    self.assertEqual(len(recorder.calls), 1)

    def test_an_in_review_issue_is_replaced_as_today(self):
        first, _ = li.replace_spec_section(self.BODY, "draft one")
        recorder = self.install([self.stated(first, "started"), AppendBody.ok()])
        line = li.write_spec("k", "ENG-1", "the spec", dry_run=False)
        self.assertIn("SPEC REPLACED in ENG-1", line)
        self.assertEqual(len(recorder.calls), 2)

    def test_dry_run_reports_the_refusal_not_would_spec(self):
        self.install([self.stated(self.BODY, "completed")])
        with self.assertRaisesRegex(li.LinearIssueError, "completed"):
            li.write_spec("k", "ENG-1", "the spec", dry_run=True)


class Find(_Stubbed):
    @staticmethod
    def rows(nodes):
        return {"issues": {"nodes": nodes}}

    def test_only_identifier_and_title_come_back(self):
        self.install(
            [self.rows([{"identifier": "ENG-7", "title": "Reference price guard"}])]
        )
        got = li.find("k", query="reference", project_id=None, state=None, limit=5)
        self.assertEqual(got, ["ENG-7  Reference price guard"])

    def test_the_title_predicate_is_sent(self):
        # The one clause that is never optional, and the entire reason the
        # subcommand exists. Without this assertion the base filter could be
        # replaced with `{}` — a search returning every issue in the workspace,
        # truncated to `first` — and every other Find test would stay green.
        recorder = self.install([self.rows([])])
        li.find("k", query="reference price", project_id=None, state=None, limit=5)
        sent = recorder.calls[-1][1]["filter"]
        self.assertEqual(sent["title"], {"containsIgnoreCase": "reference price"})

    def test_the_filters_are_sent_when_given(self):
        recorder = self.install([self.rows([])])
        li.find("k", query="q", project_id="p1", state="Backlog", limit=5)
        sent = recorder.calls[-1][1]["filter"]
        self.assertEqual(sent["project"], {"id": {"eq": "p1"}})
        self.assertEqual(sent["state"], {"name": {"eq": "Backlog"}})

    def test_the_limit_is_floored_as_well_as_capped(self):
        # `first: 0` or a negative returns a raw GraphQL error rather than the
        # one clean stderr line this module promises.
        recorder = self.install([self.rows([])])
        li.find("k", query="q", project_id=None, state=None, limit=0)
        self.assertEqual(recorder.calls[-1][1]["first"], 1)

    def test_the_cli_accepts_dry_run_after_the_subcommand(self):
        # The form the module's own Usage block teaches. Registered only on the
        # parent parser it exited 2 with "unrecognized arguments" — and this
        # tool's only write guard was unreachable in its documented spelling.
        args = li._parse_args(
            ["linear_issue.py", "append", "--id", "ENG-1", "--text", "x", "--dry-run"]
        )
        self.assertTrue(args.dry_run)

    def test_the_cli_accepts_dry_run_before_the_subcommand(self):
        # And the subparser's default must not overwrite it back to False.
        args = li._parse_args(
            ["linear_issue.py", "--dry-run", "append", "--id", "ENG-1", "--text", "x"]
        )
        self.assertTrue(args.dry_run)

    def test_absent_filters_are_omitted_rather_than_sent_as_null(self):
        recorder = self.install([self.rows([])])
        li.find("k", query="q", project_id=None, state=None, limit=5)
        sent = recorder.calls[-1][1]["filter"]
        self.assertNotIn("project", sent)
        self.assertNotIn("state", sent)

    def test_the_limit_is_capped(self):
        recorder = self.install([self.rows([])])
        li.find("k", query="q", project_id=None, state=None, limit=10_000)
        self.assertEqual(recorder.calls[-1][1]["first"], li.MAX_FIND)

    def test_no_matches_is_an_empty_list_not_an_error(self):
        self.install([self.rows([])])
        self.assertEqual(
            li.find("k", query="q", project_id=None, state=None, limit=5), []
        )


class FindMany(_Stubbed):
    """Several queries in one call: one grouped block per query."""

    def setUp(self):
        super().setUp()
        saved = os.environ.get("DROPSET_LINEAR_API_KEY")
        os.environ["DROPSET_LINEAR_API_KEY"] = "k"
        self.addCleanup(
            lambda: (
                os.environ.pop("DROPSET_LINEAR_API_KEY")
                if saved is None
                else os.environ.__setitem__("DROPSET_LINEAR_API_KEY", saved)
            )
        )

    def run_cli(self, argv):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(li.run(["linear_issue.py", *argv]), 0)
        return out.getvalue().splitlines()

    def test_one_query_keeps_the_bare_row_shape(self):
        self.install([Find.rows([{"identifier": "ENG-7", "title": "Price guard"}])])
        self.assertEqual(
            self.run_cli(["find", "--query", "price"]), ["ENG-7  Price guard"]
        )

    def test_each_query_gets_its_own_group_and_count(self):
        recorder = self.install(
            [
                Find.rows([{"identifier": "ENG-7", "title": "Price guard"}]),
                Find.rows([]),
            ]
        )
        got = self.run_cli(["find", "--query", "price", "--query", "fold stamp"])
        self.assertEqual(
            got,
            [
                "## price — 1 match(es)",
                "ENG-7  Price guard",
                "## fold stamp — 0 match(es)",
            ],
        )
        sent = [
            call[1]["filter"]["title"]["containsIgnoreCase"] for call in recorder.calls
        ]
        self.assertEqual(sent, ["price", "fold stamp"])

    def test_a_queries_file_adds_to_the_flags_and_skips_blank_lines(self):
        recorder = self.install([Find.rows([]), Find.rows([]), Find.rows([])])
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
            fh.write("alpha\n\n  beta  \n")
        self.addCleanup(os.unlink, fh.name)
        self.run_cli(["find", "--query", "first", "--queries-file", fh.name])
        sent = [
            call[1]["filter"]["title"]["containsIgnoreCase"] for call in recorder.calls
        ]
        self.assertEqual(sent, ["first", "alpha", "beta"])

    def test_repeated_and_blank_queries_are_sent_once(self):
        recorder = self.install([Find.rows([]), Find.rows([])])
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
            fh.write("alpha\nbeta\n")
        self.addCleanup(os.unlink, fh.name)
        self.run_cli(
            ["find", "--query", " alpha ", "--query", "  ", "--queries-file", fh.name]
        )
        sent = [c[1]["filter"]["title"]["containsIgnoreCase"] for c in recorder.calls]
        self.assertEqual(sent, ["alpha", "beta"])

    def test_no_query_at_all_is_a_clean_error(self):
        self.install([])
        with self.assertRaises(li.LinearIssueError):
            li.run(["linear_issue.py", "find"])


class CreateIssue(_Stubbed):
    """The bulk filer. Its reason to exist is that `save_issue` echoes the
    whole stored body on a *create* too, which is worst for exactly the callers
    whose bodies are long by design — one audit session's 9 calls cost ≈22.8k
    and supplied six of its eight largest results."""

    CREATED = {
        "issueCreate": {
            "success": True,
            "issue": {"identifier": "ENG-500", "url": "https://x/ENG-500"},
        }
    }

    def test_it_files_in_one_call_and_echoes_no_body(self):
        rec = self.install([self.CREATED])
        line = li.create_issue(
            "k",
            team_id="team-1",
            project_id="proj-1",
            title="Audit: something",
            body="a long body with FINDINGS in it",
            dry_run=False,
        )
        self.assertEqual(len(rec.calls), 1, "one call — no filing then amending")
        sent = rec.calls[0][1]["input"]
        self.assertEqual(sent["title"], "[Task/Bedrock] Audit: something")
        self.assertIn("FINDINGS", sent["description"])
        # The whole point: the body went to the wire, not to stdout.
        self.assertNotIn("FINDINGS", line)
        self.assertIn("ENG-500", line)

    def test_a_malformed_grows_line_refuses_before_any_call(self):
        rec = self.install([self.CREATED])
        with self.assertRaisesRegex(li.LinearIssueError, "no directory"):
            li.create_issue(
                "k",
                team_id="t",
                project_id="p",
                title="Claude: Grow it",
                body="b\n\n**Grows**: SKILL.md +~100",
            )
        self.assertEqual(rec.calls, [])

    def _filed_priority(self, title, **kwargs):
        rec = self.install([self.CREATED])
        line = li.create_issue(
            "k", team_id="t", project_id="p", title=title, body="b", **kwargs
        )
        return rec.calls[0][1]["input"].get("priority"), line

    def test_a_claude_task_with_no_priority_files_at_urgent(self):
        for title in ("Claude: Fix the tool", "[Chore/Anthropic] Claude: Fix it"):
            with self.subTest(title=title):
                priority, _ = self._filed_priority(title, claude_urgent=True)
                self.assertEqual(priority, li.CLAUDE_PRIORITY)
                self.assertEqual(priority, 1)

    def test_a_stated_priority_beats_the_claude_default(self):
        for stated in (2, 0):
            with self.subTest(stated=stated):
                priority, _ = self._filed_priority(
                    "Claude: Fix it", priority=stated, claude_urgent=True
                )
                self.assertEqual(priority, stated)

    def test_the_claude_default_needs_the_flag_and_the_mark(self):
        priority, _ = self._filed_priority("Claude: Fix it")
        self.assertIsNone(priority, "no flag: no default")
        priority, _ = self._filed_priority("Fix the Claude: parser", claude_urgent=True)
        self.assertIsNone(priority, "the mark leads the title, never mid-subject")

    def test_a_dry_run_names_the_claude_default(self):
        line = li.create_issue(
            "k",
            team_id="t",
            project_id="p",
            title="Claude: Fix it",
            body="b",
            claude_urgent=True,
            dry_run=True,
        )
        self.assertIn("priority 1 (Claude: default)", line)

    def test_the_cli_takes_claude_urgent(self):
        base = ["prog", "create", "--body-dir", "d"]
        self.assertFalse(li._parse_args(base).claude_urgent)
        self.assertTrue(li._parse_args([*base, "--claude-urgent"]).claude_urgent)

    PARENT = {"issue": {"id": "uuid-2323", "identifier": "ENG-2323"}}

    def test_a_parent_rides_the_one_create_as_parent_id(self):
        rec = self.install([self.PARENT, self.CREATED])
        line = li.create_issue(
            "k", team_id="t", project_id="p", title="t", body="b", parent="eng-2323"
        )
        self.assertEqual(len(rec.calls), 2, "one parent read, one create")
        self.assertEqual(rec.calls[0][1], {"id": "ENG-2323"})
        self.assertEqual(rec.calls[1][1]["input"]["parentId"], "uuid-2323")
        self.assertIn("parent ENG-2323", line)

    def test_a_dry_run_resolves_the_parent_and_names_its_id(self):
        rec = self.install([self.PARENT])
        line = li.create_issue(
            "k",
            team_id="t",
            project_id="p",
            title="t",
            body="b",
            parent="ENG-2323",
            dry_run=True,
        )
        self.assertEqual(len(rec.calls), 1, "the parent read only — no create")
        self.assertIn("WOULD FILE", line)
        self.assertIn("parentId uuid-2323", line)

    def test_an_unresolved_parent_refuses_before_any_create(self):
        for response in (
            {"issue": None},
            {"issue": {"id": "x", "identifier": "ENG-9"}},
        ):
            with self.subTest(response=response):
                rec = self.install([response])
                with self.assertRaises(li.LinearIssueError):
                    li.create_issue(
                        "k",
                        team_id="t",
                        project_id="p",
                        title="t",
                        body="b",
                        parent="ENG-2323",
                    )
                self.assertEqual(len(rec.calls), 1, "no create was sent")

    def test_a_transport_failure_on_the_parent_refuses_too(self):
        def boom(api_key, query, variables):
            raise li.LinearIssueError("Linear GraphQL error: Entity not found")

        li._post = boom
        with self.assertRaisesRegex(li.LinearIssueError, "did not resolve"):
            li.create_issue(
                "k", team_id="t", project_id="p", title="t", body="b", parent="ENG-1"
            )

    def test_a_malformed_parent_is_refused_without_a_call(self):
        rec = self.install([])
        with self.assertRaises(li.LinearIssueError):
            li.create_issue(
                "k", team_id="t", project_id="p", title="t", body="b", parent="2323"
            )
        self.assertEqual(rec.calls, [])

    def test_a_plain_backlog_filing_reminds_to_message_the_curator(self):
        states = {"team": {"states": {"nodes": [{"id": "s-b", "name": "Backlog"}]}}}
        self.install([states, self.CREATED])
        line = li.create_issue(
            "k", team_id="t", project_id="p", title="t", body="b", state="backlog"
        )
        first, reminder = line.split("\n")
        self.assertIn("ENG-500", first)
        self.assertEqual(reminder, li.CURATOR_REMINDER)

    def test_a_parked_or_todo_filing_carries_no_reminder(self):
        states = {
            "team": {
                "states": {
                    "nodes": [
                        {"id": "s-b", "name": "Backlog"},
                        {"id": "s-t", "name": "Todo"},
                    ]
                }
            }
        }
        milestones = {
            "project": {
                "projectMilestones": {"nodes": [{"id": "m", "name": "Session pending"}]}
            }
        }
        self.install([states, milestones, self.CREATED, states, self.CREATED])
        parked = li.create_issue(
            "k",
            team_id="t",
            project_id="p",
            title="t",
            body="b",
            state="Backlog",
            milestone="Session pending",
        )
        todo = li.create_issue(
            "k", team_id="t", project_id="p", title="t", body="b", state="Todo"
        )
        self.assertNotIn("REMINDER", parked)
        self.assertNotIn("REMINDER", todo)

    def test_state_and_milestone_are_resolved_from_names(self):
        """`board_batch.py fields` deliberately refuses a milestone NAME, which
        is right for a field write; a filer that could not name its own
        milestone would push the lookup back into the transcript."""
        rec = self.install(
            [
                {"team": {"states": {"nodes": [{"id": "s-todo", "name": "Todo"}]}}},
                {
                    "project": {
                        "projectMilestones": {
                            "nodes": [{"id": "m-af", "name": "Session pending"}]
                        }
                    }
                },
                self.CREATED,
            ]
        )
        li.create_issue(
            "k",
            team_id="team-1",
            project_id="proj-1",
            title="t",
            body="b",
            state="todo",  # case-insensitive
            milestone="Session pending",
            priority=3,
        )
        sent = rec.calls[-1][1]["input"]
        self.assertEqual(sent["stateId"], "s-todo")
        self.assertEqual(sent["projectMilestoneId"], "m-af")
        self.assertEqual(sent["priority"], 3)

    def test_everything_rides_the_creating_call(self):
        """Filing then amending costs a second full echo and buys nothing."""
        rec = self.install(
            [
                {"team": {"states": {"nodes": [{"id": "s", "name": "Todo"}]}}},
                self.CREATED,
            ]
        )
        li.create_issue(
            "k",
            team_id="t",
            project_id="p",
            title="t",
            body="b",
            state="Todo",
            assignee_id="me",
        )
        create_calls = [c for c in rec.calls if "issueCreate" in c[0]]
        self.assertEqual(len(create_calls), 1)
        sent = create_calls[0][1]["input"]
        self.assertEqual(sent["assigneeId"], "me")
        self.assertEqual(sent["stateId"], "s")

    def test_an_unknown_state_name_lists_what_is_available(self):
        self.install([{"team": {"states": {"nodes": [{"id": "s", "name": "Todo"}]}}}])
        with self.assertRaises(li.LinearIssueError) as ctx:
            li.create_issue(
                "k",
                team_id="t",
                project_id="p",
                title="t",
                body="b",
                state="Nope",
            )
        self.assertIn("Todo", str(ctx.exception))

    def test_a_dry_run_writes_nothing(self):
        rec = self.install([])
        line = li.create_issue(
            "k",
            team_id="t",
            project_id="p",
            title="t",
            body="b",
            state="Todo",
            milestone="Session pending",
            dry_run=True,
        )
        self.assertEqual(rec.calls, [])
        self.assertIn("WOULD FILE", line)
        self.assertIn("Session pending", line)

    def test_a_blank_title_or_body_is_refused(self):
        for kwargs in ({"title": "  "}, {"body": ""}):
            with self.subTest(kwargs=kwargs), self.assertRaises(li.LinearIssueError):
                li.create_issue(
                    "k",
                    team_id="t",
                    project_id="p",
                    **{"title": "t", "body": "b", **kwargs},
                )

    def test_an_unsuccessful_create_is_an_error_not_a_silent_pass(self):
        self.install([{"issueCreate": {"success": False}}])
        with self.assertRaises(li.LinearIssueError):
            li.create_issue("k", team_id="t", project_id="p", title="t", body="b")

    def _dry(self, **token) -> str:
        rec = self.install([])
        line = li.create_issue(
            "k",
            team_id="t",
            project_id="p",
            title="Claude: Do x",
            body="b",
            dry_run=True,
            **token,
        )
        self.assertEqual(rec.calls, [])
        return line

    def test_verb_and_substrate_prefix_the_whole_token(self):
        line = self._dry(verb="chore", substrate="anthropic")
        self.assertIn("WOULD FILE [Chore/Anthropic] Claude: Do x |", line)

    def test_token_input_is_case_insensitive_and_written_canonically(self):
        line = self._dry(verb="PLAN", substrate="Bedrock")
        self.assertIn("WOULD FILE [Plan/Bedrock] Claude: Do x |", line)

    def test_the_retired_explore_verb_is_refused(self):
        with self.assertRaises(li.LinearIssueError) as caught:
            self._dry(verb="explore", substrate="bedrock")
        self.assertIn("unknown --verb 'explore'", str(caught.exception))

    def test_task_on_either_substrate_is_written(self):
        for substrate, token in (("anthropic", "Anthropic"), ("BEDROCK", "Bedrock")):
            with self.subTest(substrate=substrate):
                line = self._dry(verb="Task", substrate=substrate)
                self.assertIn(f"WOULD FILE [Task/{token}] Claude: Do x |", line)

    def test_operator_writes_a_substrate_less_token(self):
        line = self._dry(verb="Operator")
        self.assertIn("WOULD FILE [Operator] Claude: Do x |", line)

    def test_no_flags_writes_task_on_bedrock(self):
        line = self._dry()
        self.assertIn("WOULD FILE [Task/Bedrock] Claude: Do x |", line)

    def test_no_flags_keeps_a_token_the_title_already_carries(self):
        rec = self.install([])
        line = li.create_issue(
            "k",
            team_id="t",
            project_id="p",
            title="[Chore/Anthropic] Do x",
            body="b",
            dry_run=True,
        )
        self.assertEqual(rec.calls, [])
        self.assertIn("WOULD FILE [Chore/Anthropic] Do x |", line)

    def test_no_flags_prefixes_a_bracket_that_is_not_a_token(self):
        for title in ("[WIP] Do x", "[Chore] Do x", "[Operator/Bedrock] Do x"):
            with self.subTest(title=title):
                rec = self.install([])
                line = li.create_issue(
                    "k",
                    team_id="t",
                    project_id="p",
                    title=title,
                    body="b",
                    dry_run=True,
                )
                self.assertEqual(rec.calls, [])
                self.assertIn(f"WOULD FILE [Task/Bedrock] {title} |", line)

    def test_leads_with_token(self):
        for title, want in (
            ("[Task/Bedrock] x", True),
            ("  [plan/anthropic] x", True),
            ("[Operator] x", True),
            ("[Operator/Bedrock] x", False),
            ("[Discussion] carried from 2026-12-04", True),
            ("[discussion] x", True),
            ("[Discussion/Bedrock] x", False),
            ("[Chore] x", False),
            ("[WIP] x", False),
            ("Plain x", False),
        ):
            with self.subTest(title=title):
                self.assertEqual(li.leads_with_token(title), want)

    def test_the_token_reaches_the_creating_call(self):
        rec = self.install([self.CREATED])
        li.create_issue(
            "k",
            team_id="t",
            project_id="p",
            title="Do x",
            body="b",
            verb="plan",
            substrate="bedrock",
        )
        self.assertEqual(rec.calls[0][1]["input"]["title"], "[Plan/Bedrock] Do x")

    def test_refusals_write_nothing(self):
        cases = {
            "operator with a substrate": {"verb": "operator", "substrate": "bedrock"},
            "verb alone": {"verb": "chore"},
            "substrate alone": {"substrate": "anthropic"},
            "unknown verb": {"verb": "explore", "substrate": "bedrock"},
            "unknown substrate": {"verb": "chore", "substrate": "vertex"},
        }
        for name, token in cases.items():
            with self.subTest(name), self.assertRaises(li.LinearIssueError):
                self._dry(**token)

    def test_the_cli_wires_verb_and_substrate(self):
        args = li._parse_args(
            [
                "prog",
                "create",
                "--title",
                "t",
                "--body-file",
                "f",
                "--verb",
                "chore",
                "--substrate",
                "anthropic",
            ]
        )
        self.assertEqual((args.verb, args.substrate), ("chore", "anthropic"))


class TickBoxes(unittest.TestCase):
    """The pure resolution: which lines a box text ticks, or why it refuses."""

    BODY = "\n".join(
        [
            "## Parts",
            "- [ ] Add the re-run block",
            "- [ ] Wire the probe",
            "- [x] Already landed",
            "* [ ] Fold the levers from [ENG-1986](https://linear.app/d/issue/ENG-1986/x)",
        ]
    )

    def test_an_exact_box_is_ticked_and_nothing_else_moves(self):
        body, ticked, already = li.tick_boxes(self.BODY, ["Wire the probe"])
        self.assertEqual((ticked, already), (1, 0))
        self.assertIn("- [x] Wire the probe", body)
        self.assertIn("- [ ] Add the re-run block", body)

    def test_a_tag_bearing_box_matches_on_the_bare_tag(self):
        # Linear stores the tag as a link; the stored markup is kept as is.
        body, ticked, _ = li.tick_boxes(self.BODY, ["Fold the levers from ENG-1986"])
        self.assertEqual(ticked, 1)
        self.assertIn("* [x] Fold the levers from [ENG-1986](", body)

    def test_a_unique_prefix_matches(self):
        _, ticked, _ = li.tick_boxes(self.BODY, ["Add the re-run"])
        self.assertEqual(ticked, 1)

    def test_an_already_ticked_box_is_counted_not_rewritten(self):
        body, ticked, already = li.tick_boxes(self.BODY, ["Already landed"])
        self.assertEqual((body, ticked, already), (self.BODY, 0, 1))

    def test_an_unknown_box_refuses(self):
        with self.assertRaisesRegex(li.LinearIssueError, "no checklist box"):
            li.tick_boxes(self.BODY, ["Not a box"])

    def test_duplicate_boxes_need_one_mention_each(self):
        body = "- [ ] Run lint\n## B\n- [ ] Run lint\n"
        with self.assertRaisesRegex(li.LinearIssueError, "2 box"):
            li.tick_boxes(body, ["Run lint"])
        new, ticked, _ = li.tick_boxes(body, ["Run lint", "Run lint"])
        self.assertEqual(ticked, 2)
        self.assertNotIn("[ ]", new)

    def test_a_prefix_never_lands_on_a_longer_box_past_a_ticked_one(self):
        # `Part 1` is ticked already; a prefix match must not fall through to
        # the open `Part 12`.
        body = "- [x] Part 1: foo\n- [ ] Part 12: bar\n"
        with self.assertRaisesRegex(li.LinearIssueError, "2 box"):
            li.tick_boxes(body, ["Part 1"])

    def test_two_texts_may_not_claim_one_box(self):
        with self.assertRaisesRegex(li.LinearIssueError, "both name one box"):
            li.tick_boxes(self.BODY, ["Wire the probe", "Wire the"])

    def test_naming_a_box_more_times_than_it_exists_refuses(self):
        with self.assertRaisesRegex(li.LinearIssueError, "named 2 time"):
            li.tick_boxes(self.BODY, ["Wire the probe", "Wire the probe"])

    def test_a_pasted_marker_in_any_form_is_stripped(self):
        for pasted in (
            "- [ ] Wire the probe",
            "* [X] Wire the probe",
            "  - [x] Wire the probe",
        ):
            _, ticked, _ = li.tick_boxes(self.BODY, [pasted])
            self.assertEqual(ticked, 1, pasted)

    def test_a_box_opening_with_a_code_span_matches_without_the_backticks(self):
        body = "- [ ] `linear_issue.py tick` matches **stripped** text\n"
        new, ticked, _ = li.tick_boxes(body, ["linear_issue.py tick matches stripped"])
        self.assertEqual(ticked, 1)
        # The stored markup is kept as is.
        self.assertIn("- [x] `linear_issue.py tick` matches **stripped**", new)

    def test_an_edge_underscore_is_emphasis_but_an_inner_one_is_kept(self):
        _, ticked, _ = li.tick_boxes("- [ ] _Fold_ the levers\n", ["Fold the levers"])
        self.assertEqual(ticked, 1)
        with self.assertRaisesRegex(li.LinearIssueError, "no checklist box"):
            li.tick_boxes("- [ ] rename foo_bar\n", ["rename foobar"])

    def test_a_markup_only_text_refuses_as_blank(self):
        with self.assertRaisesRegex(li.LinearIssueError, "blank box text"):
            li.tick_boxes(self.BODY, ["``"])

    def test_a_substring_of_a_ticked_box_counts_as_already_ticked(self):
        body, ticked, already = li.tick_boxes(self.BODY, ["landed"])
        self.assertEqual((body, ticked, already), (self.BODY, 0, 1))

    def test_a_unique_substring_matches_past_the_prefix(self):
        _, ticked, _ = li.tick_boxes(self.BODY, ["re-run block"])
        self.assertEqual(ticked, 1)

    def test_an_ambiguous_substring_refuses(self):
        body = "- [ ] Wire the probe\n- [ ] Rewire the probe\n"
        with self.assertRaisesRegex(li.LinearIssueError, "2 box"):
            li.tick_boxes(body, ["the probe"])

    def test_a_refusal_ticks_nothing(self):
        # Every box resolves before any is ticked: no half-applied body.
        with self.assertRaises(li.LinearIssueError):
            li.tick_boxes(self.BODY, ["Wire the probe", "Not a box"])


class Tick(_Stubbed):
    @staticmethod
    def issue(description="- [ ] One\n- [ ] Two", state=("Backlog", "unstarted")):
        return {
            "issue": {
                "id": "u1",
                "identifier": "ENG-1",
                "description": description,
                "state": {"name": state[0], "type": state[1]},
                "team": {
                    "states": {
                        "nodes": [
                            {"id": "s-ip", "name": "In Progress"},
                            {"id": "s-ir", "name": "In Review"},
                        ]
                    }
                },
            }
        }

    @staticmethod
    def ok(success=True):
        return {"issueUpdate": {"success": success}}

    def test_ticks_and_state_ride_one_write(self):
        recorder = self.install([self.issue(), self.ok()])
        line = li.tick("k", "ENG-1", ["One"])
        update = recorder.calls[-1][1]["input"]
        self.assertEqual(update["stateId"], "s-ip")
        self.assertEqual(update["description"], "- [x] One\n- [ ] Two")
        self.assertEqual(len(recorder.calls), 2)
        self.assertIn("TICKED ENG-1", line)

    def test_the_body_never_reaches_the_returned_line(self):
        self.install([self.issue("- [ ] One\nSECRET BODY"), self.ok()])
        self.assertNotIn("SECRET", li.tick("k", "ENG-1", ["One"]))

    def test_in_review_is_reclaimed(self):
        recorder = self.install([self.issue(state=("In Review", "started")), self.ok()])
        li.tick("k", "ENG-1", [], reclaim=True)
        self.assertEqual(recorder.calls[-1][1]["input"], {"stateId": "s-ip"})

    def test_a_terminal_state_is_never_regressed(self):
        recorder = self.install([self.issue(state=("Done", "completed")), self.ok()])
        line = li.tick("k", "ENG-1", ["One"])
        self.assertNotIn("stateId", recorder.calls[-1][1]["input"])
        self.assertIn("terminal", line)

    def test_in_review_is_never_moved_back_and_the_line_says_so(self):
        recorder = self.install([self.issue(state=("In Review", "started")), self.ok()])
        line = li.tick("k", "ENG-1", ["One"])
        self.assertNotIn("stateId", recorder.calls[-1][1]["input"])
        self.assertIn("state write skipped", line)

    def test_canceled_is_terminal_too(self):
        recorder = self.install([self.issue(state=("Canceled", "canceled"))])
        line = li.tick("k", "ENG-1", [])
        self.assertEqual(len(recorder.calls), 1)
        self.assertIn("terminal", line)

    def test_the_cli_wires_repeated_boxes_and_keep_state(self):
        recorder = self.install([self.issue(), self.ok()])
        real = li.linear_api.env_var
        self.addCleanup(lambda: setattr(li.linear_api, "env_var", real))
        li.linear_api.env_var = lambda *_a, **_k: "k"
        out = io.StringIO()
        with redirect_stdout(out):
            code = li.run(
                [
                    "linear_issue.py",
                    "tick",
                    "--id",
                    "ENG-1",
                    "--box",
                    "One",
                    "--box",
                    "Two",
                    "--keep-state",
                ]
            )
        self.assertEqual(code, 0)
        update = recorder.calls[-1][1]["input"]
        self.assertEqual(update, {"description": "- [x] One\n- [x] Two"})
        self.assertIn("2 box(es) ticked", out.getvalue())

    def test_the_cli_reads_code_span_boxes_from_a_box_file(self):
        """A code span in a box is refused inline by the shell guard."""
        body = "- [ ] `--since` day mode\n- [ ] Two\n- [ ] Three"
        recorder = self.install([self.issue(body), self.ok()])
        real = li.linear_api.env_var
        self.addCleanup(lambda: setattr(li.linear_api, "env_var", real))
        li.linear_api.env_var = lambda *_a, **_k: "k"
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "boxes.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("`--since` day mode\n\n")
            argv = ["linear_issue.py", "tick", "--id", "ENG-1", "--box", "Two"]
            with redirect_stdout(io.StringIO()):
                code = li.run([*argv, "--box-file", path, "--keep-state"])
        self.assertEqual(code, 0)
        self.assertEqual(
            recorder.calls[-1][1]["input"]["description"],
            "- [x] `--since` day mode\n- [x] Two\n- [ ] Three",
        )

    def test_nothing_to_tick_and_already_in_progress_writes_nothing(self):
        recorder = self.install([self.issue(state=("In Progress", "started"))])
        line = li.tick("k", "ENG-1", [])
        self.assertEqual(len(recorder.calls), 1)
        self.assertIn("NOTHING TO WRITE", line)

    def test_a_failed_write_re_fetches_and_retries_once(self):
        recorder = self.install(
            [
                self.issue(),
                self.ok(success=False),
                # The second read reflects an edit made in between; the retry
                # rebuilds from it rather than the stale snapshot.
                self.issue("- [ ] One\n- [ ] Two\n- [ ] Three"),
                self.ok(),
            ]
        )
        line = li.tick("k", "ENG-1", ["One"])
        self.assertIn("retried once", line)
        self.assertIn("Three", recorder.calls[-1][1]["input"]["description"])

    def test_a_second_failure_stops(self):
        self.install([self.issue(), self.ok(False), self.issue(), self.ok(False)])
        with self.assertRaisesRegex(li.LinearIssueError, "leaving ENG-1 alone"):
            li.tick("k", "ENG-1", ["One"])

    def test_a_resolution_refusal_is_not_retried(self):
        recorder = self.install([self.issue()])
        with self.assertRaises(li.LinearIssueError):
            li.tick("k", "ENG-1", ["Missing"])
        self.assertEqual(len(recorder.calls), 1)

    def test_dry_run_reads_but_never_writes(self):
        recorder = self.install([self.issue()])
        line = li.tick("k", "ENG-1", ["One"], dry_run=True)
        self.assertEqual(len(recorder.calls), 1)
        self.assertIn("WOULD TICK", line)

    def test_keep_state_writes_no_state(self):
        recorder = self.install([self.issue(), self.ok()])
        li.tick("k", "ENG-1", ["One"], state=None)
        self.assertNotIn("stateId", recorder.calls[-1][1]["input"])


class BodyDir(_Stubbed):
    """``create --body-dir``: N filings in one tool run, one line each, and a
    malformed file refusing the run before anything lands."""

    @staticmethod
    def created(n):
        return {
            "issueCreate": {
                "success": True,
                "issue": {"identifier": f"ENG-{n}", "url": f"https://x/ENG-{n}"},
            }
        }

    def write_dir(self, files):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        for name, text in files.items():
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as handle:
                handle.write(text)
        return tmp

    DEFAULTS = {"team_id": "t", "project_id": "p", "dry_run": False}

    def test_the_header_sets_title_and_overrides_and_the_body_follows(self):
        fields, body = li.parse_body_file(
            "title: Claude: Do X\npriority: 2\n\n# Part 1\n\nBODY\n", "f.md"
        )
        self.assertEqual(fields, {"title": "Claude: Do X", "priority": 2})
        self.assertEqual(body, "# Part 1\n\nBODY")

    def test_a_file_without_a_title_line_is_refused(self):
        with self.assertRaisesRegex(li.LinearIssueError, "title:"):
            li.parse_body_file("# Part 1\n\nbody", "f.md")

    def test_an_unknown_header_key_or_empty_body_is_refused(self):
        with self.assertRaisesRegex(li.LinearIssueError, "not one of"):
            li.parse_body_file("title: t\nlabel: x\n\nbody", "f.md")
        with self.assertRaisesRegex(li.LinearIssueError, "empty"):
            li.parse_body_file("title: t\n\n\n", "f.md")

    def test_a_malformed_grows_line_is_refused_naming_the_file(self):
        with self.assertRaisesRegex(li.LinearIssueError, r"f\.md: .*no directory"):
            li.parse_body_file("title: t\n\nbody\n\n**Grows**: CLAUDE.md +~9", "f.md")
        _, body = li.parse_body_file(
            "title: t\n\nbody\n\n**Grows**: ./CLAUDE.md +~9", "f.md"
        )
        self.assertIn("**Grows**: ./CLAUDE.md +~9", body)

    def test_an_estimate_line_is_accepted_and_a_malformed_one_refused(self):
        for line in (
            "**Estimate**: ~580 changed lines",
            r"**Estimate**: \~580 changed lines",
            "**Estimate**: ~1,200 changed lines",
        ):
            _, body = li.parse_body_file(f"title: t\n\nbody\n\n{line}", "f.md")
            self.assertIn(line, body)
        for line in ("**Estimate**: 580", "**Estimate**: ~580 lines"):
            with self.assertRaisesRegex(li.LinearIssueError, r"f\.md: .*Estimate"):
                li.parse_body_file(f"title: t\n\nbody\n\n{line}", "f.md")

    def test_a_body_with_no_estimate_line_is_not_refused(self):
        li.check_estimate("body only")

    def test_a_two_part_body_file_needs_a_size_per_part(self):
        body = "title: T\n\n**Fingerprint**: a:x\n\n**Fingerprint**: a:y\n"
        with self.assertRaisesRegex(li.LinearIssueError, "f.md: 2 parts but 0"):
            li.parse_body_file(body, "f.md")

    def test_one_bad_file_refuses_before_any_filing(self):
        tmp = self.write_dir({"a.md": "title: A\n\nbody", "b.md": "no header"})
        rec = self.install([])
        with self.assertRaisesRegex(li.LinearIssueError, "b.md"):
            li.load_body_dir(tmp)
        self.assertEqual(rec.calls, [])

    def test_each_file_is_filed_in_name_order_with_one_line(self):
        tmp = self.write_dir(
            {
                "2-b.md": "title: B\n\nSECRET-B",
                "1-a.md": "title: A\n\nSECRET-A",
                "notes.txt": "ignored",
            }
        )
        rec = self.install([self.created(1), self.created(2)])
        lines = []
        filed = li.create_many(
            "k", li.load_body_dir(tmp), defaults=self.DEFAULTS, emit=lines.append
        )
        self.assertEqual(filed, 2)
        titles = [call[1]["input"]["title"] for call in rec.calls]
        self.assertEqual(titles, ["[Task/Bedrock] A", "[Task/Bedrock] B"])
        self.assertTrue(lines[0].startswith("1-a.md: FILED ENG-1"))
        self.assertNotIn("SECRET", "\n".join(lines))

    def test_a_header_field_wins_over_the_flag_default(self):
        tmp = self.write_dir({"a.md": "title: A\npriority: 1\n\nbody"})
        rec = self.install([self.created(1)])
        li.create_many(
            "k",
            li.load_body_dir(tmp),
            defaults={**self.DEFAULTS, "priority": 4},
            emit=lambda _line: None,
        )
        self.assertEqual(rec.calls[0][1]["input"]["priority"], 1)

    def test_the_curator_reminder_is_emitted_once(self):
        states = {"team": {"states": {"nodes": [{"id": "s-b", "name": "Backlog"}]}}}
        tmp = self.write_dir({"a.md": "title: A\n\nb", "b.md": "title: B\n\nb"})
        self.install([states, self.created(1), states, self.created(2)])
        lines = []
        li.create_many(
            "k",
            li.load_body_dir(tmp),
            defaults={**self.DEFAULTS, "state": "Backlog"},
            emit=lines.append,
        )
        self.assertEqual(lines.count(li.CURATOR_REMINDER), 1)
        self.assertEqual(lines[-1], li.CURATOR_REMINDER)

    def test_a_mid_run_failure_names_what_already_landed(self):
        tmp = self.write_dir({"a.md": "title: A\n\nb", "b.md": "title: B\n\nb"})
        self.install([self.created(1), {"issueCreate": {"success": False}}])
        with self.assertRaisesRegex(li.LinearIssueError, "1 of 2 filed"):
            li.create_many(
                "k", li.load_body_dir(tmp), defaults=self.DEFAULTS, emit=lambda _l: None
            )

    def test_the_cli_takes_body_dir_without_a_title(self):
        args = li._parse_args(["prog", "create", "--body-dir", "d"])
        self.assertEqual((args.body_dir, args.title), ("d", None))

    def test_each_remaining_header_refusal_fires(self):
        cases = (
            ("title: t\ntitle: u\n\nb", "repeated"),
            ("title: t\nmilestone:\n\nb", "no value"),
            ("title:\n\nb", "no value"),
            ("title: t\npriority: 9\n\nb", "f.md: priority 9 out of range"),
            ("title: t\npriority: soon\n\nb", "unrecognized .*urgent, high"),
            ("title: t\npriority: -1\n\nb", "unrecognized"),
            ("title: t\npriority: ٣\n\nb", "unrecognized"),
        )
        for text, message in cases:
            with self.subTest(text=text):
                with self.assertRaisesRegex(li.LinearIssueError, message):
                    li.parse_body_file(text, "f.md")

    def test_a_header_priority_takes_a_name_or_a_number(self):
        for raw, want in (("Medium", 3), ("urgent", 1), ("LOW", 4), ("0", 0)):
            with self.subTest(raw=raw):
                fields, _ = li.parse_body_file(
                    f"title: t\npriority: {raw}\n\nb", "f.md"
                )
                self.assertEqual(fields["priority"], want)

    def test_the_priority_flag_takes_a_name_or_a_number(self):
        base = ["prog", "create", "--body-file", "b.md", "--title", "t"]
        for raw, want in (("High", 2), ("3", 3)):
            with self.subTest(raw=raw):
                args = li._parse_args([*base, "--priority", raw])
                self.assertEqual(args.priority, want)

    def test_an_unknown_priority_flag_is_a_usage_error(self):
        base = ["prog", "create", "--body-file", "b.md", "--title", "t"]
        with redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit):
                li._parse_args([*base, "--priority", "soon"])
        self.assertIn("none, urgent, high, medium, low", err.getvalue())

    def test_a_directory_with_no_body_files_is_refused(self):
        tmp = self.write_dir({"notes.txt": "x"})
        with self.assertRaisesRegex(li.LinearIssueError, "no \\*.md"):
            li.load_body_dir(tmp)

    def test_a_dry_run_failure_does_not_claim_a_filing(self):
        tmp = self.write_dir({"a.md": "title: A\nverb: bogus\n\nb"})
        with self.assertRaisesRegex(li.LinearIssueError, "nothing filed"):
            li.create_many(
                "k",
                li.load_body_dir(tmp),
                defaults={**self.DEFAULTS, "dry_run": True},
                emit=lambda _l: None,
            )

    def run_cli(self, argv):
        env = {"DROPSET_LINEAR_API_KEY": "k"}
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(li, "filing_role", return_value="plan"),
            redirect_stdout(out),
            redirect_stderr(io.StringIO()),
        ):
            li.run(["prog", *argv])
        return out.getvalue()

    def test_the_cli_wires_dry_run_and_flags_through_to_each_filing(self):
        tmp = self.write_dir({"a.md": "title: A\n\nb", "b.md": "title: B\n\nb"})
        rec = self.install([])
        out = self.run_cli(
            ["create", "--body-dir", tmp, "--dry-run", "--milestone", "Session pending"]
        )
        self.assertEqual(rec.calls, [], "a dry run must not reach the wire")
        self.assertIn("a.md: WOULD FILE [Task/Bedrock] A", out)
        self.assertIn("milestone Session pending", out)

    def test_one_parent_flag_files_the_whole_directory_under_it(self):
        # An advisor session files its set as sub-issues of the governing issue,
        # so `--parent` is the batch default and a header may override it.
        tmp = self.write_dir(
            {"a.md": "title: A\n\nb", "b.md": "title: B\nparent: ENG-9\n\nb"}
        )
        with mock.patch.object(li, "create_many", return_value=2) as many:
            self.run_cli(["create", "--body-dir", tmp, "--parent", "ENG-7"])
        entries = many.call_args.args[1]
        defaults = many.call_args.kwargs["defaults"]
        self.assertEqual(defaults["parent"], "ENG-7")
        self.assertEqual(entries[1][1]["parent"], "ENG-9")
        self.assertNotIn("parent", entries[0][1])

    def test_a_bad_parent_override_in_a_later_file_files_nothing(self):
        tmp = self.write_dir(
            {
                "1.md": "title: A\n\nb",
                "2.md": "title: B\nparent: not-an-id\n\nb",
                "3.md": "title: C\n\nb",
            }
        )
        rec = self.install([])
        with self.assertRaisesRegex(li.LinearIssueError, "ENG-###"):
            li.create_many(
                "k", li.load_body_dir(tmp), defaults=self.DEFAULTS, emit=lambda _l: None
            )
        self.assertEqual(rec.calls, [], "nothing may be filed before the refusal")

    def test_a_header_milestone_is_refused_under_a_task_role(self):
        tmp = self.write_dir({"a.md": "title: A\nmilestone: Session pending\n\nb"})
        rec = self.install([])
        with (
            mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}),
            mock.patch.object(li, "filing_role", return_value="task"),
            self.assertRaisesRegex(li.LinearIssueError, "message the curator"),
        ):
            li.run(["prog", "create", "--body-dir", tmp, "--state", "Backlog"])
        self.assertEqual(rec.calls, [])

    def test_no_parking_milestone_never_reads_the_role(self):
        tmp = self.write_dir({"a.md": "title: A\n\nb"})
        self.install([])
        boom = mock.Mock(side_effect=AssertionError("role read"))
        with (
            mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}),
            mock.patch.object(li, "filing_role", boom),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            li.run(["prog", "create", "--body-dir", tmp, "--dry-run"])
        boom.assert_not_called()

    def test_the_cli_refuses_a_mixed_title_and_body_form(self):
        tmp = self.write_dir({"a.md": "title: A\n\nb"})
        with self.assertRaisesRegex(li.LinearIssueError, "header"):
            self.run_cli(["create", "--body-dir", tmp, "--title", "T"])
        with self.assertRaisesRegex(li.LinearIssueError, "--title is required"):
            self.run_cli(["create", "--body-file", "f.md"])


class Comments(_Stubbed):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.out = os.path.join(self.tmp, "sub", "comments.md")

    @staticmethod
    def page(nodes, more=False):
        return {
            "issue": {
                "identifier": "ENG-1",
                "comments": {"nodes": nodes, "pageInfo": {"hasNextPage": more}},
            }
        }

    def test_the_comment_bodies_never_reach_the_returned_line(self):
        secret = "ACCEPTANCE CRITERION THAT MUST NOT BE ECHOED"
        node = {
            "body": secret,
            "createdAt": "2026-11-21T00:00:00Z",
            "user": {"name": "A"},
        }
        self.install([self.page([node])])
        line = li.spill_comments("k", "ENG-1", self.out)
        self.assertNotIn(secret, line)
        self.assertIn("1 comment(s)", line)
        with open(self.out, encoding="utf-8") as fh:
            self.assertIn(secret, fh.read())

    def test_since_file_spills_only_new_comments_then_goes_quiet(self):
        old = {"body": "OLD", "createdAt": "2026-12-01T00:00:00Z"}
        new = {"body": "NEW", "createdAt": "2026-12-02T00:00:00Z"}
        seen = os.path.join(self.tmp, "seen.txt")
        self.install([self.page([old])])
        line = li.spill_comments("k", "ENG-1", self.out, since_file=seen)
        self.assertIn("1 comment(s)", line)
        self.install([self.page([old])])
        line = li.spill_comments("k", "ENG-1", self.out, since_file=seen)
        self.assertTrue(line.endswith("no new comments"))
        self.install([self.page([old, new])])
        line = li.spill_comments("k", "ENG-1", self.out, since_file=seen)
        self.assertIn("1 comment(s)", line)
        with open(self.out, encoding="utf-8") as fh:
            body = fh.read()
        self.assertIn("NEW", body)
        self.assertNotIn("OLD", body)

    def test_since_file_refuses_a_grep_and_keeps_the_stamp_on_a_failed_write(self):
        seen = os.path.join(self.tmp, "seen.txt")
        with self.assertRaisesRegex(li.LinearIssueError, "do not combine"):
            li.spill_comments("k", "ENG-1", self.out, grep="x", since_file=seen)
        node = {"body": "B", "createdAt": "2026-12-02T00:00:00Z"}
        self.install([self.page([node])])
        with self.assertRaises(li.LinearIssueError):
            li.spill_comments("k", "ENG-1", self.tmp, since_file=seen)
        self.assertFalse(os.path.exists(seen))

    def test_zero_comments_still_writes_an_empty_file_for_reuse(self):
        # `review-pr` reuses the spill, so a zero must leave a file behind
        # rather than nothing — absence would read as "never fetched".
        self.install([self.page([])])
        line = li.spill_comments("k", "ENG-1", self.out)
        self.assertTrue(line.endswith("0 comment(s), 0 bytes"))
        self.assertEqual(os.path.getsize(self.out), 0)

    def test_oldest_first_with_anchor_quoted_and_tags(self):
        nodes = [
            {
                "body": "later",
                "createdAt": "2026-11-02",
                "parent": {"id": "p"},
                "resolvedAt": "2026-11-03",
                "user": {"name": "B"},
            },
            {
                "body": "first",
                "createdAt": "2026-11-01",
                "quotedText": "the anchored text",
                "user": None,
            },
        ]
        text = li.render_comments(nodes)
        self.assertLess(text.index("first"), text.index("later"))
        self.assertIn("## Comment 1 — (unknown), 2026-11-01", text)
        self.assertIn("> the anchored text", text)
        self.assertIn("## Comment 2 — B, 2026-11-02, reply, resolved", text)

    def test_a_truncated_page_says_so(self):
        self.install([self.page([], more=True)])
        self.assertIn("TRUNCATED", li.spill_comments("k", "ENG-1", self.out))

    def test_a_missing_issue_is_an_error(self):
        self.install([{"issue": None}])
        with self.assertRaises(li.LinearIssueError):
            li.spill_comments("k", "ENG-404", self.out)

    def test_grep_prints_only_the_matching_paragraphs_labelled(self):
        nodes = [
            {
                "body": "Noise paragraph.\n\nTask 3 scope: the tick tool only.",
                "createdAt": "2026-11-01",
                "user": {"name": "A"},
            },
            {"body": "Unrelated chatter.", "createdAt": "2026-11-02"},
        ]
        self.install([self.page(nodes)])
        out = li.spill_comments("k", "ENG-1", self.out, grep="task 3 SCOPE")
        self.assertIn("2 comment(s)", out)
        self.assertIn("1 paragraph(s) match", out)
        self.assertIn("[Comment 1] Task 3 scope: the tick tool only.", out)
        self.assertNotIn("Noise", out)
        self.assertNotIn("Unrelated", out)
        with open(self.out, encoding="utf-8") as fh:
            self.assertIn("Unrelated chatter.", fh.read())

    def test_grep_never_matches_a_heading_and_caps_the_echo(self):
        body = "\n\n".join(f"hit {i}" for i in range(li.MAX_GREP_PARAGRAPHS + 3))
        blocks = li.comment_blocks([{"body": body, "user": {"name": "hit"}}])
        hits = li.grep_paragraphs(blocks, "hit")
        self.assertEqual(len(hits), li.MAX_GREP_PARAGRAPHS + 3)
        self.assertFalse(any("## Comment" in h for h in hits))
        self.install([self.page([{"body": body}])])
        out = li.spill_comments("k", "ENG-1", self.out, grep="hit")
        self.assertIn("... 3 more matching paragraph(s)", out)

    def test_a_body_quoting_a_heading_does_not_relabel_later_hits(self):
        body = "intro\n\n## Comment 9 quoted\n\nscope line"
        hits = li.grep_paragraphs(li.comment_blocks([{"body": body}]), "scope|quoted")
        self.assertEqual(
            hits, ["[Comment 1] ## Comment 9 quoted", "[Comment 1] scope line"]
        )

    def test_a_bad_grep_pattern_is_an_error(self):
        with self.assertRaises(li.LinearIssueError):
            li.grep_paragraphs(["text"], "(")

    def test_a_bad_grep_pattern_refuses_before_the_fetch(self):
        # No page installed: a fetch would fail differently, and no file is
        # written, so the refusal provably came first.
        self.install([])
        with self.assertRaises(li.LinearIssueError) as caught:
            li.spill_comments("k", "ENG-1", self.out, grep="(")
        self.assertIn("bad --grep pattern", str(caught.exception))
        self.assertFalse(os.path.exists(self.out))

    OUTLINED = [
        {
            "body": "# Spec\n\nintro\n\n## Part A\n\na body\n\n```md\n# fenced\n```",
            "createdAt": "2026-11-01",
            "quotedText": "anchor",
            "user": {"name": "A"},
        },
        {"body": "plain reply", "createdAt": "2026-11-02", "user": {"name": "B"}},
    ]

    def test_headings_maps_the_spill_by_file_line_without_bodies(self):
        self.install([self.page(self.OUTLINED)])
        out = li.spill_comments("k", "ENG-1", self.out, headings=True)
        rows = out.splitlines()[1:]
        self.assertNotIn("a body", out)
        with open(self.out, encoding="utf-8") as fh:
            spilled = fh.read().split("\n")
        titles = []
        for row in rows:
            number, rest = row.split(":", 1)
            title = rest.rsplit(" | ", 1)[0].strip()
            titles.append(title)
            self.assertEqual(spilled[int(number) - 1].lstrip("#").strip(), title)
        self.assertEqual(
            titles,
            [
                "Comment 1 — A, 2026-11-01",
                "Spec",
                "Part A",
                "Comment 2 — B, 2026-11-02",
            ],
        )
        self.assertNotIn("fenced", out)

    def test_a_body_heading_is_bounded_by_its_comment(self):
        blocks = li.comment_blocks(self.OUTLINED)
        rows = li.comment_outline(blocks)
        spec = next(r for r in rows if r.split(":", 1)[1].strip().startswith("Spec"))
        size = int(spec.rsplit(" | ", 1)[1].removesuffix(" B"))
        first = blocks[0].split("\n")
        start = first.index("# Spec")
        self.assertEqual(size, sum(len(x.encode()) + 1 for x in first[start:]))
        self.assertTrue(spec.split(":", 1)[1].startswith("  Spec"))
        self.assertTrue(rows[2].split(":", 1)[1].startswith("    Part A"))

    def test_headings_and_grep_are_exclusive(self):
        argv = ["prog", "comments", "--out", "x", "--grep", "a", "--headings", "E-1"]
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            li._parse_args(argv)
        self.assertTrue(li._parse_args([*argv[:4], *argv[6:]]).headings)


class Relations(_Stubbed):
    def test_one_line_per_relation_from_the_asked_issues_side(self):
        self.install(
            [
                {
                    "issue": {
                        "identifier": "ENG-1",
                        "relations": {
                            "nodes": [
                                {
                                    "type": "blocks",
                                    "relatedIssue": {"identifier": "ENG-2"},
                                },
                                {
                                    "type": "related",
                                    "relatedIssue": {"identifier": "ENG-3"},
                                },
                            ]
                        },
                        "inverseRelations": {
                            "nodes": [
                                {"type": "blocks", "issue": {"identifier": "ENG-4"}}
                            ]
                        },
                    }
                },
                {"issue": {"identifier": "ENG-5", "relations": {"nodes": []}}},
            ]
        )
        self.assertEqual(
            li.relation_lines("k", ["ENG-1", "ENG-5"]),
            [
                "ENG-1 blocks ENG-2",
                "ENG-1 related ENG-3",
                "ENG-1 blocked-by ENG-4",
                "ENG-5 (no relations)",
            ],
        )

    def test_a_full_page_is_marked_truncated(self):
        nodes = [{"type": "related", "relatedIssue": {"identifier": "ENG-9"}}] * 100
        self.install(
            [{"issue": {"identifier": "ENG-1", "relations": {"nodes": nodes}}}]
        )
        got = li.relation_lines("k", ["ENG-1"])
        self.assertEqual(len(got), 101)
        self.assertEqual(got[-1], "ENG-1 (truncated: relations hit the 100 cap)")

    def test_needs_an_identifier_and_a_resolving_issue(self):
        with self.assertRaises(li.LinearIssueError):
            li.relation_lines("k", [" "])
        self.install([{"issue": None}])
        with self.assertRaises(li.LinearIssueError):
            li.relation_lines("k", ["ENG-404"])


class State(_Stubbed):
    @staticmethod
    def issue(ident, state="Done", kind="completed", milestone=None, title="T"):
        return {
            "identifier": ident,
            "title": title,
            "state": {"name": state, "type": kind},
            "projectMilestone": {"name": milestone} if milestone else None,
        }

    def test_one_line_per_issue_in_one_round_trip(self):
        recorder = self.install(
            [
                {
                    "i0": self.issue("ENG-1"),
                    "i1": self.issue("ENG-2", "Backlog", "backlog", "Session pending"),
                }
            ]
        )
        got = li.state_lines("k", ["ENG-1", "ENG-2", "ENG-1"])
        self.assertEqual(
            got,
            [
                "ENG-1 | Done (completed) | — | T",
                "ENG-2 | Backlog (backlog) | Session pending | T",
            ],
        )
        self.assertEqual(len(recorder.calls), 1)
        self.assertEqual(recorder.calls[0][1], {"i0": "ENG-1", "i1": "ENG-2"})
        self.assertNotIn("description", recorder.calls[0][0])

    def test_a_missing_identifier_is_named_and_the_rest_still_print(self):
        def post(api_key, query, variables):
            if "ENG-404" in variables.values():
                raise li.LinearIssueError("Linear GraphQL error: Entity not found")
            return {"i0": self.issue(variables["i0"])}

        li._post = post
        got = li.state_lines("k", ["ENG-1", "ENG-404"])
        self.assertEqual(
            got, ["ENG-1 | Done (completed) | — | T", "ENG-404 | (not found)"]
        )

    def test_another_error_is_raised_not_masked(self):
        def post(*_a):
            raise li.LinearIssueError("HTTP 401")

        li._post = post
        with self.assertRaises(li.LinearIssueError):
            li.state_lines("k", ["ENG-1", "ENG-2"])

    def test_a_transport_not_found_is_raised_not_read_as_missing_issues(self):
        # A bare "not found" match turned an HTTP 404 into one "(not found)"
        # line per issue and exit 0 — a real failure dressed as an answer.
        def post(*_a):
            raise li.LinearIssueError("HTTP 404: Not Found")

        li._post = post
        with self.assertRaises(li.LinearIssueError):
            li.state_lines("k", ["ENG-1", "ENG-2"])

    def test_no_identifier_is_refused(self):
        with self.assertRaises(li.LinearIssueError):
            li.state_lines("k", ["  "])


class NewSubcommandCli(_Stubbed):
    """The argparse layer and dispatch, not just the functions behind them."""

    def _run(self, *argv):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                code = li.run(["prog", *argv])
        return code, out.getvalue()

    def test_state_takes_several_identifiers_and_prints_a_line_each(self):
        issue = State.issue
        self.install([{"i0": issue("ENG-1"), "i1": issue("ENG-2")}])
        code, out = self._run("state", "ENG-1", "ENG-2")
        self.assertEqual(code, 0)
        self.assertEqual(len(out.splitlines()), 2)

    def test_state_needs_an_identifier(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            li._parse_args(["prog", "state"])

    def test_comments_needs_out_and_prints_the_count_line(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            li._parse_args(["prog", "comments", "ENG-1"])
        self.install([Comments.page([])])
        with tempfile.TemporaryDirectory() as d:
            code, out = self._run("comments", "--out", f"{d}/c.md", "ENG-1")
        self.assertEqual(code, 0)
        self.assertIn("0 comment(s), 0 bytes", out)


class Read(unittest.TestCase):
    """``read`` is ``linear_patch.py read`` under the tool sessions reach for
    first — one reader, two front doors."""

    def setUp(self):
        real = li.linear_patch._post
        self.addCleanup(lambda: setattr(li.linear_patch, "_post", real))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def test_it_writes_the_body_and_prints_only_its_size(self):
        li.linear_patch._post = lambda *_a: {
            "issue": {"id": "u", "identifier": "ENG-7", "description": "SECRET body"}
        }
        out = os.path.join(self.tmp, "sub", "body.md")
        line = li.read_body("k", "ENG-7", out)
        self.assertNotIn("SECRET", line)
        self.assertIn("ENG-7", line)
        with open(out, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "SECRET body")

    def test_title_line_heads_the_file_and_stays_off_the_transcript(self):
        li.linear_patch._post = lambda *_a: {
            "issue": {"id": "u", "identifier": "ENG-7", "title": "Two\nlines",
                      "description": "SECRET body"}
        }  # fmt: skip
        out = os.path.join(self.tmp, "b.md")
        line = li.read_body("k", "ENG-7", out, title_line=True)
        self.assertNotIn("SECRET", line)
        self.assertIn("(11 chars)", line)
        with open(out, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "title: Two lines\n\nSECRET body")

    def test_title_line_with_no_title_refuses_and_writes_nothing(self):
        li.linear_patch._post = lambda *_a: {
            "issue": {"id": "u", "identifier": "ENG-7", "description": "b"}
        }
        out = os.path.join(self.tmp, "b.md")
        with self.assertRaisesRegex(li.LinearIssueError, "no title"):
            li.read_body("k", "ENG-7", out, title_line=True)
        self.assertFalse(os.path.exists(out))

    def test_the_cli_passes_the_title_line_flag_through(self):
        li.linear_patch._post = lambda *_a: {
            "issue": {"id": "u", "identifier": "ENG-7", "title": "T",
                      "description": "b"}
        }  # fmt: skip
        out = os.path.join(self.tmp, "b.md")
        with (
            mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}),
            redirect_stdout(io.StringIO()),
        ):
            li.run(["prog", "read", "ENG-7", "--title-line", "--out", out])
        with open(out, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "title: T\n\nb")

    def test_it_prints_the_parent_and_children_after_the_read_line(self):
        seen = {}

        def post(_key, query, variables):
            seen.update(query=query, variables=variables)
            return {
                "issue": {
                    "id": "u",
                    "identifier": "ENG-7",
                    "description": "SECRET body",
                    "parent": {"identifier": "ENG-5", "title": "Design the feed"},
                    "children": {
                        "nodes": [
                            {"identifier": "ENG-8", "title": "Part A"},
                            {"identifier": "ENG-9", "title": "Part B"},
                        ],
                        "pageInfo": {"hasNextPage": True},
                    },
                }
            }

        li.linear_patch._post = post
        lines = li.read_body("k", "ENG-7", os.path.join(self.tmp, "b.md")).split("\n")
        self.assertTrue(lines[0].startswith("READ ENG-7 -> "))
        self.assertEqual(
            lines[1:],
            [
                "parent ENG-5 Design the feed",
                "child ENG-8 Part A",
                "child ENG-9 Part B",
                f"child … more past the first {li.linear_patch.MAX_CHILDREN}",
            ],
        )
        self.assertIn("parent {", seen["query"])
        self.assertIn("children(first: $first)", seen["query"])
        self.assertEqual(seen["variables"]["first"], li.linear_patch.MAX_CHILDREN)

    def test_a_failed_tree_query_still_reads_the_body(self):
        # A parent the key cannot see can fail the nested query; the body,
        # which the init-pr bootstrap's spec step needs, must still land.
        def post(_key, query, _variables):
            if "children(" in query:
                raise li.linear_patch.LinearPatchError("Entity not found:\nIssue")
            return {"issue": {"id": "u", "identifier": "ENG-7", "description": "b\nx"}}

        li.linear_patch._post = post
        out = os.path.join(self.tmp, "b.md")
        lines = li.read_body("k", "ENG-7", out).split("\n")
        self.assertEqual(lines[1:], ["tree: unavailable (Entity not found: Issue)"])
        with open(out, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "b\nx")

    def test_a_title_newline_stays_on_its_row(self):
        li.linear_patch._post = lambda *_a: {
            "issue": {"id": "u", "identifier": "ENG-7", "description": "b",
                      "parent": {"identifier": "ENG-5", "title": "Two\nlines"}}
        }  # fmt: skip
        line = li.read_body("k", "ENG-7", os.path.join(self.tmp, "b.md"))
        self.assertEqual(line.split("\n")[1:], ["parent ENG-5 Two lines"])

    def test_an_issue_with_no_tree_says_so_in_one_line(self):
        li.linear_patch._post = lambda *_a: {
            "issue": {"id": "u", "identifier": "ENG-7", "description": "b",
                      "parent": None, "children": {"nodes": []}}
        }  # fmt: skip
        line = li.read_body("k", "ENG-7", os.path.join(self.tmp, "b.md"))
        self.assertEqual(line.split("\n")[1:], ["tree: no parent, no children"])

    def test_a_reader_failure_surfaces_as_this_tools_error(self):
        li.linear_patch._post = lambda *_a: {"issue": None}
        with self.assertRaises(li.LinearIssueError):
            li.read_body("k", "ENG-404", os.path.join(self.tmp, "b.md"))

    def test_the_cli_takes_the_identifier_positionally_or_as_id(self):
        for argv in (
            ["read", "--out", "o", "ENG-1"],
            ["read", "--id", "ENG-1", "--out", "o"],
        ):
            args = li._parse_args(["prog", *argv])
            self.assertEqual(args.identifier or args.id, "ENG-1")

    def test_the_cli_refuses_both_or_neither_identifier(self):
        for argv in (
            ["read", "--out", "o", "--id", "ENG-1", "ENG-2"],
            ["read", "--out", "o"],
        ):
            with (
                self.subTest(argv=argv),
                mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}),
            ):
                with self.assertRaisesRegex(li.LinearIssueError, "once"):
                    li.run(["prog", *argv])


class InputShapeExamples(unittest.TestCase):
    """The ``create`` and ``find`` input shapes are shown in ``--help`` and in
    the refusal, and the body-file example parses."""

    def _help(self, cmd: str) -> str:
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit):
            li._parse_args(["prog", cmd, "--help"])
        return out.getvalue()

    def test_help_shows_the_examples(self):
        indented = textwrap.indent(li.BODY_FILE_EXAMPLE, "  ")
        self.assertIn(indented, self._help("create"))
        self.assertIn(li.FIND_EXAMPLE, self._help("find"))

    def test_the_example_commands_parse(self):
        """A renamed flag must fail here, not in a session copying the help."""
        find_args = li._parse_args(["prog", *shlex.split(li.FIND_EXAMPLE)[1:]])
        self.assertEqual(find_args.query, ["board tool help", "call shapes"])
        self.assertEqual(find_args.limit, 5)
        create_line = li.CREATE_EPILOG.split("one issue: ", 1)[1]
        create_args = li._parse_args(
            ["prog", *shlex.split(create_line.replace("\\\n", " "))[1:]]
        )
        self.assertEqual(create_args.milestone, "Session pending")

    def test_the_body_file_example_parses_as_copied(self):
        """Stored flush left: a file copied verbatim from the refusal parses."""
        fields, body = li.parse_body_file(li.BODY_FILE_EXAMPLE, "example.md")
        self.assertEqual(fields["title"], "Claude: Give the tool a read")
        self.assertEqual(fields["parent"], "ENG-120")
        self.assertIn("**Fingerprint**", body)

    def test_a_body_file_with_no_title_line_shows_the_shape(self):
        with self.assertRaises(li.LinearIssueError) as caught:
            li.parse_body_file("# Part 1\n\nbody", "bad.md")
        self.assertIn(li.BODY_FILE_EXAMPLE, str(caught.exception))

    def test_find_with_no_query_shows_the_flags(self):
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            with self.assertRaises(li.LinearIssueError) as caught:
                li.run(["prog", "find"])
        self.assertIn(li.FIND_EXAMPLE, str(caught.exception))


class ParkingRole(unittest.TestCase):
    """`Session pending` is a plan session's alone: the refusal names the fix."""

    def test_a_task_role_is_refused(self):
        with self.assertRaisesRegex(li.LinearIssueError, "message the curator"):
            li.check_parking_role(["Session pending"], "task")

    def test_a_chore_role_is_refused(self):
        with self.assertRaisesRegex(li.LinearIssueError, "a chore session"):
            li.check_parking_role(["Session pending"], "chore")

    def test_a_plan_role_is_unchanged(self):
        li.check_parking_role(["Session pending", None], "plan")

    def test_an_unset_role_is_refused(self):
        with self.assertRaisesRegex(li.LinearIssueError, "no recorded role"):
            li.check_parking_role(["session pending"], None)

    def test_no_milestone_files_from_any_role(self):
        for role in ("task", "chore", "plan", None):
            li.check_parking_role([None, "", "Other"], role)

    def test_the_create_command_refuses_before_any_write(self):
        posted = mock.Mock()
        argv = [
            "prog",
            "create",
            "--title",
            "t",
            "--body-file",
            "b.md",
            "--state",
            "Backlog",
            "--milestone",
            "Session pending",
        ]
        with (
            mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}),
            mock.patch.object(li, "filing_role", return_value="task"),
            mock.patch.object(li, "_post", posted),
            self.assertRaisesRegex(li.LinearIssueError, "message the curator"),
        ):
            li.run(argv)
        posted.assert_not_called()

    def test_a_body_dir_header_milestone_is_checked_too(self):
        with self.assertRaises(li.LinearIssueError):
            li.check_parking_role([None, "Session pending"], "task")


class FilingRole(unittest.TestCase):
    """The role is the launch's recorded one, read from the base checkout."""

    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.markers = os.path.join(self.base, ".claude", "session-substrate")
        os.makedirs(self.markers)
        self.cwd = os.path.join(self.base, ".claude", "worktrees", "3246")

    def marker(self, tier=None):
        open(os.path.join(self.markers, "3246"), "w").close()
        if tier:
            with open(os.path.join(self.markers, "3246.tier"), "w") as f:
                f.write(tier)

    def test_a_task_marker_reads_task(self):
        self.marker()
        self.assertEqual(li.filing_role(self.cwd), "task")

    def test_a_helper_tier_reads_chore(self):
        self.marker("helper")
        self.assertEqual(li.filing_role(self.cwd), "chore")

    def test_an_advisor_tier_reads_plan(self):
        self.marker("advisor")
        self.assertEqual(li.filing_role(self.cwd), "plan")

    def test_no_marker_and_a_base_session_read_unset(self):
        self.assertIsNone(li.filing_role(self.cwd))
        self.assertIsNone(li.filing_role(self.base))


# REMOVE-ALIAS(ENG-2989)
class RetiredVerbTests(unittest.TestCase):
    def test_the_old_verb_files_under_the_new_token(self):
        self.assertEqual(li.title_token("architect", "bedrock"), "[Plan/Bedrock]")


if __name__ == "__main__":
    unittest.main()
