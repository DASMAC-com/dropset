# cspell:word NOSYSTEM
"""Stdlib ``unittest`` tests for the atomic session-close tool.

Run via the repo's ``make tools-tests`` (discovery adds ``.claude/tools`` as
the top-level dir so the bare ``import close_session`` below resolves).
"""

import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import board_batch
import close_session
from tests import dev_config_fixture
from close_session import (
    Refusal,
    ancestor_pids,
    close,
    issue_for,
    lock_reasons,
    lock_verdict,
    pid_alive,
    pr_verdict,
    remove,
)

BASE = "/repo/dropset"
TREE = "/repo/dropset/.claude/worktrees/eng-1669"
SESSION_PID = 4242
LOCK = f"claude session eng-1669 (pid {SESSION_PID} start Tue Oct 13 01:17:34 2026)"

PORCELAIN = f"""\
worktree {BASE}
HEAD abc
branch refs/heads/main

worktree {TREE}
HEAD def
branch refs/heads/eng-1669
locked {LOCK}

worktree /repo/dropset/.claude/worktrees/eng-7
HEAD 012
branch refs/heads/eng-7
"""


class FakeRun:
    """Answers each command from a small table; records every call.

    Defaults describe a closable session: clean, pushed, PR merged, locked by
    an ancestor pid. Tests flip one field to introduce one hazard.
    """

    def __init__(self, **overrides):
        self.cwd_top = TREE
        self.porcelain = PORCELAIN
        self.status = ""
        self.unpushed = "0"
        self.upstream = True
        self.beyond_main = "0"
        self.head = "abc123"
        self.prs = [{"number": 503, "state": "MERGED", "headRefOid": "abc123"}]
        self.gh_rc = 0
        self.gh_out = None
        self.parents = {1000: 999, 999: SESSION_PID, SESSION_PID: 1}
        self.comms = {SESSION_PID: "/Users/x/.local/bin/claude", 999: "zsh"}
        self.directories = {SESSION_PID: TREE}
        self.remove_rc = 0
        self.unlock_rc = 0
        self.lock_rc = 0
        self.branch_rc = 0
        self.make_rc = 0
        self.rm_rc = 0
        self.__dict__.update(overrides)
        self.calls: list[list[str]] = []

    def __call__(self, cmd, cwd=None):
        self.calls.append(cmd)
        if cmd[0] == "make":
            return self.make_rc, "", "make: *** [clean] Error 1"
        if cmd[0] == "rm":
            return self.rm_rc, "", "rm: cannot remove"
        if cmd[:3] == ["ps", "-o", "comm="]:
            name = self.comms.get(int(cmd[-1]))
            return (0, f"{name}\n", "") if name else (1, "", "")
        if cmd[0] == "lsof":
            cwd = self.directories.get(int(cmd[3]))
            # `lsof -Fn` output: a pid line, a file-descriptor line, a name line.
            fields = (f"p{cmd[3]}", "f" + "cwd", f"n{cwd}")
            return (0, "\n".join(fields) + "\n", "") if cwd else (1, "", "")
        if cmd[:2] == ["ps", "-o"]:
            parent = self.parents.get(int(cmd[-1]))
            return (0, f"{parent}\n", "") if parent else (1, "", "")
        if cmd[0] == "gh":
            out = json.dumps(self.prs) if self.gh_out is None else self.gh_out
            return self.gh_rc, out, "gh: boom"
        args = cmd[1:]
        if args[:2] == ["-C", BASE]:
            sub = args[2:]
            if sub[:2] == ["worktree", "unlock"]:
                return self.unlock_rc, "", "unlock: no"
            if sub[:2] == ["worktree", "remove"]:
                return self.remove_rc, "", "fatal: contains modified files"
            if sub[:2] == ["worktree", "lock"]:
                return self.lock_rc, "", "lock: no"
            if sub[:2] == ["branch", "-D"]:
                return self.branch_rc, "", "error: branch busy"
            return 0, "", ""
        if args == ["rev-parse", "--show-toplevel"]:
            return 0, self.cwd_top + "\n", ""
        if args == ["worktree", "list", "--porcelain"]:
            return 0, self.porcelain, ""
        if args[2:] == ["status", "--porcelain"]:
            return 0, self.status, ""
        if args[2:] == ["rev-parse", "HEAD"]:
            return 0, self.head + "\n", ""
        if args[2:3] == ["rev-list"] and args[-1] == "origin/main..HEAD":
            return 0, self.beyond_main + "\n", ""
        if args[2:3] == ["rev-list"]:
            if not self.upstream:
                return 128, "", "fatal: no upstream configured"
            return 0, self.unpushed + "\n", ""
        raise AssertionError(f"unexpected command {cmd}")


def ledger_file(entries) -> str:
    """A leftover ledger on disk, removed when the test run ends."""
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(entries if isinstance(entries, str) else json.dumps(entries))
    unittest.addModuleCleanup(os.unlink, path)
    return path


EMPTY_LEDGER = None


def ns(**kw):
    global EMPTY_LEDGER
    if EMPTY_LEDGER is None:
        EMPTY_LEDGER = ledger_file([])
    base = {
        "state": "Done",
        "issue": None,
        "keep_worktree": False,
        "dry_run": False,
        "session_id": None,
        "leftovers_file": EMPTY_LEDGER,
    }
    base.update(kw)
    return SimpleNamespace(**base)


class Writer:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls: list[tuple] = []

    def __call__(self, issue, state, dry_run):
        self.calls.append((issue, state, dry_run))
        if self.fail:
            raise board_batch.BoardBatchError("no state named 'Bogus'")


def run_close(args=None, writer=None, alive=lambda _pid: True, **fake):
    runner = FakeRun(**fake)
    writer = writer or Writer()
    rc, result = close(args or ns(), run=runner, writer=writer, pid=1000, alive=alive)
    return rc, result, runner, writer


# Every close removes the issue's private cargo target dir; no test may reach
# the real cargo home's.
_CARGO_HOME = mock.patch.dict(os.environ, {"CARGO_HOME": "/nonexistent-cargo-home"})


# `main()` clears the done-ask mark on every real call, which here would be the
# developer's own tab.
_CLEAR = mock.patch.object(close_session.iterm_api, "clear_done_ask")


def setUpModule():
    _CARGO_HOME.start()
    _CLEAR.start()


def tearDownModule():
    _CLEAR.stop()
    _CARGO_HOME.stop()


class PrivateTargetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "target")
        self.private = os.path.join(self.root, "dropset-1669")
        os.makedirs(os.path.join(self.private, "debug"))
        with open(os.path.join(self.private, "debug", "lib"), "wb") as f:
            f.write(b"x" * 8192)
        # A sibling's private dir and the pool's lane are never touched.
        os.makedirs(os.path.join(self.root, "dropset-7"))
        os.makedirs(os.path.join(self.root, "dropset-2200"))

    def _close(self, args):
        runner = FakeRun()
        rc, result = close(
            args, run=runner, writer=Writer(), pid=1000, target_root=Path(self.root)
        )
        return rc, result, runner

    def test_a_done_close_removes_it_before_the_worktree(self):
        rc, result, runner = self._close(ns())
        self.assertEqual(rc, 0, result)
        self.assertFalse(os.path.exists(self.private))
        self.assertEqual(sorted(os.listdir(self.root)), ["dropset-2200", "dropset-7"])
        out = result["private_target"]
        self.assertEqual(out["action"], "removed")
        self.assertGreater(out["bytes"], 0)
        self.assertTrue(any("removed (" in n for n in result["notes"]), result)
        self.assertTrue(result["removed"])
        # The removal's tab signal runs from the first worktree-list entry.
        self.assertEqual(result["main_checkout"], BASE)

    def test_a_kept_worktree_still_loses_it_on_done(self):
        rc, result, _ = self._close(ns(keep_worktree=True))
        self.assertEqual(rc, 0, result)
        self.assertFalse(os.path.exists(self.private))

    def test_a_dry_run_only_sizes_it(self):
        rc, result, _ = self._close(ns(dry_run=True))
        self.assertEqual(rc, 0, result)
        self.assertTrue(os.path.isdir(self.private))
        self.assertEqual(result["private_target"]["action"], "would remove")

    def test_an_in_review_handoff_keeps_it(self):
        rc, result, _ = self._close(ns(state="In Review", keep_worktree=True))
        self.assertEqual(rc, 0, result)
        self.assertTrue(os.path.isdir(self.private))
        self.assertIsNone(result["private_target"])

    def test_a_failed_removal_is_a_note_and_the_close_still_completes(self):
        failed = {"path": self.private, "bytes": 8192, "action": "failed: busy"}
        with mock.patch.object(
            close_session.cargo_lanes, "remove_private", return_value=failed
        ):
            rc, result, _ = self._close(ns())
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["removed"])
        self.assertIn(
            f"private target dir {self.private} not removed: failed: busy",
            result["notes"],
        )
        with mock.patch.object(
            close_session.cargo_lanes, "remove_private", side_effect=OSError("du")
        ):
            rc, result, _ = self._close(ns())
        self.assertEqual(rc, 0, result)
        self.assertIn("private target dir not checked: du", result["notes"])

    def test_an_issue_number_that_could_name_a_lane_is_never_checked(self):
        result = {"notes": [], "private_target": None}
        with mock.patch.object(close_session.cargo_lanes, "remove_private") as rm:
            close_session.reclaim_private("ENG-7", True, result, Path(self.root))
        rm.assert_not_called()
        self.assertEqual(result["notes"], [])

    def test_no_private_dir_is_no_note(self):
        shutil.rmtree(self.private)
        rc, result, _ = self._close(ns())
        self.assertEqual(rc, 0, result)
        self.assertIsNone(result["private_target"])
        self.assertFalse(any("private target" in n for n in result["notes"]))


