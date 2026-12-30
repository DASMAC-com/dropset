#!/usr/bin/env python3
"""Unit tests for ratify_staged.py's discussion paths: the move, the ledger,
the shared fetch, the flagged review item and the close.

Every network call goes through ``board_batch._post``; the fake below answers
it from embedded fixtures, so nothing here touches Linear.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock


import ratify_staged as rs
from ratify_staged import RatifyError, build_ask
from tests.test_ratify_staged import FakeLinear, RunTests, _inbox

#: Embedded fixtures: the day's discussion and its first notes.
TALK = "[Discussion] Monday"
NOTES = "Hold the node deploy.\n\nThe frontend rate limits look low."
STAMP = "2026-12-07T09:00:00+00:00"


class FakeTalk(FakeLinear):
    """``FakeLinear`` that also answers a discussion's body and comment reads,
    the body write, the post, its read-back and the thread writes."""

    def __init__(self, issues, bodies=None, comments=None):
        super().__init__(issues, comments=comments)
        self.bodies = dict(bodies or {})
        self.calls = []
        self.typed = []  # text the operator types right after each post
        self.body_fails = 0
        # Linear stores an issue number as a mention: the body read back
        # differs from the body sent.
        self.rewrite = False

    def _ident(self, uuid):
        return f"ENG-{uuid.removeprefix('uuid-')}"

    def __call__(self, api_key, query, variables):
        if query == rs._DISCUSSION_QUERY:
            ident = variables["id"]
            issue = dict(self.issues[int(ident.split("-")[1])])
            issue["description"] = self.bodies.get(ident, "")
            nodes = list(self.comments.get(ident, []))
            issue["comments"] = {"pageInfo": {"hasNextPage": False}, "nodes": nodes}
            return {"issue": issue}
        if query == rs._BODY_UPDATE and "description" in variables["input"]:
            ident = self._ident(variables["id"])
            if self.body_fails:
                self.body_fails -= 1
                return {"issueUpdate": {"success": False}}
            body = variables["input"]["description"]
            self.bodies[ident] = body.replace("ENG-", "@ENG-") if self.rewrite else body
            self.calls.append(("body", ident, body))
            return {"issueUpdate": {"success": True}}
        if query == rs._REPLY_MUTATION:
            ident = self._ident(variables["issueId"])
            nodes = self.comments.setdefault(ident, [])
            node = {
                "id": f"c-{ident}-{len(nodes)}",
                "body": (
                    variables["body"].replace("ENG-", "@ENG-")
                    if self.rewrite
                    else variables["body"]
                ),
                "parentId": variables["parentId"],
                "resolvedAt": None,
                "createdAt": "2026-12-07T12:00:00+00:00",
                "url": f"https://linear.example/c-{len(nodes)}",
            }
            nodes.append(node)
            self.calls.append(("comment", ident, variables["parentId"]))
            if self.typed:
                self.bodies[ident] += self.typed.pop(0)
            return {"commentCreate": {"success": True, "comment": {"id": node["id"]}}}
        if query == rs._THREAD_QUERY:
            for ident, nodes in self.comments.items():
                for node in nodes:
                    if node["id"] == variables["id"]:
                        number = int(ident.split("-")[1])
                        issue = {
                            "id": f"uuid-{number}",
                            "identifier": ident,
                            "title": self.issues[number]["title"],
                        }
                        return {"comment": {**node, "issue": issue}}
            return {"comment": None}
        if query == rs._RESOLVE_MUTATION:
            self.calls.append(("resolve", variables["id"]))
            return {"commentResolve": {"success": True}}
        return super().__call__(api_key, query, variables)


def _thread(cid, body, resolved=None, created="2026-12-07T10:00:00+00:00"):
    return {
        "id": cid,
        "body": body,
        "parentId": None,
        "resolvedAt": resolved,
        "createdAt": created,
        "url": f"https://linear.example/{cid}",
        "user": {"name": "operator"},
    }


class _Base(unittest.TestCase):
    setUp = RunTests.setUp
    _run = RunTests._run
    #: The day's discussion title; the ``Plain*`` subclasses below re-run
    #: each class under the operator's template title.
    TITLE = TALK

    def talk(self, number=9, title=None, **kwargs):
        return _inbox(number, title=title or self.TITLE, **kwargs)

    def stored(self, ident="ENG-9"):
        return rs.read_json_store(rs.DISCUSSION_STORE).get(ident) or {}

    def _reply(self, fake, cid="t-9", body="Why is the node held?", text="Held."):
        fake.comments.setdefault("ENG-9", []).append(_thread(cid, body))
        pairs = json.dumps([{"thread": cid, "reply": text}])
        return self._run(fake, ["resolve", "--pairs", pairs])

    def _tick(self, fake, ident="ENG-9"):
        argv = ["review", "--pool", "inbox", "--ids", ident, "--read", ident]
        return self._run(fake, argv)

    def write_file(self, text):
        path = Path(tempfile.mkdtemp(dir=self.records)) / "ledger.md"
        path.write_text(text)
        return str(path)


class MoveTests(_Base):
    def test_the_move_posts_confirms_then_clears(self):
        fake = FakeTalk([self.talk()], bodies={"ENG-9": NOTES})
        code, out = self._run(fake, ["discussions", "--begin", "ENG-9"])
        self.assertEqual(code, 0)
        self.assertEqual(
            fake.calls, [("comment", "ENG-9", None), ("body", "ENG-9", "")]
        )
        self.assertEqual(fake.comments["ENG-9"][0]["body"], NOTES)
        self.assertIn("CLEARED ENG-9", out)
        self.assertTrue(self.stored()["moved_at"])

    def test_interrupted_after_the_post_a_re_run_only_clears(self):
        fake = FakeTalk([self.talk()], bodies={"ENG-9": NOTES})
        fake.body_fails = 1
        with self.assertRaisesRegex(RatifyError, "body write failed"):
            self._run(fake, ["discussions", "--begin", "ENG-9"])
        # The text sits in both places, never in neither.
        self.assertEqual(fake.bodies["ENG-9"], NOTES)
        self.assertEqual(len(fake.comments["ENG-9"]), 1)
        code, out = self._run(fake, ["discussions", "--begin", "ENG-9"])
        self.assertEqual(code, 0)
        self.assertEqual(len(fake.comments["ENG-9"]), 1)
        self.assertIn("ALREADY ENG-9", out)
        self.assertEqual(fake.bodies["ENG-9"], "")

    def test_a_body_changed_during_the_move_refuses_the_clear(self):
        fake = FakeTalk([self.talk()], bodies={"ENG-9": NOTES})
        fake.typed = ["\n\nAnd the indexer lag."]
        with self.assertRaisesRegex(RatifyError, "changed during the move"):
            self._run(fake, ["discussions", "--begin", "ENG-9"])
        self.assertTrue(fake.bodies["ENG-9"].startswith(NOTES))
        # The re-run posts the rest alone, then clears.
        code, _ = self._run(fake, ["discussions", "--begin", "ENG-9"])
        self.assertEqual(code, 0)
        bodies = [c["body"] for c in fake.comments["ENG-9"]]
        self.assertEqual(bodies, [NOTES, "And the indexer lag."])
        self.assertEqual(fake.bodies["ENG-9"], "")

    def test_a_read_discussion_is_never_moved_again(self):
        fake = FakeTalk([self.talk()], bodies={"ENG-9": NOTES})
        self._run(fake, ["discussions", "--begin", "ENG-9"])
        with self.assertRaisesRegex(RatifyError, "already read"):
            self._run(fake, ["discussions", "--begin", "ENG-9"])

    def test_a_non_discussion_is_refused(self):
        fake = FakeTalk([_inbox(4)], bodies={"ENG-4": "x"})
        with self.assertRaisesRegex(RatifyError, "not a discussion"):
            self._run(fake, ["discussions", "--begin", "ENG-4"])
        self.assertEqual(fake.calls, [])


class ListingTests(_Base):
    def test_no_discussion_filed_lists_none_and_writes_nothing(self):
        fake = FakeTalk([_inbox(1)])
        code, out = self._run(fake, ["discussions"])
        self.assertEqual(
            (code, out.strip()), (0, "none open — no discussion is in Backlog")
        )
        self.assertEqual((fake.calls, fake.writes), ([], []))

    def test_a_fresh_curator_sees_read_and_unread_by_title(self):
        fake = FakeTalk(
            [self.talk(9), self.talk(10, title="[Discussion] carried from 2026-12-04")],
            bodies={"ENG-9": NOTES, "ENG-10": "Open: the node hold"},
        )
        self._run(fake, ["discussions", "--begin", "ENG-9"])
        code, out = self._run(fake, ["discussions"])
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("READ ENG-9 | moved "))
        self.assertIn("ledger clean", lines[0])
        self.assertTrue(lines[1].startswith("UNREAD ENG-10 | notes waiting"))

    def test_operator_text_after_the_yes_is_flagged_and_kept_by_the_ledger(self):
        fake = FakeTalk([self.talk()], bodies={"ENG-9": NOTES})
        self._run(fake, ["discussions", "--begin", "ENG-9"])
        fake.bodies["ENG-9"] = "One more thing."
        _, out = self._run(fake, ["discussions"])
        self.assertIn("OPERATOR TEXT", out)
        ledger = self.write_file("- Filed ENG-12 (node hold)")
        _, out = self._run(fake, ["ledger", "--id", "ENG-9", "--file", ledger])
        self.assertIn("FLAGGED", out)
        self.assertEqual(
            fake.bodies["ENG-9"], "One more thing.\n\n- Filed ENG-12 (node hold)\n"
        )

    def test_the_ledger_refuses_an_unread_discussion(self):
        fake = FakeTalk([self.talk()], bodies={"ENG-9": NOTES})
        with self.assertRaisesRegex(RatifyError, "not read yet"):
            self._run(fake, ["ledger", "--id", "ENG-9", "--file", self.write_file("x")])

    def test_the_inbox_list_marks_a_discussion(self):
        fake = FakeTalk([_inbox(1), self.talk()])
        _, out = self._run(fake, ["list", "--pool", "inbox"])
        line = next(x for x in out.splitlines() if x.startswith("ENG-9"))
        self.assertIn("[discussion]", line)


class SharedFetchTests(_Base):
    def test_review_returns_a_discussion_thread_beside_the_tasks(self):
        fake = FakeTalk(
            [_inbox(1), self.talk()],
            comments={"ENG-9": [_thread("t-9", "Why is the node held?")]},
        )
        code, out = self._run(
            fake, ["review", "--pool", "inbox", "--ids", "ENG-1,ENG-9"]
        )
        self.assertEqual(code, 0)
        self.assertIn("APPROVED ENG-1", out)
        self.assertIn("DISCUSSION ENG-9 | 1 open thread(s)", out)
        self.assertIn("Why is the node held?", out)
        self.assertTrue(self.stored()["read_at"])
        self.assertEqual(fake.writes, [])

    def test_a_reply_on_a_discussion_is_kept_for_the_next_ask(self):
        fake = FakeTalk(
            [self.talk()], comments={"ENG-9": [_thread("t-9", "Why is the node held?")]}
        )
        pairs = json.dumps([{"thread": "t-9", "reply": "Held until the fix lands."}])
        self._run(fake, ["resolve", "--pairs", pairs])
        self.assertEqual(
            self.stored()["replies"],
            [
                {
                    "id": "c-ENG-9-1",
                    "on": "Why is the node held?",
                    "reply": "Held until the fix lands.",
                }
            ],
        )


class FlaggedItemTests(_Base):
    def _replied(self, fake):
        fake.comments["ENG-9"] = [_thread("t-9", "Why is the node held?")]
        pairs = json.dumps([{"thread": "t-9", "reply": "Held until the fix lands."}])
        self._run(fake, ["resolve", "--pairs", pairs])

    def test_an_ask_after_a_reply_carries_the_flagged_item(self):
        fake = FakeTalk([_inbox(1), self.talk()])
        self._replied(fake)
        _, out = self._run(fake, ["ask", "--pool", "inbox", "--ids", "ENG-1"])
        (question,) = json.loads(out)["calls"][0]["questions"]
        self.assertEqual(question["header"], rs.ASK_HEADER)
        self.assertEqual(
            [o["label"] for o in question["options"]], ["ENG-1", rs.DISCUSSION_HEADER]
        )
        self.assertEqual(
            question["options"][1]["description"],
            "ENG-9 · answered on “Why is the node held?”: Held until the fix lands.",
        )

    def test_the_summary_line_maps_the_label_to_its_id(self):
        fake = FakeTalk([_inbox(1), self.talk()])
        self._replied(fake)
        out_file = str(self.records / "ask.json")
        _, out = self._run(
            fake, ["ask", "--pool", "inbox", "--ids", "ENG-1", "--out", out_file]
        )
        self.assertIn("discussion Discussion = ENG-9", out.splitlines()[0])

    def test_two_discussions_keep_distinct_labels(self):
        fake = FakeTalk([self.talk(), self.talk(12)])
        fake.comments["ENG-9"] = [_thread("t-9", "Why is the node held?")]
        fake.comments["ENG-12"] = [_thread("t-12", "And the SDK?")]
        pairs = json.dumps(
            [
                {"thread": "t-9", "reply": "Held until the fix lands."},
                {"thread": "t-12", "reply": "Next week."},
            ]
        )
        self._run(fake, ["resolve", "--pairs", pairs])
        out_file = str(self.records / "ask.json")
        _, out = self._run(fake, ["ask", "--pool", "inbox", "--out", out_file])
        self.assertIn(
            "discussion Discussion ENG-9 = ENG-9, Discussion ENG-12 = ENG-12",
            out.splitlines()[0],
        )
        with open(out_file, encoding="utf-8") as handle:
            (question,) = json.load(handle)["calls"][0]["questions"]
        options = question["options"][:2]
        self.assertEqual(
            [o["label"] for o in options], ["Discussion ENG-9", "Discussion ENG-12"]
        )
        self.assertEqual([rs.discussion_id(o) for o in options], ["ENG-9", "ENG-12"])

    def test_a_tick_on_it_approves_nothing(self):
        fake = FakeTalk([self.talk()])
        self._replied(fake)
        with self.assertRaisesRegex(RatifyError, "a discussion is never approved"):
            self._run(fake, ["approve", "--pool", "inbox", "--ids", "ENG-9"])
        with self.assertRaisesRegex(RatifyError, "a discussion is never approved"):
            self._run(fake, ["approve", "--pool", "inbox", "--cancel", "ENG-9"])
        self.assertEqual(fake.writes, [])

    def test_an_empty_inbox_asks_the_item_alone(self):
        fake = FakeTalk([self.talk()])
        self._replied(fake)
        _, out = self._run(fake, ["ask", "--pool", "inbox"])
        (question,) = json.loads(out)["calls"][0]["questions"]
        self.assertEqual(question["header"], rs.DISCUSSION_HEADER)
        self.assertEqual(
            [o["label"] for o in question["options"]],
            [rs.DISCUSSION_HEADER, "Not yet"],
        )

    def test_no_reply_since_the_last_ask_carries_no_item(self):
        fake = FakeTalk([_inbox(1), self.talk()])
        _, out = self._run(fake, ["ask", "--pool", "inbox", "--ids", "ENG-1,ENG-9"])
        payload = json.loads(out)
        labels = [
            o["label"] for q in payload["calls"][0]["questions"] for o in q["options"]
        ]
        self.assertNotIn("ENG-9", labels)
        # The discussion id passed as a task is skipped and named.
        self.assertEqual(payload["skipped"], ["ENG-9"])
        with self.assertRaisesRegex(RatifyError, "nothing to ask"):
            self._run(fake, ["ask", "--pool", "inbox"])

    def test_the_mark_rides_the_reply_and_the_tick_clears_the_replies_only(self):
        fake = FakeTalk([_inbox(1), self.talk()])
        self._replied(fake)
        self._run(fake, ["mark", "--ids", "ENG-1"])
        self.assertEqual(
            sorted(w[0] for w in fake.writes if "projectMilestoneId" in w[1]),
            ["uuid-1", "uuid-9"],
        )
        fake.issues[9]["projectMilestone"] = {"name": rs.CURATOR_MILESTONE}
        fake.writes.clear()
        self._run(fake, ["ask", "--pool", "inbox"])
        self._tick(fake)
        self.assertFalse(self.stored().get("replies"))
        # The mark stays until the close, the sweep included.
        self.assertEqual(fake.writes, [])
        self._run(fake, ["unmark", "--all"])
        self.assertEqual(fake.writes, [])

    def test_a_full_checklist_puts_the_item_in_a_second_question(self):
        tasks = [_inbox(n) for n in (1, 2, 3, 4)]
        item = {"label": "ENG-9", "description": "Discussion · answered x"}
        (call,) = build_ask(tasks, discussions=[item])["calls"]
        headers = [q["header"] for q in call["questions"]]
        self.assertEqual(headers, [rs.ASK_HEADER, rs.DISCUSSION_HEADER])
        self.assertEqual(
            [o["label"] for o in call["questions"][1]["options"]], ["ENG-9", "Not yet"]
        )

    def test_a_lone_task_s_filler_gives_way_to_the_item(self):
        item = {"label": "ENG-9", "description": "Discussion · answered x"}
        (call,) = build_ask([_inbox(1)], discussions=[item])["calls"]
        (question,) = call["questions"]
        self.assertEqual([o["label"] for o in question["options"]], ["ENG-1", "ENG-9"])


class GuardTests(_Base):
    def test_retoken_and_a_merge_proposal_refuse_a_discussion(self):
        fake = FakeTalk([_inbox(1), self.talk()])
        with self.assertRaisesRegex(RatifyError, "ENG-9 is a discussion"):
            self._run(fake, ["retoken", "--ids", "ENG-9", "--verb", "chore"])
        merge = json.dumps([{"merge": ["ENG-1", "ENG-9"], "reason": "same"}])
        with self.assertRaisesRegex(RatifyError, "kills or merges a discussion"):
            self._run(
                fake, ["ask", "--pool", "inbox", "--ids", "ENG-1", "--proposals", merge]
            )
        self.assertEqual(fake.writes, [])


class CloseTests(_Base):
    def _read_talk(self, fake, ident="ENG-9"):
        self._run(fake, ["discussions", "--begin", ident])

    def _close(self, fake, ident="ENG-9", topics="node hold, frontend rate limits"):
        argv = ["close-discussion", "--id", ident, "--topics", topics]
        argv += [
            "--ledger-file",
            self.write_file("- Closed the day"),
            "--date",
            "2026-12-07",
        ]
        return self._run(fake, argv)

    def test_the_close_appends_renames_and_moves_done(self):
        fake = FakeTalk([self.talk()], bodies={"ENG-9": NOTES})
        self._read_talk(fake)
        fake.comments["ENG-9"].append(_thread("t-2", "Still open: the indexer"))
        code, out = self._close(fake)
        self.assertEqual(code, 0)
        self.assertEqual(fake.bodies["ENG-9"], "- Closed the day\n")
        # The move stamped the mark; the close is the write that clears it.
        mark, write = fake.writes
        self.assertEqual(mark, ("uuid-9", {"projectMilestoneId": "m-Curator"}))
        self.assertEqual(
            write[1]["title"],
            "[Discussion] 2026-12-07: node hold, frontend rate limits",
        )
        self.assertEqual(write[1]["stateId"], "s-Done")
        self.assertIsNone(write[1]["projectMilestoneId"])
        # Both the moved notes and the later comment are open: the carry's links.
        self.assertEqual(out.count("OPEN ENG-9 thread"), 2)
        self.assertIn("https://linear.example/t-2", out)
        self.assertEqual(self.stored(), {})

    def test_two_discussions_the_same_day_both_close(self):
        fake = FakeTalk(
            [self.talk(9), self.talk(10, title="[Discussion] afternoon")],
            bodies={"ENG-9": NOTES, "ENG-10": "Later notes"},
        )
        for ident in ("ENG-9", "ENG-10"):
            self._read_talk(fake, ident)
            self._close(fake, ident, topics="")
        titles = [w[1]["title"] for w in fake.writes if "title" in w[1]]
        self.assertEqual(titles, ["[Discussion] 2026-12-07: nothing raised"] * 2)

    def test_a_plain_discussion_title_closes_to_the_dated_rename(self):
        fake = FakeTalk([self.talk(title="Discussion")], bodies={"ENG-9": NOTES})
        self._read_talk(fake)
        self._close(fake, topics="node hold")
        self.assertEqual(
            fake.writes[-1][1]["title"], "[Discussion] 2026-12-07: node hold"
        )

    def test_the_close_refuses_a_non_discussion_and_an_unread_one(self):
        fake = FakeTalk([_inbox(4), self.talk()], bodies={"ENG-9": NOTES})
        with self.assertRaisesRegex(RatifyError, "not a discussion"):
            self._close(fake, "ENG-4")
        with self.assertRaisesRegex(RatifyError, "never read"):
            self._close(fake)
        self.assertEqual(fake.writes, [])


class ReviewFixTests(_Base):
    """The adversarial pass's findings, each pinned."""

    def test_a_mention_rewrite_neither_re_posts_nor_flags_the_ledger(self):
        fake = FakeTalk([self.talk()], bodies={"ENG-9": "Hold ENG-12 for now."})
        fake.rewrite, fake.body_fails = True, 1
        with self.assertRaisesRegex(RatifyError, "body write failed"):
            self._run(fake, ["discussions", "--begin", "ENG-9"])
        self._run(fake, ["discussions", "--begin", "ENG-9"])
        self.assertEqual(len(fake.comments["ENG-9"]), 1)
        ledger = self.write_file("- Filed ENG-13 (node hold)")
        _, out = self._run(fake, ["ledger", "--id", "ENG-9", "--file", ledger])
        self.assertNotIn("FLAGGED", out)
        _, out = self._run(fake, ["discussions"])
        self.assertIn("ledger clean", out)

    def test_two_partial_posts_then_a_failed_clear_post_nothing_twice(self):
        fake = FakeTalk([self.talk()], bodies={"ENG-9": NOTES})
        fake.typed = [" More.", " Still more."]
        for _ in range(2):
            with self.assertRaisesRegex(RatifyError, "changed during the move"):
                self._run(fake, ["discussions", "--begin", "ENG-9"])
        fake.body_fails = 1
        with self.assertRaisesRegex(RatifyError, "body write failed"):
            self._run(fake, ["discussions", "--begin", "ENG-9"])
        self._run(fake, ["discussions", "--begin", "ENG-9"])
        bodies = [c["body"] for c in fake.comments["ENG-9"]]
        self.assertEqual(bodies, [NOTES, "More.", "Still more."])
        self.assertEqual(fake.bodies["ENG-9"], "")

    def test_an_edit_inside_the_posted_part_is_refused_not_re_posted(self):
        fake = FakeTalk([self.talk()], bodies={"ENG-9": NOTES})
        fake.typed = [" More."]
        with self.assertRaises(RatifyError):
            self._run(fake, ["discussions", "--begin", "ENG-9"])
        fake.bodies["ENG-9"] = "Rewritten from the top."
        with self.assertRaisesRegex(RatifyError, "inside the part already posted"):
            self._run(fake, ["discussions", "--begin", "ENG-9"])
        self.assertEqual(len(fake.comments["ENG-9"]), 1)

    def test_a_discussion_parked_under_another_milestone_is_not_moved(self):
        talk = _inbox(9, title=TALK)
        talk["projectMilestone"] = {"name": "Session pending"}
        fake = FakeTalk([talk], bodies={"ENG-9": NOTES})
        with self.assertRaisesRegex(RatifyError, "not an open discussion"):
            self._run(fake, ["discussions", "--begin", "ENG-9"])

    def test_mark_skips_a_discussion_with_no_reply(self):
        fake = FakeTalk([self.talk()])
        _, out = self._run(fake, ["mark", "--ids", "ENG-9"])
        self.assertIn("SKIPPED ENG-9 | an unread discussion", out)
        self.assertEqual(fake.writes, [])

    def test_the_unmark_sweep_keeps_unread_replies(self):
        fake = FakeTalk([self.talk()])
        self._reply(fake)
        fake.issues[9]["projectMilestone"] = {"name": rs.CURATOR_MILESTONE}
        self._run(fake, ["unmark", "--all"])
        self.assertTrue(self.stored()["replies"])

    def test_a_reply_after_the_ask_survives_the_tick(self):
        fake = FakeTalk([self.talk()])
        self._reply(fake)
        self._run(fake, ["ask", "--pool", "inbox"])
        self._reply(fake, cid="t-10", body="And the indexer?", text="Looking.")
        self._tick(fake)
        self._tick(fake)  # A re-run drops nothing the ask never showed.
        self.assertEqual(
            [r["on"] for r in self.stored()["replies"]], ["And the indexer?"]
        )

    def test_a_ticked_item_returns_only_with_a_new_reply(self):
        fake = FakeTalk([self.talk()])
        self._reply(fake)
        self._run(fake, ["ask", "--pool", "inbox"])
        self._tick(fake)
        with self.assertRaisesRegex(RatifyError, "nothing to ask"):
            self._run(fake, ["ask", "--pool", "inbox"])
        self._reply(fake, cid="t-10", body="And the indexer?", text="Looking.")
        _, out = self._run(fake, ["ask", "--pool", "inbox"])
        option = json.loads(out)["calls"][0]["questions"][0]["options"][0]
        self.assertEqual(
            option["description"], "ENG-9 · answered on “And the indexer?”: Looking."
        )

    def test_an_unticked_item_is_carried(self):
        fake = FakeTalk([self.talk()])
        self._reply(fake)
        self._run(fake, ["ask", "--pool", "inbox"])
        self._run(fake, ["review", "--pool", "inbox", "--ids", "ENG-9"])
        _, out = self._run(fake, ["ask", "--pool", "inbox"])
        self.assertIn("answered on “Why is the node held?”", out)

    def test_read_refuses_what_is_no_open_discussion_among_the_ids(self):
        fake = FakeTalk([_inbox(1), self.talk()])
        self._reply(fake)
        self._run(fake, ["ask", "--pool", "inbox"])
        argv = ["review", "--pool", "inbox", "--ids", "ENG-1", "--read", "ENG-9"]
        with self.assertRaisesRegex(RatifyError, "no open discussion"):
            self._run(fake, argv)
        self.assertTrue(self.stored()["replies"])

    def test_reply_leaves_the_thread_open_flags_it_and_never_replies_twice(self):
        fake = FakeTalk([self.talk()])
        fake.comments["ENG-9"] = [_thread("t-9", "Can the node ship?")]
        pairs = json.dumps([{"thread": "t-9", "reply": "Pending the audit."}])
        _, out = self._run(fake, ["reply", "--pairs", pairs])
        self.assertIn("REPLIED ENG-9 thread t-9 | left open", out)
        _, out = self._run(fake, ["reply", "--pairs", pairs])
        self.assertIn("ALREADY REPLIED", out)
        self.assertEqual([c for c in fake.calls if c[0] == "resolve"], [])
        self.assertEqual(len(fake.comments["ENG-9"]), 2)
        self.assertEqual(len(self.stored()["replies"]), 1)

    def test_a_different_reply_into_a_pending_thread_is_posted(self):
        fake = FakeTalk([self.talk()])
        fake.comments["ENG-9"] = [_thread("t-9", "Can the node ship?")]
        first = json.dumps([{"thread": "t-9", "reply": "Pending the audit."}])
        self._run(fake, ["reply", "--pairs", first])
        then = json.dumps([{"thread": "t-9", "reply": "The audit passed; ship it."}])
        _, out = self._run(fake, ["resolve", "--pairs", then])
        self.assertIn("RESOLVED ENG-9", out)
        self.assertEqual(len(fake.comments["ENG-9"]), 3)

    def test_a_stale_reply_on_a_closed_discussion_asks_nothing(self):
        fake = FakeTalk([self.talk()])
        self._reply(fake)
        fake.issues[9]["state"] = {"name": "Done", "type": "completed"}
        with self.assertRaisesRegex(RatifyError, "nothing to ask"):
            self._run(fake, ["ask", "--pool", "inbox"])
        self.assertEqual(self.stored(), {})

    def test_approve_with_a_task_beside_a_discussion_writes_nothing(self):
        fake = FakeTalk([_inbox(1), self.talk()])
        with self.assertRaisesRegex(RatifyError, "never approved"):
            self._run(
                fake,
                ["approve", "--pool", "inbox", "--ids", "ENG-1", "--cancel", "ENG-9"],
            )
        with self.assertRaisesRegex(RatifyError, "nor an inbox"):
            self._run(fake, ["approve", "--chore", "ENG-9"])
        self.assertEqual(fake.writes, [])

    def test_a_close_re_run_after_a_failed_move_appends_the_ledger_once(self):
        fake = FakeTalk([self.talk()], bodies={"ENG-9": NOTES})
        fake.rewrite = True
        self._run(fake, ["discussions", "--begin", "ENG-9"])
        argv = ["close-discussion", "--id", "ENG-9", "--topics", "x", "--date"]
        argv += ["2026-12-07", "--ledger-file", self.write_file("- Filed ENG-13")]
        with mock.patch.object(
            rs.board_batch, "apply_fields", side_effect=RatifyError("down")
        ):
            with self.assertRaisesRegex(RatifyError, "down"):
                self._run(fake, argv)
        self._run(fake, argv)
        self.assertEqual(fake.bodies["ENG-9"].count("Filed"), 1)
        self.assertEqual(fake.writes[-1][1]["stateId"], "s-Done")

    def test_a_canceled_discussion_is_not_closed(self):
        fake = FakeTalk([self.talk()], bodies={"ENG-9": NOTES})
        self._run(fake, ["discussions", "--begin", "ENG-9"])
        fake.issues[9]["state"] = {"name": "Canceled", "type": "canceled"}
        argv = ["close-discussion", "--id", "ENG-9", "--topics", "x"]
        argv += ["--ledger-file", self.write_file("- x")]
        with self.assertRaisesRegex(RatifyError, "not an open discussion"):
            self._run(fake, argv)

    def test_a_linear_z_timestamp_in_the_read_second_is_not_new(self):
        entry = {"moved_at": "2026-12-07", "ledger": rs._digest(""), "read_at": STAMP}
        issue = {
            "identifier": "ENG-9",
            "title": TALK,
            "description": "",
            "comments": [_thread("t-1", "old", created="2026-12-07T09:00:00.500Z")],
        }
        self.assertIn("1 new comment(s)", rs.discussion_line(issue, entry))
        issue["comments"][0]["createdAt"] = "2026-12-07T08:59:59.900Z"
        self.assertIn("0 new comment(s)", rs.discussion_line(issue, entry))


