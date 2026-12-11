#!/usr/bin/env python3
"""Unit tests for node_deploy.py's ``rehearse-revert`` line.

A fake runner keyed on the command stands in for `gh` and `aws`: it tracks
the staging service's desired count and names each one-off task by its image
and step, so a test sets one step's exit or reply and reads the call order.
Nothing here touches GitHub or AWS.
"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import node_deploy as nd  # noqa: E402

CANDIDATE, PROD = "0.3.0-rc.1", "0.2.0"
# Placeholders in the names' shape, never a real ARN or account id: the tool
# reads each one from AWS at run time, so none is a constant here.
REPO_URI = "registry.example/docker-hub/dasmac/dropset-node"
TD = "task-definition/dropset-node-staging-"
TASK = "task/dropset-node-staging-cluster/"
SERVICE_ROLE = "the-service-execution-role"
REVERT_ROLE = "the-revert-execution-role-from-the-outputs"
SECRETS = [{"name": "DROPSET_NODE_KRAKEN_SECRET", "valueFrom": "kraken/secret"}]
PROD_FILE = f"---\nparameters:\n  ImageTag: '{PROD}'\n...\n"
AHEAD = "dropset-node db status: database 7, binary 6, database-ahead"
MATCH = "dropset-node db status: database 6, binary 6, match"
DENIED = (254, "", "An error occurred (AccessDeniedException): User is not "
          "authorized to perform: ecs:UpdateService")  # fmt: skip


class RehearseShell:
    """The staging service, its one-off tasks and the prod deploy file.

    ``status`` holds the two ``db status`` replies on prod's image (the probe,
    then the acceptance), each ``(exit, line)``; ``fail`` maps a command verb
    to a reply that replaces its own.
    """

    def __init__(self, status=None, apply_exit=0, health="HEALTHY", fail=None,
                 still_running=False, interrupt=None):  # fmt: skip
        self.still_running = still_running
        # A verb whose call after the stop raises KeyboardInterrupt.
        self.interrupt = interrupt
        self.status = list(status or [(4, AHEAD), (0, MATCH)])
        self.apply_exit = apply_exit
        self.health = health
        self.fail = dict(fail or {})
        self.desired = 1
        self.calls: list[list[str]] = []
        self.counts: list[str] = []
        self.registered: list[dict] = []
        self.exits: dict[str, object] = {}

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[0] == "gh":
            return 0, base64.b64encode(PROD_FILE.encode()).decode(), ""
        verb = argv[2] if argv[1] != "logs" else "logs"
        if argv[1] == "ecs" and argv[2] == "wait":
            verb = f"wait {argv[3]}"
        if verb == self.interrupt and self.desired == 0:
            self.interrupt = None
            raise KeyboardInterrupt
        if verb in self.fail:
            reply = self.fail.pop(verb)
            if reply is not None:
                return reply
        handler = getattr(self, "_" + verb.replace("-", "_").replace(" ", "_"))
        return 0, json.dumps(handler(argv)), ""

    def _describe_services(self, argv):
        return {"services": [{
            "taskDefinition": TD + "node:4",
            "networkConfiguration": {"awsvpcConfiguration": {"subnets": ["s"]}},
        }]}  # fmt: skip

    def _describe_task_definition(self, argv):
        return {"taskDefinition": {
            "family": "dropset-node-staging-node", "cpu": "256",
            "executionRoleArn": SERVICE_ROLE,
            "containerDefinitions": [{
                "name": "node", "image": f"{REPO_URI}:{CANDIDATE}",
                "healthCheck": {"command": ["CMD", "dropset-node", "health"]},
                "environment": [{"name": "DROPSET_NODE_RUN_DIR", "value": "/tmp"}],
                "secrets": SECRETS,
            }],
        }}  # fmt: skip

    def _describe_stacks(self, argv):
        stack = argv[argv.index("--stack-name") + 1]
        assert stack == "dropset-node-foundation", stack
        return {"Stacks": [{"Outputs": [
            {"OutputKey": "StagingTaskExecutionRoleArn", "OutputValue": SERVICE_ROLE},
            {"OutputKey": "StagingRevertExecutionRoleArn", "OutputValue": REVERT_ROLE},
        ]}]}  # fmt: skip

    def _describe_images(self, argv):
        return {"imageDetails": [{}]}

    def _list_tasks(self, argv):
        running = self.desired or self.still_running
        return {"taskArns": [TASK + "svc"] if running else []}

    def _update_service(self, argv):
        count = argv[argv.index("--desired-count") + 1]
        self.counts.append(count)
        self.desired = int(count)
        return {}

    def _wait_tasks_stopped(self, argv):
        return {}

    def _wait_services_stable(self, argv):
        return {}

    def _register_task_definition(self, argv):
        spec = json.loads(argv[argv.index("--cli-input-json") + 1])
        self.registered.append(spec)
        image = spec["containerDefinitions"][0]["image"]
        which = "older" if image.endswith(f":{PROD}") else "newer"
        return {"taskDefinition": {"taskDefinitionArn": TD + f"revert:{which}"}}

    def _run_task(self, argv):
        which = argv[argv.index("--task-definition") + 1].rsplit(":", 1)[-1]
        command = json.loads(argv[argv.index("--overrides") + 1])[
            "containerOverrides"][0]["command"]  # fmt: skip
        step = "apply" if "--apply" in command else "status"
        task = TASK + f"{which}-{step}-{len(self.calls)}"
        if step == "status":
            code, line = self.status.pop(0)
            self.exits[task] = (code, line)
        else:
            self.exits[task] = (self.apply_exit, "revert: reverted 7 (chains)")
        return {"tasks": [{"taskArn": task}]}

    def _describe_tasks(self, argv):
        arn = argv[argv.index("--tasks") + 1]
        if arn.endswith("/svc"):
            return {"tasks": [{"lastStatus": "RUNNING", "healthStatus": self.health,
                               "containers": [{"name": "node"}]}]}  # fmt: skip
        return {"tasks": [{"containers": [{"name": "node",
                                           "exitCode": self.exits[arn][0]}]}]}  # fmt: skip

    def _logs(self, argv):
        task = argv[argv.index("--log-stream-name") + 1].rsplit("/", 1)[-1]
        arn = TASK + task
        text = self.exits[arn][1] if arn in self.exits else "started"
        return {"events": [{"message": text}]}

    def steps(self) -> list[str]:
        """The one-off tasks run, as ``<image>-<step>``, in order."""
        return [
            c[c.index("--task-definition") + 1].rsplit(":", 1)[-1] + "-"
            + ("apply" if "--apply" in c[c.index("--overrides") + 1] else "status")
            for c in self.calls if c[1:3] == ["ecs", "run-task"]
        ]  # fmt: skip


class Clock:
    """``now`` advancing 42 seconds a call, so the revert's span is known."""

    def __init__(self) -> None:
        self.t = datetime(2026, 12, 10, 10, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        self.t += timedelta(seconds=42)
        return self.t


def run(shell, env="staging"):
    out, err = io.StringIO(), io.StringIO()
    deploy = nd.Deploy(nd.Names(env), runner=shell, now=Clock(), sleep=lambda _: None)
    with redirect_stdout(out), redirect_stderr(err):
        code = nd.main(["rehearse-revert", env, "--profile", ""], deploy=deploy)
    return code, out.getvalue(), err.getvalue()


def verdict(out: str) -> str:
    return [ln for ln in out.splitlines() if ln.startswith(nd.REHEARSE)][-1]


class RehearseTests(unittest.TestCase):
    def test_pass_runs_the_steps_in_order(self) -> None:
        shell = RehearseShell()
        code, out, err = run(shell)
        self.assertEqual(code, nd.EXIT_OK, err)
        self.assertEqual(shell.steps(), ["older-status", "newer-apply", "older-status"])
        self.assertEqual(shell.counts, ["0", "1"])
        order = [" ".join(c[1:3]) for c in shell.calls if c[0] == "aws"]
        runs = [i for i, verb in enumerate(order) if verb == "ecs run-task"]
        updates = [i for i, verb in enumerate(order) if verb == "ecs update-service"]
        # The probe runs before the stop, the revert and acceptance between
        # the stop and the restart.
        self.assertLess(runs[0], updates[0])
        self.assertTrue(updates[0] < runs[1] < runs[2] < updates[1])
        newer = shell.registered[1]["containerDefinitions"][0]
        self.assertEqual(newer["image"], f"{REPO_URI}:{CANDIDATE}")
        self.assertNotIn("healthCheck", newer)
        apply_call = [c for c in shell.calls if c[1:3] == ["ecs", "run-task"]][1]
        self.assertIn(
            '"--to", "6", "--apply"', apply_call[apply_call.index("--overrides") + 1]
        )
        self.assertEqual(shell.registered[0]["family"], "dropset-node-staging-revert")

    def test_staging_one_offs_take_the_revert_role_and_no_secret(self) -> None:
        shell = RehearseShell()
        code, _, err = run(shell)
        self.assertEqual(code, nd.EXIT_OK, err)
        self.assertEqual(len(shell.registered), 2)
        for spec in shell.registered:
            self.assertEqual(spec["executionRoleArn"], REVERT_ROLE)
            node = spec["containerDefinitions"][0]
            self.assertNotIn("secrets", node)
            self.assertEqual(node["environment"][0]["name"], "DROPSET_NODE_RUN_DIR")
        # The outputs are read once, however many one-offs register.
        reads = [
            c for c in shell.calls if c[1:3] == ["cloudformation", "describe-stacks"]
        ]
        self.assertEqual(len(reads), 1)

    def test_a_missing_revert_role_output_fails_before_the_stop(self) -> None:
        shell = RehearseShell(fail={"describe-stacks": (0, json.dumps(
            {"Stacks": [{"Outputs": []}]}), "")})  # fmt: skip
        err = self.assert_failed_at(shell, "probe", [])
        self.assertIn("StagingRevertExecutionRoleArn", err)
        self.assertEqual(shell.registered, [])

    def test_prod_one_offs_keep_the_service_role_and_drop_secrets(self) -> None:
        shell = RehearseShell()
        deploy = nd.Deploy(nd.Names("prod"), runner=shell)
        definition = shell._describe_task_definition([])["taskDefinition"]
        deploy.register_one_off(definition, f"{REPO_URI}:{PROD}",
                                nd.node_command("db", "status"))  # fmt: skip
        spec = shell.registered[0]
        self.assertEqual(spec["executionRoleArn"], SERVICE_ROLE)
        self.assertEqual(spec["family"], "dropset-node-prod-revert")
        self.assertNotIn("secrets", spec["containerDefinitions"][0])
        self.assertEqual(definition["containerDefinitions"][0]["secrets"], SECRETS)
        self.assertFalse(any(c[1] == "cloudformation" for c in shell.calls))

    def test_the_verdict_line_shape(self) -> None:
        _, out, _ = run(RehearseShell())
        self.assertEqual(
            verdict(out),
            f"REHEARSE-REVERT PASS: candidate {CANDIDATE}, prod {PROD}, "
            "versions 7 -> 6, revert 42s",
        )

    def test_prod_is_refused(self) -> None:
        shell = RehearseShell()
        code, _, err = run(shell, env="prod")
        self.assertEqual(code, nd.EXIT_REFUSED)
        self.assertIn("staging only", err)
        self.assertEqual(shell.calls, [])

    def test_no_migration_skips_and_changes_nothing(self) -> None:
        shell = RehearseShell(status=[(0, MATCH)])
        code, out, _ = run(shell)
        self.assertEqual(code, nd.EXIT_OK)
        self.assertTrue(verdict(out).startswith("REHEARSE-REVERT SKIP: "))
        self.assertEqual(shell.counts, [])
        self.assertEqual(shell.steps(), ["older-status"])

    def assert_failed_at(self, shell, step: str, counts: list[str]) -> str:
        code, out, err = run(shell)
        self.assertNotEqual(code, nd.EXIT_OK)
        self.assertTrue(verdict(out).startswith(f"REHEARSE-REVERT FAIL at {step}: "),
                        verdict(out))  # fmt: skip
        self.assertEqual(shell.counts, counts)
        self.assertIn("clone: ", err)
        return err

    def test_a_failed_read_changes_nothing(self) -> None:
        shell = RehearseShell(fail={"describe-images": (254, "", "ImageNotFound")})
        err = self.assert_failed_at(shell, "read", [])
        self.assertIn("unchanged", err)

    def test_a_clone_behind_prod_fails_the_probe(self) -> None:
        shell = RehearseShell(status=[(4, "dropset-node db status: database 5, "
                                       "binary 6, database-behind")])  # fmt: skip
        self.assert_failed_at(shell, "probe", [])

    def test_a_stop_that_leaves_a_task_restores_the_count(self) -> None:
        shell = RehearseShell(still_running=True)
        err = self.assert_failed_at(shell, "stop", ["0", "1"])
        self.assertIn("back at 1", err)

    def test_a_denied_stop_changes_nothing(self) -> None:
        shell = RehearseShell(fail={"update-service": DENIED})
        code, out, err = run(shell)
        self.assertEqual(code, nd.EXIT_DENIED)
        self.assertIn("FAIL at stop", verdict(out))
        self.assertEqual(shell.counts, [])
        self.assertNotIn("back at 1", err)

    def test_a_failed_revert_holds_the_count_while_it_may_run(self) -> None:
        # The revert task may outlive its wait, so the candidate is not
        # restarted to migrate against it.
        err = self.assert_failed_at(RehearseShell(apply_exit=1), "revert", ["0"])
        self.assertIn("may have applied in part", err)
        self.assertIn("was not restarted", err)
        self.assertIn("--desired-count 1", err)

    def test_a_failed_acceptance_names_the_version_read(self) -> None:
        shell = RehearseShell(status=[(4, AHEAD), (4, AHEAD)])
        err = self.assert_failed_at(shell, "accept", ["0", "1"])
        self.assertIn("reads the clone at 7", err)

    def test_a_restore_that_fails_too_names_the_hand_line(self) -> None:
        shell = RehearseShell(status=[(4, AHEAD), (4, AHEAD)], health="UNHEALTHY")
        err = self.assert_failed_at(shell, "accept", ["0", "1"])
        self.assertIn("restart failed too", err)
        self.assertIn("--desired-count 1", err)

    def test_a_status_with_no_line_fails_the_probe(self) -> None:
        err = self.assert_failed_at(RehearseShell(status=[(4, "")]), "probe", [])
        self.assertIn("printed no status line", err)

    def test_an_interrupt_after_the_stop_restores_the_count(self) -> None:
        shell = RehearseShell(interrupt="register-task-definition")
        out, err = io.StringIO(), io.StringIO()
        deploy = nd.Deploy(nd.Names("staging"), runner=shell, now=Clock(),
                           sleep=lambda _: None)  # fmt: skip
        with redirect_stdout(out), redirect_stderr(err):
            with self.assertRaises(KeyboardInterrupt):
                nd.main(["rehearse-revert", "staging", "--profile", ""],
                        deploy=deploy)  # fmt: skip
        self.assertEqual(shell.counts, ["0", "1"])
        self.assertIn("FAIL at revert", verdict(out.getvalue()))

    def test_an_unhealthy_restart_names_the_hand_line(self) -> None:
        err = self.assert_failed_at(
            RehearseShell(health="UNHEALTHY"), "restart", ["0", "1"]
        )
        self.assertIn("--desired-count 1", err)

    def test_the_status_line_parses(self) -> None:
        self.assertEqual(nd.parse_status_line(AHEAD),
                         {"database": 7, "binary": 6, "verdict": "database-ahead"})  # fmt: skip
        self.assertIsNone(nd.parse_status_line("database 6, binary 7"))


if __name__ == "__main__":
    unittest.main()
