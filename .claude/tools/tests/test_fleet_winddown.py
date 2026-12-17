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


def pr(
    number,
    state="OPEN",
    mergeable="MERGEABLE",
    merge_state="CLEAN",
    queue=None,
    draft=False,
    checks=None,
    threads=(),
    message="feat: work",
):
    return {
        "number": number,
        "state": state,
        "isDraft": draft,
        "mergeable": mergeable,
        "mergeStateStatus": merge_state,
        "mergeQueueEntry": {"state": queue} if queue else None,
        "reviewThreads": {"nodes": [{"isResolved": r} for r in threads]},
        "commits": {
            "nodes": [
                {
                    "commit": {
                        "message": message,
                        "statusCheckRollup": {"state": checks} if checks else None,
                    }
                }
            ]
        },
    }


SKIP_HEAD = "chore: work\n\n\nskip-checks: true"


# An In Progress PR waiting only on its running checks, its head the trigger
# commit (no skip trailer): the finish-on-green row.
def waiting(**kw):
    return pr(1, **{"merge_state": "BLOCKED", "checks": "PENDING", **kw})


class AwaitingDone(unittest.TestCase):
    ASK = "**Resume brief**: the ask is up.\nOnly the Done question is left"

    def test_a_body_ending_in_the_terminal_brief_is_recognized(self):
        self.assertTrue(fw.on_terminal_brief(f"spec\n\n{self.ASK}\n"))

    def test_a_mid_sentence_mention_is_not_a_brief(self):
        for body in (
            "Only the Done question is left, said the note, then more.",
            f"{self.ASK}\n\nLater, another paragraph.",
            "",
            None,
        ):
            with self.subTest(body):
                self.assertFalse(fw.on_terminal_brief(body))

    def test_an_asking_chore_is_listed_awaiting_done_and_never_messaged(self):
        listed = fw.rows(
            [issue(7, "In Progress"), issue(8, "In Progress")], {"7", "8"}, {}, {"7"}
        )
        groups = {r["tag"]: r["group"] for r in listed}
        self.assertEqual(groups, {"7": fw.AWAITING, "8": fw.PAUSE})
        self.assertNotIn(fw.AWAITING, fw.MESSAGES)
        text = "\n".join(fw.summary(listed, None))
        self.assertIn("awaiting Done (1):", text)

    def test_only_in_progress_chore_titles_are_read(self):
        issues = [
            {**issue(1, "In Progress"), "title": "[Chore/Bedrock] a"},
            {**issue(2, "In Progress"), "title": "[Task/Bedrock] b"},
            {**issue(3, "In Review"), "title": "[Chore/Bedrock] c"},
        ]
        body = {"c1": {"description": f"x\n\n{self.ASK}"}}
        with mock.patch.object(fw.fleet_resume, "_post", return_value=body) as post:
            self.assertEqual(fw.terminal_chores("k", issues), {"1"})
        self.assertNotIn("ENG-2", post.call_args.args[1])
        self.assertNotIn("ENG-3", post.call_args.args[1])


