#!/usr/bin/env python3
"""Unit tests for node_deploy.py's ``watch``.

A release is a list of changes to one fake world, one applied per poll, and the
clock is the fake sleep's. The run, job and log shapes are those of the 0.3.0
release's image run and of a run started by hand. Nothing here waits, or
touches GitHub or AWS.
"""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone

import node_deploy as nd
from tests.test_node_deploy import (
    DENIED,
    DEPLOY_FILE,
    REFUSAL,
    TASK_ARN,
    FakeShell,
    encoded,
    healthy,
)

OLD, NEW = "0.1.2", "0.1.3"
OLD_SHA, NEW_SHA, FIX_SHA = "a" * 40, "b" * 40, "f" * 40
START = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
BEFORE, AFTER = "2026-12-08T09:00:00Z", "2026-12-08T13:00:00Z"
SYNCED = "2026-12-08T12:30:00Z"
RUN, HAND_RUN, FIX_RUN = 11, 22, 33
NOT_FOUND = (1, "", "gh: Not Found (HTTP 404)")
OFFLINE = (1, "", "error connecting to api.github.com")
EXPIRED = (255, "", "Error loading SSO Token: Token has expired")
IMAGE = "registry.example/docker-hub/dasmac/dropset-node"


def url(run: int) -> str:
    return f"https://github.com/{nd.REPO}/actions/runs/{run}"


def run_of(run: int, sha: str, status="in_progress", conclusion=None,
           created=BEFORE) -> dict:  # fmt: skip
    return {"id": run, "head_sha": sha, "status": status, "conclusion": conclusion,
            "created_at": created, "html_url": url(run)}  # fmt: skip


def job(name: str, conclusion: str | None = "success", status="completed") -> dict:
    return {"id": 7, "name": name, "status": status, "conclusion": conclusion}


BUILDING = [
    job("Read the target"),
    job("Build / Build the node image", None, "in_progress"),
]
BUILT = [job("Read the target"), job("Build / Build the node image"),
         job("Tag the release")]  # fmt: skip
WAITING = [*BUILT, job("Point prod at the commit", None, "waiting")]
POINTED = [*BUILT, job("Point prod at the commit")]
FAILED_BUILD = [job("Read the target"), job("Build / Build the node image", "failure"),
                job("Point prod at the commit", "skipped")]  # fmt: skip
UNRELEASED = [job("Read the target"), job("Build", "skipped"),
              job("Tag the release", "skipped"),
              job("Point prod at the commit", "skipped")]  # fmt: skip


