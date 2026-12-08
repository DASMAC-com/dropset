#!/usr/bin/env python3
"""Unit tests for node_deploy.py.

Every command goes through the injected runner, so a fake keyed on the command
stands in for `gh` and `aws`, its replies built from embedded fixtures of the
real shapes. Nothing here touches GitHub or AWS.
"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import node_deploy as nd  # noqa: E402

SHA = "c" * 40
OTHER_SHA = "d" * 40
TAG = "0.1.2"
TASK_ARN = "arn:aws:ecs:us-east-1:111122223333:task/dropset-node-prod-cluster/abc123"
DENIED = (
    254,
    "",
    "An error occurred (AccessDeniedException) when calling the DescribeStacks "
    "operation: User: arn:aws:iam::111122223333:user/agent is not authorized "
    "to perform: cloudformation:DescribeStacks",
)

DEPLOY_FILE = f"""---
parameters:
  DesiredCount: '1'
  EnvironmentName: 'dropset-node-prod'
  ImageTag: '{TAG}'
template-file-path: 'infra/aws/node-service.yml'
...
"""


def healthy() -> dict:
    """One reply per command family, for a deploy that agrees end to end."""
    return {
        "commits": SHA + "\n",
        "contents": base64.b64encode(DEPLOY_FILE.encode()).decode() + "\n",
        "sync": json.dumps({"LatestSync": {
            "Status": "SUCCEEDED", "StartedAt": "2026-12-08T10:00:00Z",
            "TargetRevision": {"Sha": SHA},
        }}),
        "stack": json.dumps({"Stacks": [{
            "StackStatus": "UPDATE_COMPLETE",
            "Parameters": [{"ParameterKey": "ImageTag", "ParameterValue": TAG}],
        }]}),
        "list-tasks": json.dumps({"taskArns": [TASK_ARN]}),
        "describe-tasks": json.dumps({"tasks": [{
            "lastStatus": "RUNNING", "healthStatus": "HEALTHY",
            "containers": [{
                "name": "node",
                "image": f"111122223333.dkr.ecr.us-east-1.amazonaws.com/"
                         f"docker-hub/dasmac/dropset-node:{TAG}",
                "imageDigest": "sha256:" + "e" * 64,
            }],
        }]}),
        "logs": json.dumps({"events": [
            {"message": f"dropset-node {TAG} {SHA} started"},
            {"message": "dropset-node heartbeat 1"},
        ]}),
        "describe-services": json.dumps({"services": [{
            "networkConfiguration": {"awsvpcConfiguration": {
                "securityGroups": ["sg-0123"],
            }},
        }]}),
        "sgs": json.dumps({"SecurityGroups": [
            {"GroupId": "sg-0123", "IpPermissions": []},
        ]}),
        "execute-command": "Starting session\nmanifest: 3 chains\n",
    }  # fmt: skip


class FakeShell:
    def __init__(self, **overrides) -> None:
        self.replies = {**healthy(), **overrides}
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> tuple[int, str, str]:
        self.calls.append(argv)
        if argv[0] == "gh":
            key = "commits" if "/commits/" in argv[2] else "contents"
        else:
            key = {
                "codeconnections": "sync",
                "cloudformation": "stack",
                "logs": "logs",
                "ec2": "sgs",
            }.get(argv[1], argv[2])
        reply = self.replies[key]
        return reply if isinstance(reply, tuple) else (0, reply, "")


def run_status(shell: FakeShell, *extra: str) -> tuple[int, str]:
    out = io.StringIO()
    deploy = nd.Deploy(nd.Names("prod"), runner=shell)
    with redirect_stdout(out):
        code = nd.main(["status", "prod", "--profile", "", *extra], deploy=deploy)
    return code, out.getvalue()


def verdict_line(output: str) -> str:
    return output.strip().splitlines()[-1]


class StatusTests(unittest.TestCase):
    def test_agree(self) -> None:
        code, out = run_status(FakeShell())
        self.assertEqual(code, nd.EXIT_OK)
        self.assertEqual(verdict_line(out), "verdict: AGREE")
        self.assertIn("task: RUNNING, health HEALTHY", out)
        self.assertIn(f"version {TAG}, commit {SHA[:12]}", out)

    def test_branch_against_sync(self) -> None:
        sync = json.dumps({"LatestSync": {
            "Status": "SUCCEEDED", "TargetRevision": {"Sha": OTHER_SHA},
        }})  # fmt: skip
        code, out = run_status(FakeShell(sync=sync))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertTrue(verdict_line(out).startswith("verdict: DISAGREE branch/sync"))

    def test_sync_in_progress_is_branch_against_sync(self) -> None:
        sync = json.dumps({"LatestSync": {
            "Status": "IN_PROGRESS", "TargetRevision": {"Sha": SHA},
        }})  # fmt: skip
        code, out = run_status(FakeShell(sync=sync))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn("latest sync IN_PROGRESS", verdict_line(out))

    def test_sync_against_stack(self) -> None:
        stack = json.dumps({"Stacks": [{
            "StackStatus": "UPDATE_COMPLETE",
            "Parameters": [{"ParameterKey": "ImageTag", "ParameterValue": "0.1.1"}],
        }]})  # fmt: skip
        code, out = run_status(FakeShell(stack=stack))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertTrue(verdict_line(out).startswith("verdict: DISAGREE sync/stack"))

    def test_rolled_back_stack_is_sync_against_stack(self) -> None:
        stack = json.dumps({"Stacks": [{
            "StackStatus": "UPDATE_ROLLBACK_COMPLETE",
            "Parameters": [{"ParameterKey": "ImageTag", "ParameterValue": TAG}],
        }]})  # fmt: skip
        code, out = run_status(FakeShell(stack=stack))
        self.assertIn("UPDATE_ROLLBACK_COMPLETE", verdict_line(out))
        self.assertEqual(code, nd.EXIT_DISAGREE)

    def test_stack_against_task(self) -> None:
        reply = json.loads(healthy()["describe-tasks"])
        reply["tasks"][0]["containers"][0]["image"] = "repo/dropset-node:0.1.1"
        code, out = run_status(FakeShell(**{"describe-tasks": json.dumps(reply)}))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertTrue(verdict_line(out).startswith("verdict: DISAGREE stack/task"))

    def test_start_line_version_against_stack(self) -> None:
        logs = json.dumps({"events": [{"message": json.dumps(
            {"ts": "2026-12-08T10:00:00Z", "level": "info", "msg": "started",
             "version": "0.1.1", "commit": SHA},
        )}]})  # fmt: skip
        code, out = run_status(FakeShell(logs=logs))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn("node version '0.1.1'", verdict_line(out))

    def test_missing_task(self) -> None:
        code, out = run_status(FakeShell(**{"list-tasks": '{"taskArns": []}'}))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn("task: MISSING no running task", out)
        self.assertTrue(verdict_line(out).startswith("verdict: DISAGREE stack/task"))

    def test_open_door(self) -> None:
        sgs = json.dumps({"SecurityGroups": [{"IpPermissions": [
            {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22},
        ]}]})  # fmt: skip
        code, out = run_status(FakeShell(sgs=sgs))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn("door: 1 inbound rule(s)", out)
        self.assertTrue(verdict_line(out).startswith("verdict: DISAGREE door"))

    def test_access_denied_read(self) -> None:
        code, out = run_status(FakeShell(stack=DENIED))
        self.assertEqual(code, nd.EXIT_DENIED)
        self.assertIn("stack: DENIED", out)
        self.assertTrue(
            verdict_line(out).startswith("verdict: UNKNOWN: the stack read was denied")
        )

    def test_missing_deploy_file(self) -> None:
        contents = (1, "", "gh: Not Found (HTTP 404)")
        code, out = run_status(FakeShell(contents=contents))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn("branch: MISSING", out)

    def test_json_gives_full_reads(self) -> None:
        code, out = run_status(FakeShell(), "--json")
        self.assertEqual(code, nd.EXIT_OK)
        doc = json.loads(out)
        self.assertEqual(doc["verdict"], "AGREE")
        self.assertEqual(doc["facts"]["door"]["inbound"], 0)
        self.assertIn("LatestSync", doc["facts"]["sync"]["raw"])

    def test_profile_is_passed(self) -> None:
        shell = FakeShell()
        deploy = nd.Deploy(nd.Names("prod"), runner=shell)
        with redirect_stdout(io.StringIO()):
            nd.main(["status", "prod", "--profile", "ds"], deploy=deploy)
        aws_calls = [c for c in shell.calls if c[0] == "aws"]
        self.assertTrue(all(c[-2:] == ["--profile", "ds"] for c in aws_calls))


class StartLineTests(unittest.TestCase):
    def test_plain_and_json_forms(self) -> None:
        self.assertEqual(
            nd.parse_start_line(f"dropset-node {TAG} {SHA} started"),
            {"version": TAG, "commit": SHA},
        )
        line = json.dumps({"ts": "t", "level": "info", "msg": "started",
                           "version": TAG, "build": SHA})  # fmt: skip
        self.assertEqual(nd.parse_start_line(line), {"version": TAG, "commit": SHA})
        self.assertIsNone(nd.parse_start_line("dropset-node heartbeat 3"))
        self.assertIsNone(nd.parse_start_line('{"msg": "heartbeat"}'))


class ExecTests(unittest.TestCase):
    def run_exec(self, args, shell=None, plugin="/usr/bin/session-manager-plugin"):
        shell = shell or FakeShell()
        deploy = nd.Deploy(nd.Names("prod"), runner=shell, which=lambda _: plugin)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = nd.main(["exec", "prod", "--profile", "", "--", *args],
                           deploy=deploy)  # fmt: skip
        return code, out.getvalue(), err.getvalue(), shell

    def test_runs_a_node_subcommand(self) -> None:
        code, out, _, shell = self.run_exec(["manifest", "--check"])
        self.assertEqual(code, nd.EXIT_OK)
        self.assertIn("manifest: 3 chains", out)
        exec_call = next(c for c in shell.calls if "execute-command" in c)
        self.assertEqual(
            exec_call[exec_call.index("--command") + 1], "dropset-node manifest --check"
        )

    def test_refuses_a_non_node_command(self) -> None:
        for args in (["/bin/sh", "-c", "ls"], ["bash"], ["cat", "/etc/passwd"], []):
            code, _, err, shell = self.run_exec(args)
            self.assertEqual(code, nd.EXIT_REFUSED, args)
            self.assertIn("REFUSED", err)
            self.assertEqual(shell.calls, [], args)

    def test_refuses_a_shell_character(self) -> None:
        code, _, err, _ = self.run_exec(["reload", "x;rm"])
        self.assertEqual(code, nd.EXIT_REFUSED)
        self.assertIn("shell character", err)

    def test_accepts_the_binary_name_first(self) -> None:
        code, _, _, _ = self.run_exec(["dropset-node", "reload"])
        self.assertEqual(code, nd.EXIT_OK)

    def test_missing_plugin_says_so(self) -> None:
        code, _, err, shell = self.run_exec(["reload"], plugin=None)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("Session Manager plugin", err)
        self.assertEqual(shell.calls, [])

    def test_denied_exec_is_a_denial(self) -> None:
        denied = (254, "", "An error occurred (AccessDeniedException) when "
                  "calling the ExecuteCommand operation: not authorized")  # fmt: skip
        code, _, err, _ = self.run_exec(
            ["reload"], shell=FakeShell(**{"execute-command": denied})
        )
        self.assertEqual(code, nd.EXIT_DENIED)
        self.assertIn("DENIED", err)
        self.assertIn("ask", err)


if __name__ == "__main__":
    unittest.main()