class Split(unittest.TestCase):
    def test_without_a_pr_in_review_finishes_and_everything_else_pauses(self):
        self.assertEqual(fw.split("In Review"), fw.FINISH)
        for state in ("In Progress", "Todo", None):
            self.assertEqual(fw.split(state), fw.PAUSE)

    def test_one_row_per_verdict(self):
        # Tags run against verdict order, so the sort by verdict is what's seen.
        listed = fw.rows(
            [issue(3, "In Review"), issue(2, "In Progress"), issue(1, "In Progress")],
            {"1", "2", "3"},
            {"3": [pr(30)], "2": [waiting()], "1": [pr(10)]},  # 1: no checks ran
        )
        self.assertEqual(
            [(r["tag"], r["group"]) for r in listed],
            [("3", fw.FINISH), ("2", fw.FINISH_ON_GREEN), ("1", fw.PAUSE)],
        )
        text = "\n".join(fw.summary(listed, None))
        self.assertIn("finish-on-green (1):\n  2 [In Progress]", text)

    def test_finish_on_green_needs_every_part_of_the_signal(self):
        cases = (
            ({}, fw.FINISH_ON_GREEN),
            ({"checks": "SUCCESS", "merge_state": "CLEAN"}, fw.FINISH_ON_GREEN),
            ({"threads": (True,)}, fw.FINISH_ON_GREEN),  # a resolved thread
            ({"mergeable": "UNKNOWN"}, fw.PAUSE),  # as on the night
            ({"merge_state": "UNKNOWN"}, fw.PAUSE),
            # The race window: a draft with the trigger head and checks running
            # is terminal-to-be; the draft flag is never read.
            ({"draft": True, "merge_state": "DRAFT"}, fw.FINISH_ON_GREEN),
            ({"draft": True}, fw.FINISH_ON_GREEN),
            ({"draft": True, "checks": "PENDING"}, fw.FINISH_ON_GREEN),
            # A ready PR whose head carries the skip trailer waits on nothing.
            ({"message": SKIP_HEAD}, fw.PAUSE),
            ({"message": SKIP_HEAD, "draft": True}, fw.PAUSE),
            ({"message": ""}, fw.PAUSE),  # an unread head is no trigger
            ({"threads": (True, False)}, fw.PAUSE),  # an open review thread
            ({"checks": "FAILURE"}, fw.PAUSE),
            ({"checks": "EXPECTED"}, fw.PAUSE),  # nothing may be running
            ({"checks": None}, fw.PAUSE),  # skip-trailer head: no run started
            ({"merge_state": "UNSTABLE"}, fw.PAUSE),  # a red non-required check
            ({"mergeable": "CONFLICTING", "merge_state": "DIRTY"}, fw.PAUSE),
            ({"merge_state": "BEHIND"}, fw.PAUSE),  # a rebase owed
        )
        for kw, want in cases:
            with self.subTest(**{k: str(v) for k, v in kw.items()}):
                self.assertEqual(fw.split("In Progress", waiting(**kw)), want)

    def test_finish_on_green_is_for_in_progress_only(self):
        self.assertEqual(fw.split("In Review", waiting()), fw.FINISH)
        self.assertEqual(fw.split("Todo", waiting()), fw.PAUSE)

    def test_an_unread_or_missing_pr_pauses(self):
        self.assertEqual(fw.split("In Progress", None), fw.PAUSE)
        for commits in (None, {"nodes": []}, {"nodes": [None]}):
            bare = {**waiting(), "commits": commits}
            self.assertEqual(fw.split("In Progress", bare), fw.PAUSE)
        row = fw.rows([issue(2, "In Progress")], {"2"}, None)[0]
        self.assertEqual((row["group"], row["draft"]), (fw.PAUSE, "?"))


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

    def test_a_finisher_row_names_its_stage(self):
        issues = [issue(1, "In Review"), issue(2, "In Review"), issue(3, "In Review")]
        prs = {
            "1": [pr(10)],
            "2": [pr(20, queue="QUEUED")],
            "3": [pr(30, state="MERGED")],
        }
        listed = {r["tag"]: r for r in fw.rows(issues, set(), prs)}
        self.assertEqual(
            [listed[t]["stage"] for t in "123"], ["on checks", "queued", "merged"]
        )
        self.assertIn("[In Review queued]", fw.line(listed["2"]))
        # No open PR to place (PR-less by design): no stage is claimed.
        bare = fw.rows([issue(5, "In Review")], set(), {"5": []})[0]
        self.assertIsNone(bare["stage"])
        self.assertIn("[In Review] no tab", fw.line(bare))

    def test_a_linear_outage_leaves_the_listing_by_trigger_head(self):
        # The listing reads the board's state and the PR, never the gate's
        # mark: an In Progress trigger-head draft still lists finish-on-green.
        row = fw.rows([issue(4, "In Progress")], set(), {"4": [waiting(draft=True)]})
        self.assertEqual(row[0]["group"], fw.FINISH_ON_GREEN)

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