class World(FakeShell):
    """GitHub and AWS at one moment: main names NEW, prod runs OLD."""

    def __init__(self, env: str = "prod") -> None:
        super().__init__()
        self.env = env
        self.tags = {"main": NEW, OLD_SHA: OLD, NEW_SHA: NEW, FIX_SHA: NEW}
        self.pointer = OLD_SHA
        self.runs = {RUN: run_of(RUN, NEW_SHA)}
        self.hand: list[int] = []
        self.jobs = {RUN: BUILDING}
        self.pending: list[str] = []
        self.reviews: list[str] = []
        self.release_tag = ""
        self.log: tuple | str = NOT_FOUND
        self.overrides: dict = {}
        self.settle(OLD, OLD_SHA)

    # --- the changes a release makes ---

    def approval(self) -> None:
        self.jobs[RUN], self.pending = WAITING, ["node-prod"]
        self.runs[RUN]["status"], self.release_tag = "waiting", NEW_SHA

    def moving(self) -> None:
        """Approved, and the job that moves the branch is at work."""
        self.jobs[RUN] = [*BUILT, job("Point prod at the commit", None, "in_progress")]
        self.pending, self.runs[RUN]["status"] = [], "in_progress"

    def fail(self, run: int = RUN) -> None:
        self.runs[run].update(status="completed", conclusion="failure")
        self.jobs[run] = FAILED_BUILD

    def approve(self) -> None:
        self.jobs[RUN], self.pending = POINTED, []
        self.runs[RUN].update(status="completed", conclusion="success")

    def point(self, sha: str = NEW_SHA) -> None:
        self.pointer = sha

    def sync(self, status: str = "IN_PROGRESS", sha: str = NEW_SHA,
             started: str = SYNCED) -> None:  # fmt: skip
        self.replies["sync"] = json.dumps({"LatestSync": {
            "Status": status, "StartedAt": started, "TargetRevision": {"Sha": sha},
        }})  # fmt: skip

    def stack(self, status: str, tag: str, updated: str = AFTER) -> None:
        self.replies["stack"] = json.dumps({"Stacks": [{
            "StackStatus": status, "LastUpdatedTime": updated,
            "Parameters": [{"ParameterKey": "ImageTag", "ParameterValue": tag}],
        }]})  # fmt: skip

    def task(self, tag: str, sha: str, start_line: bool = True) -> None:
        reply = json.loads(healthy()["describe-tasks"])
        reply["tasks"][0]["containers"][0]["image"] = f"{IMAGE}:{tag}"
        self.replies["describe-tasks"] = json.dumps(reply)
        line = f"dropset-node {tag} {sha} started" if start_line else "booting"
        self.replies["logs"] = json.dumps({"events": [{"message": line}]})

    def settle(self, tag: str = NEW, sha: str = NEW_SHA) -> None:
        self.sync("SUCCEEDED", sha)
        self.stack("UPDATE_COMPLETE", tag)
        self.task(tag, sha)
        self.replies["list-tasks"] = lambda argv: json.dumps(
            {"taskArns": [] if "STOPPED" in argv else [TASK_ARN]}
        )

    def refuse(self, tag: str, created: str = AFTER) -> None:
        """No task runs; the newest stopped one refused the schema."""
        self.replies["list-tasks"] = lambda argv: json.dumps(
            {"taskArns": [TASK_ARN] if "STOPPED" in argv else []}
        )
        self.replies["describe-tasks"] = json.dumps({"tasks": [{
            "taskArn": TASK_ARN, "createdAt": created, "stoppedAt": AFTER,
            "containers": [{"name": "node", "image": f"{IMAGE}:{tag}"}],
        }]})  # fmt: skip
        self.replies["logs"] = json.dumps({"events": [{"message": REFUSAL}]})

    # --- the replies ---

    def __call__(self, argv: list[str]) -> tuple[int, str, str]:
        if argv[0] != "gh":
            return super().__call__(argv)
        self.calls.append(argv)
        reply = self.github(argv[2].removeprefix(f"repos/{nd.REPO}/"))
        if isinstance(reply, tuple):
            return reply
        return 0, reply if isinstance(reply, str) else json.dumps(reply), ""

    def github(self, path: str):
        for part, reply in self.overrides.items():
            if part in path:
                return reply
        if path.startswith("contents/"):
            tag = self.tags.get(path.partition("?ref=")[2])
            return NOT_FOUND if tag is None else encoded(DEPLOY_FILE.replace(OLD, tag))
        if path == f"commits/{self.env}":
            return self.pointer + "\n"
        if path.startswith("commits?"):
            return [{"sha": sha, "commit": {"committer": {"date": BEFORE}}}
                    for sha in (NEW_SHA, OLD_SHA)]  # fmt: skip
        if path.startswith("git/ref/tags/"):
            known = {f"dropset-node-v{NEW}": self.release_tag,
                     f"dropset-node-v{OLD}": OLD_SHA}  # fmt: skip
            sha = known.get(path.rsplit("/", 1)[-1])
            return {"object": {"sha": sha}} if sha else NOT_FOUND
        if "event=workflow_dispatch" in path:
            return {"workflow_runs": [self.runs[r] for r in self.hand]}
        if "event=push" in path:
            sha = path.partition("head_sha=")[2]
            runs = [r for n, r in sorted(self.runs.items(), reverse=True)
                    if n not in self.hand and (not sha or r["head_sha"] == sha)]  # fmt: skip
            return {"workflow_runs": runs}
        if path.endswith("/logs"):
            return self.log
        run, _, rest = path.removeprefix("actions/runs/").partition("/")
        if rest == "jobs":
            return {"jobs": self.jobs[int(run)]}
        if rest == "pending_deployments":
            return [{"environment": {"name": name}} for name in self.pending]
        if rest == "approvals":
            return [{"state": state, "environments": [{"name": "node-prod"}]}
                    for state in self.reviews]  # fmt: skip
        return self.runs[int(run)]


