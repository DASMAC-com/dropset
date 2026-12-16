#!/usr/bin/env python3
# cspell:word proirity
"""Unit tests for board_batch.py.

Every network call goes through ``_post``, so the tests patch that one seam
and assert on the GraphQL operations the tool would have sent. Nothing here
touches Linear.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import board_batch as bb  # noqa: E402
from board_batch import (  # noqa: E402
    BoardBatchError,
    apply_fields,
    build_update_input,
    drop_milestoned,
    format_listing,
    index_by_number,
    normalize_priority,
    place_edges,
    resolve_issue,
    run,
)


_SLEEP = mock.patch.object(bb.time, "sleep")


def setUpModule():
    # The resolver's fresh-issue retry waits before re-reading; no test here
    # should pay that wait for real.
    _SLEEP.start()


def tearDownModule():
    _SLEEP.stop()


def _issue(number, title="A title", priority=0, milestone=None, ident=None):
    return {
        "id": f"uuid-{number}",
        "identifier": ident or f"ENG-{number}",
        "number": number,
        "title": title,
        "priority": priority,
        "state": {"name": "Backlog", "type": "backlog"},
        "projectMilestone": {"name": milestone} if milestone else None,
    }


class PriorityTests(unittest.TestCase):
    def test_names_map_to_the_linear_scale(self):
        self.assertEqual(normalize_priority("urgent"), 1)
        self.assertEqual(normalize_priority("Medium"), 3)
        self.assertEqual(normalize_priority("none"), 0)

    def test_integers_pass_through(self):
        self.assertEqual(normalize_priority(2), 2)

    def test_out_of_range_and_garbage_are_rejected(self):
        for bad in (7, -1, "sideways", None, True):
            with self.subTest(bad=bad), self.assertRaises(BoardBatchError):
                normalize_priority(bad)


class StateAliasTests(unittest.TestCase):
    """The single-issue `state` alias over `fields`.

    It exists so the per-session lifecycle transitions are one command rather
    than a JSON file composed to carry one enum — those writes cost ~3.6k each
    through the MCP, which echoes the whole stored body back.
    """

    def test_it_widens_to_the_fields_shape(self):
        self.assertEqual(
            bb._normalize_state_update("ENG-123", "In Review"),
            {"ENG-123": {"state": "In Review"}},
        )

    def test_the_identifier_is_kept_whole_rather_than_parsed(self):
        # Passed through so `_as_ref` can validate the team prefix. Parsing to
        # an int here would let FIN-123 silently mutate ENG-123.
        self.assertIn("FIN-123", bb._normalize_state_update("FIN-123", "Done"))

    def test_the_parser_accepts_the_subcommand(self):
        args = bb._parse_args(
            ["board_batch.py", "state", "--id", "ENG-9", "--state", "In Review"]
        )
        self.assertEqual(args.cmd, "state")
        self.assertEqual(args.id, "ENG-9")
        self.assertEqual(args.state, "In Review")


class UpdateInputTests(unittest.TestCase):
    def test_maps_field_names_to_mutation_arguments(self):
        got = build_update_input({"priority": "high", "parent": "uuid-1"})
        self.assertEqual(got, {"priority": 2, "parentId": "uuid-1"})

    def test_a_null_milestone_passes_through_to_clear_it(self):
        """Clearing the milestone is how a parked audit finding is promoted,
        so `null` must reach the mutation rather than being dropped."""
        self.assertEqual(
            build_update_input({"milestone": None}), {"projectMilestoneId": None}
        )

    def test_unknown_field_names_are_rejected(self):
        """A typo that silently updated nothing would report success."""
        with self.assertRaises(BoardBatchError) as ctx:
            build_update_input({"proirity": 1})
        self.assertIn("proirity", str(ctx.exception))

    def test_description_is_not_an_accepted_field(self):
        """Body edits go through `linear_patch.py`, never a field write."""
        with self.assertRaises(BoardBatchError):
            build_update_input({"description": "nope"})

    def test_empty_field_map_is_rejected(self):
        with self.assertRaises(BoardBatchError):
            build_update_input({})

    def test_labels_maps_to_labelIds_and_requires_a_list(self):
        """The only list-valued field, and the only one whose argument name
        differs non-trivially — a wrong mapping would otherwise ship green."""
        self.assertEqual(
            build_update_input({"labels": ["a", "b"]}), {"labelIds": ["a", "b"]}
        )
        with self.assertRaises(BoardBatchError):
            build_update_input({"labels": "not-a-list"})

    def test_title_maps_to_title_and_keeps_its_whitespace(self):
        """The whole point of adding `title` here: retitling otherwise had to
        go through an MCP save_issue, which echoes the entire stored body back
        to write a short string — 116,512 characters on the fold task, enough
        to overflow the tool-result cap.

        The id-shaped refusal must NOT fire on it. A title is human-readable
        prose, so the whitespace heuristic that protects `milestone` and
        `assignee` would reject every real value."""
        self.assertEqual(
            build_update_input({"title": "Claude: Meta batch — guard fixes"}),
            {"title": "Claude: Meta batch — guard fixes"},
        )

    def test_title_cannot_be_cleared(self):
        """Unlike a milestone, whose `null` is the documented un-park, a title
        is not clearable — so null/blank is a caller mistake, caught here
        rather than sent as an opaque Argument Validation Error."""
        for bad in (None, "", "   "):
            with self.subTest(value=bad), self.assertRaises(BoardBatchError) as ctx:
                build_update_input({"title": bad})
            self.assertIn("non-empty string", str(ctx.exception))

    def test_title_composes_with_other_fields(self):
        self.assertEqual(
            build_update_input({"title": "New name", "state": "uuid-state"}),
            {"title": "New name", "stateId": "uuid-state"},
        )

    def test_a_relation_key_is_rejected(self):
        """Relations are a separate mutation pair and live in `edges`; three
        docs once promised `fields` handled them."""
        for key in ("relation", "blocks", "relations"):
            with self.subTest(key=key), self.assertRaises(BoardBatchError):
                build_update_input({key: "ENG-1"})


class ResolveIssueTests(unittest.TestCase):
    def setUp(self):
        self.by_number = index_by_number([_issue(10), _issue(11)])

    def test_a_bare_number_resolves(self):
        self.assertEqual(resolve_issue(10, self.by_number)["identifier"], "ENG-10")
        self.assertEqual(resolve_issue("10", self.by_number)["identifier"], "ENG-10")

    def test_a_matching_prefix_resolves(self):
        self.assertEqual(
            resolve_issue("ENG-10", self.by_number)["identifier"], "ENG-10"
        )

    def test_a_foreign_team_prefix_is_refused_not_silently_resolved(self):
        """Linear numbers are per-team, so discarding the prefix would let
        FIN-10 mutate ENG-10."""
        with self.assertRaises(BoardBatchError) as ctx:
            resolve_issue("FIN-10", self.by_number)
        self.assertIn("FIN", str(ctx.exception))

    def test_a_non_positive_or_unreadable_number_is_refused(self):
        for bad in ("-5", "0", "abc", "ENG-", True):
            with self.subTest(bad=bad), self.assertRaises(BoardBatchError):
                resolve_issue(bad, self.by_number)

    def test_a_duplicate_number_makes_the_index_refuse_to_guess(self):
        dup = [_issue(10), _issue(10, ident="FIN-10")]
        with self.assertRaises(BoardBatchError) as ctx:
            index_by_number(dup)
        self.assertIn("ambiguous", str(ctx.exception))


class ListingTests(unittest.TestCase):
    def test_listing_is_one_compact_line_per_issue_sorted_by_number(self):
        lines = format_listing([_issue(20, "Later"), _issue(3, "Earlier", 1)])
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("ENG-3 "))
        self.assertIn("urgent", lines[0])
        self.assertIn("Earlier", lines[0])
        self.assertTrue(lines[1].startswith("ENG-20 "))

    def test_listing_carries_no_description_field(self):
        joined = "\n".join(format_listing([_issue(1, "T")]))
        self.assertNotIn("description", joined)

    def test_milestoned_issues_are_dropped_client_side(self):
        issues = [_issue(1), _issue(2, milestone="Session pending")]
        self.assertEqual([i["number"] for i in drop_milestoned(issues)], [1])

    def test_show_milestone_appends_the_name(self):
        lines = format_listing([_issue(1, milestone="Hardening")], show_milestone=True)
        self.assertIn("[Hardening]", lines[0])


class DispatchOrderTests(unittest.TestCase):
    """``view`` lists the unblocked Urgent ``Claude:`` rows first, oldest
    first, so the scheduler reads its first-in-first-out order off the
    listing."""

    @staticmethod
    def _row(number, title, priority, created, blocker=None):
        issue = _issue(number, title, priority)
        issue["createdAt"] = created
        if blocker:
            issue["inverseRelations"] = {
                "nodes": [
                    {
                        "type": "blocks",
                        "issue": {"identifier": blocker, "state": {"type": "started"}},
                    }
                ]
            }
        return issue

    def test_urgent_claude_rows_lead_oldest_first_then_the_rest_by_number(self):
        issues = [
            self._row(5, "Plain urgent", 1, "2026-12-01T00:00:00.000Z"),
            self._row(9, "[Task/Bedrock] Claude: Newer", 1, "2026-12-06T00:00:00.000Z"),
            self._row(2, "Claude: High, not urgent", 2, "2026-11-01T00:00:00.000Z"),
            self._row(
                30, "[Task/Bedrock] Claude: Older", 1, "2026-12-02T00:00:00.000Z"
            ),
            self._row(1, "Low", 4, "2026-10-01T00:00:00.000Z"),
        ]
        order = [i["number"] for i in bb.dispatch_order(issues)]
        self.assertEqual(order, [30, 9, 1, 2, 5])

    def test_a_blocked_urgent_claude_row_keeps_its_number_place(self):
        issues = [
            self._row(4, "Claude: Blocked", 1, "2026-11-01T00:00:00.000Z", "ENG-3"),
            self._row(8, "Claude: Free", 1, "2026-12-01T00:00:00.000Z"),
            self._row(6, "Other", 0, "2026-10-01T00:00:00.000Z"),
        ]
        order = [i["number"] for i in bb.dispatch_order(issues)]
        self.assertEqual(order, [8, 4, 6])

    def test_a_parked_urgent_claude_row_keeps_its_number_place(self):
        parked = self._row(3, "Claude: Parked", 1, "2026-11-01T00:00:00.000Z")
        parked["projectMilestone"] = {"name": "Session pending"}
        free = self._row(9, "Claude: Free", 1, "2026-12-01T00:00:00.000Z")
        self.assertEqual(
            [i["number"] for i in bb.dispatch_order([parked, free])], [9, 3]
        )

    def test_a_missing_creation_date_sorts_last_in_its_class(self):
        undated = self._row(2, "Claude: Undated", 1, None)
        dated = self._row(8, "Claude: Dated", 1, "2026-12-01T00:00:00.000Z")
        self.assertEqual(
            [i["number"] for i in bb.dispatch_order([undated, dated])], [8, 2]
        )

    def test_a_creation_tie_breaks_on_number(self):
        same = "2026-12-01T00:00:00.000Z"
        issues = [
            self._row(7, "Claude: B", 1, same),
            self._row(3, "Claude: A", 1, same),
        ]
        self.assertEqual([i["number"] for i in bb.dispatch_order(issues)], [3, 7])

    def test_ordered_listing_keeps_the_given_order(self):
        issues = [self._row(9, "Claude: X", 1, "a"), self._row(2, "Y", 0, "b")]
        lines = format_listing(issues, ordered=True)
        self.assertTrue(lines[0].startswith("ENG-9 "))
        self.assertTrue(format_listing(issues)[0].startswith("ENG-2 "))


class BlockedMarkerTests(unittest.TestCase):
    """The listing answers "is this blocked" without a full-body fetch.

    Both directions have to be read: Linear models one edge from both ends, and
    which side carries it depends on which issue it was created from — so reading
    one side is right only half the time.
    """

    @staticmethod
    def _blocker(identifier, state_type="unstarted"):
        return {"identifier": identifier, "state": {"type": state_type}}

    def test_a_blocked_by_relation_on_the_issue_is_read(self):
        issue = _issue(10)
        issue["relations"] = {
            "nodes": [{"type": "blocked_by", "relatedIssue": self._blocker("ENG-9")}]
        }
        self.assertEqual(bb.blockers_of(issue), ["ENG-9"])
        self.assertIn("[blocked by ENG-9]", format_listing([issue])[0])

    def test_the_compact_listing_drops_the_blocker_list(self):
        issue = _issue(10, "T", 1)
        issue["relations"] = {
            "nodes": [{"type": "blocked_by", "relatedIssue": self._blocker("ENG-9")}]
        }
        (row,) = format_listing([issue], compact=True)
        self.assertNotIn("blocked by", row)
        self.assertEqual(row, format_listing([_issue(10, "T", 1)])[0])
        self.assertTrue(bb._parse_args(["prog", "list", "--compact"]).compact)

    def test_an_inverse_blocks_relation_is_read_too(self):
        issue = _issue(10)
        issue["inverseRelations"] = {
            "nodes": [{"type": "blocks", "issue": self._blocker("ENG-8")}]
        }
        self.assertEqual(bb.blockers_of(issue), ["ENG-8"])

    def test_a_COMPLETED_blocker_no_longer_blocks(self):
        # The case the first eight tests all missed, because every one of them
        # used an open blocker. A finished blocker is the STEADY STATE of a
        # curated edge, so counting it makes the marker permanent — and a
        # permanent marker is a spurious edge, which drops the issue out of the
        # operator's available view. That is the expensive direction.
        for state_type in ("completed", "canceled"):
            with self.subTest(state=state_type):
                issue = _issue(10)
                issue["inverseRelations"] = {
                    "nodes": [
                        {"type": "blocks", "issue": self._blocker("ENG-8", state_type)}
                    ]
                }
                self.assertEqual(bb.blockers_of(issue), [])
                self.assertNotIn("blocked by", format_listing([issue])[0])

    def test_a_completed_blocker_on_the_defensive_branch_is_also_excluded(self):
        issue = _issue(10)
        issue["relations"] = {
            "nodes": [
                {
                    "type": "blocked_by",
                    "relatedIssue": self._blocker("ENG-9", "completed"),
                }
            ]
        }
        self.assertEqual(bb.blockers_of(issue), [])

    def test_a_live_blocker_survives_beside_a_completed_one(self):
        # The mixed case: filtering must not be all-or-nothing.
        issue = _issue(10)
        issue["inverseRelations"] = {
            "nodes": [
                {"type": "blocks", "issue": self._blocker("ENG-7", "completed")},
                {"type": "blocks", "issue": self._blocker("ENG-8", "started")},
            ]
        }
        self.assertEqual(bb.blockers_of(issue), ["ENG-8"])

    def test_a_blocker_with_no_state_selected_is_treated_as_live(self):
        # Fail-safe direction: if the query ever stops selecting state, report the
        # blocker rather than silently clearing every marker.
        issue = _issue(10)
        issue["inverseRelations"] = {
            "nodes": [{"type": "blocks", "issue": {"identifier": "ENG-8"}}]
        }
        self.assertEqual(bb.blockers_of(issue), ["ENG-8"])

    def test_a_blocking_edge_with_no_readable_issue_is_refused(self):
        # Dropped, the edge's blocker vanished and the issue listed unblocked.
        for related in (None, {}, {"identifier": None}):
            for key, kind, side in (
                ("inverseRelations", "blocks", "issue"),
                ("relations", "blocked_by", "relatedIssue"),
            ):
                with self.subTest(related=related, key=key):
                    issue = _issue(10)
                    issue[key] = {"nodes": [{"type": kind, side: related}]}
                    with self.assertRaisesRegex(BoardBatchError, "ENG-10.*unread"):
                        bb.blockers_of(issue)

    def test_the_listing_query_selects_the_nested_state(self):
        # The filter is worthless if the query does not fetch what it filters on.
        self.assertIn("state { type }", bb._ISSUES_QUERY)

    def test_an_unblocked_issue_gets_no_marker(self):
        issue = _issue(10)
        issue["relations"] = {"nodes": []}
        self.assertEqual(bb.blockers_of(issue), [])
        self.assertNotIn("blocked by", format_listing([issue])[0])

    def test_a_non_blocking_relation_is_ignored(self):
        # A `related` edge is not a blocker, and treating it as one would drop an
        # available issue out of the Next view — the expensive direction.
        issue = _issue(10)
        issue["relations"] = {
            "nodes": [{"type": "related", "relatedIssue": {"identifier": "ENG-7"}}]
        }
        self.assertEqual(bb.blockers_of(issue), [])

    def test_the_same_blocker_from_both_sides_appears_once(self):
        issue = _issue(10)
        issue["relations"] = {
            "nodes": [{"type": "blocked_by", "relatedIssue": {"identifier": "ENG-9"}}]
        }
        issue["inverseRelations"] = {
            "nodes": [{"type": "blocks", "issue": {"identifier": "ENG-9"}}]
        }
        self.assertEqual(bb.blockers_of(issue), ["ENG-9"])

    def test_several_blockers_are_all_named(self):
        issue = _issue(10)
        issue["relations"] = {
            "nodes": [
                {"type": "blocked_by", "relatedIssue": {"identifier": "ENG-1"}},
                {"type": "blocked_by", "relatedIssue": {"identifier": "ENG-2"}},
            ]
        }
        self.assertEqual(bb.blockers_of(issue), ["ENG-1", "ENG-2"])

    def test_missing_relation_keys_are_not_an_error(self):
        # An issue fetched by a path that does not select relations must not crash
        # the listing.
        self.assertEqual(bb.blockers_of(_issue(10)), [])

    def test_the_listing_still_carries_no_description(self):
        issue = _issue(10)
        issue["relations"] = {
            "nodes": [{"type": "blocked_by", "relatedIssue": {"identifier": "ENG-9"}}]
        }
        self.assertNotIn("description", "\n".join(format_listing([issue])))


def _edge(kind, ident, state_type="unstarted"):
    """One ``inverseRelations`` node: ``ident`` ``kind`` the listed issue."""
    return {"type": kind, "issue": {"identifier": ident, "state": {"type": state_type}}}


class NestedRelationsPagingTests(unittest.TestCase):
    """An issue whose edges overflow the listing's nested page never lists as
    unblocked while a live blocker stands on a later page."""

    def _overflowing_listing(self):
        """A listing of one issue whose inverse edges fill the nested page with
        non-blocking ``related`` edges and say more exist — the live blocker
        sits only on the page the completion read returns."""
        issue = _issue(10)
        issue["relations"] = {"pageInfo": {"hasNextPage": False}, "nodes": []}
        issue["inverseRelations"] = {
            "pageInfo": {"hasNextPage": True},
            "nodes": [
                _edge("related", f"ENG-{n}")
                for n in range(100, 100 + bb.NESTED_RELATIONS_FIRST)
            ],
        }
        return {"issues": {"pageInfo": {"hasNextPage": False}, "nodes": [issue]}}

    def _fake_post(self, calls):
        listing = self._overflowing_listing()
        # The completion read restarts from the first edge, so its pages hold
        # every edge: the nested page's related edges, then the live blocker.
        early = listing["issues"]["nodes"][0]["inverseRelations"]["nodes"]
        pages = {
            None: {
                "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
                "nodes": early,
            },
            "c1": {
                "pageInfo": {"hasNextPage": False},
                "nodes": [
                    _edge("blocks", "ENG-7", "completed"),
                    _edge("blocks", "ENG-8", "started"),
                ],
            },
        }

        def fake_post(api_key, query, variables):
            calls.append((query, variables))
            if "issues(" in query:
                return listing
            return {"issue": {"inverseRelations": pages[variables.get("after")]}}

        return fake_post

    def test_the_nested_reads_are_bounded_and_carry_page_info(self):
        for name in ("_ISSUES_QUERY", "_VIEW_ISSUES_QUERY", "_AGED_QUERY"):
            query = getattr(bb, name)
            for key in ("relations", "inverseRelations"):
                with self.subTest(query=name, key=key):
                    self.assertIn(f"{key}(first: {bb.NESTED_RELATIONS_FIRST})", query)
            # The outer connection pages by cursor; the two nested ones only
            # report overflow, since completion restarts from the first edge.
            self.assertEqual(query.count("hasNextPage endCursor"), 1)
        self.assertEqual(bb._ISSUE_NODE.count("pageInfo { hasNextPage }"), 2)

    def test_a_blocker_on_the_later_page_is_listed(self):
        calls = []
        with mock.patch.object(bb, "_post", side_effect=self._fake_post(calls)):
            issues = bb.fetch_issues("k", "proj")
        self.assertEqual(bb.blockers_of(issues[0]), ["ENG-8"])
        self.assertIn("[blocked by ENG-8]", format_listing(issues)[0])
        # One listing page, then two completion pages for the one overflowing
        # connection; the non-overflowing `relations` costs no read.
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[1][1]["id"], "uuid-10")
        self.assertTrue(all("inverseRelations(" in q for q, _ in calls[1:]))

    def test_a_null_issue_on_the_completion_read_is_refused_not_unblocked(self):
        """An issue that vanished or lost visibility between the two reads
        returns `issue: null`. Read as an empty connection, its zero nodes
        judged it complete, so it listed unblocked."""
        listing = self._overflowing_listing()
        for second in ({"issue": None}, {"issue": {"inverseRelations": None}}):
            with self.subTest(second=second):

                def fake_post(api_key, query, variables, second=second):
                    return listing if "issues(" in query else second

                with mock.patch.object(bb, "_post", side_effect=fake_post):
                    with self.assertRaises(bb.BoardBatchError) as caught:
                        bb.fetch_issues("k", "proj")
                self.assertIn("ENG-10", str(caught.exception))
                self.assertIn("unread", str(caught.exception))

    def test_a_null_nested_connection_on_the_listing_is_refused_not_unblocked(self):
        """The listing-side twin of the completion read's null: a selected
        connection that comes back null, or with null nodes, read as empty and
        listed the issue unblocked."""
        for key in ("relations", "inverseRelations"):
            for null in (None, {"pageInfo": {"hasNextPage": False}, "nodes": None}):
                with self.subTest(key=key, null=null):
                    listing = self._overflowing_listing()
                    issue = listing["issues"]["nodes"][0]
                    issue["inverseRelations"]["pageInfo"]["hasNextPage"] = False
                    issue[key] = null
                    with mock.patch.object(bb, "_post", return_value=listing):
                        with self.assertRaisesRegex(BoardBatchError, "unread"):
                            bb.fetch_issues("k", "proj")
                    with self.assertRaisesRegex(BoardBatchError, "ENG-10"):
                        bb.blockers_of(issue)
                    with self.assertRaisesRegex(BoardBatchError, "unread"):
                        format_listing([issue])

    def test_the_view_and_aged_reads_complete_too(self):
        def view_post(calls):
            inner = self._fake_post(calls)

            def fake(api_key, query, variables):
                if "customViews(" in query:
                    return {"customViews": {"nodes": [{"id": "v", "name": "Next"}]}}
                if "customView(" in query:
                    return {"customView": inner(api_key, "issues(", variables)}
                return inner(api_key, query, variables)

            return fake

        calls = []
        with mock.patch.object(bb, "_post", side_effect=view_post(calls)):
            issues = bb.fetch_view_issues("k", "Next")
        self.assertEqual(bb.blockers_of(issues[0]), ["ENG-8"])
        calls = []
        with mock.patch.object(bb, "_post", side_effect=self._fake_post(calls)):
            issues = bb.fetch_todo_with_history("k", "proj")
        self.assertEqual(bb.blockers_of(issues[0]), ["ENG-8"])

    def test_a_partial_connection_is_refused_never_judged_unblocked(self):
        # The backstop for a read that skips completion: the nested page holds
        # no blocker, so judging it would print the issue as available.
        issue = self._overflowing_listing()["issues"]["nodes"][0]
        with self.assertRaisesRegex(BoardBatchError, "partial"):
            bb.blockers_of(issue)
        with self.assertRaisesRegex(BoardBatchError, "partial"):
            format_listing([issue])

    def test_an_issue_within_the_nested_page_costs_no_extra_read(self):
        issue = _issue(10)
        issue["inverseRelations"] = {
            "pageInfo": {"hasNextPage": False},
            "nodes": [_edge("blocks", "ENG-8")],
        }
        listing = {"issues": {"pageInfo": {"hasNextPage": False}, "nodes": [issue]}}
        with mock.patch.object(bb, "_post", return_value=listing) as posted:
            issues = bb.fetch_issues("k", "proj")
        self.assertEqual(posted.call_count, 1)
        self.assertEqual(bb.blockers_of(issues[0]), ["ENG-8"])

    def test_a_blocked_by_on_an_overflowing_relations_page_is_listed(self):
        # The forward connection: its own selection (`relatedIssue`) and its
        # own blocker type, so its completion read renders a different query.
        def related(kind, ident, state_type="unstarted"):
            return {
                "type": kind,
                "relatedIssue": {"identifier": ident, "state": {"type": state_type}},
            }

        early = [
            related("related", f"ENG-{n}")
            for n in range(100, 100 + bb.NESTED_RELATIONS_FIRST)
        ]
        issue = _issue(10)
        issue["relations"] = {"pageInfo": {"hasNextPage": True}, "nodes": early}
        listing = {"issues": {"pageInfo": {"hasNextPage": False}, "nodes": [issue]}}
        pages = {
            None: {
                "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
                "nodes": early,
            },
            "c1": {
                "pageInfo": {"hasNextPage": False},
                "nodes": [related("blocked_by", "ENG-9", "started")],
            },
        }
        calls = []

        def fake_post(api_key, query, variables):
            calls.append(query)
            if "issues(" in query:
                return listing
            return {"issue": {"relations": pages[variables.get("after")]}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            issues = bb.fetch_issues("k", "proj")
        self.assertEqual(bb.blockers_of(issues[0]), ["ENG-9"])
        self.assertTrue(all("relatedIssue" in q for q in calls[1:]))
        self.assertTrue(all("inverseRelations" not in q for q in calls[1:]))


class ApplyFieldsTests(unittest.TestCase):
    def setUp(self):
        self.by_number = index_by_number([_issue(10), _issue(11)])

    def test_sends_one_mutation_per_issue_and_reports_a_line_each(self):
        calls = []

        def fake_post(api_key, query, variables):
            calls.append(variables)
            return {"issueUpdate": {"success": True}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            lines = apply_fields(
                "k", {"10": {"priority": "low"}, "11": {"priority": 1}}, self.by_number
            )
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["input"], {"priority": 4})
        self.assertEqual(calls[1]["input"], {"priority": 1})
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(line.startswith("SET ENG-1") for line in lines))

    def test_the_mutation_selects_success_only(self):
        """The whole point: no body comes back."""
        seen = {}

        def fake_post(api_key, query, variables):
            seen["query"] = query
            return {"issueUpdate": {"success": True}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            apply_fields("k", {"10": {"priority": 1}}, self.by_number)
        self.assertIn("success", seen["query"])
        self.assertNotIn("description", seen["query"])
        self.assertNotIn("title", seen["query"])

    def test_an_eng_prefixed_number_resolves(self):
        with mock.patch.object(
            bb, "_post", return_value={"issueUpdate": {"success": True}}
        ):
            lines = apply_fields("k", {"ENG-10": {"priority": 1}}, self.by_number)
        self.assertIn("ENG-10", lines[0])

    def test_an_unknown_issue_number_is_refused_not_guessed(self):
        with self.assertRaises(BoardBatchError) as ctx:
            apply_fields("k", {"999": {"priority": 1}}, self.by_number)
        self.assertIn("999", str(ctx.exception))

    def test_a_failed_mutation_raises(self):
        with mock.patch.object(
            bb, "_post", return_value={"issueUpdate": {"success": False}}
        ):
            with self.assertRaises(BoardBatchError):
                apply_fields("k", {"10": {"priority": 1}}, self.by_number)

    def test_dry_run_writes_nothing(self):
        with mock.patch.object(bb, "_post") as posted:
            lines = apply_fields(
                "k", {"10": {"priority": 1}}, self.by_number, dry_run=True
            )
        posted.assert_not_called()
        self.assertTrue(lines[0].startswith("WOULD SET"))


class TitleTokenTests(unittest.TestCase):
    TITLE = "[Chore/Anthropic] [Operator] Claude: Old subject"

    def setUp(self):
        self.by_number = index_by_number([_issue(10, title=self.TITLE)])

    def test_the_token_run_reads_brackets_then_the_claude_prefix(self):
        self.assertEqual(
            bb.title_token(self.TITLE),
            ("[Chore/Anthropic]", "[Operator]", "Claude:"),
        )
        self.assertEqual(bb.title_token("Plain subject"), ())

    def test_a_retitle_that_keeps_the_token_is_accepted(self):
        new = "[Chore/Anthropic] [Operator] Claude: New subject"
        with mock.patch.object(bb, "_post") as posted:
            lines = apply_fields(
                "k", {"10": {"title": new}}, self.by_number, dry_run=True
            )
        posted.assert_not_called()
        self.assertTrue(lines[0].startswith("WOULD SET ENG-10"))

    def test_a_dry_run_that_changes_the_token_is_refused(self):
        for new in (
            "[Task/Bedrock] [Operator] Claude: Old subject",
            "[Chore/Anthropic] Claude: Old subject",
            "[Chore/Anthropic] [Operator] Old subject",
        ):
            with self.subTest(new=new), mock.patch.object(bb, "_post") as posted:
                with self.assertRaises(BoardBatchError) as ctx:
                    apply_fields(
                        "k", {"10": {"title": new}}, self.by_number, dry_run=True
                    )
                posted.assert_not_called()
                self.assertIn("--retoken", str(ctx.exception))

    def test_retoken_lets_the_token_change(self):
        new = "[Task/Bedrock] Old subject"
        with mock.patch.object(bb, "_post"):
            lines = apply_fields(
                "k",
                {"10": {"title": new}},
                self.by_number,
                dry_run=True,
                retoken=True,
            )
        self.assertTrue(lines[0].startswith("WOULD SET ENG-10"))

    def test_run_hands_retoken_to_apply_fields(self):
        env = {"DROPSET_LINEAR_API_KEY": "k"}
        with (
            mock.patch.object(bb, "env_var", side_effect=lambda n: env[n]),
            mock.patch.object(
                bb, "load_json_file", return_value={"10": {"title": "x"}}
            ),
            mock.patch.object(bb, "fetch_issues_by_number", return_value=[_issue(10)]),
            mock.patch.object(bb, "apply_fields") as applied,
        ):
            bb.run(["prog", "fields", "--updates", "u.json", "--retoken"])
            self.assertTrue(applied.call_args.kwargs["retoken"])
            bb.run(["prog", "fields", "--updates", "u.json"])
            self.assertFalse(applied.call_args.kwargs["retoken"])

    def test_the_cli_takes_retoken_on_fields_only(self):
        args = bb._parse_args(["prog", "fields", "--updates", "u.json", "--retoken"])
        self.assertTrue(args.retoken)
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            bb._parse_args(["prog", "priorities", "--updates", "u.json", "--retoken"])


class ReadTests(unittest.TestCase):
    """`read`: one line per named issue, never a whole listing."""

    def test_one_line_per_reference_in_the_order_given(self):
        by_number = index_by_number(
            [
                _issue(10, title="Ten", priority=2, milestone="Session pending"),
                _issue(11, title="Eleven"),
            ]
        )
        self.assertEqual(
            bb.read_issues(["ENG-11", "10"], by_number),
            [
                "ENG-11 | Backlog | - | none | Eleven",
                "ENG-10 | Backlog | Session pending | high | Ten",
            ],
        )

    def test_a_live_blocker_is_marked(self):
        issue = _issue(10)
        issue["inverseRelations"] = {
            "nodes": [
                {
                    "type": "blocks",
                    "issue": {"identifier": "ENG-9", "state": {"type": "started"}},
                }
            ]
        }
        (line,) = bb.read_issues(["ENG-10"], index_by_number([issue]))
        self.assertTrue(line.endswith("[blocked by ENG-9]"))

    def test_a_wrong_team_prefix_is_refused(self):
        with self.assertRaises(BoardBatchError):
            bb.read_issues(["FIN-10"], index_by_number([_issue(10)]))

    def test_run_resolves_only_the_named_numbers_and_prints_no_body(self):
        env = {"DROPSET_LINEAR_API_KEY": "k"}
        out = io.StringIO()
        with (
            mock.patch.object(bb, "env_var", side_effect=lambda n: env[n]),
            mock.patch.object(
                bb, "fetch_issues_by_number", return_value=[_issue(10)]
            ) as fetched,
            redirect_stdout(out),
        ):
            self.assertEqual(bb.run(["prog", "read", "ENG-10"]), 0)
        self.assertEqual(fetched.call_args.args[2], [10])
        self.assertEqual(out.getvalue(), "ENG-10 | Backlog | - | none | A title\n")

    def test_run_refuses_a_malformed_reference_before_any_read(self):
        env = {"DROPSET_LINEAR_API_KEY": "k"}
        with (
            mock.patch.object(bb, "env_var", side_effect=lambda n: env[n]),
            mock.patch.object(bb, "fetch_issues_by_number") as fetched,
            self.assertRaises(BoardBatchError),
        ):
            bb.run(["prog", "read", "ENG-10", "junk"])
        fetched.assert_not_called()


class EdgesTests(unittest.TestCase):
    def setUp(self):
        self.by_number = index_by_number([_issue(10), _issue(11)])

    def test_places_a_blocks_relation(self):
        calls = []

        def fake_post(api_key, query, variables):
            calls.append(variables)
            return {"issueRelationCreate": {"success": True}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            lines = place_edges("k", [{"blocker": 10, "blocked": 11}], self.by_number)
        # The first call reads the blocker's relations (none here); the second
        # is the create.
        self.assertEqual(
            calls[0], {"id": "uuid-10", "first": bb.INHERIT_FIRST, "after": None}
        )
        self.assertEqual(
            calls[1]["input"],
            {"issueId": "uuid-10", "relatedIssueId": "uuid-11", "type": "blocks"},
        )
        self.assertEqual(lines, ["LINKED ENG-10 blocks ENG-11"])

    def test_related_places_a_related_link_unless_one_is_held(self):
        calls = []

        def fake_post(api_key, query, variables):
            calls.append(variables)
            return {"issueRelationCreate": {"success": True}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            lines = place_edges(
                "k",
                [{"blocker": 10, "blocked": 11}],
                self.by_number,
                relation_type="related",
            )
        self.assertEqual(calls[-1]["input"]["type"], "related")
        self.assertEqual(lines, ["LINKED ENG-10 relates to ENG-11"])
        # Held in the reverse direction counts as present: no create posted.
        held = {
            "issue": {
                "relations": {
                    "nodes": [
                        {
                            "id": "r",
                            "type": "related",
                            "relatedIssue": {"id": "uuid-10", "identifier": "ENG-10"},
                        }
                    ]
                }
            }
        }
        queries = []

        def held_post(api_key, query, variables):
            queries.append(query)
            return held if variables.get("id") == "uuid-11" else {"issue": {}}

        with mock.patch.object(bb, "_post", side_effect=held_post):
            lines = place_edges(
                "k",
                [{"blocker": 10, "blocked": 11}],
                self.by_number,
                relation_type="related",
            )
        self.assertTrue(lines[0].startswith("PRESENT"))
        self.assertFalse(any("issueRelationCreate" in q for q in queries))

    def test_related_remove_deletes_a_link_held_in_either_direction(self):
        deleted = []

        def fake_post(api_key, query, variables):
            if "relations" in query:
                held = variables.get("id") == "uuid-11"
                nodes = (
                    [
                        {
                            "id": "rel-r",
                            "type": "related",
                            "relatedIssue": {"id": "uuid-10", "identifier": "ENG-10"},
                        }
                    ]
                    if held
                    else []
                )
                return {"issue": {"relations": {"nodes": nodes}}}
            deleted.append(variables)
            return {"issueRelationDelete": {"success": True}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            lines = place_edges(
                "k",
                [{"blocker": 10, "blocked": 11}],
                self.by_number,
                remove=True,
                relation_type="related",
            )
        self.assertEqual(lines, ["UNLINKED ENG-10 relates to ENG-11"])
        self.assertEqual(deleted, [{"id": "rel-r"}])

    @staticmethod
    def _relations(*ids: str) -> dict:
        """A relations read holding ``ENG-10 blocks ENG-11`` once per id."""
        return {
            "issue": {
                "relations": {
                    "nodes": [
                        {
                            "id": rel,
                            "type": "blocks",
                            "relatedIssue": {"id": "uuid-11", "identifier": "ENG-11"},
                        }
                        for rel in ids
                    ]
                }
            }
        }

    def test_a_repeated_create_posts_nothing(self):
        """A second create of a held pair is how a pair comes to be held
        twice, so the one-pair path skips it as the set form does."""
        queries = []

        def fake_post(api_key, query, variables):
            queries.append(query)
            return self._relations("rel-1")

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            lines = place_edges("k", [{"blocker": 10, "blocked": 11}], self.by_number)
        self.assertEqual(lines[0].split(" (")[0], "PRESENT ENG-10 blocks ENG-11")
        self.assertFalse(any("issueRelationCreate" in q for q in queries))

    def test_remove_deletes_every_copy_of_a_pair_held_twice(self):
        deleted = []

        def fake_post(api_key, query, variables):
            if "relations" in query:
                return self._relations("rel-1", "rel-2")
            deleted.append(variables["id"])
            return {"issueRelationDelete": {"success": True}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            lines = place_edges(
                "k", [{"blocker": 10, "blocked": 11}], self.by_number, remove=True
            )
        self.assertEqual(deleted, ["rel-1", "rel-2"])
        self.assertEqual(lines, ["UNLINKED ENG-10 blocks ENG-11 (2 copies)"])

    def test_a_failed_second_delete_names_the_copy_already_removed(self):
        def fake_post(api_key, query, variables):
            if "relations" in query:
                return self._relations("rel-1", "rel-2")
            ok = variables["id"] == "rel-1"
            return {"issueRelationDelete": {"success": ok}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            with self.assertRaises(BoardBatchError) as ctx:
                place_edges(
                    "k", [{"blocker": 10, "blocked": 11}], self.by_number, remove=True
                )
        self.assertIn("1 of 2 copies removed", str(ctx.exception))

    def test_an_empty_pair_list_is_refused(self):
        """No discovery mode: an edge nobody decided is the spurious edge the
        human-curated rule exists to prevent."""
        with self.assertRaises(BoardBatchError) as ctx:
            place_edges("k", [], self.by_number)
        self.assertIn("empty", str(ctx.exception))

    def test_a_self_edge_is_refused(self):
        with self.assertRaises(BoardBatchError):
            place_edges("k", [{"blocker": 10, "blocked": 10}], self.by_number)

    def test_a_malformed_pair_is_refused(self):
        for bad in ([{"blocker": 10}], [{"blocked": 11}], ["ENG-10"]):
            with self.subTest(bad=bad), self.assertRaises(BoardBatchError):
                place_edges("k", bad, self.by_number)

    def test_an_unknown_endpoint_is_refused_not_guessed(self):
        with self.assertRaises(BoardBatchError):
            place_edges("k", [{"blocker": 10, "blocked": 999}], self.by_number)

    def test_dry_run_writes_nothing(self):
        with mock.patch.object(bb, "_post") as posted:
            lines = place_edges(
                "k", [{"blocker": 10, "blocked": 11}], self.by_number, dry_run=True
            )
        posted.assert_not_called()
        self.assertTrue(lines[0].startswith("WOULD LINK"))

    def test_a_bad_pair_late_in_the_batch_places_no_edge_at_all(self):
        """Pre-flight: a half-applied set of blocking edges is worse than none
        — it silently drops issues out of the operator's available set."""
        pairs = [
            {"blocker": 10, "blocked": 11},
            {"blocker": 10, "blocked": 999},
        ]
        with mock.patch.object(bb, "_post") as posted:
            with self.assertRaises(BoardBatchError):
                place_edges("k", pairs, self.by_number)
        posted.assert_not_called()

    def test_remove_deletes_the_matching_relation(self):
        calls = []

        def fake_post(api_key, query, variables):
            calls.append((query, variables))
            if "relations" in query:
                return {
                    "issue": {
                        "relations": {
                            "nodes": [
                                {
                                    "id": "rel-1",
                                    "type": "blocks",
                                    "relatedIssue": {
                                        "id": "uuid-11",
                                        "identifier": "ENG-11",
                                    },
                                }
                            ]
                        }
                    }
                }
            return {"issueRelationDelete": {"success": True}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            lines = place_edges(
                "k", [{"blocker": 10, "blocked": 11}], self.by_number, remove=True
            )
        self.assertEqual(lines, ["UNLINKED ENG-10 blocks ENG-11"])
        self.assertEqual(calls[-1][1], {"id": "rel-1"})

    def test_remove_reports_an_absent_edge_without_raising(self):
        """The operator's intended end state is reached either way; aborting
        would strand the rest of the batch."""

        def fake_post(api_key, query, variables):
            return {"issue": {"relations": {"nodes": []}}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            lines = place_edges(
                "k", [{"blocker": 10, "blocked": 11}], self.by_number, remove=True
            )
        self.assertTrue(lines[0].startswith("ABSENT"))

    def test_remove_ignores_a_relation_of_another_type_or_target(self):
        def fake_post(api_key, query, variables):
            return {
                "issue": {
                    "relations": {
                        "nodes": [
                            {
                                "id": "rel-x",
                                "type": "related",
                                "relatedIssue": {"id": "uuid-11"},
                            },
                            {
                                "id": "rel-y",
                                "type": "blocks",
                                "relatedIssue": {"id": "uuid-99"},
                            },
                        ]
                    }
                }
            }

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            lines = place_edges(
                "k", [{"blocker": 10, "blocked": 11}], self.by_number, remove=True
            )
        self.assertTrue(lines[0].startswith("ABSENT"))

    @staticmethod
    def _paged_relations(edge_ids: tuple[str, ...]):
        """A fake ``_post`` whose blocker holds a full first page of unrelated
        ``blocks`` edges and ``ENG-10 blocks ENG-11`` (once per id) only on the
        second page, past where an unpaged read stopped."""
        first = {
            "pageInfo": {"hasNextPage": True, "endCursor": "cursor-1"},
            "nodes": [
                {
                    "id": f"rel-other-{n}",
                    "type": "blocks",
                    "relatedIssue": {"id": f"uuid-{1000 + n}"},
                }
                for n in range(bb.INHERIT_FIRST)
            ],
        }
        second = {
            "pageInfo": {"hasNextPage": False, "endCursor": "cursor-2"},
            "nodes": [
                {"id": rel, "type": "blocks", "relatedIssue": {"id": "uuid-11"}}
                for rel in edge_ids
            ],
        }
        calls = []

        def fake_post(api_key, query, variables):
            calls.append((query, variables))
            if "relations" in query:
                page = second if variables.get("after") == "cursor-1" else first
                return {"issue": {"relations": page}}
            if "issueRelationDelete" in query:
                return {"issueRelationDelete": {"success": True}}
            return {"issueRelationCreate": {"success": True}}

        return fake_post, calls

    def test_place_finds_an_edge_on_a_later_relations_page(self):
        fake_post, calls = self._paged_relations(("rel-late",))
        with mock.patch.object(bb, "_post", side_effect=fake_post):
            lines = place_edges("k", [{"blocker": 10, "blocked": 11}], self.by_number)
        self.assertEqual(lines[0].split(" (")[0], "PRESENT ENG-10 blocks ENG-11")
        self.assertFalse(any("issueRelationCreate" in q for q, _ in calls))
        self.assertEqual([v.get("after") for _, v in calls], [None, "cursor-1"])

    def test_remove_finds_every_copy_on_a_later_relations_page(self):
        fake_post, calls = self._paged_relations(("rel-late-1", "rel-late-2"))
        with mock.patch.object(bb, "_post", side_effect=fake_post):
            lines = place_edges(
                "k", [{"blocker": 10, "blocked": 11}], self.by_number, remove=True
            )
        deleted = [v["id"] for q, v in calls if "issueRelationDelete" in q]
        self.assertEqual(deleted, ["rel-late-1", "rel-late-2"])
        self.assertEqual(lines, ["UNLINKED ENG-10 blocks ENG-11 (2 copies)"])

    def test_a_full_relations_page_without_page_info_is_refused(self):
        """No ``pageInfo`` on a full page cannot be told from a truncated read,
        so the one-pair path refuses it rather than create a duplicate."""
        full = {
            "issue": {
                "relations": {
                    "nodes": [
                        {"id": f"r{n}", "type": "blocks", "relatedIssue": {"id": "x"}}
                        for n in range(bb.INHERIT_FIRST)
                    ]
                }
            }
        }
        with mock.patch.object(bb, "_post", return_value=full) as posted:
            with self.assertRaises(BoardBatchError) as ctx:
                place_edges("k", [{"blocker": 10, "blocked": 11}], self.by_number)
        self.assertIn("no pageInfo", str(ctx.exception))
        self.assertEqual(posted.call_count, 1)


class PaginationTests(unittest.TestCase):
    """The 250-issue cliff, and the scoped resolver that removes it.

    The tool shipped reading exactly one page and raising if it filled. That
    held until the project crossed the page size in August 2026, at which point
    the resolver read — project-wide and unfiltered — failed on *every* write
    subcommand, and the documented fallback was the full-body MCP write the tool
    exists to avoid. These pin both halves of the fix.
    """

    def test_a_listing_read_follows_the_cursor_across_pages(self):
        pages = [
            {
                "issues": {
                    "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
                    "nodes": [_issue(1)],
                }
            },
            {
                "issues": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": [_issue(2)],
                }
            },
        ]
        seen = []

        def fake_post(api_key, query, variables):
            seen.append(variables.get("after"))
            return pages[len(seen) - 1]

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            issues = bb.fetch_issues("k", "p")
        self.assertEqual([i["number"] for i in issues], [1, 2])
        self.assertEqual(seen, [None, "c1"])

    def test_another_page_with_no_cursor_refuses_rather_than_looping(self):
        with mock.patch.object(
            bb,
            "_post",
            return_value={
                "issues": {
                    "pageInfo": {"hasNextPage": True, "endCursor": None},
                    "nodes": [_issue(1)],
                }
            },
        ):
            with self.assertRaises(BoardBatchError) as caught:
                bb.fetch_issues("k", "p")
        self.assertIn("no cursor", str(caught.exception))

    def test_an_endless_cursor_trips_the_page_backstop(self):
        with mock.patch.object(
            bb,
            "_post",
            return_value={
                "issues": {
                    "pageInfo": {"hasNextPage": True, "endCursor": "always"},
                    "nodes": [_issue(1)],
                }
            },
        ):
            with self.assertRaises(BoardBatchError) as caught:
                bb.fetch_issues("k", "p")
        self.assertIn("did not terminate", str(caught.exception))

    def test_a_short_page_with_no_pageinfo_is_treated_as_a_final_page(self):
        with mock.patch.object(
            bb, "_post", return_value={"issues": {"nodes": [_issue(1)]}}
        ):
            self.assertEqual(len(bb.fetch_issues("k", "p")), 1)

    def test_a_full_page_with_no_pageinfo_is_refused(self):
        """Trusting `hasNextPage` alone leaves a full-but-unmarked page reading as
        a complete read. `list` has no other net, so it would print a truncated
        board as the whole board — refuse instead."""
        nodes = [_issue(n) for n in range(bb.PAGE_SIZE)]
        with mock.patch.object(bb, "_post", return_value={"issues": {"nodes": nodes}}):
            with self.assertRaises(BoardBatchError) as caught:
                bb.fetch_issues("k", "p")
        self.assertIn("no pageInfo", str(caught.exception))

    def test_the_edge_reference_keys_have_one_owner(self):
        # `pair_refs` and `place_edges` must not be able to disagree about which
        # keys a pair carries; a third key in one and not the other would be
        # silently under-fetched.
        self.assertEqual(bb.EDGE_REF_KEYS, ("blocker", "blocked"))
        self.assertEqual(
            bb.pair_refs([{k: 1 for k in bb.EDGE_REF_KEYS}]),
            [1] * len(bb.EDGE_REF_KEYS),
        )

    def test_the_resolver_read_filters_on_the_numbers_it_was_given(self):
        seen = []

        def fake_post(api_key, query, variables):
            seen.append(variables["filter"])
            return {"issues": {"nodes": [_issue(10), _issue(12)]}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            bb.fetch_issues_by_number("k", "p", [12, 10, 12])
        self.assertEqual(len(seen), 1)
        # Deduplicated, sorted, and scoped to the project as well as the numbers.
        self.assertEqual(seen[0]["number"], {"in": [10, 12]})
        self.assertEqual(seen[0]["project"], {"id": {"eq": "p"}})

    def test_the_resolver_read_chunks_a_large_reference_set(self):
        numbers = list(range(1, bb.RESOLVE_CHUNK * 2 + 3))
        chunks = []

        def fake_post(api_key, query, variables):
            chunks.append(variables["filter"]["number"]["in"])
            return {"issues": {"nodes": []}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            bb.fetch_issues_by_number("k", "p", numbers)
        # Nothing came back, so the fresh-issue retry re-reads every number in
        # the same chunks: two identical passes.
        self.assertEqual(len(chunks), 6)
        first = chunks[:3]
        self.assertEqual(
            [len(c) for c in first], [bb.RESOLVE_CHUNK, bb.RESOLVE_CHUNK, 2]
        )
        self.assertEqual(sorted(n for c in first for n in c), numbers)
        self.assertEqual(chunks[3:], first)

    def test_a_number_the_first_read_missed_is_re_read_once_after_a_wait(self):
        # A just-filed issue lags the project filter: `edges` refused one twice
        # within two minutes of filing.
        seen = []

        def fake_post(api_key, query, variables):
            seen.append(variables["filter"]["number"]["in"])
            if len(seen) == 1:
                return {"issues": {"nodes": [_issue(10)]}}
            return {"issues": {"nodes": [_issue(12)]}}

        with (
            mock.patch.object(bb, "_post", side_effect=fake_post),
            mock.patch.object(bb.time, "sleep") as slept,
        ):
            got = bb.fetch_issues_by_number("k", "p", [10, 12])
        self.assertEqual(seen, [[10, 12], [12]])
        slept.assert_called_once_with(bb.FRESH_RETRY_SECONDS)
        self.assertEqual(sorted(i["number"] for i in got), [10, 12])

    def test_a_complete_first_read_neither_waits_nor_re_reads(self):
        with (
            mock.patch.object(
                bb, "_post", return_value={"issues": {"nodes": [_issue(10)]}}
            ) as posted,
            mock.patch.object(bb.time, "sleep") as slept,
        ):
            bb.fetch_issues_by_number("k", "p", [10])
        self.assertEqual(posted.call_count, 1)
        slept.assert_not_called()

    def test_a_number_still_missing_after_the_retry_is_refused(self):
        with mock.patch.object(
            bb, "_post", return_value={"issues": {"nodes": []}}
        ) as posted:
            by_number = index_by_number(bb.fetch_issues_by_number("k", "p", [99]))
        self.assertEqual(posted.call_count, 2)
        with self.assertRaises(BoardBatchError) as caught:
            resolve_issue("ENG-99", by_number)
        self.assertIn("not in this project", str(caught.exception))

    def test_an_empty_reference_set_reads_nothing_at_all(self):
        with mock.patch.object(bb, "_post") as posted:
            self.assertEqual(bb.fetch_issues_by_number("k", "p", []), [])
        posted.assert_not_called()

    def test_an_unparseable_reference_is_left_for_the_preflight_to_reject(self):
        self.assertEqual(bb.referenced_numbers(["ENG-7", 9, "junk", "0"]), [7, 9])

    def test_pair_refs_reads_both_ends_and_skips_a_malformed_pair(self):
        pairs = [{"blocker": 1, "blocked": 2}, "nonsense", {"blocker": 3}]
        self.assertEqual(bb.pair_refs(pairs), [1, 2, 3])


class BoardSizeIndependenceTests(unittest.TestCase):
    """A write must not care how large the board has grown.

    Precisely what these pin, since the distinction matters: the resolver read is
    **scoped to the payload's numbers**. They do NOT model a 575-issue board —
    no fixture here serves one — so board-size independence is an *inference*
    from the scoping, not something measured. Pagination is measured separately
    in :class:`PaginationTests`.

    They are still non-vacuous against the defect: the old resolver sent no
    `number` key at all, so `variables["filter"]["number"]` raises `KeyError`
    under the pre-fix implementation before any assertion runs.
    """

    def setUp(self):
        self.env = mock.patch.dict(
            os.environ,
            {"DROPSET_LINEAR_API_KEY": "k"},
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def _write(self, payload):
        d = tempfile.mkdtemp()
        path = Path(d) / "payload.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return str(path)

    def test_fields_writes_on_a_board_far_past_the_page_size(self):
        reads, writes = [], []

        def fake_post(api_key, query, variables):
            if "issues(" in query:
                reads.append(variables["filter"])
                wanted = variables["filter"]["number"]["in"]
                # The server answers the filter: only the named issues come back,
                # however many the project holds in total.
                return {"issues": {"nodes": [_issue(n) for n in wanted]}}
            writes.append(variables)
            return {"issueUpdate": {"success": True}}

        path = self._write({"430": {"priority": "urgent"}, "889": {"priority": "high"}})
        with mock.patch.object(bb, "_post", side_effect=fake_post):
            rc = run(["board_batch.py", "fields", "--updates", path])

        self.assertEqual(rc, 0)
        self.assertEqual(len(writes), 2)
        # One scoped read, naming only the two issues the payload touches — no
        # project-wide index, so a 575-issue board is indistinguishable from a
        # 5-issue one from here.
        self.assertEqual(len(reads), 1)
        self.assertEqual(reads[0]["number"], {"in": [430, 889]})

    def test_edges_resolves_only_the_issues_its_pairs_name(self):
        reads = []

        def fake_post(api_key, query, variables):
            if "issues(" in query:
                reads.append(variables["filter"]["number"]["in"])
                return {
                    "issues": {
                        "nodes": [
                            _issue(n) for n in variables["filter"]["number"]["in"]
                        ]
                    }
                }
            return {"issueRelationCreate": {"success": True}}

        path = self._write([{"blocker": "ENG-889", "blocked": 914}])
        with mock.patch.object(bb, "_post", side_effect=fake_post):
            rc = run(["board_batch.py", "edges", "--pairs", path])

        self.assertEqual(rc, 0)
        self.assertEqual(reads, [[889, 914]])


class ViewTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(
            os.environ,
            {"DROPSET_LINEAR_API_KEY": "k"},
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def _run_view(self, views, nodes, argv=("board_batch.py", "view")):
        calls = []

        def fake_post(api_key, query, variables):
            calls.append((query, variables))
            if "customViews(" in query:
                return {"customViews": {"nodes": views}}
            return {"customView": {"issues": {"nodes": nodes}}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            with mock.patch("sys.stdout") as out:
                rc = run(list(argv))
        printed = "".join(c.args[0] for c in out.write.call_args_list if c.args)
        return rc, printed, calls

    def test_view_lists_the_named_view_without_dropping_milestoned_rows(self):
        nodes = [_issue(1, "Live"), _issue(2, "Parked", milestone="Follow-ups")]
        rc, printed, calls = self._run_view([{"id": "v1", "name": "Next"}], nodes)
        self.assertEqual(rc, 0)
        self.assertIn("Live", printed)
        # The view's own filter is the authority; no client-side drop, and a
        # parked row is marked so the drift is visible.
        self.assertIn("Parked", printed)
        self.assertIn("[Follow-ups]", printed)
        self.assertEqual(calls[0][1], {"name": "Next"})
        self.assertEqual(calls[1][1]["id"], "v1")

    def test_view_prints_urgent_claude_rows_oldest_first(self):
        newer, older, plain = (
            _issue(5, "Claude: Newer", 1),
            _issue(40, "Claude: Older", 1),
            _issue(2, "Plain", 1),
        )
        newer["createdAt"] = "2026-12-05T00:00:00.000Z"
        older["createdAt"] = "2026-12-01T00:00:00.000Z"
        plain["createdAt"] = "2026-11-01T00:00:00.000Z"
        _, printed, calls = self._run_view(
            [{"id": "v1", "name": "Next"}], [newer, plain, older]
        )
        rows = [line.split(" |")[0] for line in printed.splitlines()]
        self.assertEqual(rows, ["ENG-40", "ENG-5", "ENG-2"])
        self.assertIn("createdAt", calls[1][0])

    def test_view_name_is_overridable(self):
        _, _, calls = self._run_view(
            [{"id": "v2", "name": "Blocked"}],
            [],
            argv=("board_batch.py", "view", "--name", "Blocked"),
        )
        self.assertEqual(calls[0][1], {"name": "Blocked"})

    def test_view_pages_under_the_complexity_ceiling(self):
        _, _, calls = self._run_view([{"id": "v1", "name": "Next"}], [])
        self.assertEqual(calls[1][1]["first"], bb.VIEW_PAGE_SIZE)
        self.assertLess(bb.VIEW_PAGE_SIZE, bb.PAGE_SIZE)

    def test_a_missing_view_is_refused(self):
        with self.assertRaises(BoardBatchError):
            self._run_view([], [])

    def test_an_ambiguous_view_name_is_refused(self):
        views = [{"id": "a", "name": "Next"}, {"id": "b", "name": "Next"}]
        with self.assertRaises(BoardBatchError):
            self._run_view(views, [])

    def test_the_view_query_carries_no_description(self):
        # GraphQL `#` comments in the shared node selection mention the field.
        selected = "\n".join(
            line.split("#", 1)[0] for line in bb._VIEW_ISSUES_QUERY.splitlines()
        )
        self.assertNotIn("description", selected)
        self.assertIn("inverseRelations", selected)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(
            os.environ,
            {"DROPSET_LINEAR_API_KEY": "k"},
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def _write(self, payload):
        d = tempfile.mkdtemp()
        path = Path(d) / "payload.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return str(path)

    def test_priorities_widens_a_flat_map(self):
        calls = []

        def fake_post(api_key, query, variables):
            if "issues(" in query:
                return {"issues": {"nodes": [_issue(10)]}}
            calls.append(variables)
            return {"issueUpdate": {"success": True}}

        path = self._write({"10": "urgent"})
        with mock.patch.object(bb, "_post", side_effect=fake_post):
            rc = run(["board_batch.py", "priorities", "--updates", path])
        self.assertEqual(rc, 0)
        self.assertEqual(calls[0]["input"], {"priority": 1})

    def test_fields_fetches_a_parent_the_payload_names_by_number(self):
        """The bounded read once fetched only the issues being updated, so a
        parent given as a number was refused as not in this project."""
        filters, writes = [], []

        def fake_post(api_key, query, variables):
            if "issues(" in query:
                filters.append(variables["filter"])
                wanted = variables["filter"]["number"]["in"]
                return {"issues": {"nodes": [_issue(n) for n in wanted]}}
            writes.append(variables)
            return {"issueUpdate": {"success": True}}

        for parent in (20, "20", "ENG-20"):
            with self.subTest(parent=parent):
                filters.clear()
                writes.clear()
                path = self._write({"10": {"parent": parent}})
                with mock.patch.object(bb, "_post", side_effect=fake_post):
                    with mock.patch("sys.stdout"):
                        rc = run(["board_batch.py", "fields", "--updates", path])
                self.assertEqual(rc, 0)
                self.assertEqual(filters[0]["number"], {"in": [10, 20]})
                self.assertEqual(writes[0]["input"], {"parentId": "uuid-20"})

    def test_update_refs_skips_a_parent_that_is_already_a_uuid(self):
        uuid = "0b1e7f0a-1111-2222-3333-444455556666"
        refs = bb.update_refs({"10": {"parent": uuid}, "11": {"parent": "ENG-3"}})
        self.assertEqual(refs, ["10", "11", "ENG-3"])

    def test_list_drops_milestoned_issues_by_default(self):
        nodes = [_issue(1, "Live"), _issue(2, "Parked", milestone="Session pending")]
        with mock.patch.object(bb, "_post", return_value={"issues": {"nodes": nodes}}):
            with mock.patch("sys.stdout") as out:
                rc = run(["board_batch.py", "list"])
        self.assertEqual(rc, 0)
        printed = "".join(c.args[0] for c in out.write.call_args_list if c.args)
        self.assertIn("Live", printed)
        self.assertNotIn("Parked", printed)

    def _listing_filter(self, argv: list[str]) -> dict:
        sent = []

        def fake_post(api_key, query, variables):
            sent.append(variables["filter"])
            return {"issues": {"nodes": []}}

        with mock.patch.object(bb, "_post", side_effect=fake_post):
            with mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                self.assertEqual(run(["board_batch.py", "list", *argv]), 0)
        return sent[0]

    def test_updated_since_takes_a_timestamp_into_the_request_filter(self):
        got = self._listing_filter(["--updated-since", "2026-10-21T09:00:00Z"])
        self.assertEqual(got["updatedAt"], {"gte": "2026-10-21T09:00:00Z"})
        self.assertEqual(got["state"], {"name": {"in": ["Backlog"]}})

    def test_updated_since_signs_a_duration_as_that_long_ago(self):
        # A signed value needs the `=` form, or argparse reads it as a flag.
        for raw, sent in (("P1D", "-P1D"), ("PT6H", "-PT6H"), ("-P2W", "-P2W")):
            with self.subTest(raw=raw):
                got = self._listing_filter([f"--updated-since={raw}"])
                self.assertEqual(got["updatedAt"], {"gte": sent})

    def test_the_default_listing_sends_no_activity_filter(self):
        self.assertNotIn("updatedAt", self._listing_filter([]))

    def test_an_unparseable_updated_since_is_refused_before_any_request(self):
        for raw in ("yesterday", "P", "PT", "1D"):
            with self.subTest(raw=raw):
                with mock.patch.object(bb, "_post") as post:
                    with mock.patch("sys.stderr"):
                        with self.assertRaises(SystemExit):
                            run(["board_batch.py", "list", "--updated-since", raw])
                post.assert_not_called()

    def test_an_empty_updates_file_is_refused(self):
        path = self._write({})
        with mock.patch.object(
            bb, "_post", return_value={"issues": {"nodes": [_issue(10)]}}
        ):
            with self.assertRaises(BoardBatchError):
                run(["board_batch.py", "fields", "--updates", path])

    def test_a_missing_env_var_is_a_clean_error(self):
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": ""}):
            with self.assertRaises(BoardBatchError) as ctx:
                run(["board_batch.py", "list"])
        self.assertIn("DROPSET_LINEAR_API_KEY", str(ctx.exception))

    def test_a_non_printable_api_key_is_refused_without_echoing_it(self):
        """An embedded newline otherwise reaches http.client's header
        validation, whose ValueError message quotes the credential."""
        secret = "sk-live-SENTINEL\nX"
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": secret}):
            with self.assertRaises(BoardBatchError) as ctx:
                run(["board_batch.py", "list"])
        self.assertNotIn("SENTINEL", str(ctx.exception))

    def test_edges_cli_is_wired(self):
        calls = []

        def fake_post(api_key, query, variables):
            if "issues(" in query:
                return {"issues": {"nodes": [_issue(10), _issue(11)]}}
            calls.append(variables)
            return {"issueRelationCreate": {"success": True}}

        path = self._write([{"blocker": 10, "blocked": 11}])
        with mock.patch.object(bb, "_post", side_effect=fake_post):
            rc = run(["board_batch.py", "edges", "--pairs", path])
        self.assertEqual(rc, 0)
        # calls[0] is the existing-edge read; the create follows it.
        self.assertEqual(calls[1]["input"]["type"], "blocks")

    def test_edges_rejects_a_non_list_payload(self):
        path = self._write({"blocker": 10})
        with mock.patch.object(
            bb, "_post", return_value={"issues": {"nodes": [_issue(10)]}}
        ):
            with self.assertRaises(BoardBatchError):
                run(["board_batch.py", "edges", "--pairs", path])

    def test_dry_run_is_accepted_after_the_subcommand(self):
        """Registered only at the top level, `edges --pairs f --dry-run` — the
        form anyone would type — exited 2 on an unrecognized argument."""
        posted = []

        def fake_post(api_key, query, variables):
            if "issues(" in query:
                return {"issues": {"nodes": [_issue(10), _issue(11)]}}
            posted.append(variables)
            return {"issueRelationCreate": {"success": True}}

        path = self._write([{"blocker": 10, "blocked": 11}])
        with mock.patch.object(bb, "_post", side_effect=fake_post):
            rc = run(["board_batch.py", "edges", "--pairs", path, "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertEqual(posted, [])

    def test_dry_run_before_the_subcommand_is_not_reset_by_the_subparser(self):
        """A `False` default on the subparser would overwrite the top-level
        value after parsing — turning the rehearsal flag into a live run."""
        posted = []

        def fake_post(api_key, query, variables):
            if "issues(" in query:
                return {"issues": {"nodes": [_issue(10), _issue(11)]}}
            posted.append(variables)
            return {"issueRelationCreate": {"success": True}}

        path = self._write([{"blocker": 10, "blocked": 11}])
        with mock.patch.object(bb, "_post", side_effect=fake_post):
            rc = run(["board_batch.py", "--dry-run", "edges", "--pairs", path])
        self.assertEqual(rc, 0)
        self.assertEqual(posted, [])

    def test_a_bad_entry_late_in_a_fields_batch_writes_nothing(self):
        posted = []

        def fake_post(api_key, query, variables):
            if "issues(" in query:
                return {"issues": {"nodes": [_issue(10), _issue(11)]}}
            posted.append(variables)
            return {"issueUpdate": {"success": True}}

        path = self._write({"10": {"priority": 1}, "999": {"priority": 1}})
        with mock.patch.object(bb, "_post", side_effect=fake_post):
            with self.assertRaises(BoardBatchError):
                run(["board_batch.py", "fields", "--updates", path])
        self.assertEqual(posted, [])


class CancelWithReasonTests(unittest.TestCase):
    """``reason`` beside ``state``: N cancels and their reasons in one call."""

    STATE_ID = "11111111-2222-3333-4444-555555555555"

    def setUp(self):
        self.by_number = index_by_number([_issue(10), _issue(11)])
        self.order = []

        self.inputs = []

        def fake_post(api_key, query, variables):
            self.order.append(("state", variables["id"]))
            self.inputs.append(variables["input"])
            return {"issueUpdate": {"success": True}}

        def fake_append(api_key, identifier, text, *, dry_run):
            self.order.append(("append", identifier, text))
            return "APPENDED"

        self.post = fake_post
        self.append = fake_append

    def _apply(self, updates, **kw):
        lines = []
        with mock.patch.object(bb, "_post", side_effect=self.post):
            with mock.patch.object(
                bb.linear_issue, "append_body", side_effect=self.append
            ):
                apply_fields("k", updates, self.by_number, emit=lines.append, **kw)
        return lines

    def test_each_reason_is_appended_after_its_own_state_write(self):
        lines = self._apply(
            {
                "10": {"state": self.STATE_ID, "reason": "dup of a sibling"},
                "11": {"state": self.STATE_ID, "reason": "superseded"},
            }
        )
        kinds = [entry[0] for entry in self.order]
        self.assertEqual(kinds, ["state", "append", "state", "append"])
        self.assertEqual(self.order[1][2], "dup of a sibling")
        self.assertTrue(all(line.endswith("reason appended") for line in lines))
        # The reason never reaches the issueUpdate input.
        self.assertEqual(self.inputs, [{"stateId": self.STATE_ID}] * 2)

    def test_dry_run_names_the_reason_per_issue_and_writes_nothing(self):
        lines = self._apply(
            {"10": {"state": self.STATE_ID, "reason": "dup"}}, dry_run=True
        )
        self.assertEqual(self.order, [])
        self.assertIn("WOULD SET ENG-10", lines[0])
        self.assertIn("+reason (3 char(s))", lines[0])

    def test_a_reason_without_a_state_is_refused_before_any_write(self):
        with self.assertRaises(BoardBatchError):
            self._apply(
                {
                    "10": {"state": self.STATE_ID},
                    "11": {"priority": 2, "reason": "why"},
                }
            )
        self.assertEqual(self.order, [])

    def test_a_blank_reason_is_refused(self):
        with self.assertRaises(BoardBatchError):
            self._apply({"10": {"state": self.STATE_ID, "reason": "  "}})
        self.assertEqual(self.order, [])

    def test_a_failed_append_names_the_issue_and_stops_the_batch(self):
        def failing(api_key, identifier, text, *, dry_run):
            raise bb.linear_issue.LinearIssueError("write reported failure")

        self.append = failing
        with self.assertRaises(BoardBatchError) as ctx:
            self._apply(
                {
                    "10": {"state": self.STATE_ID, "reason": "a"},
                    "11": {"state": self.STATE_ID, "reason": "b"},
                }
            )
        self.assertIn("ENG-10", str(ctx.exception))
        self.assertIn("never the whole file", str(ctx.exception))
        self.assertEqual(self.order, [("state", _issue(10)["id"])])


class FieldValueResolutionTests(unittest.TestCase):
    """A state NAME must become a UUID before it reaches Linear.

    Passing the name through is not a loud failure — it dies as an unnamed
    ``Argument Validation Error``, which cost one session ~2k and six round
    trips to trace back to a documented example that was simply wrong. Worse,
    ``--dry-run`` reported a confident green throughout, because it resolved
    issue numbers and never field values.
    """

    STATE_ID = "11111111-2222-3333-4444-555555555555"

    def setUp(self):
        issue = _issue(10)
        issue["team"] = {"id": "team-1"}
        self.by_number = index_by_number([issue, _issue(11)])

    def _post_factory(self, calls):
        def fake_post(api_key, query, variables):
            calls.append((query, variables))
            if "TeamStates" in query:
                return {
                    "team": {
                        "states": {
                            "nodes": [
                                {"id": self.STATE_ID, "name": "In Review"},
                                {"id": "other-id", "name": "Done"},
                            ]
                        }
                    }
                }
            return {"issueUpdate": {"success": True}}

        return fake_post

    def test_a_state_name_is_resolved_to_a_uuid(self):
        calls = []
        with mock.patch.object(bb, "_post", side_effect=self._post_factory(calls)):
            apply_fields("k", {"10": {"state": "In Review"}}, self.by_number)
        writes = [v for q, v in calls if "issueUpdate" in q]
        self.assertEqual(writes[0]["input"], {"stateId": self.STATE_ID})

    def test_the_name_match_is_case_insensitive(self):
        calls = []
        with mock.patch.object(bb, "_post", side_effect=self._post_factory(calls)):
            apply_fields("k", {"10": {"state": "in review"}}, self.by_number)
        writes = [v for q, v in calls if "issueUpdate" in q]
        self.assertEqual(writes[0]["input"], {"stateId": self.STATE_ID})

    def test_a_uuid_state_passes_through_without_a_lookup(self):
        calls = []
        with mock.patch.object(bb, "_post", side_effect=self._post_factory(calls)):
            apply_fields("k", {"10": {"state": self.STATE_ID}}, self.by_number)
        self.assertFalse([q for q, _ in calls if "TeamStates" in q])

    def test_an_unknown_state_name_names_the_available_states(self):
        calls = []
        with mock.patch.object(bb, "_post", side_effect=self._post_factory(calls)):
            with self.assertRaises(BoardBatchError) as caught:
                apply_fields("k", {"10": {"state": "Shipped"}}, self.by_number)
        self.assertIn("In Review", str(caught.exception))

    def test_a_dry_run_resolves_field_values_rather_than_reporting_a_false_green(self):
        # The regression this guards: --dry-run resolved issue numbers only, so
        # a bad state name passed the check and then failed on the real run.
        calls = []
        with mock.patch.object(bb, "_post", side_effect=self._post_factory(calls)):
            with self.assertRaises(BoardBatchError):
                apply_fields(
                    "k", {"10": {"state": "Shipped"}}, self.by_number, dry_run=True
                )
        self.assertFalse([q for q, _ in calls if "issueUpdate" in q])

    def test_the_states_lookup_is_read_once_per_team(self):
        calls = []
        issue11 = _issue(11)
        issue11["team"] = {"id": "team-1"}
        by_number = index_by_number([self.by_number[10], issue11])
        with mock.patch.object(bb, "_post", side_effect=self._post_factory(calls)):
            apply_fields(
                "k",
                {"10": {"state": "In Review"}, "11": {"state": "Done"}},
                by_number,
            )
        self.assertEqual(len([q for q, _ in calls if "TeamStates" in q]), 1)

    def test_a_SECOND_team_gets_its_own_lookup(self):
        # With both issues forced onto one team, a cache keyed on nothing at all
        # passes identically — so the "per team" in the name above was untested.
        # A globally-keyed cache would write issue 11 a stateId belonging to
        # team-1, which is the unnamed Argument Validation Error this whole
        # class exists to prevent.
        calls = []
        issue11 = _issue(11)
        issue11["team"] = {"id": "team-2"}
        by_number = index_by_number([self.by_number[10], issue11])
        with mock.patch.object(bb, "_post", side_effect=self._post_factory(calls)):
            apply_fields(
                "k",
                {"10": {"state": "In Review"}, "11": {"state": "In Review"}},
                by_number,
            )
        team_queries = [v for q, v in calls if "TeamStates" in q]
        self.assertEqual(len(team_queries), 2)
        self.assertEqual(
            sorted(v["teamId"] for v in team_queries), ["team-1", "team-2"]
        )

    def test_a_parent_issue_number_resolves_through_the_existing_lookup(self):
        calls = []
        with mock.patch.object(bb, "_post", side_effect=self._post_factory(calls)):
            apply_fields("k", {"10": {"parent": "ENG-11"}}, self.by_number)
        writes = [v for q, v in calls if "issueUpdate" in q]
        self.assertEqual(writes[0]["input"], {"parentId": "uuid-11"})

    def test_a_milestone_name_is_refused_with_the_reason(self):
        # No cheap lookup exists for these, so the next best thing is failing
        # with a message that names the problem instead of an opaque API error.
        with self.assertRaises(BoardBatchError) as caught:
            build_update_input({"milestone": "Session pending"})
        self.assertIn("name rather than an id", str(caught.exception))

    def test_an_opaque_id_without_whitespace_still_passes_through(self):
        # The guard keys on whitespace precisely so it never second-guesses an
        # id it cannot validate.
        self.assertEqual(
            build_update_input({"milestone": "abc123"}),
            {"projectMilestoneId": "abc123"},
        )

    def test_clearing_a_milestone_with_null_still_works(self):
        # This is how a parked finding is un-parked; it must survive the guard.
        self.assertEqual(
            build_update_input({"milestone": None}), {"projectMilestoneId": None}
        )


class InlineFormTests(unittest.TestCase):
    """One write as flags, beside the file form: the inline payload must be
    exactly what the file would have carried, so both meet one validation."""

    def _run(self, argv, *, target="apply_fields"):
        env = {"DROPSET_LINEAR_API_KEY": "k"}
        with (
            mock.patch.object(bb, "env_var", side_effect=lambda n: env[n]),
            mock.patch.object(bb, "load_json_file") as loaded,
            mock.patch.object(
                bb, "fetch_issues_by_number", return_value=[_issue(1), _issue(2)]
            ),
            mock.patch.object(bb, target) as applied,
        ):
            self.assertEqual(bb.run(["prog", *argv]), 0)
        loaded.assert_not_called()
        return applied.call_args.args[1]

    def test_priorities_inline_widens_like_the_file(self):
        self.assertEqual(
            self._run(["priorities", "--id", "ENG-1", "--priority", "2"]),
            {"ENG-1": {"priority": 2}},
        )
        self.assertEqual(
            self._run(["priorities", "--id", "ENG-1", "--priority", "urgent"]),
            {"ENG-1": {"priority": "urgent"}},
        )

    def test_fields_inline_decodes_json_and_keeps_strings(self):
        got = self._run(
            [
                "fields",
                "--id",
                "ENG-1",
                "--set",
                "milestone=null",
                "--set",
                "state=In Review",
            ]
        )
        self.assertEqual(got, {"ENG-1": {"milestone": None, "state": "In Review"}})

    def test_edges_inline_is_a_one_pair_list(self):
        got = self._run(
            ["edges", "--blocker", "ENG-1", "--blocked", "ENG-2"], target="place_edges"
        )
        self.assertEqual(got, [{"blocker": "ENG-1", "blocked": "ENG-2"}])

    def _edges(self, argv):
        env = {"DROPSET_LINEAR_API_KEY": "k"}
        with (
            mock.patch.object(bb, "env_var", side_effect=lambda n: env[n]),
            mock.patch.object(
                bb, "fetch_issues_by_number", return_value=[_issue(1), _issue(2)]
            ),
            mock.patch.object(bb, "place_edges") as placed,
        ):
            rc = bb.run(["prog", "edges", *argv])
        return rc, placed

    def test_related_passes_its_relation_type_and_dry_run(self):
        rc, placed = self._edges(
            ["--blocker", "ENG-1", "--blocked", "ENG-2", "--related", "--dry-run"]
        )
        self.assertEqual(rc, 0)
        self.assertEqual(placed.call_args.kwargs["relation_type"], "related")
        self.assertTrue(placed.call_args.kwargs["dry_run"])

    def test_without_related_the_type_stays_blocks(self):
        _, placed = self._edges(["--blocker", "ENG-1", "--blocked", "ENG-2"])
        self.assertEqual(placed.call_args.kwargs["relation_type"], "blocks")

    def test_related_refuses_the_set_form(self):
        with self.assertRaises(BoardBatchError):
            self._edges(["--blocker", "ENG-1,ENG-2", "--blocked", "ENG-3", "--related"])

    def test_the_file_and_inline_forms_are_exclusive(self):
        for argv in (
            ["priorities", "--updates", "u.json", "--id", "ENG-1"],
            ["edges", "--pairs", "p.json", "--blocker", "ENG-1"],
            ["fields"],
        ):
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                bb._parse_args(["prog", *argv])

    def test_an_incomplete_or_stray_inline_flag_is_refused(self):
        env = {"DROPSET_LINEAR_API_KEY": "k"}
        cases = (
            (["priorities", "--id", "ENG-1"], "needs --priority"),
            (["fields", "--id", "ENG-1"], "needs at least one --set"),
            (["fields", "--id", "ENG-1", "--set", "nonsense"], "FIELD=VALUE"),
            (["edges", "--blocker", "ENG-1"], "needs --blocked"),
            # The file loader is stubbed with a valid payload, so only the
            # stray-flag guard can be what refuses these three.
            (["edges", "--pairs", "p.json", "--blocked", "ENG-2"], "inline form"),
            (["priorities", "--updates", "u.json", "--priority", "2"], "inline form"),
            (["fields", "--updates", "u.json", "--set", "state=Todo"], "inline form"),
        )
        for argv, message in cases:
            with (
                self.subTest(argv=argv),
                mock.patch.object(bb, "env_var", side_effect=lambda n: env[n]),
                mock.patch.object(bb, "load_json_file", return_value={"1": 2}),
                mock.patch.object(bb, "_post") as posted,
            ):
                with self.assertRaisesRegex(bb.BoardBatchError, message):
                    bb.run(["prog", *argv])
                posted.assert_not_called()


class FakeSetLinear:
    """Relations in ``self.rels`` as ``[((blocker, blocked), relation id)]``
    uuids — a list, so a pair can be held twice; every issue number resolves,
    and each write lands unless its request number is ``fail_write``.
    ``short_read`` drops the last node from every relations read."""

    def __init__(self, edges=(), fail_write=None, short_read=False):
        self.rels = [(pair, f"rel-{n}") for n, pair in enumerate(edges)]
        self.writes = []
        self.reads = []
        self.fail_write = fail_write
        self.short_read = short_read

    @property
    def edges(self):
        return sorted(pair for pair, _ in self.rels)

    def __call__(self, api_key, query, variables):
        if "issues(filter: $filter" in query:
            wanted = variables["filter"]["number"]["in"]
            return {"issues": {"nodes": [_issue(n) for n in wanted]}}
        if "filter: { id" in query:
            self.reads.append(list(variables["ids"]))
            nodes = [
                {
                    "id": i,
                    "relations": {
                        "pageInfo": {"hasNextPage": False},
                        "nodes": [
                            {"id": rel, "type": "blocks", "relatedIssue": {"id": b}}
                            for (a, b), rel in self.rels
                            if a == i
                        ],
                    },
                }
                for i in variables["ids"]
            ]
            return {"issues": {"nodes": nodes[:-1] if self.short_read else nodes}}
        self.writes.append((query, variables))
        if len(self.writes) == self.fail_write:
            raise BoardBatchError("HTTP 500")
        result = {}
        for n in range(len(variables)):
            value = variables[f"i{n}"]
            if "issueRelationDelete" in query:
                self.rels = [(p, rel) for p, rel in self.rels if rel != value]
            else:
                pair = (value["issueId"], value["relatedIssueId"])
                self.rels.append((pair, f"rel-new-{len(self.rels)}"))
            result[f"e{n}"] = {"success": True}
        return result


class EdgeSetTests(unittest.TestCase):
    """The set form: every ``--blocker`` blocks every ``--blocked``, placed in
    chunks with what already exists skipped, reported in one line."""

    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def _run(self, fake, *argv):
        out = []
        with (
            mock.patch.object(bb, "_post", side_effect=fake),
            mock.patch("builtins.print", side_effect=out.append),
        ):
            self.assertEqual(run(["board_batch.py", "edges", *argv]), 0)
        return out

    def test_one_blocker_over_many_blocked(self):
        fake = FakeSetLinear()
        out = self._run(fake, "--blocker", "ENG-1", "--blocked", "ENG-2,ENG-3,ENG-4")
        self.assertEqual(
            sorted(fake.edges), [("uuid-1", f"uuid-{n}") for n in (2, 3, 4)]
        )
        self.assertEqual(
            out, ["EDGES ENG-1 x ENG-2 ENG-3 ENG-4: placed 3, skipped 0 existing"]
        )

    def test_a_set_times_a_set_mixes_repeats_and_commas_in_chunks(self):
        fake = FakeSetLinear()
        with mock.patch.object(bb, "INHERIT_CHUNK", 4):
            out = self._run(
                fake,
                "--blocker", "ENG-1,ENG-2",
                "--blocker", "ENG-3",
                "--blocked", "ENG-4",
                "--blocked", "ENG-5, ENG-4",
            )  # fmt: skip
        want = [(f"uuid-{a}", f"uuid-{b}") for a in (1, 2, 3) for b in (4, 5)]
        self.assertEqual(sorted(fake.edges), want)
        self.assertEqual([len(v) for _, v in fake.writes], [4, 2])
        self.assertIn("placed 6, skipped 0 existing", out[0])

    def test_existing_edges_are_skipped_and_a_rerun_places_nothing(self):
        fake = FakeSetLinear(edges=[("uuid-1", "uuid-3")])
        out = self._run(fake, "--blocker", "ENG-1,ENG-2", "--blocked", "ENG-3")
        self.assertIn("placed 1, skipped 1 existing", out[0])
        out = self._run(fake, "--blocker", "ENG-1,ENG-2", "--blocked", "ENG-3")
        self.assertIn("placed 0, skipped 2 existing", out[0])
        self.assertEqual(len(fake.writes), 1)

    def test_remove_deletes_present_edges_and_skips_absent_ones(self):
        fake = FakeSetLinear(edges=[("uuid-1", "uuid-3"), ("uuid-2", "uuid-4")])
        out = self._run(
            fake, "--blocker", "ENG-1,ENG-2", "--blocked", "ENG-3,ENG-4", "--remove"
        )
        self.assertEqual(fake.edges, [])
        self.assertIn("issueRelationDelete(id: $i0)", fake.writes[0][0])
        self.assertEqual(sorted(fake.writes[0][1].values()), ["rel-0", "rel-1"])
        self.assertIn("removed 2, skipped 2 absent", out[0])

    def test_dry_run_reads_but_writes_nothing(self):
        fake = FakeSetLinear(edges=[("uuid-1", "uuid-3")])
        out = self._run(
            fake, "--blocker", "ENG-1", "--blocked", "ENG-3,ENG-4", "--dry-run"
        )
        self.assertEqual(fake.writes, [])
        self.assertIn("would place 1, skipped 1 existing", out[0])

    def test_an_issue_in_both_sets_or_an_empty_item_is_refused_unwritten(self):
        for argv, message in (
            (["--blocker", "ENG-1,ENG-2", "--blocked", "ENG-2,ENG-3"], "ENG-2 in both"),
            (["--blocker", "ENG-1,,ENG-2", "--blocked", "ENG-3"], "empty item"),
        ):
            fake = FakeSetLinear()
            with (
                self.subTest(argv=argv),
                self.assertRaisesRegex(BoardBatchError, message),
            ):
                self._run(fake, *argv)
            self.assertEqual(fake.writes, [])

    def test_a_bare_number_and_its_prefixed_form_are_one_issue(self):
        """`2` and `ENG-2` resolve to one issue, so the pair is written once."""
        fake = FakeSetLinear()
        out = self._run(fake, "--blocker", "1,ENG-1", "--blocked", "2,ENG-2,ENG-3")
        self.assertEqual(fake.edges, [("uuid-1", "uuid-2"), ("uuid-1", "uuid-3")])
        self.assertEqual(
            out, ["EDGES ENG-1 x ENG-2 ENG-3: placed 2, skipped 0 existing"]
        )

    def test_remove_deletes_every_copy_of_a_pair_linear_holds_twice(self):
        fake = FakeSetLinear(edges=[("uuid-1", "uuid-3"), ("uuid-1", "uuid-3")])
        argv = ("--blocker", "ENG-1", "--blocked", "ENG-3,ENG-4", "--remove")
        rehearsal = self._run(fake, *argv, "--dry-run")
        self.assertIn("would remove 1, skipped 1 absent", rehearsal[0])
        out = self._run(fake, *argv)
        self.assertEqual(fake.edges, [])
        self.assertIn("removed 1 (2 relations), skipped 1 absent", out[0])

    def test_blockers_are_read_in_chunks_and_a_short_read_is_refused(self):
        fake = FakeSetLinear()
        with mock.patch.object(bb, "INHERIT_READ_CHUNK", 2):
            self._run(fake, "--blocker", "ENG-1,ENG-2,ENG-3", "--blocked", "ENG-4")
        self.assertEqual(fake.reads, [["uuid-1", "uuid-2"], ["uuid-3"]])
        fake = FakeSetLinear(short_read=True)
        with self.assertRaisesRegex(BoardBatchError, "partial read"):
            self._run(fake, "--blocker", "ENG-1,ENG-2", "--blocked", "ENG-4")
        self.assertEqual(fake.writes, [])

    def test_a_failed_chunk_reports_what_landed_and_a_rerun_resumes(self):
        fake = FakeSetLinear(fail_write=2)
        with (
            mock.patch.object(bb, "INHERIT_CHUNK", 2),
            self.assertRaisesRegex(BoardBatchError, "at least 2 of 4 placed"),
        ):
            self._run(fake, "--blocker", "ENG-1,ENG-2", "--blocked", "ENG-3,ENG-4")
        fake.fail_write = None
        out = self._run(fake, "--blocker", "ENG-1,ENG-2", "--blocked", "ENG-3,ENG-4")
        self.assertIn("placed 2, skipped 2 existing", out[0])
        self.assertEqual(len(fake.edges), 4)


class FakeInheritLinear:
    """A governing issue ENG-1 with open children ENG-2 and ENG-3, a canceled
    child ENG-8, and outgoing ``blocks`` edges onto open ENG-5 and ENG-6 and
    done ENG-7. Edges live in ``self.edges`` as ``(blocker, blocked)`` uuids,
    so a placed edge is visible to the next run's read."""

    STATES = {7: "completed", 8: "canceled"}

    def __init__(self, fail_chunk=None, refuse=None):
        self.edges = {("uuid-1", f"uuid-{n}") for n in (5, 6, 7)}
        self.children = [2, 3, 8]
        self.writes = []
        self.queries = []
        self.child_reads = []
        self.fail_chunk = fail_chunk
        # (blocker, blocked) uuid pairs whose alias reports success: false.
        self.refuse = refuse or set()

    def _node(self, n):
        return {
            "id": f"uuid-{n}",
            "identifier": f"ENG-{n}",
            "state": {"type": self.STATES.get(n, "backlog")},
        }

    def _relations(self, uuid):
        nodes = [
            {"type": "blocks", "relatedIssue": self._node(int(b.split("-")[1]))}
            for a, b in sorted(self.edges)
            if a == uuid
        ]
        return {"pageInfo": {"hasNextPage": False}, "nodes": nodes}

    def __call__(self, api_key, query, variables):
        self.queries.append(query)
        if "issues(filter: $filter" in query:
            wanted = variables["filter"]["number"]["in"]
            return {"issues": {"nodes": [_issue(n) for n in wanted]}}
        if "children(first" in query:
            return {
                "issue": {
                    "id": "uuid-1",
                    "identifier": "ENG-1",
                    "relations": self._relations("uuid-1"),
                    "children": {
                        "pageInfo": {"hasNextPage": False},
                        "nodes": [self._node(n) for n in self.children],
                    },
                }
            }
        if "filter: { id" in query:
            self.child_reads.append(list(variables["ids"]))
            return {
                "issues": {
                    "nodes": [
                        {"id": i, "relations": self._relations(i)}
                        for i in variables["ids"]
                    ]
                }
            }
        self.writes.append(variables)
        if self.fail_chunk is not None and len(self.writes) == self.fail_chunk:
            raise BoardBatchError("HTTP 500")
        result = {}
        for n in range(len(variables)):
            edge = variables[f"i{n}"]
            pair = (edge["issueId"], edge["relatedIssueId"])
            ok = pair not in self.refuse
            if ok:
                self.edges.add(pair)
            result[f"e{n}"] = {"success": ok}
        return result

    def placed(self):
        return sorted(
            (e["issueId"], e["relatedIssueId"]) for w in self.writes for e in w.values()
        )


class InheritTests(unittest.TestCase):
    """``inherit``: the parent blocks its children, the children inherit the
    parent's open blocked set, and the operator's strikes remove exactly what
    they name."""

    ALL = [
        ("uuid-1", "uuid-2"),
        ("uuid-1", "uuid-3"),
        ("uuid-2", "uuid-5"),
        ("uuid-2", "uuid-6"),
        ("uuid-3", "uuid-5"),
        ("uuid-3", "uuid-6"),
    ]

    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def _run(self, fake, *argv):
        out = []
        with (
            mock.patch.object(bb, "_post", side_effect=fake),
            mock.patch("builtins.print", side_effect=out.append),
        ):
            rc = run(["board_batch.py", "inherit", "--from", "ENG-1", *argv])
        self.assertEqual(rc, 0)
        return out

    def test_preview_prints_the_open_blocked_set_and_writes_nothing(self):
        fake = FakeInheritLinear()
        out = self._run(fake)
        self.assertEqual(
            out,
            [
                "INHERIT ENG-1 blocks 2 open issue(s): ENG-5 ENG-6 (1 closed, "
                "ignored); existing open child(ren) also covered: ENG-2 ENG-3"
            ],
        )
        self.assertEqual(fake.writes, [])

    def test_preview_drops_children_the_parent_already_blocks(self):
        """An earlier round's child is named only while it lacks the parent
        edge — the case where a placement would silently re-place a strike."""
        fake = FakeInheritLinear()
        fake.edges |= {("uuid-1", "uuid-2"), ("uuid-2", "uuid-5"), ("uuid-2", "uuid-6")}
        out = self._run(fake)
        self.assertTrue(out[0].endswith("also covered: ENG-3"), out[0])

    def test_preview_names_a_child_whose_earlier_target_strike_would_be_undone(self):
        fake = FakeInheritLinear()
        self._run(fake, "--parent-children", "--strike-target", "ENG-6")
        out = self._run(fake)
        self.assertTrue(out[0].endswith("also covered: ENG-2 ENG-3"), out[0])
        fake.edges |= {("uuid-2", "uuid-6"), ("uuid-3", "uuid-6")}
        self.assertNotIn("also covered", self._run(fake)[0])

    def test_placement_places_both_edge_kinds_in_one_summary_line(self):
        fake = FakeInheritLinear()
        out = self._run(fake, "--parent-children")
        self.assertEqual(fake.placed(), self.ALL)
        self.assertEqual(len(out), 1)
        self.assertIn("placed 6, skipped 0 existing, struck 0", out[0])

    def test_closed_targets_and_closed_children_carry_no_edge(self):
        fake = FakeInheritLinear()
        self._run(fake, "--parent-children")
        touched = {u for pair in fake.placed() for u in pair}
        self.assertNotIn("uuid-7", touched)
        self.assertNotIn("uuid-8", touched)

    def test_a_second_run_skips_existing_edges_and_reports_them(self):
        fake = FakeInheritLinear()
        self._run(fake, "--parent-children")
        fake.writes.clear()
        out = self._run(fake, "--parent-children")
        self.assertEqual(fake.writes, [])
        self.assertIn("placed 0, skipped 6 existing", out[0])

    def test_a_child_never_inherits_an_edge_onto_its_sibling(self):
        """After rule 1 the parent blocks its children too; those are not
        part of the inherited set."""
        fake = FakeInheritLinear()
        self._run(fake, "--parent-children")
        out = self._run(fake)
        self.assertIn("blocks 2 open issue(s): ENG-5 ENG-6", out[0])

    def test_each_strike_removes_exactly_what_it_names(self):
        cases = {
            ("--strike-child", "ENG-2"): {
                ("uuid-1", "uuid-2"),
                ("uuid-2", "uuid-5"),
                ("uuid-2", "uuid-6"),
            },
            ("--strike-target", "6"): {("uuid-2", "uuid-6"), ("uuid-3", "uuid-6")},
            ("--strike-pair", "ENG-3", "ENG-5"): {("uuid-3", "uuid-5")},
            ("--strike-pair", "ENG-1", "ENG-2"): {("uuid-1", "uuid-2")},
            ("--no-parent-edges",): {("uuid-1", "uuid-2"), ("uuid-1", "uuid-3")},
        }
        for flags, dropped in cases.items():
            with self.subTest(flags=flags):
                fake = FakeInheritLinear()
                out = self._run(fake, "--parent-children", *flags)
                self.assertEqual(fake.placed(), sorted(set(self.ALL) - dropped))
                self.assertIn(f"struck {len(dropped)}", out[0])

    def test_a_strike_naming_nothing_is_refused_before_any_write(self):
        for flags in (
            ("--strike-child", "ENG-5"),
            ("--strike-target", "ENG-2"),
            ("--strike-pair", "ENG-2", "ENG-3"),
            ("--strike-child", "FIN-2"),
        ):
            with self.subTest(flags=flags):
                fake = FakeInheritLinear()
                with self.assertRaisesRegex(BoardBatchError, "names no"):
                    self._run(fake, "--parent-children", *flags)
                self.assertEqual(fake.writes, [])

    def test_a_strike_beside_the_preview_is_refused(self):
        with self.assertRaisesRegex(BoardBatchError, "--parent-children"):
            self._run(FakeInheritLinear(), "--strike-child", "ENG-2")

    def test_dry_run_prints_the_summary_and_writes_nothing(self):
        fake = FakeInheritLinear()
        out = self._run(fake, "--parent-children", "--dry-run")
        self.assertEqual(fake.writes, [])
        self.assertIn("would place 6, skipped 0 existing", out[0])

    def test_writes_are_chunked(self):
        fake = FakeInheritLinear()
        with mock.patch.object(bb, "INHERIT_CHUNK", 4):
            self._run(fake, "--parent-children")
        self.assertEqual([len(w) for w in fake.writes], [4, 2])
        self.assertEqual(fake.placed(), self.ALL)

    def test_a_partial_failure_is_recovered_by_re_running(self):
        fake = FakeInheritLinear(fail_chunk=2)
        with mock.patch.object(bb, "INHERIT_CHUNK", 4):
            with self.assertRaisesRegex(BoardBatchError, "at least 4 of 6"):
                self._run(fake, "--parent-children")
            fake.fail_chunk = None
            out = self._run(fake, "--parent-children")
        self.assertIn("placed 2, skipped 4 existing", out[0])
        self.assertTrue(set(self.ALL) <= fake.edges)

    def test_a_refused_alias_names_the_pair_and_the_strike_way_out(self):
        fake = FakeInheritLinear(refuse={("uuid-3", "uuid-6")})
        with self.assertRaisesRegex(BoardBatchError, "ENG-3 blocks ENG-6") as ctx:
            self._run(fake, "--parent-children")
        self.assertIn("--strike-pair", str(ctx.exception))
        fake.refuse.clear()
        out = self._run(fake, "--parent-children", "--strike-pair", "ENG-3", "ENG-6")
        self.assertIn("placed 0, skipped 5 existing, struck 1", out[0])

    def test_the_parent_own_edges_are_untouched(self):
        """Only creates are sent: no delete mutation reaches Linear."""
        fake = FakeInheritLinear()
        self._run(fake, "--parent-children")
        self.assertTrue(any("issueRelationCreate" in q for q in fake.queries))
        self.assertFalse(any("issueRelationDelete" in q for q in fake.queries))
        self.assertFalse(any("issueUpdate" in q for q in fake.queries))

    def test_the_children_relations_read_is_chunked(self):
        fake = FakeInheritLinear()
        with mock.patch.object(bb, "INHERIT_READ_CHUNK", 1):
            self._run(fake, "--parent-children")
        self.assertEqual(fake.child_reads, [["uuid-2"], ["uuid-3"]])

    def test_a_child_missing_from_the_relations_read_is_refused(self):
        fake = FakeInheritLinear()
        real = fake.__call__

        def dropping(api_key, query, variables):
            data = real(api_key, query, variables)
            if "filter: { id" in query:
                data["issues"]["nodes"] = data["issues"]["nodes"][:1]
            return data

        with self.assertRaisesRegex(BoardBatchError, "partial read"):
            self._run(dropping, "--parent-children")
        self.assertEqual(fake.writes, [])

    def test_the_summary_names_the_inherited_targets(self):
        out = self._run(FakeInheritLinear(), "--parent-children", "--dry-run")
        self.assertIn("inherited targets: ENG-5 ENG-6", out[0])

    def test_a_truncated_read_is_refused(self):
        fake = FakeInheritLinear()
        real = fake.__call__

        def truncated(api_key, query, variables):
            data = real(api_key, query, variables)
            if "children(first" in query:
                data["issue"]["children"]["pageInfo"]["hasNextPage"] = True
            return data

        with self.assertRaisesRegex(BoardBatchError, "partial"):
            self._run(truncated, "--parent-children")
        self.assertEqual(fake.writes, [])


class InputShapeExampleTests(unittest.TestCase):
    """Each file shape's worked example is in the subcommand's ``--help`` and
    its refusal, and is itself a payload the validation accepts."""

    def _help(self, cmd: str) -> str:
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit):
            bb._parse_args(["prog", cmd, "--help"])
        return out.getvalue()

    def test_help_shows_each_file_example(self):
        for cmd, example in (
            ("fields", bb.FIELDS_FILE_EXAMPLE),
            ("priorities", bb.PRIORITIES_FILE_EXAMPLE),
            ("edges", bb.EDGES_FILE_EXAMPLE),
        ):
            with self.subTest(cmd=cmd):
                self.assertIn(example, self._help(cmd))
        self.assertIn("--retoken is passed", self._help("fields"))

    def test_fields_example_passes_validation(self):
        updates = json.loads(bb.FIELDS_FILE_EXAMPLE)
        reasons = 0
        for ref, fields in updates.items():
            bb._as_ref(ref)
            rest, reason = bb.split_reason(fields, {"identifier": ref})
            reasons += reason is not None
            self.assertTrue(bb.build_update_input(rest))
        self.assertEqual(reasons, 1)

    def test_priorities_and_edges_examples_are_well_formed(self):
        widened = bb._normalize_priority_updates(json.loads(bb.PRIORITIES_FILE_EXAMPLE))
        for fields in widened.values():
            bb.build_update_input(fields)
        pairs = json.loads(bb.EDGES_FILE_EXAMPLE)
        self.assertEqual(sorted(pairs[0]), ["blocked", "blocker"])

    def _refusal(self, cmd: str, flag: str, payload: object) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "in.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            env = {"DROPSET_LINEAR_API_KEY": "k"}
            with mock.patch.dict(os.environ, env):
                with self.assertRaises(BoardBatchError) as caught:
                    bb.run(["prog", cmd, flag, str(path)])
        return str(caught.exception)

    def test_a_malformed_file_refusal_carries_the_example(self):
        self.assertIn(bb.FIELDS_FILE_EXAMPLE, self._refusal("fields", "--updates", [1]))
        self.assertIn(
            bb.PRIORITIES_FILE_EXAMPLE,
            self._refusal("priorities", "--updates", [1]),
        )
        self.assertIn(
            bb.EDGES_FILE_EXAMPLE, self._refusal("edges", "--pairs", {"a": 1})
        )

    def test_an_empty_file_shows_its_own_commands_example(self):
        self.assertIn(bb.FIELDS_FILE_EXAMPLE, self._refusal("fields", "--updates", {}))
        refusal = self._refusal("priorities", "--updates", {})
        self.assertIn(bb.PRIORITIES_FILE_EXAMPLE, refusal)
        self.assertNotIn(bb.FIELDS_FILE_EXAMPLE, refusal)

    def test_the_other_shape_refusals_carry_an_example(self):
        with self.assertRaises(BoardBatchError) as caught:
            bb.build_update_input(5)
        self.assertIn(bb.FIELDS_FILE_EXAMPLE, str(caught.exception))
        args = bb._parse_args(["prog", "fields", "--id", "ENG-1"])
        with self.assertRaises(BoardBatchError) as caught:
            bb.inline_updates(args)
        self.assertIn("--set state=Todo --set milestone=null", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