class PureTests(unittest.TestCase):
    def test_issue_from_branch_and_override(self):
        self.assertEqual(issue_for("eng-1669", None), "ENG-1669")
        self.assertEqual(issue_for("worktree-eng-42", None), "ENG-42")
        # A bare-number architect session never renames its branch.
        self.assertEqual(issue_for("worktree-1572", None), "ENG-1572")
        self.assertEqual(issue_for("worktree-ceo-1571", "eng-1571"), "ENG-1571")
        with self.assertRaises(Refusal):
            issue_for("worktree-ceo-1571", None)
        with self.assertRaises(Refusal):
            issue_for("eng-1", "FIN-1")
        self.assertEqual(issue_for("eng-1669", "ENG-1669"), "ENG-1669")
        with self.assertRaisesRegex(Refusal, "disagrees"):
            issue_for("eng-1669", "ENG-1")

    def test_lock_reasons(self):
        locks = lock_reasons(PORCELAIN)
        self.assertIsNone(locks[BASE])
        self.assertEqual(locks[TREE], LOCK)
        self.assertEqual(lock_reasons("worktree /x\nlocked\n"), {"/x": ""})

    def test_lock_reasons_keys_resolve_through_symlinks(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        real = os.path.join(tmp, "real")
        os.mkdir(real)
        link = os.path.join(tmp, "link")
        os.symlink(real, link)
        locks = lock_reasons(f"worktree {link}\nlocked {LOCK}\n")
        self.assertEqual(locks, {os.path.realpath(real): LOCK})

    def test_lock_verdict(self):
        self.assertFalse(lock_verdict(None, set()))
        self.assertTrue(lock_verdict(LOCK, {SESSION_PID}))
        with self.assertRaisesRegex(Refusal, "another live process"):
            lock_verdict(LOCK, {1, 2}, alive=lambda _pid: True)
        with self.assertRaisesRegex(Refusal, "stale lock from pid 4242"):
            lock_verdict(LOCK, {1, 2}, alive=lambda _pid: False)
        with self.assertRaisesRegex(Refusal, "no session pid"):
            lock_verdict("", {SESSION_PID})

    def test_pid_alive(self):
        self.assertTrue(pid_alive(os.getpid()))
        proc = subprocess.Popen(["true"])
        proc.wait()
        self.assertFalse(pid_alive(proc.pid))

    def test_pr_verdict(self):
        self.assertIsNone(pr_verdict([]))
        merged = {"number": 1, "state": "MERGED"}
        self.assertEqual(pr_verdict([merged]), merged)
        with self.assertRaisesRegex(Refusal, "#2 is still open"):
            pr_verdict([merged, {"number": 2, "state": "OPEN"}])

    def test_ancestor_pids_walks_to_init(self):
        runner = FakeRun()
        self.assertEqual(ancestor_pids(runner, 1000), {1000, 999, SESSION_PID})


class CloseTests(unittest.TestCase):
    def test_happy_path_writes_then_unlocks_removes_and_deletes(self):
        rc, result, runner, writer = run_close()
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["state_written"])
        self.assertTrue(result["removed"])
        self.assertEqual(writer.calls, [("ENG-1669", "Done", False)])
        cmds = [c[3:5] for c in runner.calls if c[1:3] == ["-C", BASE]]
        self.assertEqual(
            cmds,
            [
                ["worktree", "unlock"],
                ["worktree", "remove"],
                ["branch", "-D"],
                ["worktree", "prune"],
            ],
        )
        remove = next(c for c in runner.calls if c[3:5] == ["worktree", "remove"])
        self.assertNotIn("--force", remove)
        self.assertNotIn("-f", remove)

    def test_a_stale_lock_is_released_by_the_removal_and_said(self):
        # --no-exit: no client is in this chain; the subject is the lock.
        rc, result, runner, writer = run_close(
            ns(no_exit=True), alive=lambda _pid: False, parents={1000: 999, 999: 1}
        )
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["removed"])
        self.assertEqual(result["stale_lock"], SESSION_PID)
        self.assertIn(
            f"stale session lock from pid {SESSION_PID}, which is not running: "
            "released",
            result["notes"],
        )
        cmds = [c[3:5] for c in runner.calls if c[1:3] == ["-C", BASE]]
        self.assertEqual(cmds[:2], [["worktree", "unlock"], ["worktree", "remove"]])

    def test_a_stale_lock_on_a_dry_run_is_only_reported(self):
        rc, result, runner, _ = run_close(
            ns(dry_run=True, no_exit=True),
            alive=lambda _pid: False,
            parents={1000: 999, 999: 1},
        )
        self.assertEqual(rc, 0, result)
        self.assertIn("would be released", " ".join(result["notes"]))
        self.assertFalse([c for c in runner.calls if c[3:5] == ["worktree", "unlock"]])

    def test_a_failed_removal_never_says_a_stale_lock_was_released(self):
        rc, result, *_ = run_close(
            ns(no_exit=True),
            alive=lambda _pid: False,
            parents={1000: 999, 999: 1},
            remove_rc=1,
        )
        self.assertEqual(rc, 2, result)
        self.assertNotIn("released", " ".join(result["notes"]))

    def test_another_live_sessions_lock_still_refuses_a_removal(self):
        rc, result, _, writer = run_close(parents={1000: 999, 999: 1})
        self.assertEqual(rc, 1)
        self.assertIn("another live process", result["refused"])
        self.assertEqual(writer.calls, [])

    def test_state_is_written_before_any_removal(self):
        order = []
        runner = FakeRun()

        def tracking_run(cmd, cwd=None):
            if cmd[1:3] == ["-C", BASE]:
                order.append("git")
            return runner(cmd, cwd)

        def writer(*_):
            order.append("write")

        close(ns(), run=tracking_run, writer=writer, pid=1000)
        self.assertEqual(order[0], "write")

    def test_failed_state_write_removes_nothing(self):
        rc, result, runner, _ = run_close(writer=Writer(fail=True))
        self.assertEqual(rc, 1)
        self.assertIn("state write failed", result["refused"])
        self.assertFalse(result["removed"])
        self.assertFalse(any(c[1:3] == ["-C", BASE] for c in runner.calls))

    def test_each_gate_refuses_before_the_write(self):
        cases = {
            "uncommitted": ({"status": " M a.py\n"}, "uncommitted"),
            "unpushed": ({"unpushed": "2"}, "2 unpushed commit(s)"),
            "open PR": ({"prs": [{"number": 503, "state": "OPEN"}]}, "still open"),
            "gh failure": ({"gh_rc": 1}, "could not read the branch's PRs"),
            "gh garbage": ({"gh_out": "not json"}, "unreadable gh pr list"),
            "gh non-list": ({"gh_out": "{}"}, "unreadable gh pr list"),
            "foreign lock": ({"parents": {1000: 1}}, "another live process"),
            "base checkout": ({"cwd_top": BASE}, "not the base checkout"),
        }
        for name, (fake, why) in cases.items():
            with self.subTest(name):
                rc, result, _, writer = run_close(**fake)
                self.assertEqual(rc, 1, result)
                self.assertIn(why, result["refused"])
                self.assertEqual(writer.calls, [])

    def test_live_state_refuses_removal_unless_kept(self):
        rc, result, _, writer = run_close(args=ns(state="In Review"))
        self.assertEqual(rc, 1)
        self.assertIn("--keep-worktree", result["refused"])
        self.assertEqual(writer.calls, [])
        rc, result, _, _ = run_close(args=ns(state="In Review", keep_worktree=True))
        self.assertEqual(rc, 0, result)

    def test_squash_merged_branch_with_upstream_is_not_held_to_main(self):
        rc, result, _, _ = run_close(beyond_main="3")
        self.assertEqual(rc, 0, result)

    def test_no_upstream_passes_with_nothing_beyond_main(self):
        rc, result, _, _ = run_close(
            args=ns(issue="ENG-1669"), upstream=False, head="def456"
        )
        self.assertEqual(rc, 0, result)

    def test_no_upstream_passes_when_head_is_the_merged_pr_head(self):
        rc, result, _, _ = run_close(upstream=False, beyond_main="3")
        self.assertEqual(rc, 0, result)

    def test_no_upstream_refuses_unproven_commits(self):
        cases = {
            "head differs": {"head": "def456"},
            "head of an unmerged PR": {
                "prs": [{"number": 503, "state": "CLOSED", "headRefOid": "abc123"}]
            },
        }
        for name, fake in cases.items():
            with self.subTest(name):
                rc, result, _, writer = run_close(
                    upstream=False, beyond_main="3", **fake
                )
                self.assertEqual(rc, 1, result)
                self.assertIn("3 commit(s) beyond origin/main", result["refused"])
                self.assertEqual(writer.calls, [])

    def test_no_pr_is_a_terminal_state(self):
        rc, result, _, _ = run_close(prs=[])
        self.assertEqual(rc, 0, result)
        self.assertIsNone(result["pr"])

    def test_keep_worktree_writes_and_skips_lock_and_removal(self):
        rc, result, runner, writer = run_close(
            args=ns(keep_worktree=True, no_exit=True), parents={1000: 1}
        )
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["state_written"])
        self.assertFalse(result["removed"])
        self.assertEqual(len(writer.calls), 1)
        self.assertFalse(any(c[1:3] == ["-C", BASE] for c in runner.calls))

    def test_dry_run_resolves_state_and_mutates_nothing(self):
        rc, result, runner, writer = run_close(args=ns(dry_run=True))
        self.assertEqual(rc, 0, result)
        self.assertEqual(writer.calls, [("ENG-1669", "Done", True)])
        self.assertFalse(result["state_written"])
        self.assertFalse(any(c[1:3] == ["-C", BASE] for c in runner.calls))

    def test_refused_removal_after_write_locks_again_and_exits_2(self):
        rc, result, runner, _ = run_close(remove_rc=1)
        self.assertEqual(rc, 2)
        self.assertTrue(result["state_written"])
        self.assertFalse(result["removed"])
        locks = [c for c in runner.calls if c[3:5] == ["worktree", "lock"]]
        self.assertEqual(
            locks, [["git", "-C", BASE, "worktree", "lock", "--reason", LOCK, TREE]]
        )
        self.assertFalse(any(c[3:5] == ["branch", "-D"] for c in runner.calls))

    def test_failed_lock_restore_is_reported(self):
        rc, result, _, _ = run_close(remove_rc=1, lock_rc=1)
        self.assertEqual(rc, 2)
        self.assertIn("re-lock FAILED", " ".join(result["notes"]))

    def test_failed_unlock_stops_before_remove(self):
        rc, result, runner, _ = run_close(unlock_rc=1)
        self.assertEqual(rc, 2)
        self.assertIn("unlock failed", " ".join(result["notes"]))
        self.assertFalse(any(c[3:5] == ["worktree", "remove"] for c in runner.calls))

    def test_failed_branch_delete_is_noted(self):
        rc, result, _, _ = run_close(branch_rc=1)
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["removed"])
        self.assertIn("git branch -D failed", " ".join(result["notes"]))

    def test_unlocked_tree_removes_without_unlocking(self):
        porcelain = PORCELAIN.replace(f"locked {LOCK}\n", "")
        rc, result, runner, _ = run_close(
            ns(no_exit=True), porcelain=porcelain, parents={1000: 1}
        )
        self.assertEqual(rc, 0, result)
        self.assertFalse(any(c[3:5] == ["worktree", "unlock"] for c in runner.calls))


class ReclaimTests(unittest.TestCase):
    """``make clean`` runs in the closing tree after the state write and
    before the removal, on the removal path only."""

    def _cleans(self, runner):
        return [i for i, c in enumerate(runner.calls) if c[0] == "make"]

    def test_clean_runs_in_the_tree_between_the_write_and_the_removal(self):
        order = []
        runner = FakeRun()

        def tracking_run(cmd, cwd=None):
            if cmd[0] == "make" or cmd[3:5] == ["worktree", "remove"]:
                order.append(cmd[0] if cmd[0] == "make" else "remove")
            return runner(cmd, cwd)

        def writer(*_):
            order.append("write")

        rc, result = close(ns(), run=tracking_run, writer=writer, pid=1000)
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["reclaimed"])
        self.assertEqual(order, ["write", "make", "remove"])
        (at,) = self._cleans(runner)
        self.assertEqual(runner.calls[at], ["make", "-C", TREE, "clean"])

    def test_a_failed_clean_is_a_note_and_the_removal_still_happens(self):
        rc, result, _, _ = run_close(make_rc=2)
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["removed"])
        self.assertFalse(result["reclaimed"])
        self.assertIn("make clean failed: make: *** [clean] Error 1", result["notes"])

    def test_no_clean_when_the_tree_stays_or_nothing_is_written(self):
        for args, fake in (
            (ns(keep_worktree=True), {}),
            (ns(dry_run=True), {}),
            (ns(), {"status": " M x\n"}),
        ):
            _, result, runner, _ = run_close(args, **fake)
            self.assertEqual(self._cleans(runner), [], args)
            self.assertFalse(result["reclaimed"])