def watch(world: World, *changes, args: tuple = (), profile: str = "",
          deployed: bool = True) -> tuple[int, list[str], float]:  # fmt: skip
    """Run the watch, applying one change per poll: its exit, lines and minutes."""
    clock = [START]
    left = list(changes)

    def sleep(seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)
        if left:
            left.pop(0)()

    deploy = nd.Deploy(nd.Names(world.env), runner=world, now=lambda: clock[0],
                       sleep=sleep, deployed=lambda: deployed)  # fmt: skip
    out = io.StringIO()
    with redirect_stdout(out):
        code = nd.main(["watch", world.env, "--profile", profile, *args], deploy=deploy)
    minutes = (clock[0] - START).total_seconds() / 60
    return code, out.getvalue().splitlines(), minutes


def nothing() -> None:
    pass


def pointed() -> World:
    """The branch has just moved to NEW; AWS still shows OLD."""
    world = World()
    world.approval()
    world.approve()
    world.point()
    return world


LIVE = (
    f"LIVE prod dropset-node {NEW} {NEW_SHA}, digest sha256:{'e' * 64}, health HEALTHY"
)


class ReleaseTests(unittest.TestCase):
    def test_a_whole_release_from_the_merge(self) -> None:
        w = World()
        code, lines, _ = watch(
            w, nothing, nothing, w.approval, nothing, w.approve, w.point, nothing,
            w.sync, lambda: w.sync("SUCCEEDED"),
            lambda: w.stack("UPDATE_IN_PROGRESS", NEW), nothing, w.settle,
        )  # fmt: skip
        self.assertEqual(code, nd.EXIT_OK)
        self.assertEqual(lines, [
            f"image run: building dropset-node {NEW} from {NEW_SHA[:12]}: {url(RUN)}",
            f"approval: the run waits on node-prod: {url(RUN)}",
            f"  approving it moves prod to {NEW_SHA} (dropset-node {NEW})",
            f"pointer: waiting for prod to name dropset-node {NEW}",
            f"rollout: prod names {NEW} at {NEW_SHA[:12]}",
            f"  waiting on branch/sync: branch at {NEW_SHA[:12]}, latest sync "
            f"SUCCEEDED at {OLD_SHA[:12]}",
            f"  waiting on sync/stack: synced ImageTag '{NEW}', stack "
            f"UPDATE_COMPLETE with ImageTag '{OLD}'",
            LIVE,
        ])  # fmt: skip

    def test_it_only_reads(self) -> None:
        w = World()
        watch(w, w.approval, w.approve, w.point, w.settle)
        reads = ("get-", "list-", "describe-")
        for argv in w.calls:
            if argv[0] == "gh":
                self.assertEqual(argv[1], "api")
                self.assertFalse(
                    {"-X", "--method", "-f", "-F", "--field", "--input"} & set(argv)
                )
            else:
                self.assertTrue(argv[2].startswith(reads), argv)

    def test_already_live_prints_the_line_at_once(self) -> None:
        w = pointed()
        w.settle()
        code, lines, minutes = watch(w)
        self.assertEqual((code, lines, minutes), (nd.EXIT_OK, [LIVE], 0))

    def test_the_status_notes_follow_the_live_line(self) -> None:
        w = pointed()
        w.settle()
        _, lines, _ = watch(w, deployed=False)
        self.assertEqual(lines[0], LIVE)
        self.assertIn("note: prod agrees but node.deployed is still false", lines[1])

    def test_a_restart_begins_at_the_approval(self) -> None:
        w = World()
        w.approval()
        code, lines, _ = watch(w, w.approve, w.point, w.settle)
        self.assertEqual(code, nd.EXIT_OK)
        self.assertTrue(lines[0].startswith("approval:"))

    def test_the_move_under_way_is_the_pointer_step(self) -> None:
        w = World()
        w.approval()
        _, lines, _ = watch(w, w.moving, nothing, w.approve, w.point, w.settle)
        self.assertEqual([ln.split(":")[0] for ln in lines if ln[0] != " "],
                         ["approval", "pointer", "rollout", LIVE.split(":")[0]])  # fmt: skip

    def test_a_restart_begins_at_the_pointer(self) -> None:
        w = World()
        w.moving()
        code, lines, _ = watch(w, w.approve, w.point, w.settle)
        self.assertEqual(code, nd.EXIT_OK)
        self.assertTrue(lines[0].startswith("pointer:"))

    def test_a_release_landed_inside_a_group_follows_the_groups_run(self) -> None:
        # The push's one run is at the group's last commit, not the release's.
        w = World()
        w.runs = {FIX_RUN: run_of(FIX_RUN, FIX_SHA, created=AFTER),
                  FIX_RUN + 1: run_of(FIX_RUN + 1, "9" * 40, created=AFTER)}  # fmt: skip
        w.jobs = {FIX_RUN: BUILDING, FIX_RUN + 1: BUILDING}
        w.tags["9" * 40] = NEW
        code, lines, _ = watch(w, lambda: w.point(FIX_SHA),
                               lambda: w.settle(NEW, FIX_SHA))  # fmt: skip
        self.assertEqual(code, nd.EXIT_OK)
        self.assertIn(f"from {FIX_SHA[:12]}: {url(FIX_RUN)}", lines[0])

    def test_another_versions_build_is_not_the_releases(self) -> None:
        # The release's own run is not registered yet.
        w = World()
        own = w.runs.pop(RUN)
        w.runs[9] = run_of(9, "9" * 40, created=AFTER)
        w.jobs[9], w.tags["9" * 40] = BUILDING, OLD
        _, lines, _ = watch(w, lambda: w.runs.update({RUN: own}))
        self.assertIn(f"from {NEW_SHA[:12]}: {url(RUN)}", lines[0])

    def test_a_cancelled_hand_run_does_not_hide_the_releases_approval(self) -> None:
        w = World()
        w.approval()
        w.runs[HAND_RUN] = run_of(HAND_RUN, NEW_SHA, "completed", "cancelled", AFTER)
        w.hand, w.jobs[HAND_RUN] = [HAND_RUN], [job("Read the target")]
        w.log = f"| Commit | `{NEW_SHA}` |\n| Tag | `{NEW}` |\n"
        code, lines, _ = watch(w, nothing, w.approve, w.point, w.settle)
        self.assertEqual(code, nd.EXIT_OK)
        self.assertEqual(lines[0], f"approval: the run waits on node-prod: {url(RUN)}")

    def test_a_task_with_no_start_line_is_waited_for(self) -> None:
        w = pointed()
        w.settle()
        w.task(NEW, NEW_SHA, start_line=False)
        code, lines, _ = watch(w, nothing, w.settle)
        self.assertEqual(code, nd.EXIT_OK)
        self.assertIn("  waiting on the start line: the task has not printed one yet",
                      lines)  # fmt: skip

    def test_a_log_stream_not_there_yet_is_waited_for(self) -> None:
        w = pointed()
        w.settle()
        w.replies["logs"] = (254, "", "ResourceNotFoundException: no log stream")
        code, _, _ = watch(w, w.settle)
        self.assertEqual(code, nd.EXIT_OK)

    def test_a_fix_merged_after_a_failed_build_is_followed(self) -> None:
        w = World()
        w.runs[RUN].update(status="completed", conclusion="failure")
        w.jobs[RUN] = FAILED_BUILD
        w.runs[FIX_RUN] = run_of(FIX_RUN, FIX_SHA, created=AFTER)
        w.jobs[FIX_RUN] = BUILDING
        code, lines, _ = watch(w, lambda: w.point(FIX_SHA),
                               lambda: w.settle(NEW, FIX_SHA))  # fmt: skip
        self.assertEqual(code, nd.EXIT_OK)
        self.assertIn(f"from {FIX_SHA[:12]}: {url(FIX_RUN)}", lines[0])


