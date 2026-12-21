"""The curator's pending-discussion read and the hook that announces it."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ratify_staged as rs

HOOK = Path(__file__).resolve().parents[2] / "hooks" / "discussion_pending.py"
spec = importlib.util.spec_from_file_location("discussion_pending", HOOK)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


def issue(ident: str) -> dict:
    return {
        "identifier": ident,
        "title": "Discussion",
        "state": {"name": "Backlog", "type": "backlog"},
        "projectMilestone": None,
    }


def comment(cid: str, parent: str | None = None, resolved: bool = False) -> dict:
    return {
        "id": cid,
        "parentId": parent,
        "resolvedAt": "2026-12-21T10:00:00Z" if resolved else None,
        "createdAt": "2026-12-21T09:00:00Z",
    }


class PendingReadTests(unittest.TestCase):
    def read(self, store: dict, discussions: dict[str, list[dict]]) -> list[dict]:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / rs.DISCUSSION_STORE).write_text(json.dumps(store))
            with (
                mock.patch.object(rs, "ask_record_dir", lambda: Path(tmp)),
                mock.patch(
                    "board_batch.fetch_issues",
                    lambda *a, **k: [issue(i) for i in discussions],
                ),
                mock.patch.object(
                    rs,
                    "fetch_discussion",
                    lambda key, ident: {"comments": discussions[ident]},
                ),
            ):
                return rs.pending_discussions("key", "project")

    def test_open_thread_on_a_read_discussion_is_pending(self):
        got = self.read(
            {"ENG-1": {"moved_at": "2026-12-21"}},
            {"ENG-1": [comment("a"), comment("b", resolved=True)]},
        )
        self.assertEqual([(p["id"], p["count"]) for p in got], [("ENG-1", 1)])

    def test_nothing_pending_returns_nothing(self):
        got = self.read(
            {"ENG-1": {"moved_at": "2026-12-21"}},
            {"ENG-1": [comment("a", resolved=True)]},
        )
        self.assertEqual(got, [])

    def test_an_unreadable_discussion_does_not_mute_the_others(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = {"ENG-1": {"moved_at": "d"}, "ENG-2": {"moved_at": "d"}}
            (Path(tmp) / rs.DISCUSSION_STORE).write_text(json.dumps(store))

            def fetch(key, ident):
                if ident == "ENG-1":
                    raise rs.RatifyError("more than 250 comments")
                return {"comments": [comment("a")]}

            with (
                mock.patch.object(rs, "ask_record_dir", lambda: Path(tmp)),
                mock.patch(
                    "board_batch.fetch_issues",
                    lambda *a, **k: [issue("ENG-1"), issue("ENG-2")],
                ),
                mock.patch.object(rs, "fetch_discussion", fetch),
            ):
                got = rs.pending_discussions("key", "project")
        self.assertEqual([p["id"] for p in got], ["ENG-2"])

    def test_an_unread_discussion_is_not_listed(self):
        self.assertEqual(self.read({}, {"ENG-1": [comment("a")]}), [])

    def test_token_moves_with_the_thread_only(self):
        base = [comment("a")]
        same = rs.pending_token(base + [comment("z", resolved=True)])
        self.assertEqual(rs.pending_token(base), same)
        grown = rs.pending_token(base + [comment("r", parent="a")])
        self.assertNotEqual(rs.pending_token(base), grown)


class HookTests(unittest.TestCase):
    ENV = {hook.KIND_ENV: hook.KIND}
    PROMPT = {"hook_event_name": "UserPromptSubmit"}
    STOP = {"hook_event_name": "Stop"}

    def run_hook(self, payload, state, pending, now=1000.0, env=None):
        saves = []
        got = hook.evaluate(
            payload,
            self.ENV if env is None else env,
            state,
            now,
            lambda: pending,
            lambda data: saves.append(json.dumps(data)),
        )
        return got, saves

    def thread(self, token="t1"):
        return [{"id": "ENG-1", "count": 2, "token": token}]

    def test_pending_is_announced_on_a_prompt_with_its_line(self):
        got, _ = self.run_hook(self.PROMPT, {}, self.thread())
        self.assertEqual(got[0], "UserPromptSubmit")
        self.assertIn("ENG-1: 2 open thread(s)", got[1])

    def test_not_pending_writes_nothing(self):
        got, _ = self.run_hook(self.PROMPT, {}, [])
        self.assertIsNone(got)

    def test_once_per_token_until_the_thread_changes(self):
        state: dict = {}
        self.assertIsNotNone(self.run_hook(self.PROMPT, state, self.thread())[0])
        again = self.run_hook(self.PROMPT, state, self.thread(), now=2000.0)[0]
        self.assertIsNone(again)
        changed = self.run_hook(self.PROMPT, state, self.thread("t2"), now=3000.0)[0]
        self.assertIsNotNone(changed)

    def test_a_stop_is_held_once_per_token(self):
        state: dict = {}
        first = self.run_hook(self.STOP, state, self.thread())[0]
        self.assertEqual(first[0], "Stop")
        self.assertIsNone(self.run_hook(self.STOP, state, self.thread(), 2000.0)[0])

    def test_a_stop_is_held_though_the_prompt_announced_it(self):
        state: dict = {}
        self.run_hook(self.PROMPT, state, self.thread())
        self.assertIsNotNone(self.run_hook(self.STOP, state, self.thread(), 2000.0)[0])

    def test_a_continued_stop_is_never_held_again(self):
        payload = dict(self.STOP, stop_hook_active=True)
        self.assertIsNone(self.run_hook(payload, {}, self.thread())[0])

    def test_the_floor_skips_the_read(self):
        state = {"checked_UserPromptSubmit": 990.0}
        got, saves = self.run_hook(self.PROMPT, state, self.thread(), now=1000.0)
        self.assertIsNone(got)
        self.assertEqual(saves, [])

    def test_a_stop_just_after_a_prompt_read_is_still_held(self):
        state: dict = {}
        self.run_hook(self.PROMPT, state, self.thread(), now=1000.0)
        got, _ = self.run_hook(self.STOP, state, self.thread(), now=1005.0)
        self.assertEqual(got[0], "Stop")

    def test_the_ledger_forgets_a_resolved_thread(self):
        state: dict = {}
        self.run_hook(self.PROMPT, state, self.thread(), now=1000.0)
        self.run_hook(self.PROMPT, state, [], now=2000.0)
        again = self.run_hook(self.PROMPT, state, self.thread(), now=3000.0)[0]
        self.assertIsNotNone(again)

    def test_the_floor_counts_a_failed_read(self):
        state: dict = {}
        saves = []

        def broken():
            raise OSError("down")

        with self.assertRaises(OSError):
            hook.evaluate(self.PROMPT, self.ENV, state, 1000.0, broken, saves.append)
        self.assertEqual(state["checked_UserPromptSubmit"], 1000.0)
        self.assertEqual(len(saves), 1)

    def test_a_non_curator_session_pays_nothing(self):
        def never():
            raise AssertionError("read")

        for env in ({}, {hook.KIND_ENV: "schedule"}):
            self.assertIsNone(hook.evaluate(self.PROMPT, env, {}, 1000.0, never, never))

    def test_a_sub_agent_call_is_skipped(self):
        payload = dict(self.PROMPT, agent_id="a1")
        self.assertIsNone(self.run_hook(payload, {}, self.thread())[0])

    def test_render_blocks_a_stop_and_adds_context_otherwise(self):
        self.assertEqual(hook.render(None), "")
        held = json.loads(hook.render(("Stop", "line")))
        self.assertEqual(held, {"decision": "block", "reason": "line"})
        added = json.loads(hook.render(("UserPromptSubmit", "line")))
        out = added["hookSpecificOutput"]
        self.assertEqual(out["additionalContext"], "line")

    def test_main_fails_open_when_the_read_raises(self):
        def broken():
            raise OSError("down")

        payload = json.dumps(self.PROMPT)
        out = io.StringIO()
        with (
            mock.patch.dict("os.environ", self.ENV),
            mock.patch("sys.stdin", io.StringIO(payload)),
            mock.patch("sys.stdout", out),
            mock.patch.object(hook, "_real", lambda: ({}, broken, lambda data: None)),
        ):
            self.assertEqual(hook.main([]), 0)
        self.assertEqual(out.getvalue(), "")

    def test_main_skips_the_import_for_a_non_curator(self):
        def never():
            raise AssertionError("imported")

        with (
            mock.patch.dict("os.environ", {hook.KIND_ENV: "schedule"}),
            mock.patch("sys.stdin", io.StringIO(json.dumps(self.PROMPT))),
            mock.patch.object(hook, "_real", never),
        ):
            self.assertEqual(hook.main([]), 0)

    def test_pending_flag_prints_one_line_per_discussion(self):
        out = io.StringIO()
        found = [{"id": "ENG-1", "count": 2, "token": "t"}]
        args = rs._parse_args(["discussions", "--pending"])
        with (
            mock.patch.object(rs, "pending_discussions", lambda k, p: found),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(rs.run_discussion(args, "key", "project"), 0)
        self.assertEqual(out.getvalue(), "ENG-1 | 2\n")

    def test_main_fails_open_on_garbage_input(self):
        with mock.patch("sys.stdin") as stdin:
            stdin.read.return_value = "not json"
            self.assertEqual(hook.main([]), 0)


if __name__ == "__main__":
    unittest.main()