class LeftoverTests(unittest.TestCase):
    """The ledger gate: every leftover filed, handed or dropped before a
    Done close, refused before any write otherwise."""

    GOOD = [
        {"item": "stale USD fallback", "disposition": "filed", "ref": "ENG-2400"},
        {"item": "proxy query", "disposition": "handed", "ref": "schedule-30"},
        {"item": "nit: rename", "disposition": "Dropped", "ref": "landed in #730"},
    ]

    def test_every_disposition_passes_and_counts(self):
        rc, result, _, writer = run_close(
            args=ns(leftovers_file=ledger_file(self.GOOD))
        )
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["leftovers"], 3)
        self.assertEqual(len(writer.calls), 1)

    def test_gaps_name_each_undisposed_item(self):
        gaps = close_session.leftover_gaps(
            [
                {"item": "a", "disposition": "noted in the PR body", "ref": "#594"},
                {"item": "b", "disposition": "filed", "ref": "later"},
                {"item": "c", "disposition": "dropped"},
                {"disposition": "filed", "ref": "ENG-1"},
                "d",
                {"item": "e", "disposition": "handed", "ref": "Operator"},
            ]
        )
        self.assertEqual(len(gaps), 6, gaps)
        self.assertIn("not a live session", gaps[5])
        self.assertIn("'noted in the PR body'", gaps[0])
        self.assertIn("no ENG-###", gaps[1])
        self.assertIn("no ref", gaps[2])
        self.assertIn("names no item", gaps[3])
        self.assertIn("not an object", gaps[4])
        self.assertEqual(close_session.leftover_gaps([]), [])
        self.assertEqual(len(close_session.leftover_gaps({})), 1)

    def test_a_reason_beside_the_word_splits_and_fills_an_empty_ref(self):
        self.assertEqual(
            close_session.leftover_gaps(
                [
                    {"item": "a", "disposition": "dropped — superseded by #812"},
                    {"item": "b", "disposition": "Handed: schedule-30"},
                    {"item": "c", "disposition": "filed - ENG-2400"},
                    {"item": "d", "disposition": "dropped – moot", "ref": "kept"},
                ]
            ),
            [],
        )
        # The split still gates what the word needs of its ref.
        gaps = close_session.leftover_gaps(
            [
                {"item": "e", "disposition": "filed — later"},
                {"item": "f", "disposition": "handed — operator"},
                {"item": "g", "disposition": "dropped —"},
                {"item": "h", "disposition": "handedness"},
                # A reason needs a dash or colon after the word: prose that
                # merely opens with one is no disposition.
                {"item": "i", "disposition": "handed to the operator"},
                {"item": "j", "disposition": "handed off"},
                {"item": "k", "disposition": "dropped?"},
                {"item": "l", "disposition": "handed — the operator"},
                {"item": "m", "disposition": "handed", "ref": "the user"},
            ]
        )
        self.assertEqual(len(gaps), 9, gaps)
        for n in (4, 5, 6):
            self.assertIn("want one of", gaps[n])
        for n in (7, 8):
            self.assertIn("not a live session", gaps[n])
        self.assertIn("no ENG-###", gaps[0])
        self.assertIn("not a live session", gaps[1])
        self.assertIn("no ref", gaps[2])
        self.assertIn("want one of", gaps[3])

    def test_the_refusal_prints_the_expected_shape(self):
        path = ledger_file([{"item": "a", "disposition": "noted in the PR"}])
        with self.assertRaises(close_session.Refusal) as caught:
            close_session.read_leftovers(path, "Done")
        self.assertIn(close_session.LEDGER_EXAMPLE, str(caught.exception))
        # The example is itself a ledger the gate accepts.
        self.assertEqual(
            close_session.leftover_gaps(json.loads(close_session.LEDGER_EXAMPLE)),
            [],
        )

    def test_bad_ledgers_refuse_before_the_write(self):
        cases = {
            "missing flag": (None, "needs --leftovers-file"),
            "unreadable": ("/nonexistent/ledger.json", "unreadable --leftovers-file"),
            "not json": (ledger_file("not json"), "unreadable --leftovers-file"),
            "undisposed": (
                ledger_file([{"item": "x", "disposition": "pr-body", "ref": "#1"}]),
                "1 leftover(s) have no disposition",
            ),
        }
        for name, (path, why) in cases.items():
            with self.subTest(name):
                for keep in (False, True):
                    rc, result, _, writer = run_close(
                        args=ns(leftovers_file=path, keep_worktree=keep)
                    )
                    self.assertEqual(rc, 1, result)
                    self.assertIn(why, result["refused"])
                    self.assertEqual(writer.calls, [])

    def test_dry_run_runs_the_gate(self):
        path = ledger_file([{"item": "x", "disposition": "", "ref": ""}])
        rc, result, _, writer = run_close(args=ns(leftovers_file=path, dry_run=True))
        self.assertEqual(rc, 1)
        self.assertIn("no disposition", result["refused"])
        self.assertEqual(writer.calls, [])

    def test_live_handoff_needs_no_ledger(self):
        rc, result, _, _ = run_close(
            args=ns(state="In Review", keep_worktree=True, leftovers_file=None)
        )
        self.assertEqual(rc, 0, result)
        self.assertIsNone(result["leftovers"])

    def test_parse_args_takes_the_ledger(self):
        args = close_session.parse_args(
            ["close_session.py", "--state", "Done", "--leftovers-file", "l.json"]
        )
        self.assertEqual(args.leftovers_file, "l.json")

    def test_mark_done_ask_needs_a_dry_run(self):
        with mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            close_session.parse_args(
                ["close_session.py", "--state", "Done", "--mark-done-ask"]
            )

    def test_main_marks_the_tab_only_after_a_clean_dry_run(self):
        argv = ["close_session.py", "--state", "Done", "--dry-run", "--mark-done-ask"]
        # A real worktree Done close's dry run reports ``end: true`` too.
        worktree = {"dry_run": True, "client_pid": None, "end": True}
        for rc, result, marked, flags in (
            (0, worktree, True, []),
            (1, dict(worktree), False, []),
            (0, dict(worktree), False, ["--end", "--issue", "ENG-1"]),
        ):
            with (
                mock.patch("sys.argv", [*argv, *flags]),
                mock.patch.object(close_session, "close", return_value=(rc, result)),
                mock.patch.object(
                    close_session.iterm_api, "mark_done_ask", return_value="marked"
                ) as mark,
                redirect_stdout(io.StringIO()),
            ):  # fmt: skip
                close_session.main()
            self.assertEqual(mark.called, marked, (rc, result))
            self.assertEqual("done_ask" in result, marked)

    def test_main_clears_the_done_mark_on_a_real_call_only(self):
        argv = ["close_session.py", "--state", "Done"]
        for flags, cleared in (([], True), (["--dry-run"], False)):
            result = {"dry_run": bool(flags), "client_pid": None}
            with (
                mock.patch("sys.argv", [*argv, *flags]),
                # A refused close: the question was still answered.
                mock.patch.object(close_session, "close", return_value=(1, result)),
                mock.patch.object(close_session.iterm_api, "clear_done_ask") as clear,
                redirect_stdout(io.StringIO()),
            ):  # fmt: skip
                close_session.main()
            self.assertEqual(clear.called, cleared, flags)

    SUMMARY = [
        "--checklist", "fully ticked", "--tree", "clean", "--issue-state", "In Review",
    ]  # fmt: skip

    def test_the_summary_flags_need_each_other_and_a_dry_run(self):
        base = ["close_session.py", "--state", "Done"]
        for flags in (self.SUMMARY, ["--dry-run", "--checklist", "x"]):
            with (
                self.subTest(flags=flags),
                mock.patch("sys.stderr", io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                close_session.parse_args([*base, *flags])

    def test_main_prints_the_summary_beside_the_brief(self):
        argv = ["close_session.py", "--state", "Done", "--dry-run", *self.SUMMARY]
        result = {
            "issue": "ENG-1",
            "pr": {"number": 7, "state": "MERGED"},
            "brief": "the brief",
            "dry_run": True,
            "client_pid": None,
        }
        out = io.StringIO()
        with (
            mock.patch("sys.argv", argv),
            mock.patch.object(close_session, "close", return_value=(0, result)),
            redirect_stdout(out),
        ):
            close_session.main()
        # The tab mark is not asked for here, so only the JSON reaches stdout.
        printed = json.loads(out.getvalue())
        self.assertEqual(printed["brief"], "the brief")
        self.assertIn("ENG-1 landed as PR #7", printed["summary"])
        self.assertIn("- Metrics: captured", printed["summary"])

    def test_the_summary_names_each_ending(self):
        args = SimpleNamespace(
            issue_state="In Review",
            verdict_file=None,
            leftovers_file=None,
            checklist="ticked",
            tree="clean",
        )
        for pr, said in (
            ({"number": 7, "state": "CLOSED"}, "PR #7 was closed unmerged"),
            (None, "no PR; is In Review"),
        ):
            with self.subTest(pr=pr):
                text = close_session.summary_for(
                    args, {"issue": "ENG-1", "pr": pr, "brief": None}
                )
                self.assertIn(said, text)
                self.assertIn("- Metrics: not captured", text)

    def test_parse_args_defaults_the_session_id_to_the_env(self):
        argv = ["close_session.py", "--state", "Done"]
        env = {"CLAUDE_SESSION_ID": "sid-env"}
        self.assertEqual(close_session.parse_args(argv, env).session_id, "sid-env")
        flagged = [*argv, "--session-id", "sid-flag"]
        self.assertEqual(close_session.parse_args(flagged, env).session_id, "sid-flag")
        # With neither, the shared newest-transcript fallback answers.
        sm = close_session.session_metrics
        for fallback, expected in (
            (("sid-live", "newest"), "sid-live"),
            ((None, "ambiguous"), None),
        ):
            with mock.patch.object(sm, "newest_transcript_id", lambda: fallback):
                self.assertEqual(
                    close_session.parse_args(argv, {}).session_id, expected
                )


class CostLineTests(unittest.TestCase):
    LINE = (
        "**Cost actual**: $72 estimate, 2026-10-27\n\n"
        "- at Bedrock rates\n"
        "- 140 turns, cache-hit 95%\n"
        "- 0 cold reloads\n"
        "- 412 changed lines\n"
    )

    def _close(self, args, coster, appender=None, writer=None):
        order: list[str] = []
        writer = writer or (lambda *_: order.append("write"))

        def append(issue, line):
            order.append("append")
            if appender is not None:
                appender(issue, line)

        runner = FakeRun()

        def tracking_run(cmd, cwd=None):
            if cmd[3:5] == ["worktree", "remove"]:
                order.append("remove")
            return runner(cmd, cwd)

        rc, result = close(
            args,
            run=tracking_run,
            writer=writer,
            pid=1000,
            alive=lambda _pid: True,
            coster=coster,
            appender=append,
        )
        return rc, result, order

    def test_line_is_appended_after_the_state_and_before_removal(self):
        priced = []

        def coster(sid, _notes):
            priced.append(sid)
            return self.LINE

        events: list[str] = []
        rc, result, order = self._close(
            ns(session_id="sid-1"),
            coster,
            writer=lambda *_: events.append(f"write after {len(priced)} pricing"),
            appender=lambda *_: events.append("append"),
        )
        self.assertEqual(rc, 0, result)
        self.assertEqual(priced, ["sid-1"])
        # Priced before the write, appended only after it, removed last.
        self.assertEqual(events, ["write after 1 pricing", "append"])
        self.assertEqual(order, ["append", "remove"])
        self.assertEqual(result["cost_line"], self.LINE)

    def test_the_brief_rides_the_result_beside_the_line(self):
        briefed = []

        def briefer(sid):
            briefed.append(sid)
            return "Session sid-1: $72 · 140 turns.\n"

        for dry in (True, False):
            with self.subTest(dry_run=dry):
                briefed.clear()
                rc, result = close(
                    ns(session_id="sid-1", dry_run=dry),
                    run=FakeRun(),
                    writer=lambda *_: None,
                    pid=1000,
                    alive=lambda _pid: True,
                    coster=lambda *_: self.LINE,
                    appender=lambda *_: None,
                    briefer=briefer,
                )
                self.assertEqual(rc, 0, result)
                self.assertEqual(briefed, ["sid-1"])
                self.assertEqual(result["brief"], "Session sid-1: $72 · 140 turns.\n")

    def test_an_unpriced_session_has_no_brief_and_no_extra_note(self):
        def missing(_sid, *_):
            raise FileNotFoundError("no transcript")

        with mock.patch.object(close_session.session_metrics, "session_brief", missing):
            self.assertIsNone(close_session.brief_session("sid-x"))
        self.assertIsNone(close_session.brief_session(None))

    def test_no_session_id_appends_nothing(self):
        rc, result, order = self._close(ns(), close_session.price_session)
        self.assertEqual(rc, 0, result)
        self.assertNotIn("append", order)
        self.assertIsNone(result["cost_line"])
        self.assertTrue(any("no session id" in n for n in result["notes"]))

    def test_unresolvable_session_skips_the_line_and_says_so(self):
        def missing(_sid, *_):
            raise FileNotFoundError("no transcript sid-x.jsonl found")

        with mock.patch.object(
            close_session.session_metrics, "session_cost_line", missing
        ):
            rc, result, order = self._close(
                ns(session_id="sid-x"), close_session.price_session
            )
        self.assertEqual(rc, 0, result)
        self.assertNotIn("append", order)
        self.assertTrue(any("cost line skipped" in n for n in result["notes"]))

    def test_a_failed_append_is_a_note_not_a_refusal(self):
        def boom(*_):
            raise RuntimeError("linear down")

        rc, result, order = self._close(
            ns(session_id="sid-1"), lambda *_: self.LINE, appender=boom
        )
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["removed"])
        self.assertIsNone(result["cost_line"])
        self.assertTrue(any("not appended" in n for n in result["notes"]))

    def test_dry_run_prices_but_appends_nothing(self):
        rc, result, order = self._close(
            ns(session_id="sid-1", dry_run=True), lambda *_: self.LINE
        )
        self.assertEqual(rc, 0, result)
        self.assertNotIn("append", order)
        self.assertEqual(result["cost_line"], self.LINE)

    def test_failed_state_write_appends_nothing(self):
        rc, result, order = self._close(
            ns(session_id="sid-1"), lambda *_: self.LINE, writer=Writer(fail=True)
        )
        self.assertEqual(rc, 1)
        self.assertEqual(order, [])


class ParkTests(unittest.TestCase):
    OPEN = [{"number": 715, "state": "OPEN", "headRefOid": "abc123"}]
    BRIEF = (
        "spec…\n\n**Resume brief**: PR #715 green, held behind #717; owed: enqueue\n"
    )

    def _park(
        self,
        body=BRIEF,
        session_id=None,
        dry_run=False,
        no_exit=False,
        alive=lambda _pid: True,
        issue_state="In Progress",
        tier=None,
        **fake,
    ):
        fake.setdefault("prs", self.OPEN)
        runner = NotifyingRun(**fake)
        writer = Writer()
        appended: list[tuple] = []
        rc, result = close(
            ns(
                state=None,
                park=True,
                no_exit=no_exit,
                session_id=session_id,
                dry_run=dry_run,
            ),
            run=runner,
            writer=writer,
            state_reader=lambda _issue: issue_state,
            tier_reader=lambda _base, _worktree: tier,
            pid=1000,
            alive=alive,
            coster=lambda sid, _notes: f"cost {sid}\n" if sid else None,
            appender=lambda issue, line: appended.append((issue, line)),
            body_reader=lambda _issue: body,
        )
        return rc, result, runner, writer, appended

    def assert_untouched(self, runner, writer):
        self.assertEqual(writer.calls, [])
        for cmd in runner.calls:
            self.assertNotIn("remove", cmd)
            self.assertNotIn("-D", cmd)

    def test_park_succeeds_with_an_open_pr(self):
        rc, result, runner, writer, appended = self._park(session_id="sid-9")
        self.assertEqual(rc, 0, result)
        self.assertIsNone(result["refused"])
        self.assertTrue(result["park"])
        self.assertTrue(result["keep_worktree"])
        self.assertEqual(result["pr"]["number"], 715)
        self.assertFalse(result["state_written"])
        self.assertFalse(result["removed"])
        self.assertEqual(appended, [("ENG-1669", "cost sid-9\n")])
        self.assertEqual(result["cost_line"], "cost sid-9\n")
        self.assert_untouched(runner, writer)
        self.assertEqual(
            result["notifications"], "dismissed 0 notification(s), unsubscribed 0"
        )

    def test_park_of_an_in_review_session_with_an_open_pr_writes_in_progress(self):
        # A remote red, conflict or dequeue ends terminal: the way back.
        rc, result, _, writer, _ = self._park(issue_state="In Review")
        self.assertEqual(rc, 0, result)
        self.assertEqual(writer.calls, [("ENG-1669", "In Progress", False)])
        self.assertIn("left terminal", " ".join(result["notes"]))

    def test_an_advisor_worktree_park_writes_no_state(self):
        rc, result, _, writer, _ = self._park(issue_state="In Review", tier="advisor")
        self.assertEqual(rc, 0, result)
        self.assertEqual(writer.calls, [])

    def test_a_merged_prs_park_stays_in_review(self):
        brief = "spec\n\n**Resume brief**: next step, finish the tail\n"
        merged = [{"number": 503, "state": "MERGED", "headRefOid": "x"}]
        rc, result, _, writer, _ = self._park(
            body=brief, prs=merged, issue_state="In Review"
        )
        self.assertEqual(rc, 0, result)
        self.assertEqual(writer.calls, [])

    def test_a_failed_state_write_on_a_park_is_a_note_never_a_refusal(self):
        def boom(_issue):
            raise RuntimeError("linear down")

        rc, result = close(
            ns(state=None, park=True, no_exit=False, session_id=None, dry_run=False),
            run=NotifyingRun(prs=self.OPEN),
            writer=Writer(),
            state_reader=boom,
            tier_reader=lambda _b, _w: None,
            pid=1000,
            alive=lambda _pid: True,
            coster=lambda sid, _notes: None,
            body_reader=lambda _issue: self.BRIEF,
        )
        self.assertEqual(rc, 0, result)
        self.assertTrue(any("terminal state not left" in n for n in result["notes"]))

    def test_park_marks_its_own_prs_threads_done_and_keeps_the_subscription(self):
        rc, result, runner, _, _ = self._park(threads=[("t1", 715), ("t2", 777)])
        self.assertEqual(rc, 0, result)
        writes = [c[3:5] for c in runner.calls if c[:3] == ["gh", "api", "-X"]]
        # Only the held PR's thread, and never an ignore: the PR is open.
        self.assertEqual(writes, [["DELETE", "/notifications/threads/t1"]])
        self.assertEqual(
            result["notifications"], "dismissed 1 notification(s), unsubscribed 0"
        )

    def test_a_failed_park_dismissal_is_a_note_never_a_refusal(self):
        rc, result, *_ = self._park(threads=[("t1", 715)], delete_fails=["t1"])
        self.assertEqual(rc, 0, result)
        self.assertIsNone(result["refused"])
        self.assertTrue(any(n.startswith("notifications:") for n in result["notes"]))

    def test_park_dry_run_appends_nothing(self):
        rc, result, runner, writer, appended = self._park(
            session_id="s", dry_run=True, threads=[("t1", 715)]
        )
        self.assertEqual(rc, 0, result)
        self.assertEqual(appended, [])
        self.assertEqual(result["cost_line"], "cost s\n")
        self.assertEqual(writer.calls, [])
        self.assertFalse([c for c in runner.calls if c[:3] == ["gh", "api", "-X"]])

    def test_park_refuses_a_dirty_tree(self):
        rc, result, runner, writer, appended = self._park(status=" M src/lib.rs\n")
        self.assertEqual(rc, 1)
        self.assertIn("uncommitted", result["refused"])
        self.assertEqual(appended, [])
        self.assert_untouched(runner, writer)

    def test_park_refuses_an_unpushed_commit(self):
        rc, result, runner, writer, appended = self._park(unpushed="2")
        self.assertEqual(rc, 1)
        self.assertIn("unpushed", result["refused"])
        self.assertEqual(appended, [])
        self.assert_untouched(runner, writer)

    def test_park_refuses_without_a_brief(self):
        rc, result, _, writer, appended = self._park(body="spec only\n")
        self.assertEqual(rc, 1)
        self.assertIn("needs a resume brief", result["refused"])
        self.assertEqual((writer.calls, appended), ([], []))

    def test_park_refuses_a_brief_for_another_pr(self):
        stale = "**Resume brief**: PR #600 held behind #599\n"
        rc, result, *_ = self._park(body=stale)
        self.assertEqual(rc, 1)
        self.assertIn("does not name PR #715", result["refused"])

    def test_park_refuses_an_unreadable_body(self):
        def boom(_issue):
            raise RuntimeError("linear down")

        rc, result = close(
            ns(state=None, park=True),
            run=FakeRun(prs=self.OPEN),
            writer=Writer(),
            pid=1000,
            body_reader=boom,
        )
        self.assertEqual(rc, 1)
        self.assertIn("could not read the issue body", result["refused"])

    def test_park_with_no_open_pr_needs_only_a_brief(self):
        # The wind-down's pauser before its PR (and a chore by design): the
        # brief carries the next step and names no PR.
        brief = "spec\n\n**Resume brief**: next step, finish the parser tests\n"
        for prs in ([], [{"number": 503, "state": "MERGED", "headRefOid": "x"}]):
            with self.subTest(prs=prs):
                rc, result, runner, writer, _ = self._park(body=brief, prs=prs)
                self.assertEqual(rc, 0, result)
                self.assertIsNone(result["pr"])
                self.assertIn("no PR open", " ".join(result["notes"]))
                self.assert_untouched(runner, writer)

    def test_park_with_no_open_pr_reads_no_notifications(self):
        brief = "spec\n\n**Resume brief**: next step, finish the parser tests\n"
        rc, result, runner, *_ = self._park(body=brief, prs=[], threads=[("t1", 9)])
        self.assertEqual(rc, 0, result)
        self.assertIsNone(result["notifications"])
        self.assertFalse([c for c in runner.calls if c[:2] == ["gh", "api"]])

    def test_park_with_no_open_pr_still_needs_a_brief(self):
        rc, result, *_ = self._park(body="spec only\n", prs=[])
        self.assertEqual(rc, 1)
        self.assertIn("needs a resume brief", result["refused"])

    def test_park_with_no_open_pr_still_needs_a_clean_tree(self):
        rc, result, *_ = self._park(prs=[], status=" M src/lib.rs\n")
        self.assertEqual(rc, 1)
        self.assertIn("uncommitted", result["refused"])

    def test_park_refuses_a_state(self):
        rc, result, _, writer = run_close(ns(state="In Review", park=True))
        self.assertEqual(rc, 1)
        self.assertIn("drop --state", result["refused"])
        self.assertEqual(writer.calls, [])

    def test_done_and_canceled_with_an_open_pr_still_refuse(self):
        for state in ("Done", "Canceled"):
            for keep in (False, True):
                rc, result, runner, writer = run_close(
                    ns(state=state, keep_worktree=keep), prs=self.OPEN
                )
                self.assertEqual(rc, 1, (state, keep))
                self.assertIn("#715 is still open", result["refused"])
                self.assert_untouched(runner, writer)

    def test_no_state_without_park_refuses(self):
        rc, result, _, writer = run_close(ns(state=None))
        self.assertEqual(rc, 1)
        self.assertIn("--state is required", result["refused"])
        self.assertEqual(writer.calls, [])

    def test_cli_parses_park_without_state(self):
        args = close_session.parse_args(["close_session.py", "--park"])
        self.assertTrue(args.park)
        self.assertFalse(args.no_exit)
        self.assertIsNone(args.state)

    def test_park_names_its_own_client_from_the_lock(self):
        rc, result, *_ = self._park()
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["client_pid"], SESSION_PID)
        self.assertTrue(any("ending the client" in n for n in result["notes"]))

    def test_no_exit_leaves_the_client(self):
        # No lock to read a client from, and none needed.
        unlocked = PORCELAIN.replace(f"locked {LOCK}\n", "")
        rc, result, *_ = self._park(no_exit=True, porcelain=unlocked)
        self.assertEqual(rc, 0, result)
        self.assertIsNone(result["client_pid"])

    def test_park_refuses_when_the_client_is_unknown(self):
        # No lock, and no ancestor runs the client.
        unlocked = PORCELAIN.replace(f"locked {LOCK}\n", "")
        rc, result, _, writer, appended = self._park(
            session_id="s", porcelain=unlocked, comms={999: "zsh", SESSION_PID: "login"}
        )
        self.assertEqual(rc, 1)
        # The refusal names the whole call shape, not just the flag.
        self.assertIn("close_session.py --park --no-exit", result["refused"])
        self.assertEqual((writer.calls, appended), ([], []))

    def test_a_park_after_a_resume_ends_the_client_from_its_own_process(self):
        # `claude --resume` in an existing worktree writes no lock, so the
        # client is read from the ancestry: the nearest `claude`, not one
        # above it that launched a nested session.
        unlocked = PORCELAIN.replace(f"locked {LOCK}\n", "")
        rc, result, runner, writer, appended = self._park(
            session_id="s",
            porcelain=unlocked,
            parents={1000: 999, 999: SESSION_PID, SESSION_PID: 77, 77: 1},
            comms={SESSION_PID: "/Users/x/.local/bin/claude", 999: "zsh", 77: "claude"},
        )
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["client_pid"], SESSION_PID)
        notes = " ".join(result["notes"])
        self.assertIn("no session lock (a resumed session)", notes)
        self.assertIn(f"ending the client (pid {SESSION_PID})", notes)
        self.assertEqual(len(appended), 1)
        self.assert_untouched(runner, writer)

    def test_a_park_with_no_lock_refuses_a_client_running_elsewhere(self):
        # The nearest `claude` runs in another tree (its shell cd'd here): with
        # no lock tying it to this worktree, it is never the kill target.
        unlocked = PORCELAIN.replace(f"locked {LOCK}\n", "")
        for directories in ({SESSION_PID: "/repo/dropset"}, {}):
            with self.subTest(directories=directories):
                rc, result, _, writer, appended = self._park(
                    session_id="s", porcelain=unlocked, directories=directories
                )
                self.assertEqual(rc, 1)
                self.assertIn("not this worktree", result["refused"])
                self.assertIn("--park --no-exit", result["refused"])
                self.assertEqual((writer.calls, appended), ([], []))

    # The lock's pid is neither this process's ancestor nor running.
    STALE = {"parents": {1000: 999, 999: 1}, "alive": lambda _pid: False}

    def unlocks(self, runner):
        return [c for c in runner.calls if c[3:5] == ["worktree", "unlock"]]

    def test_park_releases_a_stale_lock_and_ends_no_client(self):
        rc, result, runner, writer, appended = self._park(session_id="s", **self.STALE)
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["stale_lock"], SESSION_PID)
        self.assertIsNone(result["client_pid"])
        self.assertEqual(
            self.unlocks(runner), [["git", "-C", BASE, "worktree", "unlock", TREE]]
        )
        notes = " ".join(result["notes"])
        self.assertIn(f"stale session lock from pid {SESSION_PID}", notes)
        self.assertIn("released", notes)
        self.assertIn("close the tab by hand", notes)
        self.assertNotIn("ending the client", notes)
        self.assertEqual(len(appended), 1)
        self.assert_untouched(runner, writer)

    def test_park_dry_run_releases_no_stale_lock(self):
        rc, result, runner, *_ = self._park(dry_run=True, **self.STALE)
        self.assertEqual(rc, 0, result)
        self.assertEqual(self.unlocks(runner), [])
        self.assertIn("would be released", " ".join(result["notes"]))

    def test_park_reports_a_failed_stale_release(self):
        rc, result, *_ = self._park(unlock_rc=1, **self.STALE)
        self.assertEqual(rc, 0, result)
        self.assertIn("not released: unlock: no", " ".join(result["notes"]))

    def test_park_refuses_another_sessions_lock(self):
        for no_exit in (False, True):
            with self.subTest(no_exit=no_exit):
                rc, result, _, writer, appended = self._park(
                    session_id="s", no_exit=no_exit, parents={1000: 999, 999: 1}
                )
                self.assertEqual(rc, 1)
                self.assertIn("another live process", result["refused"])
                self.assertEqual((writer.calls, appended), ([], []))

    def test_park_refuses_a_lock_naming_a_non_client_ancestor(self):
        # A hand-edited lock naming the shell above the tool: an ancestor, but
        # not the client, so never the kill target.
        shell_lock = LOCK.replace(f"pid {SESSION_PID}", "pid 999")
        rc, result, _, writer, appended = self._park(
            session_id="s", porcelain=PORCELAIN.replace(LOCK, shell_lock)
        )
        self.assertEqual(rc, 1)
        self.assertIn("runs 'zsh', not 'claude'", result["refused"])
        self.assertEqual((writer.calls, appended), ([], []))

    def test_no_exit_on_a_live_handoff_refuses(self):
        rc, result, _, writer = run_close(
            ns(state="In Review", keep_worktree=True, no_exit=True)
        )
        self.assertEqual(rc, 1)
        self.assertIn("--no-exit applies only to --park", result["refused"])
        self.assertEqual(writer.calls, [])

    def test_a_failed_cost_append_keeps_the_client(self):
        def boom(_issue, _line):
            raise RuntimeError("linear down")

        rc, result = close(
            ns(state=None, park=True, session_id="s"),
            run=FakeRun(prs=self.OPEN),
            writer=Writer(),
            pid=1000,
            coster=lambda *_: "cost\n",
            appender=boom,
            body_reader=lambda _issue: self.BRIEF,
        )
        # rc 1 is what stops main() from killing the client.
        self.assertEqual(rc, 1)
        self.assertIsNone(result["cost_line"])
        self.assertTrue(any("client left running" in n for n in result["notes"]))

    def test_a_park_carries_the_brief(self):
        rc, result = close(
            ns(state=None, park=True, session_id="s", dry_run=True),
            run=FakeRun(prs=self.OPEN),
            writer=Writer(),
            pid=1000,
            coster=lambda *_: "cost\n",
            appender=lambda *_: None,
            body_reader=lambda _issue: self.BRIEF,
            briefer=lambda sid: f"Session {sid}: $1.\n",
        )
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["brief"], "Session s: $1.\n")


