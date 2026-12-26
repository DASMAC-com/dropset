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
import unittest
from contextlib import redirect_stderr, redirect_stdout
from typing import Callable
from unittest import mock


import node_deploy as nd
from tests import dev_config_fixture

SHA = "c" * 40
OTHER_SHA = "d" * 40
TAG = "0.1.2"
# Placeholders, never a real ARN or account id: the tool reads each one
# from AWS at run time, so none is a constant here.
TASK_ARN = "task/dropset-node-prod-cluster/abc123"
DENIED = (
    254,
    "",
    "An error occurred (AccessDeniedException) when calling the DescribeStacks "
    "operation: User: the-agent-user is not authorized "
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
                "image": f"registry.example/docker-hub/dasmac/dropset-node:{TAG}",
                "imageDigest": "sha256:" + "e" * 64,
            }],
        }]}),
        "logs": json.dumps({"events": [
            # The node's own shape: node/src/logger/fixtures/started.jsonl.
            {"message": json.dumps({
                "ts": "2026-12-08T10:00:00.000000Z", "level": "info",
                "msg": "started", "version": TAG, "build": SHA, "pid": 1,
            })},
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
        if callable(reply):
            reply = reply(argv)
        return reply if isinstance(reply, tuple) else (0, reply, "")


def encoded(text: str) -> str:
    return base64.b64encode(text.encode()).decode() + "\n"


def contents_by_ref(files: dict[tuple[str, str], str]):
    """A `contents` reply keyed on (path, ref); an absent pair is a 404."""

    def reply(argv: list[str]):
        path, _, ref = argv[2].split("/contents/", 1)[1].partition("?ref=")
        if (path, ref) in files:
            return encoded(files[(path, ref)])
        return (1, "", "gh: Not Found (HTTP 404)")

    return reply


def synced_behind(files: dict[tuple[str, str], str]) -> FakeShell:
    """The latest sync succeeded at OTHER_SHA while the branch is at SHA."""
    sync = json.dumps({"LatestSync": {
        "Status": "SUCCEEDED", "TargetRevision": {"Sha": OTHER_SHA},
    }})  # fmt: skip
    return FakeShell(sync=sync, contents=contents_by_ref(files))


def run_status(shell: FakeShell, *extra: str, env: str = "prod",
               deployed: Callable[[], bool] = lambda: True) -> tuple[int, str]:  # fmt: skip
    out = io.StringIO()
    deploy = nd.Deploy(nd.Names(env), runner=shell, deployed=deployed)
    with redirect_stdout(out):
        code = nd.main(["status", env, "--profile", "", *extra], deploy=deploy)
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
        # The tip bumps ImageTag; the last sync is at the commit before it.
        deploy = nd.Names("prod").deploy_file
        files = {
            (deploy, SHA): DEPLOY_FILE,
            (deploy, OTHER_SHA): DEPLOY_FILE.replace(TAG, "0.1.1"),
        }
        code, out = run_status(synced_behind(files))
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

    def test_move_over_unwatched_commits_agrees(self) -> None:
        template = "Resources: {}\n"
        template_path = "infra/aws/node-service.yml"
        files = {
            (nd.Names("prod").deploy_file, SHA): DEPLOY_FILE,
            (nd.Names("prod").deploy_file, OTHER_SHA): DEPLOY_FILE,
            (template_path, SHA): template,
            (template_path, OTHER_SHA): template,
        }
        code, out = run_status(synced_behind(files))
        self.assertEqual(verdict_line(out), "verdict: AGREE")
        self.assertEqual(code, nd.EXIT_OK)

    def test_watched_change_since_sync_is_branch_against_sync(self) -> None:
        template_path = "infra/aws/node-service.yml"
        files = {
            (nd.Names("prod").deploy_file, SHA): DEPLOY_FILE,
            (nd.Names("prod").deploy_file, OTHER_SHA): DEPLOY_FILE,
            (template_path, SHA): "Resources: {new: 1}\n",
            (template_path, OTHER_SHA): "Resources: {}\n",
        }
        code, out = run_status(synced_behind(files))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertTrue(verdict_line(out).startswith("verdict: DISAGREE branch/sync"))

    def test_template_absent_at_both_commits_is_not_unchanged(self) -> None:
        deploy = nd.Names("prod").deploy_file
        files = {(deploy, SHA): DEPLOY_FILE, (deploy, OTHER_SHA): DEPLOY_FILE}
        code, out = run_status(synced_behind(files))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertTrue(verdict_line(out).startswith("verdict: DISAGREE branch/sync"))

    def test_missing_branch_is_missing(self) -> None:
        commits = (1, "", "gh: No commit found for SHA: staging (HTTP 422)")
        code, out = run_status(FakeShell(commits=commits))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn("branch: MISSING", out)

    def test_empty_image_tag_is_missing(self) -> None:
        bare = DEPLOY_FILE.replace(f"  ImageTag: '{TAG}'\n", "")
        code, out = run_status(FakeShell(contents=encoded(bare)))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn("names no ImageTag", out)

    def test_expired_login_is_unknown_not_missing(self) -> None:
        sso = (255, "", "Error loading SSO Token: Token for https://x does not exist")
        code, out = run_status(FakeShell(sync=sso))
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("login is not usable", verdict_line(out))

    def test_failed_read_is_unknown(self) -> None:
        code, out = run_status(FakeShell(sgs=(255, "", "Could not connect")))
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertTrue(
            verdict_line(out).startswith("verdict: UNKNOWN: the door read failed")
        )

    def test_missing_binary_is_a_tool_failure(self) -> None:
        def runner(argv):
            return nd._run_command(["/nonexistent/aws-binary", *argv[1:]])

        code, out = run_status(runner)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("cannot run", out)

    def test_two_tasks_is_stack_against_task(self) -> None:
        tasks = json.dumps({"taskArns": [TASK_ARN, TASK_ARN + "x"]})
        code, out = run_status(FakeShell(**{"list-tasks": tasks}))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn("task: 2 tasks running", out)
        self.assertIn("still rolling", verdict_line(out))

    def test_unhealthy_or_pending_task_is_stack_against_task(self) -> None:
        for field, value in (("healthStatus", "UNHEALTHY"), ("lastStatus", "PENDING")):
            reply = json.loads(healthy()["describe-tasks"])
            reply["tasks"][0][field] = value
            code, out = run_status(FakeShell(**{"describe-tasks": json.dumps(reply)}))
            self.assertEqual(code, nd.EXIT_DISAGREE, value)
            self.assertIn(value, verdict_line(out))

    def test_no_sync_on_record(self) -> None:
        code, out = run_status(FakeShell(sync=""))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn("no sync on record", verdict_line(out))

    def test_profile_defaults_to_the_dev_config(self) -> None:
        shell = FakeShell()
        deploy = nd.Deploy(nd.Names("prod"), runner=shell, deployed=lambda: True)
        dev_config_fixture.use(self, {"aws.profile": "from-config"})
        with redirect_stdout(io.StringIO()):
            nd.main(["status", "prod"], deploy=deploy)
        aws_calls = [c for c in shell.calls if c[0] == "aws"]
        self.assertTrue(aws_calls)
        self.assertTrue(all(c[-2:] == ["--profile", "from-config"] for c in aws_calls))

    def test_an_unreadable_dev_config_calls_nothing(self) -> None:
        shell = FakeShell()
        deploy = nd.Deploy(nd.Names("prod"), runner=shell, deployed=lambda: True)
        dev_config_fixture.use(self).write_text("[aws\n", encoding="utf-8")
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = nd.main(["status", "prod"], deploy=deploy)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("pass --profile", err.getvalue())
        self.assertEqual(shell.calls, [])
        # An explicit profile needs no dev config.
        with redirect_stdout(io.StringIO()):
            nd.main(["status", "prod", "--profile", "p"], deploy=deploy)
        self.assertTrue(shell.calls)

    def _status_with(self, config: dict, *flags: str) -> tuple[int, FakeShell, str]:
        shell = FakeShell()
        deploy = nd.Deploy(nd.Names("prod"), runner=shell, deployed=lambda: True)
        dev_config_fixture.use(self, config)
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = nd.main(["status", "prod", *flags], deploy=deploy)
        return code, shell, err.getvalue()

    def test_admin_selects_the_admin_profile(self) -> None:
        _, shell, _ = self._status_with(
            {"aws.profile": "plain", "aws.admin_profile": "adm"}, "--admin"
        )
        aws_calls = [c for c in shell.calls if c[0] == "aws"]
        self.assertTrue(aws_calls)
        self.assertTrue(all(c[-2:] == ["--profile", "adm"] for c in aws_calls))

    def test_admin_with_the_key_unset_refuses_before_any_call(self) -> None:
        code, shell, err = self._status_with({"aws.profile": "plain"}, "--admin")
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("aws.admin_profile", err)
        self.assertEqual(shell.calls, [])

    def test_an_explicit_profile_wins_over_admin(self) -> None:
        _, shell, _ = self._status_with(
            {"aws.admin_profile": "adm"}, "--admin", "--profile", "p"
        )
        aws_calls = [c for c in shell.calls if c[0] == "aws"]
        self.assertTrue(aws_calls)
        self.assertTrue(all(c[-2:] == ["--profile", "p"] for c in aws_calls))

    def test_json_gives_full_reads(self) -> None:
        code, out = run_status(FakeShell(), "--json")
        self.assertEqual(code, nd.EXIT_OK)
        doc = json.loads(out)
        self.assertEqual(doc["verdict"], "AGREE")
        self.assertEqual(doc["facts"]["door"]["inbound"], 0)
        self.assertIn("LatestSync", doc["facts"]["sync"]["raw"])

    def test_profile_is_passed(self) -> None:
        shell = FakeShell()
        deploy = nd.Deploy(nd.Names("prod"), runner=shell, deployed=lambda: True)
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

    def test_no_running_task_is_not_an_exec(self) -> None:
        code, _, err, shell = self.run_exec(
            ["reload"], shell=FakeShell(**{"list-tasks": '{"taskArns": []}'})
        )
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn("0 running tasks", err)
        self.assertFalse(any("execute-command" in c for c in shell.calls))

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
        self.assertIn("Ask the operator", err)


NEW_TAG = "0.1.3"
REPO_URI = "registry.example/docker-hub/dasmac/dropset-node"
SERVICE_TD = "task-definition/dropset-node-prod-node:4"
REVERT_TD = "task-definition/dropset-node-prod-revert:1"
ONE_OFF = "task/dropset-node-prod-cluster/"
REVERT_ROLE = "the-revert-execution-role-from-the-outputs"
# The node's own refusal wording (its database error), inside a `fatal` line.
REFUSAL = json.dumps({
    "ts": "2026-12-08T10:00:01.000000Z", "level": "fatal", "msg": "failed",
    "error": "the database dropset at host:5432 is at 7, this binary knows up "
             "to 6; run `dropset-node db revert --to 6` from the newer image",
    "exit_code": 1,
})  # fmt: skip
NOT_FOUND = (254, "", "An error occurred (ImageNotFoundException) when calling the "
             "DescribeImages operation: The image with imageId {imageTag:'9.9.9'} "
             "does not exist within the repository")  # fmt: skip


def task_definition() -> dict:
    return {"taskDefinition": {
        "taskDefinitionArn": SERVICE_TD, "family": "dropset-node-prod-node",
        "revision": 4, "status": "ACTIVE", "cpu": "256", "memory": "512",
        "networkMode": "awsvpc", "requiresCompatibilities": ["FARGATE"],
        "executionRoleArn": "the-service-execution-role",
        "taskRoleArn": "the-task-role", "volumes": [],
        "containerDefinitions": [{
            "name": "node", "image": f"{REPO_URI}:{TAG}", "essential": True,
            "healthCheck": {"command": ["CMD", "/usr/local/bin/dropset-node",
                                        "health"]},
            "logConfiguration": {"logDriver": "awslogs"},
        }],
    }}  # fmt: skip


class RevertShell(FakeShell):
    """A shell for the revert: one running task that stops, then one-offs.

    Each one-off task is named by its step (plan, apply, status), so its
    exit code and its log are keyed on the step.
    """

    def __init__(self, exits: dict | None = None, still_running=False, **kw) -> None:
        # `db status`: the probe sees the newer version (0), the closing read
        # a database reverted behind it (4).
        self.exits = {"plan": 0, "apply": 0, "status": [0, 4], **(exits or {})}
        self.stopped = False
        self.still_running = still_running
        self.registered: dict | None = None
        base = {
            "describe-services": json.dumps({"services": [{
                "taskDefinition": SERVICE_TD,
                "networkConfiguration": {"awsvpcConfiguration": {
                    "subnets": ["subnet-1"], "securityGroups": ["sg-0123"]}},
            }]}),
            "describe-task-definition": json.dumps(task_definition()),
            "describe-images": json.dumps({"imageDetails": [{}]}),
            "update-service": self._update,
            "wait": "",
            "list-tasks": self._list,
            "describe-db-clusters": json.dumps(
                {"DBClusters": [{"BackupRetentionPeriod": 7}]}),
            "register-task-definition": self._register,
            "run-task": self._run,
            "describe-tasks": self._describe,
            "logs": self._logs,
        }  # fmt: skip
        super().__init__(**{**base, **kw})

    def _update(self, argv):
        self.stopped = True
        return "{}"

    def _list(self, argv):
        running = not self.stopped or self.still_running
        return json.dumps({"taskArns": [TASK_ARN] if running else []})

    def _register(self, argv):
        self.registered = json.loads(argv[argv.index("--cli-input-json") + 1])
        return json.dumps({"taskDefinition": {"taskDefinitionArn": REVERT_TD}})

    @staticmethod
    def step(command: list[str]) -> str:
        if "status" in command:
            return "status"
        return "apply" if "--apply" in command else "plan"

    def _run(self, argv):
        overrides = json.loads(argv[argv.index("--overrides") + 1])
        command = overrides["containerOverrides"][0]["command"]
        return json.dumps({"tasks": [{"taskArn": ONE_OFF + self.step(command)}]})

    def _describe(self, argv):
        step = argv[argv.index("--tasks") + 1].rsplit("/", 1)[-1]
        # A list gives each run of the step its own exit, in order.
        code = self.exits[step]
        if isinstance(code, list):
            code = code.pop(0)
        return json.dumps({"tasks": [{
            "stoppedReason": "Essential container in task exited",
            "containers": [{"name": "node", "exitCode": code}],
        }]})  # fmt: skip

    def _logs(self, argv):
        step = argv[argv.index("--log-stream-name") + 1].rsplit("/", 1)[-1]
        text = {"plan": "would undo 7: DROP TABLE chains;",
                "apply": "undid 7", "status": "database 6, binary 7"}  # fmt: skip
        return json.dumps({"events": [{"message": text.get(step, "")}]})

    def steps(self) -> list[str]:
        """The one-off tasks run, in order, by step."""
        return [
            self.step(json.loads(c[c.index("--overrides") + 1])
                      ["containerOverrides"][0]["command"])
            for c in self.calls if c[2] == "run-task"
        ]  # fmt: skip

    def families(self) -> list[str]:
        """Each call as its service and verb, the plan's order."""
        return [f"{c[1]} {c[2]}" for c in self.calls]


def run_revert(shell, *args, typed="6", env="prod"):
    out, err = io.StringIO(), io.StringIO()
    deploy = nd.Deploy(
        nd.Names(env),
        runner=shell,
        ask=lambda _: typed,
        now=lambda: nd.datetime(2026, 12, 8, 10, 0, 0, tzinfo=nd.timezone.utc),
    )
    argv = ["revert", env, "--profile", "", "--image", NEW_TAG, "--to", "6", *args]
    with redirect_stdout(out), redirect_stderr(err):
        code = nd.main(argv, deploy=deploy)
    return code, out.getvalue(), err.getvalue()


class RevertTests(unittest.TestCase):
    def test_calls_run_in_the_procedures_order(self) -> None:
        shell = RevertShell()
        code, out, _ = run_revert(shell)
        self.assertEqual(code, nd.EXIT_OK)
        self.assertEqual(shell.families(), [
            "ecs describe-services", "ecs describe-task-definition",
            "ecr describe-images",
            "ecs list-tasks", "ecs update-service", "ecs wait", "ecs list-tasks",
            "rds describe-db-clusters",
            "ecs register-task-definition",
            *["ecs run-task", "ecs wait", "ecs describe-tasks",
              "logs get-log-events"] * 4,
        ])  # fmt: skip
        self.assertEqual(shell.steps(), ["status", "plan", "apply", "status"])
        update = next(c for c in shell.calls if c[2] == "update-service")
        self.assertEqual(update[update.index("--desired-count") + 1], "0")
        self.assertIn("would undo 7", out)
        self.assertIn("database 6, binary 7", out)
        self.assertIn("next: run the rollback", out)
        self.assertIn("status prod", out)

    def test_the_one_off_definition_copies_the_service(self) -> None:
        shell = RevertShell()
        run_revert(shell)
        spec = shell.registered
        self.assertEqual(spec["family"], "dropset-node-prod-revert")
        self.assertNotIn("taskDefinitionArn", spec)
        self.assertNotIn("revision", spec)
        self.assertNotIn("volumes", spec)
        (node,) = spec["containerDefinitions"]
        self.assertEqual(node["image"], f"{REPO_URI}:{NEW_TAG}")
        self.assertEqual(node["command"],
                         ["dropset-node", "db", "revert", "--to", "6"])  # fmt: skip
        self.assertNotIn("healthCheck", node)
        self.assertEqual(node["logConfiguration"], {"logDriver": "awslogs"})
        image = next(c for c in shell.calls if c[1] == "ecr")
        self.assertIn("docker-hub/dasmac/dropset-node", image)
        self.assertIn(f"imageTag={NEW_TAG}", image)

    def test_prod_prints_the_restore_point_and_its_expiry(self) -> None:
        _, out, _ = run_revert(RevertShell())
        self.assertIn("restore point is 2026-12-08T10:00:00Z (UTC)", out)
        self.assertIn("until 2026-12-15T10:00:00Z", out)
        self.assertIn("7-day backup retention", out)

    def test_retention_defaults_to_one_day(self) -> None:
        shell = RevertShell(**{"describe-db-clusters": json.dumps(
            {"DBClusters": [{}]})})  # fmt: skip
        _, out, _ = run_revert(shell)
        self.assertIn("until 2026-12-09T10:00:00Z", out)

    def test_staging_says_the_clone_is_disposable(self) -> None:
        shell = RevertShell(stack=json.dumps({"Stacks": [{"Outputs": [
            {"OutputKey": "StagingRevertExecutionRoleArn",
             "OutputValue": REVERT_ROLE}]}]}))  # fmt: skip
        code, out, _ = run_revert(shell, env="staging")
        self.assertEqual(code, nd.EXIT_OK)
        self.assertEqual(shell.registered["executionRoleArn"], REVERT_ROLE)
        self.assertIn("disposable clone", out)
        self.assertNotIn("restore point", out)
        self.assertFalse(any(c[1] == "rds" for c in shell.calls))

    def test_staging_without_the_revert_role_output_changes_nothing(self) -> None:
        shell = RevertShell(stack=json.dumps({"Stacks": [{"Outputs": []}]}))
        code, _, err = run_revert(shell, env="staging")
        self.assertNotEqual(code, nd.EXIT_OK)
        self.assertIn("StagingRevertExecutionRoleArn", err)
        self.assertFalse(shell.stopped)
        self.assertIsNone(shell.registered)

    def test_a_missing_env_word_is_refused(self) -> None:
        for argv in (["revert", "--image", NEW_TAG, "--to", "6"],
                     ["revert", "dev", "--image", NEW_TAG, "--to", "6"]):  # fmt: skip
            shell = RevertShell()
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                nd.main(argv, deploy=nd.Deploy(nd.Names("prod"), runner=shell))
            self.assertEqual(ctx.exception.code, nd.EXIT_REFUSED)
            self.assertEqual(shell.calls, [])

    def test_a_bad_version_is_refused(self) -> None:
        shell = RevertShell()
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            nd.main(["revert", "prod", "--image", NEW_TAG, "--to", "six"],
                    deploy=nd.Deploy(nd.Names("prod"), runner=shell))  # fmt: skip
        self.assertEqual(ctx.exception.code, nd.EXIT_REFUSED)
        self.assertEqual(shell.calls, [])

    def test_a_tag_with_a_path_is_refused_unread(self) -> None:
        shell = RevertShell()
        out, err = io.StringIO(), io.StringIO()
        deploy = nd.Deploy(nd.Names("prod"), runner=shell)
        with redirect_stdout(out), redirect_stderr(err):
            code = nd.main(["revert", "prod", "--image", "x/y:1", "--to", "6"],
                           deploy=deploy)  # fmt: skip
        self.assertEqual(code, nd.EXIT_REFUSED)
        self.assertEqual(shell.calls, [])

    def test_a_tag_with_no_image_stops_before_the_stop(self) -> None:
        shell = RevertShell(**{"describe-images": NOT_FOUND})
        code, _, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_REFUSED)
        self.assertIn("no image", err)
        self.assertFalse(shell.stopped)
        self.assertNotIn("ecs update-service", shell.families())

    def test_a_task_still_running_goes_no_further(self) -> None:
        shell = RevertShell(still_running=True)
        code, _, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("still run", err)
        self.assertIsNone(shell.registered)
        self.assertNotIn("ecs run-task", shell.families())

    def test_a_wrong_typed_version_stops_before_the_apply(self) -> None:
        shell = RevertShell()
        code, out, err = run_revert(shell, typed="7")
        self.assertEqual(code, nd.EXIT_REFUSED)
        self.assertIn("would undo 7", out)
        self.assertIn("left stopped", err)
        self.assertEqual(shell.steps(), ["status", "plan"])

    def test_a_failed_plan_reports_its_exit_and_leaves_the_node_stopped(self) -> None:
        shell = RevertShell(exits={"plan": 2})
        code, _, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("plan task exited 2", err)
        self.assertIn("left stopped", err)
        self.assertEqual(shell.steps(), ["status", "plan"])
        updates = [c for c in shell.calls if c[2] == "update-service"]
        self.assertEqual(len(updates), 1)

    def test_a_node_without_db_status_stops_before_any_revert(self) -> None:
        # An older node's usage error: its `db revert` would apply at once.
        shell = RevertShell(exits={"status": 3})
        code, _, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("did not run db status (exit 3", err)
        self.assertIn("nothing was reverted", err)
        self.assertEqual(shell.steps(), ["status"])

    def test_a_schema_ahead_of_the_image_still_passes_the_probe(self) -> None:
        shell = RevertShell(exits={"status": 4})
        code, _, _ = run_revert(shell)
        self.assertEqual(code, nd.EXIT_OK)
        self.assertEqual(shell.steps(), ["status", "plan", "apply", "status"])

    def test_a_failed_apply_reports_its_exit(self) -> None:
        shell = RevertShell(exits={"apply": 1})
        code, out, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("exited 1", out)
        self.assertIn("apply task exited 1", err)
        self.assertNotIn("next:", out)

    def test_a_task_that_never_ran_names_its_stop_reason(self) -> None:
        shell = RevertShell(exits={"plan": None})
        code, _, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("Essential container in task exited", err)

    def test_a_denied_stop_is_a_denial(self) -> None:
        shell = RevertShell(**{"update-service": DENIED})
        code, _, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_DENIED)
        self.assertIn("DENIED", err)
        self.assertNotIn("left stopped", err)

    def test_a_failed_wait_after_the_stop_says_the_node_is_left_stopped(self) -> None:
        timed_out = (255, "", "Waiter TasksStopped failed: Max attempts exceeded")
        shell = RevertShell(wait=timed_out)
        code, _, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("left stopped", err)
        self.assertIsNone(shell.registered)

    def test_a_failed_version_read_after_the_apply_is_reported(self) -> None:
        shell = RevertShell(exits={"status": [0, 1]})
        code, out, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("db status exited 1, not 4", err)
        self.assertIn("next: run the rollback", out)

    def test_a_database_still_at_the_newer_version_is_a_failure(self) -> None:
        shell = RevertShell(exits={"status": [0, 0]})
        code, _, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("db status exited 0, not 4", err)

    def test_a_failed_closing_read_says_the_revert_applied(self) -> None:
        def run(argv):
            if "status" in argv[argv.index("--overrides") + 1] and shell.steps_seen:
                return (255, "", "An error occurred (ServerException): boom")
            if "status" in argv[argv.index("--overrides") + 1]:
                shell.steps_seen = True
            return shell._run(argv)

        shell = RevertShell()
        shell.steps_seen = False
        shell.replies["run-task"] = run
        code, _, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("the revert applied", err)

    def test_an_unread_plan_is_not_confirmed(self) -> None:
        def logs(argv):
            stream = argv[argv.index("--log-stream-name") + 1]
            if stream.endswith("plan"):
                return (254, "", "An error occurred (ThrottlingException): slow")
            return json.dumps({"events": []})

        asked = []
        shell = RevertShell(logs=logs)
        out, err = io.StringIO(), io.StringIO()
        deploy = nd.Deploy(nd.Names("prod"), runner=shell,
                           ask=lambda p: asked.append(p) or "6")  # fmt: skip
        with redirect_stdout(out), redirect_stderr(err):
            code = nd.main(["revert", "prod", "--profile", "", "--image", NEW_TAG,
                            "--to", "6"], deploy=deploy)  # fmt: skip
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("plan's output was not read", err.getvalue())
        self.assertEqual(asked, [])
        self.assertEqual(shell.steps(), ["status", "plan"])

    def test_a_failed_log_read_keeps_the_exit_and_stop_reason(self) -> None:
        def logs(argv):
            stream = argv[argv.index("--log-stream-name") + 1]
            if stream.endswith("plan"):
                return (254, "", "An error occurred (ResourceNotFoundException): "
                        "The specified log stream does not exist.")  # fmt: skip
            return json.dumps({"events": []})

        shell = RevertShell(exits={"plan": None}, logs=logs)
        code, out, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("the task's log was not read", out)
        self.assertIn("plan task exited None (Essential container", err)

    def test_a_failure_during_the_apply_says_it_may_have_run(self) -> None:
        def wait(argv):
            if argv[argv.index("--tasks") + 1].endswith("apply"):
                return (255, "", "Waiter TasksStopped failed: Max attempts exceeded")
            return ""

        code, _, err = run_revert(RevertShell(wait=wait))
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("the apply task may have run", err)

    def test_a_registration_with_no_arn_stops(self) -> None:
        shell = RevertShell(**{"register-task-definition": "{}"})
        code, _, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("no ARN", err)
        self.assertEqual(shell.steps(), [])

    def test_a_one_off_that_does_not_start_stops(self) -> None:
        shell = RevertShell(**{"run-task": json.dumps(
            {"tasks": [], "failures": [{"reason": "RESOURCE:CPU"}]})})  # fmt: skip
        code, _, err = run_revert(shell)
        self.assertEqual(code, nd.EXIT_ERROR)
        self.assertIn("did not start", err)
        self.assertIn("left stopped", err)


def refusing_shell(image: str = "") -> FakeShell:
    """No running task; the newest stopped task refused the schema."""

    def tasks(argv):
        stopped = "STOPPED" in argv
        return json.dumps({"taskArns": [TASK_ARN + "-old", TASK_ARN]
                           if stopped else []})  # fmt: skip

    def described(argv):
        return json.dumps({"tasks": [
            {"taskArn": TASK_ARN + "-old", "stoppedAt": "2026-12-08T09:00:00Z"},
            {"taskArn": TASK_ARN, "stoppedAt": "2026-12-08T10:00:00Z",
             "containers": [{"name": "node", "image": image}]},
        ]})  # fmt: skip

    def logs(argv):
        stream = argv[argv.index("--log-stream-name") + 1]
        text = "starting" if stream.endswith("-old") else REFUSAL
        return json.dumps({"events": [{"message": text}]})

    return FakeShell(**{"list-tasks": tasks, "describe-tasks": described,
                        "logs": logs})  # fmt: skip


class StatusNoteTests(unittest.TestCase):
    def test_a_stuck_rollback_prints_the_line_that_continues_it(self) -> None:
        stack = json.dumps({"Stacks": [{
            "StackStatus": "UPDATE_ROLLBACK_FAILED",
            "Parameters": [{"ParameterKey": "ImageTag", "ParameterValue": TAG}],
        }]})  # fmt: skip
        code, out = run_status(FakeShell(stack=stack))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn(
            "aws cloudformation continue-update-rollback --stack-name "
            "dropset-node-prod-service", out,
        )  # fmt: skip

    def test_a_refusing_stopped_task_prints_the_whole_revert_line(self) -> None:
        code, out = run_status(refusing_shell(f"{REPO_URI}:0.1.1"))
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn("the database is at 7, its binary knows up to 6", out)
        self.assertIn(
            f"python3 .claude/tools/node_deploy.py revert prod --image {TAG} --to 6",
            out,
        )

    def test_a_branch_naming_the_refusing_image_offers_no_tag(self) -> None:
        _, out = run_status(refusing_shell(f"{REPO_URI}:{TAG}"))
        self.assertIn("revert prod --image <newer tag> --to 6", out)

    def test_a_failed_stopped_task_read_is_noted(self) -> None:
        shell = refusing_shell()
        shell.replies["describe-tasks"] = DENIED
        code, out = run_status(shell)
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn("note: the stopped tasks were not read", out)

    def test_a_healthy_task_reads_no_stopped_tasks(self) -> None:
        shell = FakeShell()
        code, out = run_status(shell)
        self.assertEqual(code, nd.EXIT_OK)
        self.assertNotIn("note:", out)
        self.assertFalse(any("STOPPED" in c for c in shell.calls))


class FirstDeployNoteTests(unittest.TestCase):
    NOTE = f"{nd.DEPLOYED_KEY} is still false"

    def test_a_prod_agree_with_the_toggle_off_says_to_set_it(self) -> None:
        code, out = run_status(FakeShell(), deployed=lambda: False)
        self.assertEqual(code, nd.EXIT_OK)
        self.assertIn(self.NOTE, out)
        self.assertIn("set deployed = true under [node]", out)

    def test_the_note_rides_in_the_json_notes(self) -> None:
        _, out = run_status(FakeShell(), "--json", deployed=lambda: False)
        self.assertTrue(any(self.NOTE in n for n in json.loads(out)["notes"]))

    def test_the_toggle_on_prints_no_note(self) -> None:
        _, out = run_status(FakeShell())
        self.assertNotIn(self.NOTE, out)

    def test_a_disagree_is_not_asked_about_the_toggle(self) -> None:
        stack = json.dumps({"Stacks": [{
            "StackStatus": "UPDATE_ROLLBACK_FAILED",
            "Parameters": [{"ParameterKey": "ImageTag", "ParameterValue": TAG}],
        }]})  # fmt: skip

        def never() -> bool:
            raise AssertionError("the toggle was read on a DISAGREE")

        code, out = run_status(FakeShell(stack=stack), deployed=never)
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertNotIn(self.NOTE, out)

    def test_staging_is_not_asked_about_the_toggle(self) -> None:
        deploy = nd.Deploy(nd.Names("staging"), deployed=lambda: False)
        self.assertEqual(deploy.first_deploy_notes(), [])

    def test_the_default_reader_takes_only_a_true_toggle(self) -> None:
        deploy = nd.Deploy(nd.Names("prod"))
        with mock.patch.object(nd.dev_config, "get", return_value=True) as get:
            self.assertEqual(deploy.first_deploy_notes(), [])
        get.assert_called_once_with(nd.DEPLOYED_KEY)
        with mock.patch.object(nd.dev_config, "get", return_value=False):
            self.assertIn(self.NOTE, deploy.first_deploy_notes()[0])

    def test_an_unreadable_config_is_noted_not_raised(self) -> None:
        def broken() -> bool:
            raise nd.dev_config.DevConfigError("dev config unreadable")

        deploy = nd.Deploy(nd.Names("prod"), deployed=broken)
        self.assertEqual(deploy.first_deploy_notes(),
                         [f"note: {nd.DEPLOYED_KEY} was not read: "
                          "dev config unreadable"])  # fmt: skip


if __name__ == "__main__":
    unittest.main()
