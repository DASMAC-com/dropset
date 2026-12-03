#!/usr/bin/env python3
"""Unit tests for deploy_wait.py.

Every command goes through the injected runner, so a scripted fake stands in
for `gh` and `aws`, and a fake clock drives the timeouts. Nothing here touches
GitHub or AWS.
"""

from __future__ import annotations

import datetime
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import deploy_wait as dw  # noqa: E402

DISPATCHED = datetime.datetime(2026, 12, 2, 12, 0, tzinfo=datetime.timezone.utc)
OLD_SHA = "a" * 40
NEW_SHA = "b" * 40


def sync_status(sha: str, status: str, event: str = "") -> str:
    """A `get-resource-sync-status` reply whose latest sync targets ``sha``."""
    latest = {"Status": status, "TargetRevision": {"Sha": sha}}
    if event:
        latest["Events"] = [{"Event": event, "Type": "ERROR"}]
    return json.dumps({"LatestSync": latest})


class FakeShell:
    """Replies to each command family from its own queue; the last reply of a
    queue repeats, so a poll can be held at one state."""

    def __init__(self, **replies: list) -> None:
        self.replies = replies
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> tuple[int, str, str]:
        self.calls.append(argv)
        key = {
            ("gh", "workflow"): "dispatch",
            ("gh", "run"): "list" if argv[2] == "list" else "view",
            ("gh", "api"): "tip",
            ("aws", "codeconnections"): "sync",
        }[(argv[0], argv[1])]
        queue = self.replies[key]
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        return reply if isinstance(reply, tuple) else (0, reply, "")


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


def waiter(shell: FakeShell, lines: list[str]) -> dw.Waiter:
    clock = FakeClock()
    return dw.Waiter(
        runner=shell,
        sleep=clock.sleep,
        clock=clock,
        now=lambda: DISPATCHED,
        emit=lines.append,
    )


def run_list(*created: str) -> str:
    return json.dumps(
        [{"databaseId": 100 + i, "createdAt": c} for i, c in enumerate(created)]
    )


RUN_ARGS = [
    "run",
    "--workflow", "gitsync-branch-move.yml",
    "--field", "branch=gitsync-probe",
    "--field", f"commit={NEW_SHA}",
    "--stack", "gitsync-probe",
    "--interval", "10",
    "--timeout", "100",
]  # fmt: skip


def main(shell: FakeShell, argv: list[str]) -> tuple[int, list[str], str]:
    lines: list[str] = []
    err = io.StringIO()
    with redirect_stderr(err):
        code = dw.main(argv, waiter(shell, lines))
    return code, lines, err.getvalue()


def happy_shell(**overrides: list) -> FakeShell:
    replies = {
        "dispatch": [""],
        # The first list still shows only yesterday's run; the second has ours.
        "list": [
            run_list("2026-12-01T09:00:00Z"),
            run_list("2026-12-01T09:00:00Z", "2026-12-02T12:00:04Z"),
        ],
        "view": [
            json.dumps({"status": "in_progress"}),
            json.dumps({"status": "completed", "conclusion": "success", "url": "u"}),
        ],
        "tip": [NEW_SHA + "\n"],
        # The previous deploy's success first, then ours in flight, then done.
        "sync": [
            sync_status(OLD_SHA, "SUCCEEDED"),
            sync_status(NEW_SHA, "IN_PROGRESS"),
            sync_status(NEW_SHA, "SUCCEEDED"),
        ],
    }
    replies.update(overrides)
    return FakeShell(**replies)