class BriefVerdictTests(unittest.TestCase):
    def test_forms_that_name_the_pr(self):
        for brief in (
            "**Resume brief**: PR #715 held behind #717",
            "Resume brief: [PR 715](https://github.com/o/r/pull/715)",
            "resume brief — https://github.com/o/r/pull/715 waits on 717",
        ):
            close_session.brief_verdict(f"spec\n\n{brief}\n", 715)

    def test_a_longer_number_does_not_match(self):
        with self.assertRaisesRegex(Refusal, "does not name PR #715"):
            close_session.brief_verdict("**Resume brief**: PR #7150\n", 715)

    def test_a_later_paragraph_cannot_vouch_for_a_stale_brief(self):
        body = "**Resume brief**: PR #600 held behind #599\n\n- [ ] reopened as #715\n"
        with self.assertRaisesRegex(Refusal, "does not name PR #715"):
            close_session.brief_verdict(body, 715)

    def test_the_last_brief_wins(self):
        body = "Resume brief: PR #715\n\nResume brief: PR #800\n"
        close_session.brief_verdict(body, 800)
        with self.assertRaises(Refusal):
            close_session.brief_verdict(body, 715)

    def test_no_pr_needs_only_a_brief(self):
        close_session.brief_verdict("Resume brief: next, the parser tests\n", None)
        with self.assertRaisesRegex(Refusal, "needs a resume brief"):
            close_session.brief_verdict("spec only\n", None)

    def test_no_pr_refuses_a_brief_that_is_not_last(self):
        # An earlier park's brief, its cost line after it; or spec prose.
        for body in (
            "**Resume brief**: PR #600 waits\n\ncost $1.20\n",
            "The stand-down appends a resume brief.\n\n## History\n\nfiled\n",
        ):
            with self.subTest(body=body):
                with self.assertRaisesRegex(Refusal, "last paragraph"):
                    close_session.brief_verdict(body, None)
        close_session.brief_verdict("spec\n\n**Resume brief**: next step\n\n", None)

    def test_an_admitted_spec_needs_its_linear_home_in_the_brief(self):
        home = "**Resume brief**: next, ratify; the spec is a comment on this issue\n"
        close_session.brief_verdict(home, None, ["spec.md"])
        # The home named outside the brief paragraph does not vouch.
        body = "The spec lives in a Linear comment.\n\n**Resume brief**: next step\n"
        with self.assertRaisesRegex(Refusal, "untracked spec.md.*resume brief"):
            close_session.brief_verdict(body, None, ["spec.md"])