class StagingTests(unittest.TestCase):
    def test_staging_starts_at_the_rollout_and_looks_for_no_run(self) -> None:
        w = World("staging")
        w.point()
        code, lines, _ = watch(w, w.settle)
        self.assertEqual(code, nd.EXIT_OK)
        self.assertTrue(lines[0].startswith("rollout: staging names"))
        self.assertTrue(lines[-1].startswith(f"LIVE staging dropset-node {NEW}"))
        self.assertFalse(any("actions/" in c[2] for c in w.calls if c[0] == "gh"))

    def test_staging_waits_for_an_expected_version(self) -> None:
        w = World("staging")
        code, lines, _ = watch(w, w.point, w.settle, args=("--expect", NEW))
        self.assertEqual(code, nd.EXIT_OK)
        self.assertEqual(lines[0],
                         f"pointer: waiting for staging to name dropset-node {NEW}")  # fmt: skip

    def test_free_staging_has_no_target(self) -> None:
        w = World("staging")
        w.tags[OLD_SHA] = ""
        code, lines, _ = watch(w)
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertIn("names no ImageTag on staging", lines[-1])


class RollbackTests(unittest.TestCase):
    """prod runs NEW; a run started by hand takes it back to OLD."""

    def world(self) -> World:
        w = pointed()
        w.settle()
        # OLD's own release run, long finished, is not the run to follow.
        w.runs[5] = run_of(5, OLD_SHA, "completed", "success", "2026-12-01T00:00:00Z")
        w.jobs[5] = POINTED
        return w

    def starting(self, w: World) -> None:
        """The run has appeared; its first job has not named the target."""
        self.start(w)
        w.runs[HAND_RUN]["status"], w.pending = "in_progress", []
        w.jobs[HAND_RUN] = [job("Read the target", None, "in_progress")]

    def roll_back(self, w: World, *before) -> list[str]:
        code, lines, _ = watch(
            w, *before, lambda: self.start(w), nothing, lambda: w.point(OLD_SHA),
            lambda: w.settle(OLD, OLD_SHA), args=("--expect", OLD),
        )  # fmt: skip
        self.assertEqual(code, nd.EXIT_OK, lines)
        return lines

    def test_an_old_rejected_release_run_does_not_stop_it(self) -> None:
        w = self.world()
        w.runs[5]["conclusion"], w.reviews = "failure", ["rejected"]
        w.jobs[5] = [*BUILT, job("Point prod at the commit", "failure")]
        lines = self.roll_back(w, nothing, lambda: self.starting(w))
        self.assertTrue(lines[0].startswith("approval:"))

    def test_a_retry_is_waited_for_past_the_failed_attempt(self) -> None:
        w = self.world()
        self.start(w)
        w.runs[21] = run_of(21, NEW_SHA, created=START.isoformat())
        w.fail(21)
        w.jobs[21] = [job("Read the target"), job("Build", "failure")]
        self.starting(w)
        w.hand = [HAND_RUN, 21]
        lines = self.roll_back(w, nothing)
        self.assertIn(url(HAND_RUN), lines[0])

    def test_an_unread_target_is_asked_for_again(self) -> None:
        w = self.world()
        self.start(w)
        log, w.log = w.log, NOT_FOUND
        _, lines, minutes = watch(w, nothing, lambda: setattr(w, "log", log),
                                  args=("--expect", OLD))  # fmt: skip
        self.assertIn("its target could not be read", lines[1])
        self.assertIn(f"moves prod to {OLD_SHA}", lines[3])
        # Saying it again does not start the approval's hour again.
        self.assertEqual(minutes, 60)

    def test_a_cancelled_duplicate_does_not_hide_the_run_that_waits(self) -> None:
        w = self.world()
        self.start(w)
        w.runs[23] = run_of(23, NEW_SHA, "completed", "cancelled", AFTER)
        w.hand, w.jobs[23] = [23, HAND_RUN], [job("Read the target")]
        lines = self.roll_back(w)
        self.assertIn(url(HAND_RUN), lines[0])

    def test_an_unread_run_for_another_version_is_dropped(self) -> None:
        w = self.world()
        self.start(w)
        log, w.log = w.log.replace(OLD, "0.1.1"), NOT_FOUND
        _, lines, _ = watch(w, nothing, lambda: setattr(w, "log", log),
                            args=("--expect", OLD))  # fmt: skip
        self.assertEqual(sum(ln.startswith("approval:") for ln in lines), 1)
        self.assertTrue(lines[2].startswith("image run: not followed"))

    def reject(self, w: World) -> None:
        w.runs[HAND_RUN].update(status="completed", conclusion="failure")
        w.jobs[HAND_RUN] = [job("Read the target"),
                            job("Point prod at the commit", "failure")]  # fmt: skip
        w.pending, w.reviews = [], ["rejected"]

    def test_an_unread_run_rejected_stops_it(self) -> None:
        w = self.world()
        self.start(w)
        w.log = NOT_FOUND
        code, lines, minutes = watch(w, nothing, lambda: self.reject(w),
                                     args=("--expect", OLD))  # fmt: skip
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertLess(minutes, 2)
        self.assertIn("the approval was rejected", lines[-1])

    def test_a_rejected_run_for_another_version_does_not_stop_it(self) -> None:
        w = self.world()
        self.start(w)
        log, w.log = w.log.replace(OLD, "0.1.1"), NOT_FOUND

        def end() -> None:
            self.reject(w)
            w.log = log

        _, lines, _ = watch(w, nothing, end, args=("--expect", OLD))
        self.assertFalse(any("rejected" in ln for ln in lines))

    def test_the_releases_own_run_wins_over_an_unread_one(self) -> None:
        w = World()
        w.runs[HAND_RUN] = run_of(HAND_RUN, OLD_SHA, "waiting")
        w.hand, w.jobs[HAND_RUN] = [HAND_RUN], [job("Read the target")]
        _, lines, _ = watch(w)
        self.assertIn(url(RUN), lines[0])

    def start(self, w: World) -> None:
        w.runs[HAND_RUN] = run_of(HAND_RUN, NEW_SHA, "waiting", created=AFTER)
        w.hand, w.pending = [HAND_RUN], ["node-prod"]
        w.jobs[HAND_RUN] = [job("Read the target"), job("Build", "skipped"),
                            job("Point prod at the commit", None, "waiting")]  # fmt: skip
        w.log = (f"2026-12-08T12:00:01Z | Commit | `{OLD_SHA}` |\n"
                 f"2026-12-08T12:00:01Z | Tag | `{OLD}` |\n")  # fmt: skip

    def test_the_run_appears_after_the_watch_starts(self) -> None:
        w = self.world()
        code, lines, _ = watch(
            w, nothing, lambda: self.start(w), nothing, lambda: w.point(OLD_SHA),
            lambda: w.settle(OLD, OLD_SHA), args=("--expect", OLD),
        )  # fmt: skip
        self.assertEqual(code, nd.EXIT_OK)
        self.assertEqual(
            lines[0], f"approval: the run waits on node-prod: {url(HAND_RUN)}"
        )
        # The commit is the log's, not the run's own head.
        self.assertIn(f"moves prod to {OLD_SHA} (dropset-node {OLD})", lines[1])
        self.assertIn(f"LIVE prod dropset-node {OLD} {OLD_SHA}", lines[-1])

    def test_an_unread_target_is_said_before_the_approval(self) -> None:
        w = self.world()
        self.start(w)
        w.log = NOT_FOUND
        _, lines, _ = watch(w, args=("--expect", OLD))
        self.assertIn("its target could not be read", lines[1])

    def test_a_run_for_another_version_is_not_followed(self) -> None:
        w = self.world()
        self.start(w)
        w.log = w.log.replace(OLD, "0.1.1")
        _, lines, _ = watch(w, args=("--expect", OLD))
        self.assertTrue(lines[0].startswith("image run: not followed (none found)"))