class RunTests(unittest.TestCase):
    def test_a_clean_deploy_prints_one_line_per_phase(self):
        shell = happy_shell()
        code, lines, _ = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_OK)
        self.assertEqual(
            [ln.split()[0] for ln in lines], ["TRIGGERED", "RUN", "TARGET", "SYNC"]
        )
        # The run waited on is the one created after the dispatch, not the
        # newest of yesterday's.
        self.assertTrue(lines[1].startswith("RUN 101 success"))
        self.assertTrue(
            lines[3].startswith(f"SYNC gitsync-probe SUCCEEDED at {'b' * 12}")
        )
        dispatch = shell.calls[0]
        self.assertIn("--raw-field", dispatch)
        self.assertNotIn("--field", dispatch)

    def test_the_previous_deploys_success_is_not_read_as_this_one(self):
        """The trap the loop exists for: before the new sync starts, the latest
        sync is the old commit's SUCCEEDED, and it must be polled past."""
        shell = happy_shell(sync=[sync_status(OLD_SHA, "SUCCEEDED")])
        code, lines, err = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_TIMEOUT)
        self.assertNotIn("SYNC", " ".join(lines))
        self.assertIn(f"latest SUCCEEDED at {'a' * 12}", err)

    def test_a_failed_sync_exits_nonzero_with_its_last_event(self):
        shell = happy_shell(
            sync=[sync_status(NEW_SHA, "FAILED", "Stack update failed: bucket")]
        )
        code, _, err = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_FAILED)
        self.assertIn("FAILED", err)
        self.assertIn("Stack update failed: bucket", err)

    def test_a_failed_run_stops_before_the_sync(self):
        shell = happy_shell(
            view=[json.dumps({"status": "completed", "conclusion": "failure"})]
        )
        code, _, err = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_FAILED)
        self.assertIn("RUN 101 failure", err)
        self.assertFalse(any(c[0] == "aws" for c in shell.calls))

    def test_no_run_after_the_dispatch_times_out(self):
        shell = happy_shell(list=[run_list("2026-12-01T09:00:00Z")])
        code, _, err = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_TIMEOUT)
        self.assertIn("no gitsync-branch-move.yml run appeared", err)

    def test_an_expired_aws_session_is_an_error_not_a_poll(self):
        shell = happy_shell(sync=[(255, "", "Error when retrieving token from sso")])
        code, _, err = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_ERROR)
        self.assertIn("token from sso", err)
        self.assertEqual(sum(c[0] == "aws" for c in shell.calls), 1)

    def test_an_empty_reply_is_no_sync_yet_not_a_crash(self):
        """The live CLI exits 0 with no output for a resource with no sync on
        record; that polls on, and the timeout names it."""
        shell = happy_shell(sync=[""])
        code, _, err = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_TIMEOUT)
        self.assertIn("latest no sync yet", err)

    def test_a_non_json_reply_is_an_error(self):
        shell = happy_shell(sync=["<html>oops</html>"])
        code, _, err = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_ERROR)
        self.assertIn("non-JSON", err)

    def test_throttling_is_retried(self):
        shell = happy_shell(
            sync=[(254, "", "ThrottlingException"), sync_status(NEW_SHA, "SUCCEEDED")]
        )
        code, _, _ = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_OK)

    def test_expect_sha_skips_the_branch_lookup(self):
        shell = happy_shell()
        argv = RUN_ARGS + ["--expect-sha", NEW_SHA[:7]]
        code, lines, _ = main(shell, argv)
        self.assertEqual(code, dw.EXIT_OK)
        self.assertFalse(any(c[:2] == ["gh", "api"] for c in shell.calls))
        self.assertNotIn("TARGET", " ".join(lines))

    def test_no_watched_branch_is_refused_before_dispatching(self):
        shell = happy_shell()
        argv = ["run", "--workflow", "w.yml", "--stack", "s"]
        code, _, err = main(shell, argv)
        self.assertEqual(code, dw.EXIT_ERROR)
        self.assertIn("watched branch", err)
        self.assertEqual(shell.calls, [])

    def test_a_malformed_field_is_refused_before_dispatching(self):
        shell = happy_shell()
        code, _, _ = main(shell, RUN_ARGS + ["--field", "oops"])
        self.assertEqual(code, dw.EXIT_ERROR)
        self.assertEqual(shell.calls, [])


class SyncTests(unittest.TestCase):
    def test_sync_alone_passes_profile_and_region(self):
        shell = happy_shell()
        argv = [
            "sync", "--stack", "gitsync-probe", "--expect-sha", NEW_SHA,
            "--profile", "p", "--region", "us-east-1",
        ]  # fmt: skip
        code, lines, _ = main(shell, argv)
        self.assertEqual(code, dw.EXIT_OK)
        self.assertEqual(len(lines), 1)
        aws = shell.calls[0]
        self.assertEqual(aws[aws.index("--profile") + 1], "p")
        self.assertEqual(aws[aws.index("--region") + 1], "us-east-1")
        self.assertEqual(aws[aws.index("--sync-type") + 1], "CFN_STACK_SYNC")


if __name__ == "__main__":
    unittest.main()