ADVISOR_STATUS = "?? spec.md\n?? .claude/tools/__pycache__/\n"
SPEC_HOME = "**Spec**: posted as a comment on this issue\n"


class AdvisorSpecTests(unittest.TestCase):
    """The advisor-tier carve-out: an untracked root spec file never blocks a
    park, an In Review handoff or a Done close, and nothing else is let
    through."""

    def _close(self, args, tier="advisor", body=SPEC_HOME, **fake):
        fake.setdefault("status", ADVISOR_STATUS)
        runner = FakeRun(**fake)
        writer = Writer()
        rc, result = close(
            args,
            run=runner,
            writer=writer,
            pid=1000,
            alive=lambda _pid: True,
            coster=lambda _sid, _notes: None,
            appender=lambda _issue, _line: None,
            body_reader=lambda _issue: body,
            tier_reader=lambda _base, _tree: tier,
        )
        return rc, result, runner, writer

    def _park(self, body=f"{SPEC_HOME}\n**Resume brief**: spec in Linear\n", **kw):
        kw.setdefault("prs", [])
        return self._close(ns(state=None, park=True, no_exit=True), body=body, **kw)

    def test_admitted_untracked_reads_only_root_files_on_the_advisor_tier(self):
        admit = close_session.admitted_untracked
        runner = FakeRun(status=ADVISOR_STATUS)
        self.assertEqual(admit(runner, "advisor", TREE), ["spec.md"])
        for tier in ("executor", "helper", None):
            with self.subTest(tier=tier):
                self.assertEqual(admit(runner, tier, TREE), [])
        for status in (
            " M a.py\n?? spec.md\n",
            "?? docs/spec.md\n",
            "?? notes/\n",
            '?? "sp ec.md"\n',
            "",
        ):
            with self.subTest(status=status):
                self.assertEqual(admit(FakeRun(status=status), "advisor", TREE), [])

    def test_park_admits_the_spec_and_names_it(self):
        rc, result, _, writer = self._park()
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["admitted"], ["spec.md"])
        self.assertTrue(any("spec.md" in n for n in result["notes"]))
        self.assertEqual(writer.calls, [])

    def test_park_refuses_a_brief_without_the_spec_home(self):
        rc, result, *_ = self._park(body="**Resume brief**: next step\n")
        self.assertEqual(rc, 1)
        self.assertIn("where the spec lives in Linear", result["refused"])

    def test_every_other_dirty_tree_still_refuses(self):
        cases = {
            "advisor, tracked change": (
                {"status": " M a.py\n?? spec.md\n"},
                "uncommitted",
            ),
            "advisor, nested file": ({"status": "?? docs/spec.md\n"}, "uncommitted"),
            "advisor, unpushed commit": ({"unpushed": "2"}, "2 unpushed commit(s)"),
            "task, untracked file": ({"tier": "executor"}, "uncommitted"),
            "no marker, untracked file": ({"tier": None}, "uncommitted"),
        }
        modes = {
            "park": self._park,
            "in review": lambda **kw: self._close(
                ns(state="In Review", keep_worktree=True), **kw
            ),
            "done": lambda **kw: self._close(ns(), **kw),
        }
        for mode, call in modes.items():
            for name, (fake, why) in cases.items():
                with self.subTest(mode=mode, case=name):
                    rc, result, runner, writer = call(**fake)
                    self.assertEqual(rc, 1, result)
                    self.assertIn(why, result["refused"])
                    self.assertEqual(writer.calls, [])
                    self.assertFalse([c for c in runner.calls if c[0] == "rm"])

    def test_in_review_handoff_admits_the_spec_and_keeps_it(self):
        rc, result, runner, writer = self._close(
            ns(state="In Review", keep_worktree=True)
        )
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["admitted"], ["spec.md"])
        self.assertTrue(any("spec.md" in n for n in result["notes"]))
        self.assertEqual(writer.calls, [("ENG-1669", "In Review", False)])
        self.assertFalse([c for c in runner.calls if c[0] == "rm"])

    def test_done_close_deletes_the_spec_by_name_then_removes_without_force(self):
        rc, result, runner, writer = self._close(ns())
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["removed"])
        self.assertEqual(writer.calls, [("ENG-1669", "Done", False)])
        rm = [i for i, c in enumerate(runner.calls) if c[0] == "rm"]
        self.assertEqual(runner.calls[rm[0]], ["rm", "--", f"{TREE}/spec.md"])
        removal = next(
            i for i, c in enumerate(runner.calls) if c[3:5] == ["worktree", "remove"]
        )
        self.assertLess(rm[0], removal)
        self.assertNotIn("--force", runner.calls[removal])
        unlock = next(
            i for i, c in enumerate(runner.calls) if c[3:5] == ["worktree", "unlock"]
        )
        self.assertLess(unlock, rm[0])
        self.assertEqual(result["admitted"], ["spec.md"])
        self.assertTrue(any("spec.md" in n for n in result["notes"]))

    def test_a_failed_unlock_keeps_the_spec(self):
        rc, result, runner, _ = self._close(ns(), unlock_rc=1)
        self.assertEqual(rc, 2, result)
        self.assertFalse([c for c in runner.calls if c[0] == "rm"])

    def test_a_failed_delete_is_a_note_and_the_removal_refuses(self):
        rc, result, runner, _ = self._close(ns(), rm_rc=1, remove_rc=1)
        self.assertEqual(rc, 2, result)
        self.assertFalse(result["removed"])
        # The refused removal restores the session's lock.
        self.assertIn(
            ["git", "-C", BASE, "worktree", "lock", "--reason", LOCK, TREE],
            runner.calls,
        )
        self.assertTrue(
            any("admitted file removal failed" in n for n in result["notes"])
        )

    def test_an_unreadable_tier_marker_admits_nothing(self):
        def broken(_base, _tree):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")

        runner = FakeRun(status=ADVISOR_STATUS)
        rc, result = close(
            ns(), run=runner, writer=Writer(), pid=1000, tier_reader=broken
        )
        self.assertEqual(rc, 1)
        self.assertIn("uncommitted", result["refused"])

    def test_handoff_and_done_refuse_a_body_without_the_spec_home(self):
        for args in (ns(state="In Review", keep_worktree=True), ns()):
            with self.subTest(state=args.state):
                rc, result, _, writer = self._close(args, body="spec draft\n")
                self.assertEqual(rc, 1)
                self.assertIn("the issue body must say", result["refused"])
                self.assertEqual(writer.calls, [])

    def test_the_refusal_names_every_accepted_form(self):
        _, result, _, _ = self._close(ns(), body="spec draft\n")
        for form in close_session.SPEC_HOME_FORMS:
            with self.subTest(form=form):
                self.assertIn(repr(form), result["refused"])
                # The refusal never advertises a wording the gate rejects.
                self.assertTrue(close_session.names_spec_home(f"**Spec**: {form}"))
        self.assertIn("this issue's body", result["refused"])

    def test_the_verbatim_example_appended_passes_the_close(self):
        """Two architect closes were refused twice each, re-appending a
        guessed wording: the refusal's own line, appended, must pass."""
        _, refused, _, _ = self._close(ns(), body="spec draft\n")
        example = close_session.SPEC_HOME_EXAMPLE
        self.assertIn(repr(example), refused["refused"])
        self.assertIn(f'--text "{example}"', refused["refused"])
        rc, result, _, _ = self._close(ns(), body=f"spec draft\n\n{example}\n")
        self.assertIsNone(result["refused"])
        self.assertEqual(rc, 0)

    def test_the_park_refusal_points_into_the_brief(self):
        refusal = str(close_session.spec_home_refusal("the resume brief", ["s.md"]))
        self.assertIn("fresh resume brief", refusal)
        self.assertNotIn("--text", refusal)

    def test_the_natural_issue_body_wordings_are_accepted(self):
        """The wordings five architect sessions were refused for."""
        for body in (
            "**Spec**: this issue's body\n",
            "**Spec**: this issue’s body\n",
            "**Spec**: the issue's body, above\n",
            "The spec lives in this issue.\n",
            "**Spec**: the Design spec section below\n",
            "**Spec**: the body of this issue\n",
            "**Spec**: this issue's description\n",
            "**Spec**: this issue\n",
        ):
            with self.subTest(body=body):
                self.assertTrue(close_session.names_spec_home(body))
                rc, result, _, _ = self._close(ns(), body=body)
                self.assertIsNone(result["refused"])
                self.assertEqual(rc, 0)

    def test_a_home_without_a_spec_mention_is_still_refused(self):
        self.assertFalse(close_session.names_spec_home("see this issue's body"))

    def test_a_spec_merely_for_this_issue_is_refused(self):
        """A filed architect body says this before any spec exists."""
        self.assertFalse(
            close_session.names_spec_home("Write a design spec for this issue.")
        )


def failing_append(_issue, _line):
    raise RuntimeError("linear down")


class DoneEndsClientTests(unittest.TestCase):
    """A Done or Canceled close ends its own client, as a park does."""

    def test_a_done_close_names_its_client_from_the_lock(self):
        rc, result, _, _ = run_close()
        self.assertEqual(rc, 0, result)
        self.assertEqual((result["client_pid"], result["end"]), (SESSION_PID, True))
        self.assertIn("ending the client", " ".join(result["notes"]))

    def test_a_kept_worktree_still_ends_its_client(self):
        rc, result, _, _ = run_close(ns(keep_worktree=True))
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["client_pid"], SESSION_PID)

    def test_an_unknown_client_refuses_before_the_write(self):
        unlocked = PORCELAIN.replace(f"locked {LOCK}\n", "")
        for name, porcelain, why in (
            ("no lock, no client", unlocked, "--no-exit"),
            ("a foreign lock", PORCELAIN, "another live process"),
        ):
            with self.subTest(name):
                rc, result, _, writer = run_close(
                    ns(keep_worktree=True), porcelain=porcelain, parents={1000: 1}
                )
                self.assertEqual(rc, 1)
                self.assertIn(why, result["refused"])
                self.assertEqual(writer.calls, [])

    def test_a_stale_lock_ends_the_nearest_client_in_the_tree(self):
        rc, result, _, _ = run_close(
            alive=lambda pid: pid != SESSION_PID,
            parents={1000: 999, 999: 5000, 5000: 1},
            comms={5000: "claude", 999: "zsh"},
            directories={5000: TREE},
        )
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["client_pid"], 5000)

    def test_a_canceled_close_ends_its_client_too(self):
        rc, result, _, _ = run_close(ns(state="Canceled"))
        self.assertEqual(rc, 0, result)
        self.assertEqual((result["client_pid"], result["end"]), (SESSION_PID, True))

    def test_no_exit_on_a_done_close_names_no_client(self):
        rc, result, _, _ = run_close(ns(no_exit=True))
        self.assertEqual(rc, 0, result)
        # The last step still runs (end); only the client is kept.
        self.assertEqual((result["client_pid"], result["end"]), (None, True))

    def test_a_handoff_ends_no_client(self):
        rc, result, _, _ = run_close(ns(state="In Review", keep_worktree=True))
        self.assertEqual(rc, 0, result)
        self.assertEqual((result["client_pid"], result["end"]), (None, False))

    def test_a_failed_cost_append_keeps_the_client(self):
        rc, result = close(
            ns(session_id="s"),
            run=FakeRun(),
            writer=Writer(),
            pid=1000,
            coster=lambda *_: "cost\n",
            appender=failing_append,
        )
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["state_written"])
        # The client is kept; the tab is still signalled and the close logged.
        self.assertEqual((result["client_pid"], result["end"]), (None, True))
        self.assertIn(close_session.KEPT_ALIVE, result["notes"])