class EarlyStopTests(unittest.TestCase):
    def stopped(self, w: World, *changes) -> list[str]:
        code, lines, minutes = watch(w, *changes)
        self.assertEqual(code, nd.EXIT_DISAGREE, lines)
        self.assertLess(minutes, 5)
        return lines

    def test_a_failed_image_run(self) -> None:
        w = World()

        lines = self.stopped(w, w.fail)
        self.assertEqual(
            lines[-1],
            f"STOPPED prod {NEW}: the image run ended in failure "
            f"('Build / Build the node image'): {url(RUN)}",
        )

    def test_a_run_already_failed_stops_once_nothing_replaces_it(self) -> None:
        w = World()
        w.fail()
        lines = self.stopped(w)
        self.assertEqual(len(lines), 1)
        self.assertIn("the image run ended in failure", lines[0])

    def reviewed(self, *reviews: str) -> str:
        w = World()
        w.approval()

        def end() -> None:
            w.runs[RUN].update(status="completed", conclusion="failure")
            w.jobs[RUN] = [*BUILT, job("Point prod at the commit", "failure")]
            w.pending, w.reviews = [], list(reviews)

        return self.stopped(w, end)[-1]

    def test_a_rejected_approval(self) -> None:
        self.assertIn("the approval was rejected", self.reviewed("rejected"))

    def test_an_approved_move_that_failed_is_not_a_rejection(self) -> None:
        self.assertIn("ended in failure ('Point prod at the commit')",
                      self.reviewed("approved"))  # fmt: skip

    def test_a_run_that_asks_for_no_approval(self) -> None:
        w = World()

        def end() -> None:
            w.runs[RUN].update(status="completed", conclusion="success")
            w.jobs[RUN] = UNRELEASED

        self.assertIn("without asking for the approval", self.stopped(w, end)[-1])

    def test_a_failed_sync_of_the_targets_commit(self) -> None:
        w = pointed()
        lines = self.stopped(w, w.sync, lambda: w.sync("FAILED"))
        self.assertIn(f"the Git sync of {NEW_SHA[:12]} reads FAILED", lines[-1])

    def test_an_older_commits_failed_sync_is_waited_out(self) -> None:
        w = pointed()
        w.sync("FAILED", OLD_SHA)
        code, _, _ = watch(w, nothing, w.settle)
        self.assertEqual(code, nd.EXIT_OK)

    def test_a_stack_rolling_back(self) -> None:
        w = pointed()
        lines = self.stopped(
            w, w.sync, lambda: w.stack("UPDATE_ROLLBACK_IN_PROGRESS", OLD)
        )
        self.assertIn("the stack is in UPDATE_ROLLBACK_IN_PROGRESS", lines[-1])

    def test_an_earlier_deploys_rollback_is_waited_out(self) -> None:
        w = pointed()
        w.sync()
        w.stack("UPDATE_ROLLBACK_COMPLETE", OLD, BEFORE)
        code, _, _ = watch(w, nothing, w.settle)
        self.assertEqual(code, nd.EXIT_OK)

    def test_a_stuck_rollback_prints_the_line_that_continues_it(self) -> None:
        w = pointed()
        w.stack("UPDATE_ROLLBACK_FAILED", OLD, BEFORE)
        lines = self.stopped(w)
        self.assertIn("aws cloudformation continue-update-rollback", lines[-1])

    def test_a_refused_schema_prints_the_revert_line(self) -> None:
        w = pointed()
        lines = self.stopped(w, w.sync, lambda: w.refuse(NEW))
        self.assertIn("the node refused the database's schema", lines[-2])
        self.assertIn(
            "node_deploy.py revert prod --image <newer tag> --to 6", lines[-1]
        )

    def test_a_refusal_under_an_older_commits_sync_still_stops(self) -> None:
        # The tip moved over commits that changed no watched file.
        w = pointed()
        w.tags[FIX_SHA] = NEW
        w.sync("SUCCEEDED", FIX_SHA)
        w.stack("UPDATE_COMPLETE", NEW)
        w.refuse(NEW)
        lines = self.stopped(w)
        self.assertIn("node_deploy.py revert prod", lines[-1])

    def test_a_refusal_the_running_task_got_past_is_waited_out(self) -> None:
        w = pointed()
        w.sync()
        w.refuse(NEW)
        refused = dict(w.replies)
        w.settle()
        w.sync()
        well = dict(w.replies)
        old = TASK_ARN + "-old"
        refused["list-tasks"] = json.dumps({"taskArns": [old]})
        refused["describe-tasks"] = refused["describe-tasks"].replace(TASK_ARN, old)
        for key in ("list-tasks", "describe-tasks", "logs"):
            w.replies[key] = lambda argv, key=key: self.either(refused, well, key, argv)
        code, _, _ = watch(w, nothing, w.settle)
        self.assertEqual(code, nd.EXIT_OK)

    @staticmethod
    def either(refused: dict, well: dict, key: str, argv: list[str]):
        old = "STOPPED" in argv or any(arg.endswith("-old") for arg in argv)
        reply = (refused if old else well)[key]
        return reply(argv) if callable(reply) else reply

    def test_an_earlier_deploys_refusal_is_waited_out(self) -> None:
        w = pointed()
        w.sync()
        w.refuse(NEW, BEFORE)
        code, _, _ = watch(w, nothing, w.settle)
        self.assertEqual(code, nd.EXIT_OK)

    def test_a_branch_moved_on_during_the_rollout(self) -> None:
        w = pointed()
        lines = self.stopped(w, nothing, lambda: w.point(OLD_SHA))
        self.assertIn(f"prod has moved on and names {OLD}", lines[-1])


