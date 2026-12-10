"""Tests for ``fleet_winddown.py``: the split, the columns, the roll-call."""

from __future__ import annotations

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock

import fleet_winddown as fw


def issue(n: int, state: str) -> dict:
    return {"identifier": f"ENG-{n}", "title": f"t{n}", "state": {"name": state}}


def pr(number, state="OPEN", mergeable="MERGEABLE", merge_state="CLEAN", queue=None):
    return {
        "number": number,
        "state": state,
        "mergeable": mergeable,
        "mergeStateStatus": merge_state,
        "mergeQueueEntry": {"state": queue} if queue else None,
    }


class Split(unittest.TestCase):
    def test_in_review_finishes_and_everything_else_pauses(self):
        self.assertEqual(fw.split("In Review"), fw.FINISH)
        for state in ("In Progress", "Todo", None):
            self.assertEqual(fw.split(state), fw.PAUSE)


class Rows(unittest.TestCase):
    def test_columns_and_order(self):
        issues = [
            issue(30, "In Progress"),
            issue(20, "In Review"),
            issue(10, "In Review"),
            {"identifier": "OPS-1", "state": {"name": "In Review"}},
        ]
        prs = {
            "10": [pr(100, queue="QUEUED")],
            "20": [pr(200, mergeable="CONFLICTING", merge_state="DIRTY")],
            "30": [],
        }
        listed = fw.rows(issues, {"10", "20"}, prs)
        self.assertEqual([r["tag"] for r in listed], ["10", "20", "30"])
        first, second, third = listed
        self.assertEqual((first["pr"], first["queue"]), (100, "QUEUED"))
        self.assertFalse(first["doomed"])
        self.assertTrue(second["doomed"])
        self.assertEqual((third["group"], third["live"]), (fw.PAUSE, False))

    def test_doomed_only_for_a_live_finisher_with_an_open_pr(self):
        conflicting = [pr(1, mergeable="CONFLICTING")]
        merged = [pr(1, state="MERGED")]
        cases = (
            ("In Review", True, conflicting, True),
            ("In Review", False, conflicting, False),  # parked: tomorrow's
            ("In Progress", True, conflicting, False),  # a pauser
            ("In Review", True, merged, False),  # only its tail left
            ("In Review", True, [], False),  # PR-less by design
        )
        for state, live, branch, want in cases:
            with self.subTest(state=state, live=live, branch=branch):
                row = fw.rows(
                    [issue(5, state)], {"5"} if live else set(), {"5": branch}
                )
                self.assertEqual(row[0]["doomed"], want)

    def test_unread_prs_mark_the_columns_unknown_and_doom_nothing(self):
        row = fw.rows([issue(5, "In Review")], {"5"}, None)[0]
        self.assertEqual((row["mergeable"], row["merge_state"]), ("?", "?"))
        self.assertFalse(row["doomed"])
        # An unread branch claims neither "no PR" nor "PR merged".
        self.assertIn("| PR ?", fw.line(row))
        self.assertNotIn("no PR", fw.line(row))


class Summary(unittest.TestCase):
    def test_the_head_counts_and_both_messages_print(self):
        listed = fw.rows(
            [issue(1, "In Review"), issue(2, "In Progress")],
            {"1"},
            {"1": [pr(9, mergeable="CONFLICTING")], "2": []},
        )
        text = "\n".join(fw.summary(listed, None))
        self.assertIn("2 in flight | 1 tab(s) open | 1 no tab | 1 doomed", text)
        self.assertIn("1 [In Review] tab open |", text)
        self.assertIn("PR #9 CONFLICTING/CLEAN DOOMED", text)
        self.assertIn(fw.FINISH_MESSAGE, text)
        self.assertIn(fw.PAUSE_MESSAGE, text)

    def test_each_message_is_one_line_naming_its_verdict_and_the_doc(self):
        for verdict, message in (
            (fw.FINISH, fw.FINISH_MESSAGE),
            (fw.PAUSE, fw.PAUSE_MESSAGE),
        ):
            self.assertNotIn("\n", message)
            self.assertLess(len(message), 200)  # paid once per recipient
            self.assertIn(f"verdict {verdict}", message)
            self.assertIn(fw.WINDDOWN_DOC, message)
            self.assertIn(fw.STAND_DOWN_SECTION, message)

    def test_the_named_section_exists_and_carries_the_act(self):
        # The pointer is only as good as its target: the section must exist
        # under that exact heading and carry the rule and the park.
        root = os.path.join(os.path.dirname(fw.__file__), "..", "..")
        with open(os.path.join(root, fw.WINDDOWN_DOC), encoding="utf-8") as fh:
            doc = fh.read()
        heading = f"\n## {fw.STAND_DOWN_SECTION}\n"
        self.assertIn(heading, doc)
        section = doc.split(heading, 1)[1].split("\n## ", 1)[0]
        for needle in (
            "**Finish**",
            "**Pause**",
            "linear",
            "first safe point",
            "Standing down; ready to resume tomorrow.",
            "close_session.py --park",
            "close_session.py --end --issue",
        ):
            self.assertIn(needle, section)


class Cli(unittest.TestCase):
    def test_json_run_reads_once_and_survives_a_failed_pr_read(self):
        env = {"LINEAR_API_KEY": "k", "LINEAR_PROJECT_ID": "p"}
        out = io.StringIO()
        failing = mock.MagicMock(side_effect=fw.fleet_resume.FleetResumeError("down"))
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(
                fw.fleet_resume, "in_flight", return_value=[issue(4, "In Review")]
            ),
            mock.patch.object(fw.fleet_resume, "live_tags", return_value={"4"}),
            mock.patch.object(fw.fleet_resume, "branch_prs", failing),
            redirect_stdout(out),
        ):
            self.assertEqual(fw.run(["fleet_winddown.py", "--json"]), 0)
        payload = json.loads(out.getvalue())
        failing.assert_called_once_with(["4"])
        self.assertIn("PR columns unread", payload["note"])
        self.assertEqual(payload["rows"][0]["group"], fw.FINISH)


if __name__ == "__main__":
    unittest.main()
