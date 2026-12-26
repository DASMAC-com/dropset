#!/usr/bin/env python3
"""Unit tests for deploy_wait.py.

Every command goes through the injected runner, so a scripted fake stands in
for `gh` and `aws`, and a fake clock drives the timeouts. Nothing here touches
GitHub or AWS.
"""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stderr


import deploy_wait as dw
from tests import dev_config_fixture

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
        emit=lines.append,
    )


def run_list(*ids: int) -> str:
    return json.dumps([{"databaseId": rid} for rid in ids])


RUN_ARGS = [
    "run",
    "--workflow", "node-image.yml",
    "--branch", "prod",
    "--field", f"commit={NEW_SHA}",
    "--stack", "dropset-node-prod",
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
        # The snapshot before the dispatch and the first poll show only the
        # earlier run 100; the second poll has ours, 101.
        "list": [run_list(100), run_list(100), run_list(101, 100)],
        "view": [
            json.dumps({"status": "in_progress"}),
            json.dumps({"status": "completed", "conclusion": "success", "url": "u"}),
        ],
        # The tip before the dispatch, then the one the run moved it to.
        "tip": [OLD_SHA + "\n", NEW_SHA + "\n"],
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
            lines[3].startswith(f"SYNC dropset-node-prod SUCCEEDED at {'b' * 12}")
        )
        dispatch = next(c for c in shell.calls if c[:2] == ["gh", "workflow"])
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
        shell = happy_shell(list=[run_list(100)])
        code, _, err = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_TIMEOUT)
        self.assertIn("no node-image.yml run appeared", err)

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

    def test_a_run_that_left_the_branch_unmoved_fails_before_the_sync(self):
        """The false success the tip check closes: the run concluded success
        but the branch is where it was, so the latest sync is the previous
        deploy's SUCCEEDED and must never be polled as this one's."""
        shell = happy_shell(
            tip=[OLD_SHA + "\n"], sync=[sync_status(OLD_SHA, "SUCCEEDED")]
        )
        code, _, err = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_FAILED)
        self.assertIn("did not move it", err)
        self.assertFalse(any(c[0] == "aws" for c in shell.calls))

    def test_a_lagging_tip_read_is_reread_before_refusing(self):
        # Before-dispatch read, then one stale post-run read, then the moved tip.
        shell = happy_shell(tip=[OLD_SHA + "\n", OLD_SHA + "\n", NEW_SHA + "\n"])
        code, lines, _ = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_OK)
        self.assertIn(f"TARGET prod at {'b' * 12}", lines)

    def test_a_tip_not_at_the_commit_field_fails(self):
        other = "c" * 40
        shell = happy_shell(tip=[OLD_SHA + "\n", other + "\n"])
        code, _, err = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_FAILED)
        self.assertIn(f"not at commit {'b' * 12}", err)

    def test_a_revision_name_commit_field_is_not_compared(self):
        argv = [a if a != f"commit={NEW_SHA}" else "commit=main" for a in RUN_ARGS]
        code, _, _ = main(happy_shell(), argv)
        self.assertEqual(code, dw.EXIT_OK)

    def test_an_earlier_run_is_never_taken_for_this_dispatch(self):
        """Run 100 existed before the dispatch, so it is ignored even though
        it is listed on every poll; the run waited on is the new id."""
        shell = happy_shell()
        _, lines, _ = main(shell, RUN_ARGS)
        self.assertTrue(lines[1].startswith("RUN 101 "))
        # The snapshot is taken before the dispatch, never after it.
        prefixes = [c[:3] for c in shell.calls]
        self.assertLess(
            prefixes.index(["gh", "run", "list"]),
            prefixes.index(["gh", "workflow", "run"]),
        )

    def test_a_run_still_in_progress_at_the_timeout(self):
        shell = happy_shell(view=[json.dumps({"status": "in_progress"})])
        code, _, err = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_TIMEOUT)
        self.assertIn("RUN 101 still in_progress at the timeout", err)

    def test_a_failed_dispatch_is_an_error(self):
        shell = happy_shell(dispatch=[(1, "", "HTTP 422: Unexpected inputs")])
        code, _, err = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_ERROR)
        self.assertIn("gh workflow run failed (exit 1): HTTP 422", err)

    def test_non_json_from_gh_is_an_error_not_a_traceback(self):
        for family in ("list", "view"):
            with self.subTest(family=family):
                shell = happy_shell(**{family: ["not json"]})
                code, _, err = main(shell, RUN_ARGS)
                self.assertEqual(code, dw.EXIT_ERROR)
                self.assertIn("printed non-JSON", err)

    def test_an_empty_branch_tip_is_an_error(self):
        shell = happy_shell(tip=["\n"])
        code, _, err = main(shell, RUN_ARGS)
        self.assertEqual(code, dw.EXIT_ERROR)
        self.assertIn("returned no sha for prod", err)

    def test_a_short_expect_sha_is_refused(self):
        for bad in ("", "b", "bbbbbb", "zzzzzzz"):
            with self.subTest(bad=bad):
                shell = happy_shell()
                argv = ["sync", "--stack", "s", "--expect-sha", bad]
                code, _, err = main(shell, argv)
                self.assertEqual(code, dw.EXIT_ERROR)
                self.assertIn("--expect-sha needs", err)
                self.assertEqual(shell.calls, [])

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
            "sync", "--stack", "dropset-node-prod", "--expect-sha", NEW_SHA,
            "--profile", "p", "--region", "us-east-1",
        ]  # fmt: skip
        code, lines, _ = main(shell, argv)
        self.assertEqual(code, dw.EXIT_OK)
        self.assertEqual(len(lines), 1)
        aws = shell.calls[0]
        self.assertEqual(aws[aws.index("--profile") + 1], "p")
        self.assertEqual(aws[aws.index("--region") + 1], "us-east-1")
        self.assertEqual(aws[aws.index("--sync-type") + 1], "CFN_STACK_SYNC")

    SYNC = ["sync", "--stack", "dropset-node-prod", "--expect-sha", NEW_SHA]

    def test_the_profile_defaults_to_the_dev_config(self):
        dev_config_fixture.use(self, {"aws.profile": "from-config"})
        shell = happy_shell()
        code, _, _ = main(shell, self.SYNC)
        self.assertEqual(code, dw.EXIT_OK)
        aws = shell.calls[0]
        self.assertEqual(aws[aws.index("--profile") + 1], "from-config")

    def test_no_profile_anywhere_lets_the_cli_resolve_its_own(self):
        shell = happy_shell()
        code, _, _ = main(shell, self.SYNC)
        self.assertEqual(code, dw.EXIT_OK)
        self.assertNotIn("--profile", shell.calls[0])

    def test_an_unreadable_dev_config_calls_nothing(self):
        dev_config_fixture.use(self).write_text("[aws\n", encoding="utf-8")
        shell = happy_shell()
        code, _, err = main(shell, self.SYNC)
        self.assertEqual(code, dw.EXIT_ERROR)
        self.assertIn("pass --profile", err)
        self.assertEqual(shell.calls, [])

    def test_admin_selects_the_admin_profile(self):
        dev_config_fixture.use(
            self, {"aws.profile": "plain", "aws.admin_profile": "adm"}
        )
        shell = happy_shell()
        code, _, _ = main(shell, [*self.SYNC, "--admin"])
        self.assertEqual(code, dw.EXIT_OK)
        aws = shell.calls[0]
        self.assertEqual(aws[aws.index("--profile") + 1], "adm")

    def test_admin_with_the_key_unset_refuses_before_any_call(self):
        dev_config_fixture.use(self, {"aws.profile": "plain"})
        shell = happy_shell()
        code, _, err = main(shell, [*self.SYNC, "--admin"])
        self.assertEqual(code, dw.EXIT_ERROR)
        self.assertIn("aws.admin_profile", err)
        self.assertEqual(shell.calls, [])

    def test_an_explicit_profile_wins_over_admin(self):
        dev_config_fixture.use(self, {"aws.admin_profile": "adm"})
        shell = happy_shell()
        code, _, _ = main(shell, [*self.SYNC, "--admin", "--profile", "p"])
        self.assertEqual(code, dw.EXIT_OK)
        aws = shell.calls[0]
        self.assertEqual(aws[aws.index("--profile") + 1], "p")


if __name__ == "__main__":
    unittest.main()