class TimeOutTests(unittest.TestCase):
    def timed_out(
        self, w: World, *changes, args: tuple = ()
    ) -> tuple[list[str], float]:
        code, lines, minutes = watch(w, *changes, args=args)
        self.assertEqual(code, nd.EXIT_DISAGREE)
        self.assertTrue(any(ln.startswith(f"TIMED OUT prod {NEW}") for ln in lines))
        # A line per change, never one per poll.
        self.assertLess(len(lines), 8)
        return lines, minutes

    def test_an_image_run_that_never_ends(self) -> None:
        lines, minutes = self.timed_out(World())
        self.assertEqual(minutes, 60)
        self.assertIn("the image run has not finished", lines[-1])

    def test_an_approval_that_never_comes(self) -> None:
        w = World()
        w.approval()
        lines, minutes = self.timed_out(w)
        self.assertEqual(minutes, 60)
        self.assertIn("no approval", lines[-1])
        self.assertIn("last verdict: AGREE", lines[-1])

    def test_a_pointer_that_never_moves(self) -> None:
        w = World()
        w.approval()
        lines, _ = self.timed_out(w, w.approve, args=("--timeout", "5"))
        self.assertIn("prod does not name the target after 5 minutes", lines[-1])

    def test_a_move_aws_never_saw_names_the_connection(self) -> None:
        lines, minutes = self.timed_out(pointed())
        self.assertEqual(minutes, 20)
        self.assertIn("last verdict: DISAGREE branch/sync", lines[-2])
        self.assertIn("AWS did not see the move", lines[-1])
        self.assertIn("GitHub connection", lines[-1])

    def test_a_rollout_that_never_settles_does_not_blame_the_connection(self) -> None:
        w = pointed()
        lines, _ = self.timed_out(w, w.sync)
        self.assertIn("last verdict: DISAGREE branch/sync", lines[-1])

    def test_the_pointer_and_the_rollout_share_one_limit(self) -> None:
        w = World()
        w.approval()
        # Three polls a minute: ten minutes at the pointer, ten in the rollout.
        _, minutes = self.timed_out(w, w.approve, *[nothing] * 29, w.point)
        self.assertAlmostEqual(minutes, 20 + 1 / 3)


