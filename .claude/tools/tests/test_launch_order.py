"""Tests for ``launch_order``: the scheduler's launch order off the Next view."""

from __future__ import annotations

import os
import unittest
from unittest import mock

import board_batch as bb
import launch_order as lo


def _row(number, title, priority, created, blocker=None):
    issue = {
        "number": number,
        "identifier": f"ENG-{number}",
        "title": title,
        "priority": priority,
        "createdAt": created,
        "projectMilestone": None,
    }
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


#: An embedded fixture of the Next view, in the order the view returns it.
VIEW = [
    _row(10, "[Task/Bedrock] Product row", 2, "2026-11-01T00:00:00.000Z"),
    _row(3166, "[Task/Bedrock] Claude: Newer urgent", 1, "2026-12-10T00:00:00.000Z"),
    _row(3058, "[Task/Bedrock] Claude: Older urgent", 1, "2026-12-01T00:00:00.000Z"),
    _row(20, "[Chore/Bedrock] A chore", 3, "2026-11-20T00:00:00.000Z"),
    _row(21, "[Operator] Claude: Hand-run item", 1, "2026-11-21T00:00:00.000Z"),
    _row(30, "[Task/Bedrock] Claude: Live urgent", 1, "2026-12-02T00:00:00.000Z"),
    _row(40, "[Task/Bedrock] Blocked product", 3, "2026-11-02T00:00:00.000Z", "ENG-10"),
]


def _plan(**kwargs):
    ordered = bb.dispatch_order(VIEW)
    return lo.plan(ordered, bb.blockers_of, **kwargs)


def _numbers(rows):
    return [r["number"] for r in rows]


class PlanTests(unittest.TestCase):
    def test_urgent_claude_rows_lead_oldest_first(self):
        launch, _ = _plan(live={30})
        # A chore launches like any row: it is not left out.
        self.assertEqual(_numbers(launch), [3058, 3166, 10, 20])

    def test_a_row_freed_by_a_closed_blocker_appears_with_no_other_input(self):
        freed = _row(40, "[Task/Bedrock] Claude: Freed", 1, "2026-12-03T00:00:00.000Z")
        launch, left_out = lo.plan(
            bb.dispatch_order([*VIEW[:3], freed]), bb.blockers_of
        )
        self.assertEqual(_numbers(launch), [3058, 40, 3166, 10])
        self.assertEqual(left_out, [])

    def test_an_operator_named_row_leads(self):
        launch, _ = _plan(live={30}, first=10)
        self.assertEqual(_numbers(launch), [10, 3058, 3166, 20])

    def test_an_operator_named_row_that_cannot_launch_is_left_out(self):
        launch, left_out = _plan(first=21)
        self.assertNotIn(21, _numbers(launch))
        self.assertIn(21, _numbers([row for row, _ in left_out]))

    def test_a_named_row_absent_from_the_view_is_left_out_with_a_reason(self):
        launch, left_out = _plan(live={30}, first=9999)
        self.assertEqual(_numbers(launch), [3058, 3166, 10, 20])
        self.assertIn(
            ("ENG-9999", "named first, but not in the view"),
            [(row["identifier"], why) for row, why in left_out],
        )

    def test_left_out_rows_carry_their_reasons(self):
        _, left_out = _plan(live={30})
        reasons = {row["number"]: why for row, why in left_out}
        self.assertEqual(sorted(reasons), [21, 30, 40])
        self.assertIn("operator", reasons[21])
        self.assertIn("live", reasons[30])
        self.assertIn("blocked by ENG-10", reasons[40])

    def test_a_parked_row_is_left_out_with_its_milestone(self):
        parked = _row(50, "[Task/Bedrock] Parked", 2, "2026-11-03T00:00:00.000Z")
        parked["projectMilestone"] = {"name": "Session pending"}
        _, left_out = lo.plan([parked], bb.blockers_of)
        self.assertEqual(left_out[0][1], "parked (Session pending)")


class FormatTests(unittest.TestCase):
    def test_default_output_caps_at_five_with_a_count_line(self):
        rows = [
            _row(n, "[Task/Bedrock] Row", 2, "2026-12-01T00:00:00.000Z")
            for n in range(1, 9)
        ]
        lines = lo.format_plan(rows, [])
        self.assertEqual(len(lines), 6)
        self.assertEqual(lines[-1], "+ 3 more (--all for the full order)")

    def test_all_prints_the_full_order(self):
        rows = [
            _row(n, "[Task/Bedrock] Row", 2, "2026-12-01T00:00:00.000Z")
            for n in range(1, 9)
        ]
        self.assertEqual(len(lo.format_plan(rows, [], limit=None)), 8)

    def test_an_empty_launch_list_says_so(self):
        self.assertEqual(lo.format_plan([], []), ["nothing to launch"])


class CliTests(unittest.TestCase):
    def test_launch_subcommand_reads_the_view_fresh_and_prints_the_order(self):
        env = mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"})
        env.start()
        self.addCleanup(env.stop)
        with (
            mock.patch.object(bb, "linear_project", return_value="p"),
            mock.patch.object(bb, "fetch_view_issues", return_value=VIEW) as fetch,
            mock.patch("sys.stdout") as out,
        ):
            rc = bb.run(["board_batch.py", "launch", "--live", "30"])
        printed = "".join(c.args[0] for c in out.write.call_args_list if c.args)
        self.assertEqual(rc, 0)
        fetch.assert_called_once_with("k", "Next")
        self.assertTrue(printed.startswith("ENG-3058 |"))
        self.assertIn("left out: ENG-30 - session already live", printed)


if __name__ == "__main__":
    unittest.main()