MARK = ("uuid-9", {"projectMilestoneId": "m-Curator"})


class MarkedAllDayTests(_Base):
    """The mark goes on at the read and comes off only at the close."""

    def test_the_move_stamps_the_mark(self):
        fake = FakeTalk([self.talk()], bodies={"ENG-9": NOTES})
        _, out = self._run(fake, ["discussions", "--begin", "ENG-9"])
        self.assertEqual(fake.writes, [MARK])
        self.assertIn("CLEARED ENG-9", out)

    def test_a_template_marked_discussion_is_unread_and_asked_for(self):
        talk = self.talk()
        talk["projectMilestone"] = {"name": rs.CURATOR_MILESTONE}
        fake = FakeTalk([talk], bodies={"ENG-9": NOTES})
        _, out = self._run(fake, ["discussions"])
        self.assertTrue(out.startswith("UNREAD ENG-9 | notes waiting"))
        # The sweep at the bootstrap leaves it marked; the move writes no mark.
        self._run(fake, ["unmark", "--all"])
        self._run(fake, ["discussions", "--begin", "ENG-9"])
        self.assertEqual(fake.writes, [])

    def test_mark_re_stamps_a_read_discussion_whose_mark_was_lost(self):
        fake = FakeTalk([_inbox(1), self.talk()], bodies={"ENG-9": NOTES})
        self._run(fake, ["discussions", "--begin", "ENG-9"])
        fake.writes.clear()
        # No reply is waiting and its id is not named, yet the read
        # discussion rides the batch's mark.
        self._run(fake, ["mark", "--ids", "ENG-1"])
        self.assertEqual(sorted(w[0] for w in fake.writes), ["uuid-1", "uuid-9"])

    def test_a_read_discussion_gone_by_hand_never_blocks_the_mark(self):
        # Deleted, or moved out of the project: no longer on the board.
        rs.write_json_store(rs.DISCUSSION_STORE, {"ENG-99": {"moved_at": "2026-12-07"}})
        fake = FakeTalk([_inbox(1)])
        code, _ = self._run(fake, ["mark", "--ids", "ENG-1"])
        self.assertEqual(code, 0)
        self.assertEqual([w[0] for w in fake.writes], ["uuid-1"])
        # Its entry is kept, never pruned by the mark.
        self.assertTrue(self.stored("ENG-99")["moved_at"])

    def _gone_reply(self):
        """A stored reply on ENG-99, a discussion deleted or moved out of the
        project by hand, beside a live discussion's reply."""
        self._no_fresh_retry_sleep()
        fake = FakeTalk([_inbox(1), self.talk()])
        self._reply(fake)
        store = rs.read_json_store(rs.DISCUSSION_STORE)
        store["ENG-99"] = {"replies": [{"id": "c-x", "on": "Why?", "reply": "Held."}]}
        rs.write_json_store(rs.DISCUSSION_STORE, store)
        return fake

    def test_a_stored_reply_gone_by_hand_is_dropped_and_the_mark_carries_on(self):
        fake = self._gone_reply()
        code, out = self._run(fake, ["mark", "--ids", "ENG-1"])
        self.assertEqual(code, 0)
        self.assertEqual(out.count("DROPPED ENG-99 |"), 1)
        self.assertEqual(self.stored("ENG-99"), {})
        # The rest of the batch is untouched: the live reply still rides it.
        self.assertEqual(sorted(w[0] for w in fake.writes), ["uuid-1", "uuid-9"])
        self.assertTrue(self.stored()["replies"])

    def test_a_stored_reply_gone_by_hand_never_blocks_the_ask(self):
        fake = self._gone_reply()
        with mock.patch("sys.stderr", io.StringIO()) as err:
            code, out = self._run(fake, ["ask", "--pool", "inbox"])
        self.assertEqual(code, 0)
        # Off stdout, which may be the JSON payload itself.
        self.assertNotIn("DROPPED", out)
        self.assertIn("DROPPED ENG-99 |", err.getvalue())
        self.assertEqual(self.stored("ENG-99"), {})
        self.assertIn("ENG-9", out)

    def _no_fresh_retry_sleep(self):
        """A gone id is re-read once after a delay; skip the wait."""
        patcher = mock.patch("board_batch.time.sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_ask_whose_every_stored_reply_is_gone_refuses_but_drops(self):
        self._no_fresh_retry_sleep()
        store = {"ENG-99": {"replies": [{"id": "c-x", "on": "Why?", "reply": "Held."}]}}
        rs.write_json_store(rs.DISCUSSION_STORE, store)
        fake = FakeTalk([_inbox(1)])
        with mock.patch("sys.stderr", io.StringIO()) as err:
            with self.assertRaisesRegex(RatifyError, "nothing to ask"):
                self._run(fake, ["ask", "--pool", "inbox"])
        self.assertIn("DROPPED ENG-99 |", err.getvalue())
        # The drop sticks though the ask refused.
        self.assertEqual(self.stored("ENG-99"), {})

    def test_a_thread_opened_after_the_fetch_waits_for_the_next(self):
        fake = FakeTalk(
            [self.talk()], comments={"ENG-9": [_thread("t-9", "Why the hold?")]}
        )
        self._run(fake, ["review", "--pool", "inbox", "--ids", "ENG-9"])
        fake.comments["ENG-9"].append(_thread("t-10", "And the indexer?"))
        pairs = json.dumps([{"thread": "t-9", "reply": "Held until the fix."}])
        self._run(fake, ["resolve", "--pairs", pairs])
        self.assertEqual(
            [c for c in fake.calls if c[0] != "body"],
            [("comment", "ENG-9", "t-9"), ("resolve", "t-9")],
        )
        _, out = self._run(fake, ["review", "--pool", "inbox", "--ids", "ENG-9"])
        self.assertIn("And the indexer?", out)


# The operator's template files the discussion titled plain ``Discussion``:
# every class above runs again under it.
_PLAIN = (
    MoveTests,
    ListingTests,
    SharedFetchTests,
    FlaggedItemTests,
    GuardTests,
    CloseTests,
    MarkedAllDayTests,
)
for _cls in _PLAIN:
    _name = f"Plain{_cls.__name__}"
    globals()[_name] = type(_name, (_cls,), {"TITLE": "Discussion"})
del _cls, _name


if __name__ == "__main__":
    unittest.main()