class Terminal(unittest.TestCase):
    def test_a_finish_or_finish_on_green_row_with_a_pr_is_terminal(self):
        issues = [
            issue(1, "In Review"),  # on checks
            issue(2, "In Review"),  # merged, its Done ask left
            issue(3, "In Progress"),  # finish-on-green
            issue(4, "In Review"),  # PR-less: an architect at its filing ask
            issue(5, "In Progress"),  # a pauser
        ]
        prs = {
            "1": [pr(10)],
            "2": [pr(20, state="MERGED")],
            "3": [waiting()],
            "4": [],
            "5": [pr(50, mergeable="CONFLICTING")],
        }
        listed = {r["tag"]: r for r in fw.rows(issues, set(), prs)}
        self.assertEqual(
            [listed[t]["terminal"] for t in "12345"],
            [True, True, True, False, False],
        )

    def test_unread_prs_leave_no_row_terminal(self):
        row = fw.rows([issue(1, "In Review")], {"1"}, None)[0]
        self.assertFalse(row["terminal"])

    def test_the_listing_marks_each_terminal_row_and_counts_them(self):
        listed = fw.rows(
            [issue(1, "In Review"), issue(2, "In Review")],
            {"1"},
            {"1": [pr(10, queue="QUEUED")], "2": []},
        )
        text = "\n".join(fw.summary(listed, None))
        self.assertIn("| 1 terminal", text)
        self.assertTrue(fw.line(listed[0]).endswith(" TERMINAL"))
        self.assertNotIn("TERMINAL", fw.line(listed[1]))

    def test_the_convention_defines_the_terminal_session(self):
        root = os.path.join(os.path.dirname(fw.__file__), "..", "..")
        with open(os.path.join(root, fw.WINDDOWN_DOC), encoding="utf-8") as fh:
            doc = fh.read()
        self.assertIn("\n## The terminal session\n", doc)
        self.assertIn("Entering terminal state:", doc)


class Summary(unittest.TestCase):
    def test_the_head_counts_and_every_message_prints(self):
        listed = fw.rows(
            [issue(1, "In Review"), issue(2, "In Progress"), issue(3, "In Progress")],
            {"1", "3"},
            {
                "1": [pr(9, mergeable="CONFLICTING")],
                "2": [],
                "3": [waiting(threads=(False,), draft=True)],
            },
        )
        text = "\n".join(fw.summary(listed, None))
        self.assertIn("3 in flight | 2 tab(s) open | 1 no tab | 1 doomed", text)
        self.assertIn("1 [In Review on checks] tab open |", text)
        self.assertIn("PR #9 CONFLICTING/CLEAN checks none DOOMED", text)
        self.assertIn("checks PENDING draft 1 open thread(s)", text)
        self.assertIn("finish-on-green (0):", text)
        for message in fw.MESSAGES.values():
            self.assertIn(message, text)

    def test_each_message_is_one_line_naming_its_verdict_and_the_doc(self):
        for verdict, message in fw.MESSAGES.items():
            self.assertNotIn("\n", message)
            self.assertLess(len(message), 300)  # paid once per recipient
            self.assertIn(f"verdict {verdict}", message)
            self.assertIn(fw.WINDDOWN_DOC, message)
            self.assertIn(fw.STAND_DOWN_SECTION, message)

    def test_the_finish_on_green_message_is_the_scheduler_line_and_the_bound(self):
        message = fw.FINISH_ON_GREEN_MESSAGE
        for needle in (
            "Local check running; enqueuing on its green, standing down on a red.",
            "send the scheduler",
            f"{fw.CHECKS_WAIT_SECONDS}s at most",
        ):
            self.assertIn(needle, message)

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
            "**Finish on green**",
            f"--timeout {fw.CHECKS_WAIT_SECONDS}",
            "**Pause**",
            "linear",
            "first safe point",
            "Standing down; ready to resume tomorrow.",
            "close_session.py --park",
            "close_session.py --end --issue",
        ):
            self.assertIn(needle, section)

    def test_the_worker_skills_state_the_same_wait_bound(self):
        root = os.path.join(os.path.dirname(fw.__file__), "..", "..")
        for skill in ("init-pr", "review-pr"):
            path = os.path.join(root, ".claude", "skills", skill, "SKILL.md")
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            with self.subTest(skill=skill):
                self.assertIn(f"--timeout {fw.CHECKS_WAIT_SECONDS}", text)


class Cli(unittest.TestCase):
    def test_json_run_reads_once_and_survives_a_failed_pr_read(self):
        env = {"DROPSET_LINEAR_API_KEY": "k"}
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