def end_ns(**kw):
    return ns(**{"end": True, "state": None, "leftovers_file": None, **kw})


PAUSE_BRIEF = "Spec.\n\n**Resume brief**: next, rerun the audit."


def run_end(args, appender=lambda *_: None, writer=None, body=PAUSE_BRIEF, **fake):
    fake = {"cwd_top": BASE, "directories": {SESSION_PID: BASE}, **fake}
    runner, writer = FakeRun(**fake), writer or Writer()
    rc, result = close(
        args,
        run=runner,
        writer=writer,
        pid=1000,
        coster=lambda *_: "cost\n",
        appender=appender,
        body_reader=lambda _issue: body,
        briefer=lambda _sid: "brief",
    )
    return rc, result, writer


class EndTests(unittest.TestCase):
    """``--end``: the no-worktree end of a chore or a daily role."""

    def test_a_chore_done_writes_then_appends_then_names_its_client(self):
        order = []

        def writer(issue, state, dry):
            order.append(("write", issue, state, dry))

        def appender(issue, line):
            order.append(("append", issue, line))

        rc, result, _ = run_end(
            end_ns(state="Done", issue="ENG-5"), appender=appender, writer=writer
        )
        self.assertEqual(rc, 0, result)
        self.assertEqual(
            order, [("write", "ENG-5", "Done", False), ("append", "ENG-5", "cost\n")]
        )
        self.assertEqual((result["client_pid"], result["end"]), (SESSION_PID, True))
        self.assertTrue(result["state_written"])
        self.assertEqual(result["worktree"], BASE)

    def test_a_stand_down_writes_nothing_and_prints_the_cost_line(self):
        appended = []
        rc, result, writer = run_end(end_ns(), appender=lambda *a: appended.append(a))
        self.assertEqual(rc, 0, result)
        self.assertEqual((writer.calls, appended), ([], []))
        self.assertEqual((result["cost_line"], result["brief"]), ("cost\n", "brief"))
        self.assertEqual(result["client_pid"], SESSION_PID)

    def test_a_chore_pause_writes_no_state_appends_and_ends_its_client(self):
        # The chore's pause (a no at its close ask, a wind-down or a blocked
        # stand-down): the issue keeps its state, its cost line lands, and the
        # client is named so main signals the tab and then ends it.
        appended = []
        rc, result, writer = run_end(
            end_ns(issue="ENG-5"), appender=lambda *a: appended.append(a)
        )
        self.assertEqual(rc, 0, result)
        self.assertEqual(writer.calls, [])
        self.assertEqual(appended, [("ENG-5", "cost\n")])
        self.assertFalse(result["state_written"])
        self.assertEqual((result["client_pid"], result["end"]), (SESSION_PID, True))

    def test_a_pause_without_a_last_paragraph_brief_refuses_and_keeps_the_client(
        self,
    ):
        # A pause is resumed from its brief, so --end without one would end
        # the client with nothing to resume from: the park's no-PR rule. A
        # re-run after a --no-exit pause meets the second case, its cost line
        # now after the brief, and needs a fresh brief.
        bodies = {
            "no brief": "Spec only.",
            "a cost line after the brief": PAUSE_BRIEF + "\n\n**Cost actual**: $1",
        }
        for name, body in bodies.items():
            with self.subTest(name):
                appended = []
                rc, result, writer = run_end(
                    end_ns(issue="ENG-5"),
                    appender=lambda *a: appended.append(a),
                    body=body,
                )
                self.assertEqual(rc, 1)
                self.assertIn("resume brief", result["refused"])
                self.assertIn("then run --end again", result["refused"])
                self.assertEqual((writer.calls, appended), ([], []))
                self.assertEqual((result["client_pid"], result["end"]), (None, False))

    def test_an_unread_body_refuses_the_pause_and_keeps_the_client(self):
        def unreadable(_issue):
            raise OSError("linear down")

        appended = []
        runner = FakeRun(cwd_top=BASE, directories={SESSION_PID: BASE})
        rc, result = close(
            end_ns(issue="ENG-5"),
            run=runner,
            writer=Writer(),
            pid=1000,
            coster=lambda *_: "cost\n",
            appender=lambda *a: appended.append(a),
            body_reader=unreadable,
            briefer=lambda _sid: None,
        )
        self.assertEqual(rc, 1)
        self.assertIn("could not read the issue body: linear down", result["refused"])
        self.assertEqual(appended, [])
        self.assertEqual((result["client_pid"], result["end"]), (None, False))

    def test_an_end_with_a_state_or_no_issue_reads_no_brief(self):
        def boom(_issue):
            raise AssertionError("this --end must not read the body")

        for name, args in {
            "with a state": end_ns(state="Done", issue="ENG-5"),
            "a daily stand-down": end_ns(),
        }.items():
            with self.subTest(name):
                runner = FakeRun(cwd_top=BASE, directories={SESSION_PID: BASE})
                rc, result = close(
                    args,
                    run=runner,
                    writer=Writer(),
                    pid=1000,
                    coster=lambda *_: None,
                    appender=lambda *_: None,
                    body_reader=boom,
                    briefer=lambda _sid: None,
                )
                self.assertEqual(rc, 0, result)
                self.assertEqual(result["client_pid"], SESSION_PID)

    def test_the_chore_skill_pauses_through_the_end_never_a_bare_signal(self):
        # A parked mark on a client left running is repainted by its hooks,
        # so the chore's pause must be the call the test above covers.
        root = Path(close_session.__file__).resolve().parents[2]
        skill = (root / ".claude/skills/chore/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("close_session.py --end --issue ENG-<n>\n", skill)
        self.assertNotIn("--signal-parked", skill)

    def test_an_unknown_or_elsewhere_client_refuses_before_any_write(self):
        cases = {
            "no client": {"parents": {1000: 1}},
            "client elsewhere": {"directories": {SESSION_PID: "/elsewhere"}},
        }
        for name, fake in cases.items():
            with self.subTest(name):
                rc, result, writer = run_end(
                    end_ns(state="Done", issue="ENG-5"), **fake
                )
                self.assertEqual(rc, 1)
                self.assertIn("--no-exit", result["refused"])
                self.assertEqual(writer.calls, [])

    def test_no_exit_writes_and_names_no_client(self):
        rc, result, writer = run_end(
            end_ns(state="Done", issue="ENG-5", no_exit=True), parents={1000: 1}
        )
        self.assertEqual(rc, 0, result)
        self.assertEqual(len(writer.calls), 1)
        self.assertEqual((result["client_pid"], result["end"]), (None, True))

    def test_a_failed_write_or_append_exits_1_so_the_client_stays(self):
        rc, result, _ = run_end(
            end_ns(state="Done", issue="ENG-5"), writer=Writer(fail=True)
        )
        self.assertEqual(rc, 1)
        self.assertIn("state write failed", result["refused"])
        rc, result, _ = run_end(
            end_ns(state="Done", issue="ENG-5"), appender=failing_append
        )
        # The state landed: the client is kept, the last step still runs.
        self.assertEqual(rc, 0)
        self.assertEqual((result["client_pid"], result["end"]), (None, True))
        self.assertIn(close_session.KEPT_ALIVE, result["notes"])

    def test_a_dry_run_resolves_the_state_and_appends_nothing(self):
        appended = []
        rc, result, writer = run_end(
            end_ns(state="Done", issue="ENG-5", dry_run=True),
            appender=lambda *a: appended.append(a),
        )
        self.assertEqual(rc, 0, result)
        self.assertEqual(writer.calls, [("ENG-5", "Done", True)])
        self.assertEqual(appended, [])
        self.assertFalse(result["state_written"])

    def test_bad_shapes_refuse(self):
        cases = {
            "state without issue": (end_ns(state="Done"), "needs --issue"),
            "bad issue": (end_ns(issue="5"), "must be ENG-###"),
            "with a ledger": (
                ns(end=True, state="Done", issue="ENG-5"),
                "--leftovers-file",
            ),
            "with a park": (end_ns(park=True), "--leftovers-file"),
            "with a kept worktree": (end_ns(keep_worktree=True), "--keep-worktree"),
        }
        for name, (args, why) in cases.items():
            with self.subTest(name):
                rc, result, writer = run_end(args)
                self.assertEqual(rc, 1)
                self.assertIn(why, result["refused"])
                self.assertEqual(writer.calls, [])

    def test_a_detached_base_checkout_still_ends(self):
        # The base is the first worktree entry, not the one on main.
        detached = PORCELAIN.replace("branch refs/heads/main\n", "detached\n", 1)
        rc, result, writer = run_end(
            end_ns(state="Done", issue="ENG-5"), porcelain=detached
        )
        self.assertEqual(rc, 0, result)
        self.assertEqual(len(writer.calls), 1)

    def test_a_worktree_client_that_cd_into_the_base_refuses(self):
        rc, result, writer = run_end(
            end_ns(state="Done", issue="ENG-5"), directories={SESSION_PID: TREE}
        )
        self.assertEqual(rc, 1)
        self.assertIn("runs in the worktree", result["refused"])
        self.assertEqual(writer.calls, [])

    def test_a_live_state_refuses(self):
        rc, result, writer = run_end(end_ns(state="In Review", issue="ENG-5"))
        self.assertEqual(rc, 1)
        self.assertIn("Done or Canceled", result["refused"])
        self.assertEqual(writer.calls, [])

    def test_a_worktree_or_a_failed_toplevel_refuses(self):
        # A worktree has gates --end would skip; it closes with --state.
        for name, fake, why in (
            ("a worktree", {"cwd_top": TREE}, "only in the base checkout"),
            ("no checkout", {"cwd_top": ""}, "only in the base checkout"),
        ):
            with self.subTest(name):
                rc, result, writer = run_end(
                    end_ns(state="Done", issue="ENG-5"), **fake
                )
                self.assertEqual(rc, 1)
                self.assertIn(why, result["refused"])
                self.assertEqual(writer.calls, [])

    def test_a_daily_end_names_its_client_and_the_main_checkout(self):
        # The auditor's, scheduler's and curator's end: no issue, no state.
        rc, result, writer = run_end(end_ns())
        self.assertEqual(rc, 0, result)
        self.assertEqual(writer.calls, [])
        self.assertEqual((result["client_pid"], result["end"]), (SESSION_PID, True))
        self.assertEqual(result["main_checkout"], result["worktree"])
        self.assertNotIn("green", " ".join(result["notes"]))

    def test_the_tab_close_flag_is_gone(self):
        with mock.patch.object(close_session.sys, "stderr", io.StringIO()):
            with self.assertRaises(SystemExit):
                close_session.parse_args(
                    ["close_session.py", "--end", "--close-tab"], {}
                )

    def test_cli_parses_end(self):
        args = close_session.parse_args(
            ["close_session.py", "--end", "--state", "Done", "--issue", "ENG-5"], {}
        )
        self.assertTrue(args.end)


class SignalTabTests(unittest.TestCase):
    def test_the_signal_runs_and_a_failure_is_swallowed(self):
        calls = []
        misses = close_session.signal_tab(lambda: calls.append("signalled") or [])
        self.assertEqual((calls, misses), (["signalled"], []))

        def boom():
            raise RuntimeError("no iTerm")

        with mock.patch.object(close_session.sys, "stderr", io.StringIO()):
            misses = close_session.signal_tab(boom)  # never raises
        self.assertEqual(misses, ["tab signal failed: RuntimeError: no iTerm"])
        # The misses come back rather than being dropped.
        miss = ["could not mark /dev/ttys001"]
        self.assertEqual(close_session.signal_tab(lambda: miss), miss)

    # The machine-bound probes (the socket, iTerm's own Python, the caller's
    # tty) are the only stubs, appended to each copy: the paths stay real.
    STUBS = (
        "\npreflight = lambda: None\n"
        "bundled_interpreter = lambda: Path('/usr/bin/python3')\n"
        "caller_tty = lambda: '/dev/ttys999'\n"
    )

    def _checkout(self, root: Path) -> Path:
        """A stand-in checkout carrying the real iTerm tool and scripts."""
        here = Path(close_session.__file__).resolve().parent.parent
        for sub in ("tools", "scripts"):
            shutil.copytree(
                here / sub,
                root / ".claude" / sub,
                ignore=shutil.ignore_patterns("tests", "__pycache__"),
            )
        with open(root / ".claude/tools/iterm_api.py", "a", encoding="utf-8") as f:
            f.write(self.STUBS)
        return root

    def test_a_removed_tree_signals_from_the_main_checkout(self):
        # A removing Done close, end to end through main(): the iTerm module
        # this tool imported came from the session's tree, which the removal
        # deleted, yet the attend script and the driver file must resolve,
        # and both run, under the main checkout.
        tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.addCleanup(os.chdir, os.getcwd())
        tree = self._checkout(tmp / "tree")
        main = self._checkout(tmp / "main")
        path = tree / ".claude/tools/iterm_api.py"
        spec = importlib.util.spec_from_file_location("iterm_api_tree", path)
        stale = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(stale)
        # The tool runs inside the tree it removes: its own cwd goes too.
        os.chdir(tree)
        shutil.rmtree(tree)
        calls: list[tuple[list[str], str]] = []

        def run(argv, **_kw):
            calls.append(([str(a) for a in argv], os.getcwd()))
            out = '{"ok": true, "moved": true}' if "--_driver" in argv else ""
            return subprocess.CompletedProcess(argv, 0, out, "")

        result = {
            "dry_run": False,
            "client_pid": None,
            "end": True,
            "removed": True,
            "main_checkout": str(main),
            "notes": [],
        }
        err = io.StringIO()
        # The stubbed subprocess reaches no real tab, so the switch is off.
        dev_config_fixture.use(
            self, {**dev_config_fixture.LINEAR, "iterm.disabled": False}
        )
        env = dict(os.environ)
        with (
            mock.patch.object(close_session, "close", return_value=(0, result)),
            mock.patch.object(close_session, "parse_args"),
            mock.patch.object(close_session, "iterm_api", stale),
            mock.patch.object(subprocess, "run", run),
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(close_session.sys, "stdout", io.StringIO()),
            mock.patch.object(close_session.sys, "stderr", err),
        ):
            self.assertEqual(close_session.main(), 0)
        self.assertEqual(err.getvalue(), "")
        commands = [argv for argv, _ in calls]
        self.assertEqual(
            commands,
            [
                [
                    str(main / ".claude/scripts/iterm-attend.sh"),
                    "--tty",
                    "/dev/ttys999",
                    "--mark",
                    "--parked",
                ],
                [
                    "/usr/bin/python3",
                    str(main / ".claude/tools/iterm_api.py"),
                    "--_driver",
                ],
            ],
        )
        self.assertEqual({cwd for _, cwd in calls}, {str(main)})
        # The close log lands in the main checkout, the removed tree gone.
        log = main / close_session.CLOSE_LOG
        entry = json.loads(log.read_text(encoding="utf-8"))
        self.assertEqual((entry["marked"], entry["moved"]), (True, True))
        self.assertEqual(result["close_log"], str(log))


class LastStepTests(unittest.TestCase):
    """The shared last step's record: the result, the note, the close log
    and the detached child's tty line."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.log = self.tmp / close_session.CLOSE_LOG

    def _step(self, misses, **extra):
        result = {
            "park": False,
            "end": True,
            "issue": "ENG-5",
            "state": "Done",
            "worktree": str(self.tmp / "tree"),
            "main_checkout": str(self.tmp),
            "notes": [],
            **extra,
        }
        with mock.patch.object(close_session, "signal_tab", return_value=misses):
            step = close_session.last_step(
                result, "sid-1", tty_reader=lambda: "/dev/ttys001", now=lambda: 0.0
            )
        return result, step

    def test_a_clean_signal_is_recorded_and_logged(self):
        result, step = self._step([])
        self.assertEqual(result["tab"], {"marked": True, "moved": True, "misses": []})
        self.assertIn("green and first", result["notes"][-1])
        [entry] = [json.loads(x) for x in self.log.read_text().splitlines()]
        self.assertEqual(entry["session"], "sid-1")
        self.assertEqual(entry["mode"], "close")
        self.assertEqual(entry["time"], "1970-01-01T00:00:00Z")
        self.assertIsNone(entry["client_exited"])
        self.assertEqual((step["log"], step["tty"]), (str(self.log), "/dev/ttys001"))

    def test_iterm_absent_or_no_tty_marks_and_moves_nothing(self):
        for misses in (
            ["could not mark /dev/ttys001", "could not move /dev/ttys001"],
            ["no caller tty: the tab is left as it is"],
        ):
            with self.subTest(misses):
                result, _ = self._step(misses)
                self.assertEqual(
                    (result["tab"]["marked"], result["tab"]["moved"]), (False, False)
                )
                self.assertNotIn("green", result["notes"][-1])
                last = self.log.read_text().splitlines()[-1]
                self.assertEqual(json.loads(last)["misses"], misses)

    def test_one_line_per_close_and_the_mode(self):
        self._step([], park=True)
        self._step([], worktree=str(self.tmp))
        modes = [json.loads(x)["mode"] for x in self.log.read_text().splitlines()]
        self.assertEqual(modes, ["park", "end"])

    def test_an_unwritable_log_is_a_note_never_a_refusal(self):
        (self.tmp / ".claude").write_text("a file, not a directory")
        result, step = self._step([])
        self.assertIsNone(result.get("close_log"))
        self.assertIn("close log not written", " ".join(result["notes"]))
        self.assertIsNone(step["log"])

    def _after(self, step, alive, ps=None, pid=4242, leader=100):
        written = []
        wrote = close_session.after_exit(
            step,
            pid,
            leader,
            alive=alive,
            sleep=lambda _s: None,
            ps=ps or (lambda _pid: (1, "ttys001")),
            write=lambda tty, line: written.append((tty, line)),
        )
        return wrote, written

    def test_a_clean_end_writes_the_tty_line_and_the_exit(self):
        _, step = self._step([])
        wrote, written = self._after(step, alive=lambda p: p != 4242)
        self.assertTrue(wrote)
        self.assertEqual(written, [("/dev/ttys001", "5 marked Done, tab marked green")])
        entry = json.loads(self.log.read_text())
        self.assertIs(entry["client_exited"], True)

    def test_a_done_close_names_the_issue_and_no_position(self):
        record = {
            "issue": "ENG-3088",
            "state": "Done",
            "marked": True,
            "moved": True,
            "misses": [],
        }
        line = close_session.tty_line(record, True, 1)
        self.assertEqual(line, "3088 marked Done, tab marked green")
        self.assertNotIn("leftmost", line)

    def test_write_tty_is_bold_with_an_empty_line_after(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NO_COLOR", None)
            with (
                mock.patch("os.open", return_value=9),
                mock.patch("os.close"),
                mock.patch("os.write") as write,
            ):
                close_session.write_tty("/dev/ttys001", "x")
        write.assert_called_once_with(9, b"\r\n\x1b[1mx\x1b[0m\r\n\r\n")

    def test_a_miss_is_named_on_the_tty(self):
        _, step = self._step(["could not move /dev/ttys001"])
        _, written = self._after(step, alive=lambda p: p != 4242)
        self.assertEqual(
            written[0][1], "session ended; tab: could not move /dev/ttys001"
        )

    def test_a_client_that_outlives_the_sigterm_says_so(self):
        _, step = self._step([])
        _, written = self._after(step, alive=lambda _p: True)
        self.assertIn("client pid 4242 still running", written[0][1])
        self.assertIs(json.loads(self.log.read_text())["client_exited"], False)

    def test_a_reused_or_closed_tty_leaves_the_log_alone(self):
        _, step = self._step([])
        cases = {
            "tab closed": dict(alive=lambda p: p not in (4242, 100)),
            "tty reused": dict(
                alive=lambda p: p != 4242, ps=lambda _pid: (1, "ttys002")
            ),
            "leader was the client": dict(alive=lambda p: p != 4242, leader=4242),
        }
        for name, kw in cases.items():
            with self.subTest(name):
                wrote, written = self._after(step, **kw)
                self.assertEqual((wrote, written), (False, []))
                self.assertIs(json.loads(self.log.read_text())["client_exited"], True)

    def test_the_log_line_records_the_role_and_whether_the_shell_held_the_tty(self):
        marker = self.tmp / ".claude" / "session-substrate"
        marker.mkdir(parents=True)
        (marker / "5").write_text("bedrock")
        (marker / "5.tier").write_text("helper")
        _, step = self._step([])
        self.assertEqual(json.loads(self.log.read_text())["role"], "chore")
        self.assertIsNone(json.loads(self.log.read_text())["tty_held"])
        self._after(step, alive=lambda p: p != 4242)
        self.assertIs(json.loads(self.log.read_text())["tty_held"], True)

    def test_a_shell_that_lost_its_tty_is_recorded_with_the_role(self):
        _, step = self._step([])
        wrote, _ = self._after(step, alive=lambda p: p not in (4242, 100))
        self.assertFalse(wrote)
        entry = json.loads(self.log.read_text())
        self.assertIs(entry["tty_held"], False)
        self.assertIn("role", entry)

    def test_no_child_result_leaves_the_terminal_field_null(self):
        _, step = self._step([])
        entry = json.loads(self.log.read_text())
        self.assertIsNone(entry["client_exited"])
        self.assertIsNone(entry["tty_held"])
        # A child with no tty to check records the exit but not the field.
        self._after({**step, "tty": None}, alive=lambda p: p != 4242)
        entry = json.loads(self.log.read_text())
        self.assertIs(entry["client_exited"], True)
        self.assertIsNone(entry["tty_held"])

    def test_no_tty_skips_the_line(self):
        _, step = self._step([])
        wrote, written = self._after({**step, "tty": None}, alive=lambda p: p != 4242)
        self.assertEqual((wrote, written), (False, []))

    def test_mark_exit_touches_only_its_own_line(self):
        _, first = self._step([])
        self._step([], park=True)
        lines = self.log.read_text().splitlines()
        other = json.loads(lines[1])
        other["id"] = "other"
        self.log.write_text(lines[0] + "\n" + json.dumps(other) + "\nnot json\n")
        self.assertTrue(close_session.mark_exit(self.log, first["record"]["id"], True))
        entries = self.log.read_text().splitlines()
        self.assertEqual(len(entries), 3)
        self.assertIs(json.loads(entries[0])["client_exited"], True)
        self.assertIsNone(json.loads(entries[1])["client_exited"])
        self.assertFalse(close_session.mark_exit(self.log, "missing", True))

    def test_a_failed_fork_is_a_warning_and_no_child(self):
        def no_fork():
            raise OSError("resource temporarily unavailable")

        err = io.StringIO()
        with mock.patch.object(close_session.sys, "stderr", err):
            started = close_session.spawn_after({}, os.getpid(), fork=no_fork)
        self.assertFalse(started)
        self.assertIn("fork failed", err.getvalue())
        # The parent reaps the intermediate before the kill goes on.
        reaped = []
        started = close_session.spawn_after(
            {}, os.getpid(), fork=lambda: 77, wait=lambda p, f: reaped.append(p)
        )
        self.assertTrue(started)
        self.assertEqual(reaped, [77])


class StillOursTests(unittest.TestCase):
    def test_a_live_ancestor_client(self):
        self.assertTrue(close_session.still_ours(SESSION_PID, FakeRun(), 1000))

    def test_a_dead_client_whose_pid_was_reused(self):
        # The client died and init adopted the tool: its pid is no
        # longer an ancestor, whatever now runs under it.
        run = FakeRun(parents={1000: 1})
        self.assertFalse(close_session.still_ours(SESSION_PID, run, 1000))

    def test_an_ancestor_that_is_not_the_client(self):
        self.assertFalse(close_session.still_ours(999, FakeRun(), 1000))


class EndClientTests(unittest.TestCase):
    def test_sigterm_then_bounded_wait(self):
        sent: list[tuple] = []
        polls = iter([True, True, False])
        went = close_session.end_client(
            77,
            kill=lambda pid, sig: sent.append((pid, sig)),
            alive=lambda _pid: next(polls),
            sleep=lambda _s: None,
        )
        self.assertTrue(went)
        self.assertEqual(sent, [(77, close_session.signal.SIGTERM)])

    def test_a_client_that_outlives_the_wait(self):
        slept: list[float] = []
        went = close_session.end_client(
            77, kill=lambda *_: None, alive=lambda _pid: True, sleep=slept.append
        )
        self.assertFalse(went)
        self.assertAlmostEqual(sum(slept), close_session.EXIT_WAIT)

    def test_an_already_gone_client(self):
        def gone(*_):
            raise ProcessLookupError

        self.assertTrue(close_session.end_client(77, kill=gone))

    def _main(self, rc, result, went=True, ours=True, want=None):
        # One parent mock records stdout and the kill in call order.
        order = mock.MagicMock()
        order.end.return_value = went
        order.signal.return_value = []
        result = {"notes": [], **result}
        err = mock.MagicMock()
        with (
            mock.patch.object(close_session, "close", return_value=(rc, result)),
            mock.patch.object(close_session, "parse_args"),
            mock.patch.object(close_session, "end_client", order.end),
            mock.patch.object(close_session, "signal_tab", order.signal),
            mock.patch.object(close_session, "spawn_after", order.spawn),
            mock.patch.object(close_session, "append_close_log", order.log),
            mock.patch.object(close_session, "still_ours", return_value=ours),
            mock.patch.object(close_session.sys, "stdout", order.out),
            mock.patch.object(close_session.sys, "stderr", err),
        ):
            self.assertEqual(close_session.main(), rc if want is None else want)
        return order, err

    def test_main_ends_the_client_after_printing(self):
        order, _ = self._main(0, {"dry_run": False, "client_pid": 4242})
        names = [c[0] for c in order.mock_calls]
        self.assertIn("out.flush", names)
        self.assertEqual(names[-1], "end")
        self.assertLess(names.index("out.flush"), names.index("end"))
        order.end.assert_called_once_with(4242)

    def test_main_reports_a_client_that_outlived_the_wait(self):
        _, err = self._main(
            0, {"dry_run": False, "client_pid": 4242}, went=False, want=1
        )
        self.assertIn("still running after SIGTERM", err.write.call_args[0][0])

    def test_main_spares_a_pid_that_is_no_longer_ours(self):
        order, err = self._main(
            0, {"dry_run": False, "client_pid": 4242}, ours=False, want=1
        )
        order.end.assert_not_called()
        self.assertIn("no longer this session's", err.write.call_args[0][0])

    def test_every_mode_runs_the_last_step_in_order(self):
        # Signal, then record (the log, the printed result), then the
        # after-exit child, then the kill: one order for every mode.
        for mode in ({"park": True}, {"end": True}, {"end": True, "removed": True}):
            with self.subTest(mode):
                result = {"dry_run": False, "client_pid": 4242, **mode}
                result["main_checkout"] = "/m"
                order, _ = self._main(0, result)
                names = [c[0] for c in order.mock_calls]
                seq = ["signal", "log", "out.flush", "spawn", "end"]
                self.assertEqual(
                    [names.index(n) for n in seq],
                    sorted(names.index(n) for n in seq),
                    names,
                )

    def test_the_printed_result_carries_the_real_tab_outcome(self):
        result = {"dry_run": False, "client_pid": 4242, "end": True}
        result["notes"] = []
        order = mock.MagicMock()
        order.signal.return_value = ["could not move /dev/ttys001"]
        out = io.StringIO()
        with (
            mock.patch.object(close_session, "close", return_value=(0, result)),
            mock.patch.object(close_session, "parse_args"),
            mock.patch.object(close_session, "end_client", order.end),
            mock.patch.object(close_session, "signal_tab", order.signal),
            mock.patch.object(close_session, "spawn_after"),
            mock.patch.object(close_session, "still_ours", return_value=True),
            mock.patch.object(close_session.sys, "stdout", out),
        ):
            self.assertEqual(close_session.main(), 0)
        # A missed move never stops the end.
        order.end.assert_called_once_with(4242)
        printed = json.loads(out.getvalue())
        self.assertEqual(
            printed["tab"],
            {
                "marked": True,
                "moved": False,
                "misses": ["could not move /dev/ttys001"],
            },
        )
        self.assertNotIn("green and first", " ".join(printed["notes"]))
        self.assertIn("could not move", " ".join(printed["notes"]))

    def test_no_after_exit_child_without_a_kill(self):
        # A pid no longer ours is not ended, so nothing waits on its exit.
        order, _ = self._main(
            0, {"dry_run": False, "client_pid": 4242, "park": True}, ours=False, want=1
        )
        order.spawn.assert_not_called()
        order, _ = self._main(0, {"dry_run": False, "client_pid": None, "park": True})
        order.spawn.assert_not_called()
        order.signal.assert_called_once()

    def test_main_signals_a_removal_from_the_main_checkout(self):
        base = {"dry_run": False, "client_pid": 4242, "main_checkout": "/m"}
        order, _ = self._main(0, {**base, "end": True, "removed": True})
        order.signal.assert_called_once_with(main_checkout="/m")
        # A kept tree — a park, --keep-worktree, --end — signals as before.
        for kept in ({"park": True}, {"end": True}, {"end": True, "removed": False}):
            order, _ = self._main(0, {**base, **kept})
            order.signal.assert_called_once_with(main_checkout=None)

    def test_a_raising_signal_is_named_and_still_reaches_the_kill(self):
        # The integrity hit's justification: the broad catch exists so the
        # kill that frees the fleet slot always follows.
        end = mock.MagicMock(return_value=True)
        err = io.StringIO()
        result = {"dry_run": False, "client_pid": 4242, "park": True, "notes": []}
        boom = mock.MagicMock(side_effect=RuntimeError("iterm exploded"))
        with (
            mock.patch.object(close_session, "close", return_value=(0, result)),
            mock.patch.object(close_session, "parse_args"),
            mock.patch.object(close_session, "spawn_after"),
            mock.patch.object(close_session, "end_client", end),
            mock.patch.object(close_session, "still_ours", return_value=True),
            mock.patch.object(close_session.iterm_api, "signal_parked", boom),
            mock.patch.object(close_session.sys, "stdout", io.StringIO()),
            mock.patch.object(close_session.sys, "stderr", err),
        ):
            self.assertEqual(close_session.main(), 0)
        boom.assert_called_once()
        end.assert_called_once_with(4242)
        self.assertIn("tab signal failed: RuntimeError: iterm exploded", err.getvalue())
        self.assertEqual(
            (result["tab"]["marked"], result["tab"]["moved"]), (False, False)
        )

    def test_main_signals_no_tab_off_a_park_or_on_a_dry_run(self):
        for result in (
            {"dry_run": False, "client_pid": None},
            {"dry_run": True, "client_pid": 4242, "park": True},
        ):
            order, _ = self._main(0, result)
            order.signal.assert_not_called()
        order, _ = self._main(1, {"dry_run": False, "client_pid": 1, "park": True})
        order.signal.assert_not_called()

    def test_main_never_ends_the_client_on_a_dry_run_or_refusal(self):
        # rc 2: Done landed, the removal did not — the client stays to say so.
        for rc, dry in ((0, True), (1, False), (2, False)):
            order, _ = self._main(rc, {"dry_run": dry, "client_pid": 4242})
            order.end.assert_not_called()
        order, _ = self._main(0, {"dry_run": False, "client_pid": None})
        order.end.assert_not_called()


class NotifyingRun(FakeRun):
    """A closable session whose PR has notification threads: the repo-scoped
    list answers ``threads`` as ``(id, pr)``, and a mark-done DELETE fails for
    an id in ``delete_fails``, an ignore PUT for one in ``ignore_fails``."""

    def __init__(self, threads=(), delete_fails=(), ignore_fails=(), **overrides):
        super().__init__(**overrides)
        self.threads = list(threads)
        self.delete_fails = set(delete_fails)
        self.ignore_fails = set(ignore_fails)

    def __call__(self, cmd, cwd=None):
        if cmd[:2] == ["gh", "api"] and "notifications?" in cmd[2]:
            self.calls.append(cmd)
            url = "https://api.github.com/repos/DASMAC-com/dropset/pulls/{}"
            page = [
                {"id": t, "subject": {"url": url.format(n)}} for t, n in self.threads
            ]
            return 0, json.dumps(page), ""
        if cmd[:3] == ["gh", "api", "-X"]:
            self.calls.append(cmd)
            path = cmd[4]
            if path.endswith("/subscription"):
                fails = path.split("/")[-2] in self.ignore_fails
            else:
                fails = path.rsplit("/", 1)[1] in self.delete_fails
            return (1, "", "HTTP 500") if fails else (0, "", "")
        return super().__call__(cmd, cwd)


class NotificationTests(unittest.TestCase):
    def _close(self, args=None, **fake):
        runner = NotifyingRun(**fake)
        rc, result = close(args or ns(), run=runner, writer=Writer(), pid=1000)
        return rc, result, runner

    def test_the_branch_threads_are_dismissed_before_the_removal(self):
        rc, result, runner = self._close(threads=[("t1", 503), ("t2", 777)])
        self.assertEqual(rc, 0, result)
        writes = [c[3:5] for c in runner.calls if c[:3] == ["gh", "api", "-X"]]
        # Only the closed branch's PR — never another PR's thread.
        self.assertEqual(
            writes,
            [
                ["PUT", "/notifications/threads/t1/subscription"],
                ["DELETE", "/notifications/threads/t1"],
            ],
        )
        self.assertEqual(
            result["notifications"], "dismissed 1 notification(s), unsubscribed 1"
        )
        first_delete = next(
            i for i, c in enumerate(runner.calls) if c[:3] == ["gh", "api", "-X"]
        )
        remove_at = next(
            i for i, c in enumerate(runner.calls) if c[3:5] == ["worktree", "remove"]
        )
        self.assertLess(first_delete, remove_at)

    def test_a_closed_pr_is_marked_done_and_keeps_its_subscription(self):
        """Unsubscribe only on merge: a closed PR can be reopened."""
        closed = [{"number": 503, "state": "CLOSED", "headRefOid": "abc123"}]
        rc, result, runner = self._close(prs=closed, threads=[("t1", 503)])
        self.assertEqual(rc, 0, result)
        writes = [c[3:5] for c in runner.calls if c[:3] == ["gh", "api", "-X"]]
        self.assertEqual(writes, [["DELETE", "/notifications/threads/t1"]])

    def test_a_mixed_pr_set_unsubscribes_only_the_merged_one(self):
        prs = [
            {"number": 503, "state": "MERGED", "headRefOid": "abc123"},
            {"number": 504, "state": "CLOSED", "headRefOid": "def456"},
        ]
        rc, result, runner = self._close(prs=prs, threads=[("t1", 503), ("t2", 504)])
        self.assertEqual(rc, 0, result)
        writes = [c[3:5] for c in runner.calls if c[:3] == ["gh", "api", "-X"]]
        self.assertEqual(
            writes,
            [
                ["PUT", "/notifications/threads/t1/subscription"],
                ["DELETE", "/notifications/threads/t1"],
                ["DELETE", "/notifications/threads/t2"],
            ],
        )

    def test_a_failed_dismissal_is_a_note_not_a_refusal(self):
        rc, result, _ = self._close(threads=[("t1", 503)], delete_fails=["t1"])
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["removed"])
        self.assertIn(
            "notifications: dismissed 0 notification(s), unsubscribed 1, "
            "1 call(s) failed",
            result["notes"],
        )

    def test_a_failed_ignore_alone_is_still_a_note(self):
        rc, result, _ = self._close(threads=[("t1", 503)], ignore_fails=["t1"])
        self.assertEqual(rc, 0, result)
        self.assertIn(
            "notifications: dismissed 1 notification(s), unsubscribed 0, "
            "1 call(s) failed",
            result["notes"],
        )

    def test_no_pr_reads_no_notifications(self):
        rc, result, runner = self._close(prs=[], threads=[("t1", 503)])
        self.assertEqual(rc, 0, result)
        self.assertFalse(any(c[:2] == ["gh", "api"] for c in runner.calls))
        self.assertIsNone(result["notifications"])

    def test_an_unreadable_list_is_a_note_and_the_removal_still_happens(self):
        class ObjectPage(NotifyingRun):
            # gh exits 0 with an error object rather than a thread list.
            def __call__(self, cmd, cwd=None):
                if cmd[:2] == ["gh", "api"] and "notifications?" in cmd[2]:
                    self.calls.append(cmd)
                    return 0, json.dumps({"message": "Bad credentials"}), ""
                return super().__call__(cmd, cwd)

        runner = ObjectPage()
        rc, result = close(ns(), run=runner, writer=Writer(), pid=1000)
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["removed"])
        self.assertTrue(any("not a thread list" in n for n in result["notes"]))

    def test_a_dismissal_that_raises_is_a_note_not_a_lost_removal(self):
        def boom(*_a, **_k):
            raise AttributeError("'str' object has no attribute 'get'")

        with mock.patch.object(close_session.pr_notifications, "dismiss", boom):
            rc, result, _ = self._close(threads=[("t1", 503)])
        self.assertEqual(rc, 0, result)
        self.assertTrue(result["removed"])
        self.assertIn("dismissal failed: AttributeError", result["notifications"])

    def test_a_dry_run_or_a_refusal_dismisses_nothing(self):
        for args, fake in ((ns(dry_run=True), {}), (ns(), {"status": " M x\n"})):
            _, result, runner = self._close(args, threads=[("t1", 503)], **fake)
            self.assertFalse(any(c[:3] == ["gh", "api", "-X"] for c in runner.calls))
            self.assertIsNone(result["notifications"])


class RealGitRemoveTests(unittest.TestCase):
    """``remove`` against a real repository: a harness-style lock and an
    ignored build tree must not stop a no-``--force`` removal."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.base = os.path.join(self.tmp, "base")
        self.tree = os.path.join(self.tmp, "eng-1")
        env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        self.env = {**os.environ, **env}
        self.git("init", "-q", "-b", "main", self.base)
        with open(os.path.join(self.base, ".gitignore"), "w") as f:
            f.write("node_modules/\n")
        self.git("-C", self.base, "add", ".gitignore")
        self.git(
            "-C", self.base, "-c", "user.name=t", "-c", "user.email=t@t",
            "-c", "commit.gpgsign=false", "commit", "-qm", "init",
        )  # fmt: skip
        self.git("-C", self.base, "worktree", "add", "-q", "-b", "eng-1", self.tree)
        os.makedirs(os.path.join(self.tree, "node_modules", "x"))
        self.git("-C", self.base, "worktree", "lock", "--reason", LOCK, self.tree)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def git(self, *args):
        subprocess.run(["git", *args], check=True, capture_output=True, env=self.env)

    def run_git(self, cmd, cwd=None):
        proc = subprocess.run(cmd, capture_output=True, text=True, env=self.env)
        return proc.returncode, proc.stdout, proc.stderr

    def test_unlocks_removes_and_deletes_branch(self):
        notes = []
        self.assertIsNone(
            remove(self.run_git, self.base, self.tree, "eng-1", LOCK, notes)
        )
        self.assertEqual(notes, [])
        self.assertFalse(os.path.exists(self.tree))
        rc, out, _ = self.run_git(["git", "-C", self.base, "branch", "--list", "eng-1"])
        self.assertEqual((rc, out.strip()), (0, ""))

    def test_removes_the_tree_its_caller_stands_in(self):
        # The tool runs with its cwd inside the tree, and its later git calls
        # inherit a cwd that no longer exists; `-C base` carries them.
        here = os.getcwd()
        os.chdir(self.tree)
        self.addCleanup(os.chdir, here)
        notes = []
        self.assertIsNone(
            remove(self.run_git, self.base, self.tree, "eng-1", LOCK, notes)
        )
        self.assertEqual(notes, [])
        self.assertFalse(os.path.exists(self.tree))

    def test_still_locked_tree_is_refused_and_kept(self):
        why = remove(self.run_git, self.base, self.tree, "eng-1", None, [])
        self.assertIn("refused", why)
        self.assertTrue(os.path.isdir(self.tree))


if __name__ == "__main__":
    unittest.main()