class ReadFailureTests(unittest.TestCase):
    def test_a_denied_read_stops_with_the_denied_exit(self) -> None:
        w = pointed()
        w.replies["stack"] = DENIED
        code, lines, minutes = watch(w)
        self.assertEqual((code, minutes), (nd.EXIT_DENIED, 0))
        self.assertEqual(lines[-1],
                         "run: python3 .claude/tools/node_deploy.py status prod")  # fmt: skip

    def test_an_expired_login_stops_before_the_approval(self) -> None:
        w = World()
        w.replies["sync"] = EXPIRED
        code, lines, minutes = watch(w, profile="ops")
        self.assertEqual((code, minutes), (nd.EXIT_ERROR, 0))
        self.assertEqual(lines[-1], "run: aws sso login --profile ops")

    def test_a_denied_start_line_stops(self) -> None:
        w = pointed()
        w.settle()
        w.replies["logs"] = DENIED
        self.assertEqual(watch(w)[0], nd.EXIT_DENIED)

    def test_runs_that_cannot_be_read_are_said_and_passed_over(self) -> None:
        w = World()
        w.overrides["actions/"] = OFFLINE
        code, lines, _ = watch(w, *[nothing] * nd.WATCH_RUN_MISSES, w.point, w.settle)
        self.assertEqual(code, nd.EXIT_OK)
        self.assertIn("image run: not followed (the image runs failed", lines[0])
        self.assertTrue(lines[1].startswith("pointer:"))

    def test_a_passing_branch_failure_is_ridden_out(self) -> None:
        w = World()
        w.approval()
        code, _, _ = watch(
            w, lambda: w.overrides.update({"commits/prod": OFFLINE}), nothing,
            w.overrides.clear, w.approve, w.point, w.settle,
        )  # fmt: skip
        self.assertEqual(code, nd.EXIT_OK)

    def test_a_lasting_branch_failure_stops(self) -> None:
        w = World()
        w.approval()
        code, lines, minutes = watch(
            w, lambda: w.overrides.update({"commits/prod": OFFLINE})
        )
        self.assertEqual((code, minutes), (nd.EXIT_ERROR, 3))
        self.assertIn("the prod branch read failed", lines[-2])

    def test_one_failed_read_of_the_run_is_ridden_out(self) -> None:
        w = World()
        w.approval()
        code, lines, _ = watch(
            w, lambda: w.overrides.update({"actions/": OFFLINE}), w.overrides.clear,
            w.approve, w.point, w.settle,
        )  # fmt: skip
        self.assertEqual(code, nd.EXIT_OK)
        self.assertFalse(any("not followed" in ln for ln in lines))


if __name__ == "__main__":
    unittest.main()
