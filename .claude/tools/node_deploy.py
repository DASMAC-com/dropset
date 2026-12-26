#!/usr/bin/env python3
"""Read whether a node deploy landed, or run a node subcommand on it.

GitHub holds no AWS identity, so it cannot see whether a move of the watched
branch reached the running task. This tool reads every link of that chain from
the caller's own AWS login and says whether they agree. It holds no credential
of its own: AWS decides who may look and who may act.

Subcommands:

* ``status prod|staging`` — one line per fact, then a verdict:

  - ``branch``: the commit the branch points at, and the ``ImageTag`` its
    deploy file (``infra/aws/deploy/node-<env>.yml``) names there;
  - ``sync``: the latest Git sync's status, commit and start time;
  - ``stack``: the service stack's status and its ``ImageTag`` parameter;
  - ``task``: the running task's status, health and image digest, and the
    version and commit from its start line;
  - ``door``: the count of inbound rules on the node's security groups;
  - ``verdict``: ``AGREE``, ``DISAGREE`` naming the first pair that differs
    (branch/sync, sync/stack, stack/task, then a non-zero door), or
    ``UNKNOWN`` naming a read that was denied or failed.

  ``--json`` prints every read in full instead. Three notes follow the facts
  when they apply: a stack stuck in ``UPDATE_ROLLBACK_FAILED`` (with the AWS
  line that continues its rollback), a newest stopped task that refused the
  schema (with the whole ``revert`` line to run), and a prod ``AGREE`` while
  the dev config's ``node.deployed`` is still false (saying to set it, so the
  rehearse-revert check binds after the first deploy).

* ``watch prod|staging [--expect <version>] [--timeout <minutes>]`` — follows a
  release to the running task: the image run, the operator's approval, the
  branch, then the chain ``status`` checks. One line per change of step or of
  the pair waited on, then ``LIVE ...`` (exit 0), or ``STOPPED`` / ``TIMED OUT``
  naming the fact (exit 1, or 3 or 4 when a failed or denied read stopped it). Reads only: it never approves a run. It keeps no
  state, so it may be stopped and started again at any moment.

* ``revert prod|staging --image <tag> --to <n>`` — takes the schema back to
  version ``<n>`` with the newer image ``<tag>``, the only one holding the
  down files: stops the service (desired count 0, never set back here),
  prints the restore point, runs ``dropset-node db revert --to <n>`` as a
  one-off task to show the plan, asks for ``<n>`` to be typed, runs it again
  with ``--apply``, then ``db status``, and names the next step (the rollback
  run). It reads nothing from the stack, so it works while the stack is stuck.

* ``rehearse-revert staging`` (``prod`` is refused) — proves a candidate's
  revert on the staging clone: reads the candidate's tag from the service and
  prod's from the ``prod`` branch's deploy file, runs ``db status`` on prod's
  image (``match`` is ``SKIP``: the candidate adds no migration, and nothing
  changes), stops the service, reverts the clone to prod's version on the
  candidate's image with ``--apply`` and no typed confirmation, needs prod's
  image to read ``match``, then sets the count back to 1 and waits for a
  healthy task. One ``REHEARSE-REVERT PASS|FAIL|SKIP`` line ends it; a failure
  still restores the count and says where the clone is.

* ``exec prod|staging -- <subcommand> [args]`` — runs ``dropset-node
  <subcommand> [args]`` in the running task through ECS Exec and prints its
  output. Only the names in ``NODE_SUBCOMMANDS`` pass: this is the manifest
  and reload path, not a shell. The guard is the tool's, not a security
  boundary, since AWS cannot limit which command an exec runs. It needs the
  Session Manager plugin installed locally. A node binary that does not take
  these subcommands ignores its arguments and starts a second node in the
  task: run ``exec`` only against a node release that has them.

Exit 0 on AGREE, a watch that ends LIVE, a successful exec session, an applied revert or
a rehearsal's PASS or SKIP, 1 on DISAGREE, a watch that stopped on a fact or timed out,
or no task to exec into, 2 on a refused command or a revert not confirmed, 3 when a
read, a tool, the login, the exec, a revert task or a rehearsal step failed, 4 when AWS
denied a call: a denial is reported as such, never as a failure of the node. An exec's
exit is the session's, not the node command's, so read its output.

The AWS calls take ``--profile`` (default ``aws.profile`` in the dev config,
``dev_config.py``; an unreadable file is exit 3 before any call) and
``--region``; ``--admin`` selects ``aws.admin_profile`` for a call that creates
IAM (exit 3 when unset, ``--profile`` still wins). See ``docs/node/deploy.md``.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import shlex
import shutil
import subprocess
import sys
import time
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

import dev_config

REPO = "DASMAC-com/dropset"
ENVS = ("prod", "staging")
CONTAINER = "node"
BINARY = "dropset-node"

#: The node subcommands ``exec`` runs. Anything else is refused.
NODE_SUBCOMMANDS = ("manifest", "reload")

EXIT_OK, EXIT_DISAGREE, EXIT_REFUSED, EXIT_ERROR, EXIT_DENIED = 0, 1, 2, 3, 4

#: The dev config toggle the rehearse-revert check skips on while false.
DEPLOYED_KEY = "node.deployed"

#: Stack statuses a settled, successful deploy leaves.
STACK_SETTLED = ("CREATE_COMPLETE", "UPDATE_COMPLETE")

#: Log events read from the head of the task's stream to find its start line.
START_LINE_SCAN = 50

_DENIED = re.compile(
    r"AccessDenied|UnauthorizedOperation|not authorized to perform|"
    r"explicit deny",
    re.IGNORECASE,
)
# Checked before `_MISSING`: an absent SSO token reads "Token ... does not
# exist", which is a login to renew, not a missing resource.
_LOGIN = re.compile(
    r"SSO Token|token from sso|Token has expired|ExpiredToken|"
    r"Unable to locate credentials|"
    r"session has expired|sso login",
    re.IGNORECASE,
)
_MISSING = re.compile(
    r"does not exist|NotFound|ResourceNotFound|HTTP 404|Not Found|"
    r"No commit found",
    re.IGNORECASE,
)
_IMAGE_TAG = re.compile(r"^\s*ImageTag:\s*['\"]?([^'\"\s]*)['\"]?\s*$", re.M)
_TEMPLATE_PATH = re.compile(
    r"^\s*template-file-path:\s*['\"]?([^'\"\s]*)['\"]?\s*$", re.M
)
_PLAIN_START = re.compile(rf"^{BINARY} (\S+) (\S+) started$")
_SAFE_ARG = re.compile(r"^[A-Za-z0-9._=:,/@+-]+$")
_IMAGE_TAG_SHAPE = re.compile(r"^[A-Za-z0-9._-]+$")
# The node's refusal of a database ahead of it (the manifest design's MR5):
# "the database <target> is at 7, this binary knows up to 6; ...", carried
# in its `fatal` JSON line, so it is searched for anywhere in the line.
_REFUSAL = re.compile(r"\bis at (\d+), this binary knows up to (\d+)")

#: The stack status a rollback that could not finish leaves.
ROLLBACK_FAILED = "UPDATE_ROLLBACK_FAILED"

#: The task definition fields a registration takes back, copied as they are.
REGISTER_KEYS = (
    "containerDefinitions", "cpu", "ephemeralStorage", "executionRoleArn",
    "ipcMode", "memory", "networkMode", "pidMode", "placementConstraints",
    "proxyConfiguration", "requiresCompatibilities", "runtimePlatform",
    "taskRoleArn", "volumes",
)  # fmt: skip

#: How the rollback run is named in the revert's closing step.
ROLLBACK_RUN = (
    "the `Node image` workflow (.github/workflows/node-image.yml), run by "
    "hand with the last good commit, then its approval"
)

#: `dropset-node db status`'s exits: versions match, or they differ.
DB_STATUS_EXITS = (0, 4)

#: Its exit once the newer image has reverted below its own version.
DB_STATUS_BEHIND = 4

#: How a one-off task's output reads when its log could not be read.
LOG_NOT_READ = "(the task's log was not read"

#: The retention RDS gives a cluster that names none.
DEFAULT_RETENTION_DAYS = 1

#: The rehearsal's verdict word, which ``rehearse_revert_check.py`` looks for.
REHEARSE = "REHEARSE-REVERT"

#: Reads of the restarted task's health, and the seconds between them.
HEALTH_POLLS, HEALTH_POLL_SECS = 20, 15

#: Seconds between the watch's polls.
WATCH_POLL_SECS = 20

#: Minutes the image run, and then its approval, may each take under a watch.
WATCH_RUN_MINS = 60

#: Minutes from the approval to the running task, unless ``--timeout`` says.
WATCH_ROLLOUT_MINS = 20

#: Polls in a row that may find no image run, or fail to read the branch, before
#: the watch gives up on it. A run started by hand names its target only once
#: its first job ends, about a minute in.
WATCH_RUN_MISSES = 9

#: The image workflow, its approval's environment and the names of its jobs.
IMAGE_WORKFLOW = "node-image.yml"
APPROVAL_ENV = "node-prod"
TARGET_JOB, BUILD_JOB, POINT_JOB = (
    "Read the target", "Build", "Point prod at the commit",
)  # fmt: skip

#: The rows the target job prints (``.github/scripts/node_prod_target.py``).
_TARGET_ROW = re.compile(r"\| (Commit|Tag) \| `([^`]+)` \|")

_STATUS_LINE = re.compile(
    rf"{BINARY} db status: database (\d+), binary (\d+), "
    r"(match|database-behind|database-ahead)"
)

Runner = Callable[[list[str]], "tuple[int, str, str]"]


def _run_command(argv: list[str]) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    except OSError as exc:
        # A missing `aws` or `gh` is a tool failure (exit 3), never the
        # traceback whose exit 1 would read as DISAGREE.
        return 127, "", f"cannot run {argv[0]}: {exc}"
    return proc.returncode, proc.stdout, proc.stderr


def _last_line(text: str) -> str:
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    return lines[-1] if lines else "(no output)"


@dataclass
class Names:
    """Every AWS and repo name for one environment, from the templates."""

    env: str

    @property
    def branch(self) -> str:
        return self.env

    @property
    def deploy_file(self) -> str:
        return f"infra/aws/deploy/node-{self.env}.yml"

    @property
    def stack(self) -> str:
        return f"dropset-node-{self.env}-service"

    @property
    def cluster(self) -> str:
        return f"dropset-node-{self.env}-cluster"

    @property
    def service(self) -> str:
        return f"dropset-node-{self.env}-node"

    @property
    def log_group(self) -> str:
        return f"/dropset-node/dropset-node-{self.env}"

    @property
    def revert_family(self) -> str:
        """The one-off revert task's own family, apart from the service's."""
        return f"dropset-node-{self.env}-revert"

    @property
    def foundation_stack(self) -> str:
        return "dropset-node-foundation"

    @property
    def revert_execution_output(self) -> str | None:
        """The foundation output naming the revert family's own execution
        role, or None where the family keeps the service's (prod)."""
        return "StagingRevertExecutionRoleArn" if self.env == "staging" else None

    @property
    def db_cluster(self) -> str:
        return f"dropset-node-{self.env}"


def revert_line(env: str, tag: str, to: int | str) -> str:
    return f"python3 .claude/tools/node_deploy.py revert {env} --image {tag} --to {to}"


def parse_status_line(text: str) -> dict | None:
    """``db status``'s two versions and verdict word, or None."""
    match = _STATUS_LINE.search(text)
    if not match:
        return None
    return {"database": int(match.group(1)), "binary": int(match.group(2)),
            "verdict": match.group(3)}  # fmt: skip


def image_tag_of(definition: dict) -> str:
    """The tag of the node container's image in a task definition."""
    container = next((c for c in definition.get("containerDefinitions") or []
                      if c.get("name") == CONTAINER), {})  # fmt: skip
    name = (container.get("image") or "").split("@", 1)[0].rsplit("/", 1)[-1]
    tag = name.rpartition(":")[2] if ":" in name else ""
    if not _IMAGE_TAG_SHAPE.match(tag):
        raise ReadFailed("missing", "the staging task definition's image names no tag")
    return tag


def rehearse_line(outcome: str, step: str, seen: dict) -> str:
    """The one verdict line: outcome, the failed step, tags, versions, seconds."""
    secs = "-" if seen["secs"] is None else f"{seen['secs']:.0f}s"
    at = f" at {step}" if outcome == "FAIL" else ""
    return (f"{REHEARSE} {outcome}{at}: candidate {seen['candidate']}, prod "
            f"{seen['prod']}, versions {seen['from']} -> {seen['to']}, "
            f"revert {secs}")  # fmt: skip


def node_command(*args: str) -> list[str]:
    """A ``dropset-node`` argv; the image's CMD is the binary, with no entrypoint."""
    return [BINARY, *args]


@dataclass
class Fact:
    """One read: ``state`` is ``ok``, ``missing``, ``denied`` or ``error``."""

    state: str = "ok"
    detail: str = ""
    values: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)
    #: How the one read ``detail`` notes on an ``ok`` fact failed.
    detail_state: str = ""

    def as_json(self) -> dict:
        return {"state": self.state, "detail": self.detail, **self.values,
                "raw": self.raw}  # fmt: skip


class ReadFailed(Exception):
    """A call failed; ``state`` says how (``missing``, ``denied``, ``error``)."""

    def __init__(self, state: str, detail: str) -> None:
        super().__init__(detail)
        self.state = state


def parse_start_line(message: str) -> dict | None:
    """The version and commit from a node start line, or None.

    Two forms are read, so a task of any node release reads: the JSON
    object (``msg`` ``started``, with ``version`` and ``build`` fields,
    beside ``ts`` and ``level``) and the plain line
    (``dropset-node <version> <build> started``).
    """
    text = message.strip()
    if text.startswith("{"):
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            return None
        if not isinstance(obj, dict) or obj.get("msg") != "started":
            return None
        commit = obj.get("commit") or obj.get("build") or "unknown"
        return {"version": str(obj.get("version") or "unknown"),
                "commit": str(commit)}  # fmt: skip
    match = _PLAIN_START.match(text)
    if match:
        return {"version": match.group(1), "commit": match.group(2)}
    return None


def check_node_command(args: list[str]) -> list[str]:
    """The node argv ``exec`` runs, or a :class:`ValueError` refusing it."""
    if args and args[0] in (BINARY, f"/usr/local/bin/{BINARY}"):
        args = args[1:]
    allowed = ", ".join(NODE_SUBCOMMANDS)
    if not args:
        raise ValueError(f"name a node subcommand ({allowed})")
    if args[0] not in NODE_SUBCOMMANDS:
        raise ValueError(
            f"{args[0]!r} is not a {BINARY} subcommand ({allowed}); "
            "exec runs the node, not a shell"
        )
    for arg in args[1:]:
        if not _SAFE_ARG.match(arg):
            raise ValueError(f"argument {arg!r} carries a shell character")
    return [BINARY, *args]


@dataclass
class Deploy:
    """The reads and the exec, with the shell and the plugin check injectable."""

    names: Names
    profile: str | None = None
    region: str | None = None
    runner: Runner = _run_command
    which: Callable[[str], "str | None"] = shutil.which
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
    ask: Callable[[str], str] = input
    sleep: Callable[[float], None] = time.sleep
    deployed: Callable[[], bool] = lambda: dev_config.get(DEPLOYED_KEY) is True
    # The revert execution role, once read from the foundation stack.
    _revert_role: str | None = None

    def first_deploy_notes(self) -> list[str]:
        """On a prod AGREE: the toggle still false, or its read failing."""
        if self.names.env != "prod":
            return []
        try:
            if self.deployed():
                return []
        except dev_config.DevConfigError as exc:
            return [f"note: {DEPLOYED_KEY} was not read: {exc}"]
        return [
            f"note: prod agrees but {DEPLOYED_KEY} is still false; after the "
            "first deploy, set deployed = true under [node] in the base "
            "checkout's dev config, or the rehearse-revert check keeps skipping"
        ]

    def _call(self, argv: list[str], what: str) -> str:
        code, out, err = self.runner(argv)
        if code == 0:
            return out
        message = _last_line(err or out)
        if _DENIED.search(err or out):
            raise ReadFailed("denied", f"{what} denied: {message}")
        if _LOGIN.search(err or out):
            raise ReadFailed(
                "error", f"{what}: the AWS login is not usable, renew it: {message}"
            )
        if _MISSING.search(err or out):
            raise ReadFailed("missing", f"{what}: {message}")
        raise ReadFailed("error", f"{what} failed (exit {code}): {message}")

    def _aws(self, args: list[str], what: str) -> dict:
        argv = ["aws", *args, "--output", "json"]
        if self.profile:
            argv += ["--profile", self.profile]
        if self.region:
            argv += ["--region", self.region]
        out = self._call(argv, what)
        if not out.strip():
            return {}
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            raise ReadFailed("error", f"{what} printed non-JSON") from None

    # --- the reads ---------------------------------------------------------

    def file_at(self, path: str, ref: str) -> str | None:
        """``path``'s text at ``ref``, or None when it is absent there."""
        try:
            content = self._call(
                ["gh", "api", f"repos/{REPO}/contents/{path}?ref={ref}",
                 "--jq", ".content"],
                f"{path} at {ref[:12]}",
            )  # fmt: skip
        except ReadFailed as exc:
            if exc.state == "missing":
                return None
            raise
        try:
            return base64.b64decode(content).decode()
        except ValueError:
            raise ReadFailed("error", f"{path} at {ref[:12]} is not base64") from None

    def read_branch(self) -> Fact:
        n = self.names
        sha = self._call(
            ["gh", "api", f"repos/{REPO}/commits/{n.branch}", "--jq", ".sha"],
            f"the {n.branch} branch read",
        ).strip()
        text = self.file_at(n.deploy_file, sha)
        if text is None:
            return Fact("missing", f"no {n.deploy_file} at {sha[:12]}")
        match = _IMAGE_TAG.search(text)
        tag = match.group(1) if match else ""
        if not tag:
            return Fact(
                "missing", f"{n.deploy_file} names no ImageTag", raw={"file": text}
            )
        template = _TEMPLATE_PATH.search(text)
        return Fact(
            values={"sha": sha, "image_tag": tag,
                    "template": template.group(1) if template else ""},
            raw={"sha": sha, "file": text},
        )  # fmt: skip

    def watched_unchanged(self, branch: Fact, synced: str) -> bool:
        """Whether every file the sync watches reads the same at ``synced`` as
        at the branch tip. Git sync starts a sync only when one changes, so a
        move over other commits leaves the latest sync behind the tip while
        the deploy has fully landed."""
        tip = branch.values["sha"]
        if self.file_at(self.names.deploy_file, synced) != branch.raw["file"]:
            return False
        template = branch.values["template"]
        if not template:
            return True
        # A template absent at a commit is no evidence it is unchanged.
        at_synced = self.file_at(template, synced)
        return at_synced is not None and at_synced == self.file_at(template, tip)

    def read_sync(self) -> Fact:
        reply = self._aws(
            ["codeconnections", "get-resource-sync-status",
             "--resource-name", self.names.stack, "--sync-type", "CFN_STACK_SYNC"],
            "the sync status read",
        )  # fmt: skip
        latest = reply.get("LatestSync") or {}
        if not latest:
            return Fact("missing", "no sync on record", raw=reply)
        return Fact(
            values={
                "sha": (latest.get("TargetRevision") or {}).get("Sha") or "",
                "status": latest.get("Status") or "UNKNOWN",
                "started": latest.get("StartedAt") or "",
            },
            raw=reply,
        )

    def read_stack(self) -> Fact:
        reply = self._aws(
            ["cloudformation", "describe-stacks", "--stack-name", self.names.stack],
            "the stack read",
        )
        stacks = reply.get("Stacks") or []
        if not stacks:
            return Fact("missing", f"no stack {self.names.stack}", raw=reply)
        stack = stacks[0]
        params = {p.get("ParameterKey"): p.get("ParameterValue")
                  for p in stack.get("Parameters") or []}  # fmt: skip
        return Fact(
            values={
                "status": stack.get("StackStatus") or "UNKNOWN",
                "image_tag": params.get("ImageTag") or "",
            },  # fmt: skip
            raw=reply,
        )

    def running_tasks(self) -> list[str]:
        """The ARNs of the service's tasks whose desired status is RUNNING."""
        n = self.names
        reply = self._aws(
            ["ecs", "list-tasks", "--cluster", n.cluster, "--service-name",
             n.service, "--desired-status", "RUNNING"],
            "the task listing",
        )  # fmt: skip
        return list(reply.get("taskArns") or [])

    def read_task(self) -> Fact:
        n = self.names
        arns = self.running_tasks()
        if not arns:
            return Fact("missing", f"no running task in {n.service}")
        # The service runs one task. Two mean a deploy is still replacing the
        # old one, and which reads first is not ordered, so the count is a
        # fact the verdict refuses rather than a task picked at random.
        if len(arns) > 1:
            return Fact(values={"count": len(arns)}, raw={"arns": arns})
        arn = arns[0]
        reply = self._aws(
            ["ecs", "describe-tasks", "--cluster", n.cluster, "--tasks", arn],
            "the task read",
        )
        tasks = reply.get("tasks") or []
        if not tasks:
            return Fact("missing", f"task {arn} not found", raw=reply)
        task = tasks[0]
        container = next(
            (c for c in task.get("containers") or [] if c.get("name") == CONTAINER),
            {},
        )
        values = {
            "arn": arn,
            "status": task.get("lastStatus") or "UNKNOWN",
            "health": task.get("healthStatus") or "UNKNOWN",
            "image": container.get("image") or "",
            "digest": container.get("imageDigest") or "",
            "version": "",
            "commit": "",
        }
        raw = {"task": reply}
        task_id = arn.rsplit("/", 1)[-1]
        try:
            logs = self._aws(
                ["logs", "get-log-events", "--log-group-name", n.log_group,
                 "--log-stream-name", f"{CONTAINER}/{CONTAINER}/{task_id}",
                 "--start-from-head", "--limit", str(START_LINE_SCAN)],
                "the start line read",
            )  # fmt: skip
        except ReadFailed as exc:
            # The start line is one field of the task fact: a failed read of it
            # is noted, not taken for a failed task.
            return Fact(values=values, raw=raw, detail=str(exc),
                        detail_state=exc.state)  # fmt: skip
        raw["logs"] = logs
        for event in logs.get("events") or []:
            start = parse_start_line(event.get("message") or "")
            if start:
                values.update(start)
                break
        return Fact(values=values, raw=raw)

    def read_door(self) -> Fact:
        n = self.names
        reply = self._aws(
            ["ecs", "describe-services", "--cluster", n.cluster,
             "--services", n.service],
            "the service read",
        )  # fmt: skip
        services = reply.get("services") or []
        if not services:
            return Fact("missing", f"no service {n.service}", raw=reply)
        vpc = (services[0].get("networkConfiguration") or {}).get(
            "awsvpcConfiguration"
        ) or {}
        groups = vpc.get("securityGroups") or []
        if not groups:
            return Fact("missing", "the service names no security group", raw=reply)
        sgs = self._aws(
            ["ec2", "describe-security-groups", "--group-ids", *groups],
            "the security group read",
        )
        count = sum(len(g.get("IpPermissions") or [])
                    for g in sgs.get("SecurityGroups") or [])  # fmt: skip
        return Fact(values={"groups": groups, "inbound": count}, raw=sgs)

    def status(self) -> dict[str, Fact]:
        facts = {}
        for name, read in (
            ("branch", self.read_branch),
            ("sync", self.read_sync),
            ("stack", self.read_stack),
            ("task", self.read_task),
            ("door", self.read_door),
        ):
            try:
                facts[name] = read()
            except ReadFailed as exc:
                facts[name] = Fact(exc.state, str(exc))
        branch, sync = facts["branch"], facts["sync"]
        if (
            branch.state == sync.state == "ok"
            and sync.values["status"] == "SUCCEEDED"
            and sync.values["sha"]
            and sync.values["sha"] != branch.values["sha"]
        ):
            try:
                sync.values["watched_unchanged"] = self.watched_unchanged(
                    branch, sync.values["sha"]
                )
            except ReadFailed as exc:
                facts["sync"] = Fact(exc.state, f"the watched-file compare: {exc}")
        return facts

    def read_refusal(self) -> dict | None:
        """The newest stopped task's refusal of the schema, or None."""
        n = self.names
        reply = self._aws(
            ["ecs", "list-tasks", "--cluster", n.cluster, "--service-name",
             n.service, "--desired-status", "STOPPED"],
            "the stopped task listing",
        )  # fmt: skip
        arns = list(reply.get("taskArns") or [])[:100]
        if not arns:
            return None
        tasks = (
            self._aws(
                ["ecs", "describe-tasks", "--cluster", n.cluster, "--tasks", *arns],
                "the stopped task read",
            ).get("tasks")
            or []
        )
        if not tasks:
            return None
        newest = max(tasks, key=lambda t: str(t.get("stoppedAt") or ""))
        text = self.task_output(newest.get("taskArn") or "", START_LINE_SCAN)
        match = _REFUSAL.search(text)
        if not match:
            return None
        image = next((c.get("image") or "" for c in newest.get("containers") or []
                      if c.get("name") == CONTAINER), "")  # fmt: skip
        return {"task": newest.get("taskArn"), "at": match.group(1),
                "knows": match.group(2), "image": image,
                "created": newest.get("createdAt") or ""}  # fmt: skip

    def refusal_note(self, branch: Fact, refusal: dict) -> str:
        tag = branch.values.get("image_tag") if branch.state == "ok" else ""
        # The branch names the newer image until the rollback run moves
        # it. Once moved, it names the refusing (older) image, which holds
        # no down files, so no tag is offered.
        if tag and refusal["image"].endswith(f":{tag}"):
            tag = ""
        return (
            f"note: the newest stopped task refused the schema (the database "
            f"is at {refusal['at']}, its binary knows up to "
            f"{refusal['knows']}); revert it with: "
            + revert_line(self.names.env, tag or "<newer tag>", refusal["knows"])
        )

    def notes(self, facts: dict[str, Fact]) -> list[str]:
        """The lines that say what to run next, after the facts."""
        lines = []
        stack, task, branch = facts["stack"], facts["task"], facts["branch"]
        if stack.state == "ok" and stack.values["status"] == ROLLBACK_FAILED:
            lines.append(
                f"note: the stack is stuck in {ROLLBACK_FAILED}; continue its "
                f"rollback with: aws cloudformation continue-update-rollback "
                f"--stack-name {self.names.stack}"
            )
        t = task.values
        healthy = (task.state == "ok" and "count" not in t
                   and t.get("status") == "RUNNING"
                   and t.get("health") != "UNHEALTHY")  # fmt: skip
        if healthy:
            return lines
        try:
            refusal = self.read_refusal()
        except ReadFailed as exc:
            return [*lines, f"note: the stopped tasks were not read ({exc})"]
        if refusal:
            lines.append(self.refusal_note(branch, refusal))
        return lines

    # --- revert ------------------------------------------------------------

    def task_output(self, arn: str, limit: int | None = None) -> str:
        """The text a task of the node container wrote to its log stream."""
        task_id = arn.rsplit("/", 1)[-1]
        args = ["logs", "get-log-events", "--log-group-name", self.names.log_group,
                "--log-stream-name", f"{CONTAINER}/{CONTAINER}/{task_id}",
                "--start-from-head"]  # fmt: skip
        if limit:
            args += ["--limit", str(limit)]
        reply = self._aws(args, "the task log read")
        return "\n".join(
            (e.get("message") or "").rstrip("\n") for e in reply.get("events") or []
        )

    def service_and_definition(self) -> tuple[dict, dict]:
        n = self.names
        services = self._aws(
            ["ecs", "describe-services", "--cluster", n.cluster,
             "--services", n.service],
            "the service read",
        ).get("services") or []  # fmt: skip
        if not services:
            raise ReadFailed("missing", f"no service {n.service}")
        service = services[0]
        definition = self._aws(
            ["ecs", "describe-task-definition", "--task-definition",
             service.get("taskDefinition") or ""],
            "the task definition read",
        ).get("taskDefinition") or {}  # fmt: skip
        if not any(c.get("name") == CONTAINER
                   for c in definition.get("containerDefinitions") or []):  # fmt: skip
            raise ReadFailed(
                "missing", f"the service's task definition has no {CONTAINER} container"
            )
        return service, definition

    @staticmethod
    def image_for(definition: dict, tag: str) -> str:
        """The node container's image repository, at ``tag``."""
        container = next(c for c in definition["containerDefinitions"]
                         if c.get("name") == CONTAINER)  # fmt: skip
        repo = (container.get("image") or "").split("@", 1)[0]
        if ":" in repo.rsplit("/", 1)[-1]:
            repo = repo.rsplit(":", 1)[0]
        return f"{repo}:{tag}"

    def image_exists(self, image: str) -> bool:
        repo, _, tag = image.rpartition(":")
        try:
            self._aws(
                ["ecr", "describe-images", "--repository-name",
                 repo.split("/", 1)[-1], "--image-ids", f"imageTag={tag}"],
                f"the image {tag} read",
            )  # fmt: skip
        except ReadFailed as exc:
            if exc.state == "missing" or "ImageNotFound" in str(exc):
                return False
            raise
        return True

    def stop_service(self, on_written: Callable[[], None]) -> int:
        """Set the desired count to 0 and wait until no task runs; the count.

        ``on_written`` is called once the count is written, before the wait,
        so a failed wait is still reported with the node left stopped.
        """
        n = self.names
        arns = self.running_tasks()
        self._aws(
            ["ecs", "update-service", "--cluster", n.cluster, "--service",
             n.service, "--desired-count", "0"],
            "the desired count write",
        )  # fmt: skip
        on_written()
        if arns:
            self._aws(
                ["ecs", "wait", "tasks-stopped", "--cluster", n.cluster,
                 "--tasks", *arns],
                "the wait for the node to stop",
            )  # fmt: skip
        left = self.running_tasks()
        if left:
            raise ReadFailed("error", f"{len(left)} task(s) of {n.service} still run")
        return len(arns)

    def restore_lines(self) -> list[str]:
        if self.names.env == "staging":
            return [
                "restore: none needed; the staging database is a disposable clone "
                "of prod"
            ]
        clusters = self._aws(
            ["rds", "describe-db-clusters", "--db-cluster-identifier",
             self.names.db_cluster],
            "the database cluster read",
        ).get("DBClusters") or []  # fmt: skip
        days = (clusters[0] if clusters else {}).get("BackupRetentionPeriod")
        days = int(days or DEFAULT_RETENTION_DAYS)
        point = self.now().astimezone(timezone.utc).replace(microsecond=0)
        until = point + timedelta(days=days)
        stamp = "%Y-%m-%dT%H:%M:%SZ"
        return [
            f"restore: the point-in-time restore point is {point.strftime(stamp)} "
            f"(UTC); it can be restored until {until.strftime(stamp)}, the "
            f"cluster's {days}-day backup retention"
        ]

    def register_revert(self, definition: dict, image: str, to: int) -> str:
        """Register the one-off revert task definition; its ARN."""
        return self.register_one_off(
            definition, image, node_command("db", "revert", "--to", str(to))
        )

    def revert_execution_role(self) -> str | None:
        """The revert family's execution role ARN, read from the foundation
        stack's outputs at run time; None where the family keeps the
        service's role."""
        key = self.names.revert_execution_output
        if key is None:
            return None
        if self._revert_role is None:
            stack = self.names.foundation_stack
            reply = self._aws(
                ["cloudformation", "describe-stacks", "--stack-name", stack],
                "the foundation stack read",
            )
            outputs = ((reply.get("Stacks") or [{}])[0]).get("Outputs") or []
            value = next((o.get("OutputValue") for o in outputs
                          if o.get("OutputKey") == key), None)  # fmt: skip
            if not value:
                raise ReadFailed("missing", f"{stack} has no {key} output")
            self._revert_role = value
        return self._revert_role

    def register_one_off(self, definition: dict, image: str, command: list[str]) -> str:
        """Register a one-off task definition in the revert family; its ARN.

        The `db` commands read only the database settings, so every copied
        container secret is dropped, and staging's family runs under its own
        execution role, which reads none.
        """
        spec = {k: deepcopy(definition[k]) for k in REGISTER_KEYS
                if definition.get(k) not in (None, [], {})}  # fmt: skip
        spec["family"] = self.names.revert_family
        role = self.revert_execution_role()
        if role:
            spec["executionRoleArn"] = role
        for container in spec["containerDefinitions"]:
            container.pop("secrets", None)
            if container.get("name") == CONTAINER:
                container["image"] = image
                container["command"] = command
                container.pop("healthCheck", None)
        reply = self._aws(
            ["ecs", "register-task-definition", "--cli-input-json",
             json.dumps(spec)],
            "the revert task definition write",
        )  # fmt: skip
        arn = (reply.get("taskDefinition") or {}).get("taskDefinitionArn")
        if not arn:
            raise ReadFailed("error", "the registration returned no ARN")
        return arn

    def run_one_off(
        self, definition_arn: str, service: dict, command: list[str]
    ) -> tuple[int | None, str, str]:
        """Run ``command`` once and wait: (exit code, output, stop reason)."""
        n = self.names
        overrides = {"containerOverrides": [{"name": CONTAINER, "command": command}]}
        reply = self._aws(
            ["ecs", "run-task", "--cluster", n.cluster, "--task-definition",
             definition_arn, "--launch-type", "FARGATE",
             "--network-configuration",
             json.dumps(service.get("networkConfiguration") or {}),
             "--overrides", json.dumps(overrides), "--started-by",
             "node_deploy-revert"],
            f"the one-off {shlex.join(command)!r} start",
        )  # fmt: skip
        tasks = reply.get("tasks") or []
        if not tasks:
            raise ReadFailed(
                "error", f"the one-off task did not start: {reply.get('failures')}"
            )
        arn = tasks[0].get("taskArn") or ""
        self._aws(
            ["ecs", "wait", "tasks-stopped", "--cluster", n.cluster, "--tasks", arn],
            "the wait for the one-off task",
        )
        described = self._aws(
            ["ecs", "describe-tasks", "--cluster", n.cluster, "--tasks", arn],
            "the one-off task read",
        ).get("tasks") or [{}]
        task = described[0]
        container = next(
            (c for c in task.get("containers") or [] if c.get("name") == CONTAINER),
            {},
        )
        # A container that never ran has no log stream, and a failed log read
        # must not hide the exit code: the apply's says whether it reverted.
        try:
            output = self.task_output(arn)
        except ReadFailed as exc:
            output = f"{LOG_NOT_READ}: {exc})"
        return container.get("exitCode"), output, task.get("stoppedReason") or ""

    def revert(self, tag: str, to: int) -> int:
        """The revert procedure's first step, printing as it goes; the exit."""
        n = self.names
        if not _IMAGE_TAG_SHAPE.match(tag):
            print(f"REFUSED: {tag!r} is not an image tag", file=sys.stderr)
            return EXIT_REFUSED
        state = {"stopped": False, "applying": False, "applied": False}
        try:
            service, definition = self.service_and_definition()
            image = self.image_for(definition, tag)
            if not self.image_exists(image):
                print(f"REFUSED: no image {image}; nothing was changed",
                      file=sys.stderr)  # fmt: skip
                return EXIT_REFUSED
            # Read before the stop, so a missing or denied read changes
            # nothing; the registration reuses it.
            self.revert_execution_role()
            print(f"stop: setting {n.service}'s desired count to 0")
            count = self.stop_service(lambda: state.update(stopped=True))
            print(f"stop: no task of {n.service} runs ({count} stopped); the "
                  "rollback run sets the count back, this tool never does")  # fmt: skip
            for line in self.restore_lines():
                print(line)
            arn = self.register_revert(definition, image, to)
            print(f"plan: registered {arn}")
            # A node that takes `db status` takes the plan-then-`--apply`
            # revert with it. An older one, whose `db revert` applies at
            # once, would apply at the plan step: it fails here instead,
            # before any down file runs.
            code, out, reason = self.run_one_off(
                arn, service, node_command("db", "status")
            )
            print(f"probe: {BINARY} db status on {tag} exited {code}")
            if out:
                print(out)
            if code not in DB_STATUS_EXITS:
                print(f"FAILED: {tag}'s node did not run db status (exit {code}"
                      f"{f', {reason}' if reason else ''}), so its db revert may "
                      "not take --apply; nothing was reverted and the node is "
                      "left stopped", file=sys.stderr)  # fmt: skip
                return EXIT_ERROR
            steps = (("plan", ()), ("apply", ("--apply",)))
            for step, extra in steps:
                if step == "apply":
                    typed = self._typed(to)
                    if typed != str(to):
                        print(f"STOPPED: {typed!r} is not {to}; nothing was applied "
                              f"and the node is left stopped", file=sys.stderr)  # fmt: skip
                        return EXIT_REFUSED
                    state["applying"] = True
                command = node_command("db", "revert", "--to", str(to), *extra)
                code, out, reason = self.run_one_off(arn, service, command)
                print(f"{step}: {shlex.join(command)} exited {code}")
                if out:
                    print(out)
                if code != 0:
                    print(f"FAILED: the {step} task exited {code}"
                          f"{f' ({reason})' if reason else ''}; the node is left "
                          "stopped", file=sys.stderr)  # fmt: skip
                    return EXIT_ERROR
                # The typed version confirms the plan shown, so none is asked
                # for a plan that was not read.
                if step == "plan" and out.startswith(LOG_NOT_READ):
                    print("STOPPED: the plan's output was not read, so it cannot "
                          "be confirmed; nothing was applied and the node is "
                          "left stopped", file=sys.stderr)  # fmt: skip
                    return EXIT_ERROR
            state.update(applying=False, applied=True)
            code, out, _ = self.run_one_off(arn, service, node_command("db", "status"))
            print(f"version: {BINARY} db status on {tag} exited {code}")
            if out:
                print(out)
        except ReadFailed as exc:
            left = "; the node is left stopped" if state["stopped"] else ""
            if state["applying"]:
                left += ("; the apply task may have run, so read the database "
                         "version with a one-off db status before going on")  # fmt: skip
            if state["applied"]:
                left += ("; the revert applied, so read the database version "
                         "before the rollback run")  # fmt: skip
            prefix = "DENIED" if exc.state == "denied" else "FAILED"
            print(f"{prefix}: {exc}{left}", file=sys.stderr)
            return EXIT_DENIED if exc.state == "denied" else EXIT_ERROR
        print(f"next: run the rollback, {ROLLBACK_RUN}; then "
              f"python3 .claude/tools/node_deploy.py status {n.env}")  # fmt: skip
        # Reverted below its own version, the newer image's `db status` says
        # the database is behind it. Exit 0 would be a database still at the
        # newer version: the revert did not take.
        if code != DB_STATUS_BEHIND:
            print(f"FAILED: the revert ran, but db status exited {code}, not "
                  f"{DB_STATUS_BEHIND} (the database behind {tag}); check the "
                  "version before the rollback run", file=sys.stderr)  # fmt: skip
            return EXIT_ERROR
        return EXIT_OK

    def _typed(self, to: int) -> str:
        try:
            return self.ask(f"Type {to} to apply this revert (anything else stops): "
                            ).strip()  # fmt: skip
        except EOFError:
            return ""

    # --- rehearse-revert ---------------------------------------------------

    def db_status(
        self, step: str, arn: str, service: dict, image: str
    ) -> tuple[int | None, dict]:
        """A one-off ``db status`` on ``arn``, labelled ``step``: exit and line."""
        code, out, reason = self.run_one_off(arn, service, node_command("db", "status"))
        print(f"{step}: {BINARY} db status on {image.rsplit(':', 1)[-1]} "
              f"exited {code}")  # fmt: skip
        if out:
            print(out)
        why = f" ({reason})" if reason else ""
        if code not in DB_STATUS_EXITS:
            raise ReadFailed("error", f"db status exited {code}{why}")
        parsed = parse_status_line(out)
        if parsed is None:
            raise ReadFailed("error", f"db status exited {code} but printed no "
                             "status line")  # fmt: skip
        return code, parsed

    def start_service(self) -> None:
        """Set the desired count to 1 and wait for one healthy task."""
        n = self.names
        self._aws(
            ["ecs", "update-service", "--cluster", n.cluster, "--service",
             n.service, "--desired-count", "1"],
            "the desired count write",
        )  # fmt: skip
        self._aws(
            ["ecs", "wait", "services-stable", "--cluster", n.cluster,
             "--services", n.service],
            "the wait for the node to start",
        )  # fmt: skip
        health = "UNKNOWN"
        for _ in range(HEALTH_POLLS):
            task = self.read_task()
            health = task.values.get("health", "UNKNOWN") if task.state == "ok" else ""
            if health == "HEALTHY":
                return
            if health == "UNHEALTHY":
                break
            self.sleep(HEALTH_POLL_SECS)
        raise ReadFailed(
            "error", f"the restarted task is not healthy ({health or 'none'})"
        )

    def rehearse_revert(self) -> int:
        """Revert the staging clone to prod's version and back; the exit."""
        n = self.names
        seen = {"candidate": "?", "prod": "?", "from": "?", "to": "?", "secs": None}
        state = {"step": "read", "stopped": False, "reverting": False,
                 "reverted": False}  # fmt: skip

        def line(outcome: str) -> str:
            return rehearse_line(outcome, state["step"], seen)

        try:
            service, definition = self.service_and_definition()
            seen["candidate"] = image_tag_of(definition)
            prod = Names("prod")
            text = self.file_at(prod.deploy_file, prod.branch)
            match = _IMAGE_TAG.search(text or "")
            if not match or not match.group(1):
                raise ReadFailed("missing", f"{prod.deploy_file} on {prod.branch} "
                                 "names no ImageTag")  # fmt: skip
            seen["prod"] = match.group(1)
            prod_image = self.image_for(definition, seen["prod"])
            if not self.image_exists(prod_image):
                raise ReadFailed("missing", f"no image {prod_image}")
            print(f"read: candidate {seen['candidate']}, prod {seen['prod']}")
            # A read-only probe while the candidate still runs, so a candidate
            # that adds no migration is told apart before anything changes.
            state["step"] = "probe"
            older = self.register_one_off(definition, prod_image,
                                          node_command("db", "status"))  # fmt: skip
            _, status = self.db_status("probe", older, service, prod_image)
            seen["from"], seen["to"] = status["database"], status["binary"]
            if status["verdict"] == "match":
                print(line("SKIP"))
                return EXIT_OK
            if status["verdict"] != "database-ahead":
                raise ReadFailed("error", "the clone is behind prod's image, so the "
                                 "candidate has not migrated it")  # fmt: skip
            state["step"] = "stop"
            print(f"stop: setting {n.service}'s desired count to 0")
            self.stop_service(lambda: state.update(stopped=True))
            state["step"] = "revert"
            to = int(seen["to"])
            newer = self.register_revert(
                definition, self.image_for(definition, seen["candidate"]), to
            )
            command = node_command("db", "revert", "--to", str(to), "--apply")
            state["reverting"] = True
            began = self.now()
            code, out, reason = self.run_one_off(newer, service, command)
            seen["secs"] = (self.now() - began).total_seconds()
            print(f"revert: {shlex.join(command)} exited {code}")
            if out:
                print(out)
            if code != 0:
                raise ReadFailed("error", f"the revert task exited {code}"
                                 f"{f' ({reason})' if reason else ''}")  # fmt: skip
            state.update(reverting=False, reverted=True)
            state["step"] = "accept"
            code, status = self.db_status("accept", older, service, prod_image)
            state["reads"] = status["database"]
            if code != 0 or status["verdict"] != "match":
                raise ReadFailed("error", f"prod's image reads {status['verdict']}, "
                                 "not match, on the reverted clone")  # fmt: skip
            state["step"] = "restart"
            print(f"restart: setting {n.service}'s desired count to 1")
            self.start_service()
            state["stopped"] = False
        except ReadFailed as exc:
            print(f"{'DENIED' if exc.state == 'denied' else 'FAILED'}: {exc}",
                  file=sys.stderr)  # fmt: skip
            self._rehearse_cleanup(state, seen)
            print(line("FAIL"))
            return EXIT_DENIED if exc.state == "denied" else EXIT_ERROR
        except BaseException as exc:
            # An interrupt (a Ctrl-C in a long wait) or a defect must not
            # leave staging stopped with nothing said.
            what = "interrupted" if isinstance(exc, KeyboardInterrupt) else repr(exc)
            print(f"FAILED: {what}", file=sys.stderr)
            self._rehearse_cleanup(state, seen)
            print(line("FAIL"))
            raise
        print(line("PASS"))
        return EXIT_OK

    def _rehearse_cleanup(self, state: dict, seen: dict) -> None:
        """Restore the desired count after a failure, and say where the clone is."""
        if state["reverting"]:
            clone = (f"the revert may have applied in part, below {seen['from']}; "
                     "the candidate migrates it again at start")  # fmt: skip
        elif state["reverted"]:
            # The acceptance read, when it ran, is the clone's version; the
            # revert's own claim is not.
            at = state.get("reads", f"{seen['to']} (unconfirmed)")
            clone = (f"the revert ran and prod's image reads the clone at {at}; "
                     "the candidate migrates it again at start")  # fmt: skip
        else:
            clone = f"the clone is unchanged, at {seen['from']}"
        restored = False
        # A revert task may outlive its wait (a timeout, an interrupt), and a
        # restarted candidate would migrate up while it reverts down: the
        # count stays at 0 until the one-off is seen stopped.
        if state["reverting"]:
            clone += ("; the revert task may still run, so the node was not "
                      "restarted: wait until no task of the revert family runs")  # fmt: skip
        elif state["stopped"] and state["step"] != "restart":
            try:
                self.start_service()
                state["stopped"], restored = False, True
            except Exception as exc:  # every failure here is reported, not raised
                print(f"FAILED: the restart failed too: {exc}", file=sys.stderr)
        if state["stopped"]:
            n = self.names
            clone += ("; the node may not be running (desired count 0, or a task "
                      "not healthy): check `status staging`, and if the count is "
                      f"0 set it by hand: aws ecs update-service --cluster "
                      f"{n.cluster} --service {n.service} --desired-count 1")  # fmt: skip
        elif restored:
            clone += "; the desired count is back at 1, with a healthy task"
        print(f"clone: {clone}", file=sys.stderr)

    # --- exec --------------------------------------------------------------

    def exec_node(self, node_argv: list[str]) -> tuple[int, str]:
        """Run ``node_argv`` in the running task: (exit, message)."""
        n = self.names
        if not self.which("session-manager-plugin"):
            return EXIT_ERROR, (
                "exec needs AWS's Session Manager plugin, which is not "
                "installed: install it per AWS's 'Install the Session Manager "
                "plugin for the AWS CLI' guide, then re-run"
            )
        command = shlex.join(node_argv)
        try:
            arns = self.running_tasks()
            if len(arns) != 1:
                return EXIT_DISAGREE, (
                    f"{len(arns)} running tasks in {n.service}; exec needs exactly one"
                )
            argv = ["aws", "ecs", "execute-command", "--cluster", n.cluster,
                    "--task", arns[0], "--container", CONTAINER, "--interactive",
                    "--command", command]  # fmt: skip
            if self.profile:
                argv += ["--profile", self.profile]
            if self.region:
                argv += ["--region", self.region]
            out = self._call(argv, "ecs:ExecuteCommand")
        except ReadFailed as exc:
            if exc.state == "denied":
                return EXIT_DENIED, (
                    f"DENIED: this identity may not run {command!r} on "
                    f"{n.env} ({exc}). Ask the operator, whose login holds "
                    "ecs:ExecuteCommand, to run it."
                )
            return EXIT_ERROR, str(exc)
        return EXIT_OK, out.rstrip("\n")


# --- the verdict -----------------------------------------------------------


def verdict(facts: dict[str, Fact]) -> tuple[str, int]:
    """The verdict line and the exit code for a set of facts.

    Pairs are checked in chain order and the first that differs is named. A
    pair one of whose reads was denied or failed is UNKNOWN, not a
    disagreement: the chain was not seen, so it cannot be said to differ.
    """
    for name in ("branch", "sync", "stack", "task", "door"):
        fact = facts[name]
        if fact.state == "denied":
            return f"UNKNOWN: the {name} read was denied ({fact.detail})", EXIT_DENIED
        if fact.state == "error":
            return f"UNKNOWN: the {name} read failed ({fact.detail})", EXIT_ERROR

    branch, sync, stack, task, door = (facts[k] for k in
                                       ("branch", "sync", "stack", "task", "door"))  # fmt: skip
    b, s, k, t = branch.values, sync.values, stack.values, task.values

    def disagree(pair: str, why: str) -> tuple[str, int]:
        return f"DISAGREE {pair}: {why}", EXIT_DISAGREE

    if branch.state == "missing":
        return disagree("branch/sync", branch.detail)
    if sync.state == "missing":
        return disagree("branch/sync", sync.detail)
    synced = s["sha"] == b["sha"] or s.get("watched_unchanged", False)
    if not synced or s["status"] != "SUCCEEDED":
        return disagree(
            "branch/sync",
            f"branch at {b['sha'][:12]}, latest sync {s['status']} at "
            f"{s['sha'][:12] or '(none)'}",
        )
    if stack.state == "missing":
        return disagree("sync/stack", stack.detail)
    if k["status"] not in STACK_SETTLED or k["image_tag"] != b["image_tag"]:
        return disagree(
            "sync/stack",
            f"synced ImageTag {b['image_tag']!r}, stack {k['status']} with "
            f"ImageTag {k['image_tag']!r}",
        )
    if task.state == "missing":
        return disagree("stack/task", task.detail)
    if "count" in t:
        return disagree(
            "stack/task", f"{t['count']} tasks running: the service is still rolling"
        )
    if t["status"] != "RUNNING":
        return disagree("stack/task", f"the task is {t['status']}, not RUNNING")
    # UNKNOWN health is a task with no health check, which is not a failure.
    if t["health"] == "UNHEALTHY":
        return disagree("stack/task", "the task is UNHEALTHY")
    tag = k["image_tag"]
    if not t["image"].endswith(f":{tag}"):
        return disagree(
            "stack/task", f"stack ImageTag {tag!r}, task image {t['image']!r}"
        )
    if t["version"] and t["version"] != tag:
        return disagree(
            "stack/task", f"stack ImageTag {tag!r}, node version {t['version']!r}"
        )
    if door.state == "missing":
        return disagree("door", door.detail)
    if door.values["inbound"]:
        return disagree(
            "door", f"{door.values['inbound']} inbound rule(s); the node takes none"
        )
    return "AGREE", EXIT_OK


def summary_lines(names: Names, facts: dict[str, Fact]) -> list[str]:
    def line(name: str, ok: Callable[[dict], str]) -> str:
        fact = facts[name]
        if fact.state != "ok":
            return f"{name}: {fact.state.upper()} {fact.detail}".rstrip()
        text = f"{name}: {ok(fact.values)}"
        return f"{text} (note: {fact.detail})" if fact.detail else text

    return [
        line("branch", lambda v: f"{names.branch} at {v['sha'][:12]}, "
             f"ImageTag {v['image_tag'] or '(none)'}"),
        line("sync", lambda v: f"{v['status']} at {v['sha'][:12]}, "
             f"started {v['started'] or '(unknown)'}"),
        line("stack", lambda v: f"{names.stack} {v['status']}, "
             f"ImageTag {v['image_tag'] or '(none)'}"),
        line("task", lambda v: f"{v['count']} tasks running" if "count" in v
             else f"{v['status']}, health {v['health']}, "
             f"digest {v['digest'][:19] or '(none)'}, version "
             f"{v['version'] or '(no start line)'}, commit "
             f"{v['commit'][:12] or '(no start line)'}"),
        line("door", lambda v: f"{v['inbound']} inbound rule(s) on "
             f"{', '.join(v['groups'])}"),
    ]  # fmt: skip


# --- the watch --------------------------------------------------------------


class WatchStop(Exception):
    """The watch ends with the node not live; ``lines`` say why."""

    def __init__(self, *lines: str) -> None:
        super().__init__(lines[0])
        self.lines = lines


def _stamp(text: object) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _since(text: object, start: object) -> bool:
    """Whether ``text`` is no earlier than ``start``. A time that cannot be read
    counts as since: a stop names its fact and can be run again."""
    when, begun = _stamp(text), _stamp(start)
    return when is None or begun is None or when >= begun


def _tag_in(text: str | None) -> str:
    match = _IMAGE_TAG.search(text or "")
    return match.group(1) if match else ""


@dataclass
class Watch:
    """Follow one release to the running task. All it remembers is what it has
    already printed and the run it follows; both are found again on a restart."""

    deploy: Deploy
    expect: str | None = None
    timeout: float = WATCH_ROLLOUT_MINS
    target: str = ""
    step: str = ""
    since: datetime | None = None
    lines: tuple[str, ...] = ()
    #: The image run followed: ``id``, ``url``, ``commit`` ("" when not read).
    run: dict | None = None
    #: The id of the last run seen unfinished.
    live: int | None = None
    #: Why the run found cannot move the branch, when it was already over at first
    #: sight: a newer run may replace it, so it stops the watch only if none does.
    dead: str = ""

    @property
    def env(self) -> str:
        return self.deploy.names.env

    def say(self, line: str) -> None:
        # Flushed, so a watch running in the background can be read as it goes.
        print(line, flush=True)

    def enter(self, step: str, *lines: str) -> None:
        """Print a step's lines once, or again when they change (another run
        followed), and start its clock. The rollout shares the pointer's clock:
        one time limit covers both."""
        if step != self.step and (
            self.since is None or (self.step, step) != ("pointer", "rollout")
        ):
            self.since = self.deploy.now()
        if (step, lines) == (self.step, self.lines):
            return
        self.step, self.lines = step, lines
        for line in lines:
            self.say(line)

    def stop(self, why: str, *notes: str) -> WatchStop:
        return WatchStop(f"STOPPED {self.env} {self.target}: {why}", *notes)

    def check_time(self, minutes: float, why: str, last: str = "",
                   *notes: str) -> None:  # fmt: skip
        if self.since is None:
            return
        if self.deploy.now() - self.since < timedelta(minutes=minutes):
            return
        last = last or verdict(self.deploy.status())[0]
        raise WatchStop(
            f"TIMED OUT {self.env} {self.target}: {why} after {minutes:g} minutes; "
            f"last verdict: {last}", *notes,
        )  # fmt: skip

    def follow(self) -> int:
        try:
            facts = self._follow()
        except WatchStop as stop:
            for line in stop.lines:
                self.say(line)
            return EXIT_DISAGREE
        except ReadFailed as exc:
            return self._unread(exc)
        t = facts["task"].values
        self.say(f"LIVE {self.env} {BINARY} {t['version']} {t['commit']}, digest "
                 f"{t['digest'] or '(none)'}, health {t['health']}")  # fmt: skip
        for note in self.deploy.notes(facts) + self.deploy.first_deploy_notes():
            self.say(note)
        return EXIT_OK

    def _unread(self, exc: ReadFailed) -> int:
        """A read waiting cannot fix: ``status``'s exit for it, and what to run."""
        self.say(f"STOPPED {self.env} {self.target or '(no target yet)'}: {exc}")
        if "the AWS login is not usable" in str(exc):
            profile = self.deploy.profile
            self.say(
                "run: aws sso login" + (f" --profile {profile}" if profile else "")
            )
        else:
            self.say(f"run: python3 .claude/tools/node_deploy.py status {self.env}")
        return EXIT_DENIED if exc.state == "denied" else EXIT_ERROR

    def _follow(self) -> dict[str, Fact]:
        # Every read once before any wait, so a login to renew stops the watch
        # now and not after the approval.
        facts = self._status()
        self.target = self.expect or self._find_target(facts["branch"])
        if facts["branch"].values.get("image_tag") != self.target:
            self._to_pointer()
        return self._rollout()

    def _status(self) -> dict[str, Fact]:
        facts = self.deploy.status()
        for fact in facts.values():
            if fact.state in ("denied", "error"):
                raise ReadFailed(fact.state, fact.detail)
            # The start line's log stream may not exist yet; that one is waited for.
            if fact.detail_state in ("denied", "error"):
                raise ReadFailed(fact.detail_state, fact.detail)
        return facts

    def _find_target(self, branch: Fact) -> str:
        names = self.deploy.names
        if self.env == "prod":
            ref, tag = "main", _tag_in(self.deploy.file_at(names.deploy_file, "main"))
        else:
            ref, tag = names.branch, branch.values.get("image_tag") or ""
        if not tag:
            raise WatchStop(f"STOPPED {self.env}: {names.deploy_file} names no "
                            f"ImageTag on {ref}, so there is no target")  # fmt: skip
        return tag

    # --- steps 1 to 3: the image run, the approval, the pointer ---

    def _to_pointer(self) -> None:
        """Wait until the branch names the target."""
        release = f"{BINARY} {self.target}"
        # Staging has no approval to follow, so it starts at the pointer.
        state, misses, unread, lost = "", 0, 0, self.env != "prod"
        while True:
            if not lost:
                why = "none found"
                try:
                    seen = self._look()
                except ReadFailed as exc:
                    seen, why = None, str(exc)
                misses = 0 if seen else misses + 1
                # A failed read keeps the step; a run no longer followed does not.
                state = seen or (state if self.run else "")
                if misses >= WATCH_RUN_MISSES:
                    if self.dead:
                        raise self.stop(self.dead)
                    lost = True
                    self.say(f"image run: not followed ({why}); going on from the "
                             "pointer")  # fmt: skip
            if lost:
                state = "pointer"
            url = self.run["url"] if self.run else ""
            commit = (self.run or {}).get("commit") or ""
            if state == "image run":
                self.enter(state, f"image run: building {release} from "
                           f"{commit[:12] or '(commit not read)'}: {url}")  # fmt: skip
                self.check_time(
                    WATCH_RUN_MINS, f"the image run has not finished ({url})"
                )
            elif state == "approval":
                moves = (
                    f"  approving it moves {self.env} to {commit} ({release})"
                    if commit
                    else "  its target could not be read: check the commit on the "
                    "run's page before approving"
                )
                self.enter(state, f"approval: the run waits on {APPROVAL_ENV}: {url}",
                           moves)  # fmt: skip
                self.check_time(WATCH_RUN_MINS, f"no approval ({url})")
            elif state == "pointer":
                self.enter(state, f"pointer: waiting for {self.env} to name {release}")
                self.check_time(self.timeout, f"{self.env} does not name the target")
            self.deploy.sleep(WATCH_POLL_SECS)
            try:
                branch = self.deploy.read_branch()
            except ReadFailed as exc:
                # The wait is long, so a passing GitHub failure is ridden out.
                unread += 1
                if exc.state == "denied" or unread >= WATCH_RUN_MISSES:
                    raise
                continue
            unread = 0
            if branch.values.get("image_tag") == self.target:
                return

    def _gh(self, path: str, what: str) -> dict | list:
        out = self.deploy._call(["gh", "api", f"repos/{REPO}/{path}"], what)
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            raise ReadFailed("error", f"{what} printed non-JSON") from None

    def _jobs(self, run_id: int) -> list[dict]:
        return (
            self._gh(f"actions/runs/{run_id}/jobs", "the run's jobs").get("jobs") or []
        )

    def _runs(self, query: str) -> list[dict]:
        """The image workflow's runs, newest first."""
        path = f"actions/workflows/{IMAGE_WORKFLOW}/runs?{query}"
        return self._gh(path, "the image runs").get("workflow_runs") or []

    def _look(self) -> str | None:
        """The step the image run is at, or None when there is none to follow."""
        if self.run is None or not (self.run["commit"] or self._ended_unread()):
            self.dead = ""
            self.run = self._find_run()
            if self.run is None:
                return None
        run_id, url = self.run["id"], self.run["url"]
        run = self._gh(f"actions/runs/{run_id}", "the image run")
        point = next(
            (j for j in self._jobs(run_id) if j.get("name") == POINT_JOB), {}
        )  # fmt: skip
        seen = self.live == run_id
        if run.get("status") != "completed":
            self.live = run_id
            pending = self._gh(f"actions/runs/{run_id}/pending_deployments",
                               "the run's pending approval")  # fmt: skip
            if any((p.get("environment") or {}).get("name") == APPROVAL_ENV
                   for p in pending):  # fmt: skip
                return "approval"
            approved = seen and self.step in ("approval", "pointer")
            if approved or point.get("status") == "in_progress":
                return "pointer"
            return "image run"
        why = ""
        if run.get("conclusion") != "success":
            why = self._run_failure(run)
        elif point.get("conclusion") != "success":
            why = (f"the image run ended without asking for the approval, so it moves "
                   f"nothing (the image already existed): {url}")  # fmt: skip
        if seen:
            if why:
                raise self.stop(why)
            return "pointer"
        # It was over before this watch saw it, and the branch does not name the
        # target: the run that will move it, a rollback's or a retry, may be about
        # to appear.
        self.run, self.dead = None, why
        return None

    def _ended_unread(self) -> bool:
        """Whether the run followed, its target not read, has ended and may still be
        the target's, so its end is judged. Otherwise it is found again: its log
        may have become readable, or the release's own run may have started."""
        run_id = self.run["id"]
        run = self._gh(f"actions/runs/{run_id}", "the image run")
        if run.get("status") != "completed":
            return False
        named = self._hand_target(run_id) or {}
        return named.get("Tag", self.target) == self.target

    def _run_failure(self, run: dict) -> str:
        run_id, url = self.run["id"], self.run["url"]
        failed = [j for j in self._jobs(run_id)
                  if j.get("conclusion") not in ("success", "skipped", None)]  # fmt: skip
        if any(j.get("name") == POINT_JOB for j in failed):
            reviews = self._gh(f"actions/runs/{run_id}/approvals", "the run's reviews")
            states = [r.get("state") for r in reviews
                      if any(e.get("name") == APPROVAL_ENV
                             for e in r.get("environments") or [])]  # fmt: skip
            if "rejected" in states and "approved" not in states:
                return f"the approval was rejected: {url}"
        where = ", ".join(repr(j.get("name")) for j in failed) or "no job named"
        return f"the image run ended in {run.get('conclusion')} ({where}): {url}"

    def _find_run(self) -> dict | None:
        """The run that will move the branch to the target: one started by hand
        for it, else the push run of the release's commit."""
        recent = self.deploy.now() - timedelta(minutes=WATCH_RUN_MINS)
        unread = over = None
        for run in self._runs("event=workflow_dispatch&per_page=5"):
            done = run.get("status") == "completed"
            if done and (run.get("conclusion") == "success"
                         or not _since(run.get("created_at"), recent)):  # fmt: skip
                continue
            named = self._hand_target(run["id"])
            found = {"id": run["id"], "url": run["html_url"],
                     "commit": (named or {}).get("Commit") or ""}  # fmt: skip
            if named is None:
                continue
            if named.get("Tag") == self.target:
                if not done:
                    return found
                over = over or found
            elif not named and not done:
                unread = unread or found
        run = self._push_run()
        release = run and {"id": run["id"], "url": run["html_url"],
                           "commit": run["head_sha"]}  # fmt: skip
        if run and run.get("status") != "completed":
            return release
        # None at work is known to be the target's. The approval line of one whose
        # target was not read says so; one already over is the last resort.
        return unread or over or release

    def _push_run(self) -> dict | None:
        """The run of the merge that released the target."""
        commit, merged = self._release_commit()
        runs = self._runs(f"event=push&head_sha={commit}") if commit else []
        run = runs[0] if runs else None
        if not commit or not merged:
            return run
        # No release tag yet. The merge queue can land several PRs in one push,
        # whose run is the last one's; and a failed build is fixed by a later merge
        # at the same version. Either way another commit's run builds the image.
        if run is None:
            return self._build_since(merged)
        if run.get("status") == "completed" and run.get("conclusion") != "success":
            return self._build_since(run["created_at"], run["id"]) or run
        return run

    def _hand_target(self, run_id: int) -> dict | None:
        """The commit and tag a run started by hand names, which only its first
        job's log carries: None until that job ends, {} when the log is unread."""
        job = next(
            (j for j in self._jobs(run_id) if j.get("name") == TARGET_JOB), {}
        )  # fmt: skip
        if job.get("status") != "completed":
            return None
        try:
            log = self.deploy._call(
                ["gh", "api", f"repos/{REPO}/actions/jobs/{job['id']}/logs",
                 "--allow-escape-sequences"],
                "the run's target",
            )  # fmt: skip
        except ReadFailed:
            return {}
        return dict(_TARGET_ROW.findall(log))

    def _release_commit(self) -> tuple[str, str]:
        """The commit the release tag names, and "". Before the tag, the commit on
        main that first named the version, and its time."""
        try:
            ref = self._gh(f"git/ref/tags/{BINARY}-v{self.target}", "the release tag")
            return ref["object"]["sha"], ""
        except ReadFailed as exc:
            if exc.state != "missing":
                raise
        path, first = self.deploy.names.deploy_file, ("", "")
        for commit in self._gh(f"commits?sha=main&path={path}&per_page=20",
                               "the deploy file's history"):  # fmt: skip
            if _tag_in(self.deploy.file_at(path, commit["sha"])) == self.target:
                first = commit["sha"], commit["commit"]["committer"]["date"]
            elif first[0]:
                break
        return first

    def _build_since(self, start: str, but: int | None = None) -> dict | None:
        """The first run since ``start`` that builds the target's image and has not
        failed (a later one finds it already pushed), else the last that failed."""
        failed, path = None, self.deploy.names.deploy_file
        for run in reversed(self._runs("event=push&per_page=30")):
            if run["id"] == but or not _since(run.get("created_at"), start):
                continue
            if _tag_in(self.deploy.file_at(path, run["head_sha"])) != self.target:
                continue
            if any((j.get("name") or "").split(" / ")[0] == BUILD_JOB
                   and j.get("conclusion") != "skipped"
                   for j in self._jobs(run["id"])):  # fmt: skip
                if run.get("conclusion") in ("success", None):
                    return run
                failed = run
        return failed

    # --- step 4: the rollout ---

    def _rollout(self) -> dict[str, Fact]:
        """Wait until the chain agrees and the task has stated the target."""
        said = ""
        while True:
            facts = self._status()
            line, code = verdict(facts)
            branch, sync = facts["branch"], facts["sync"]
            named = branch.values.get("image_tag") or "no ImageTag"
            if named != self.target:
                raise self.stop(f"{self.env} has moved on and names {named}")
            if code == EXIT_OK and facts["task"].values["version"] == self.target:
                return facts
            sha = branch.values["sha"]
            self.enter(
                "rollout", f"rollout: {self.env} names {self.target} at {sha[:12]}"
            )
            self._check_rollout(facts)
            pair, _, why = line.removeprefix("DISAGREE ").partition(": ")
            if code == EXIT_OK:
                pair, why = "the start line", "the task has not printed one yet"
            if pair != said:
                said = pair
                self.say(f"  waiting on {pair}: {why}")
            notes = []
            if pair == "branch/sync" and sync.values.get("sha") != sha:
                notes.append(
                    f"AWS did not see the move: no sync of {sha[:12]} started. The "
                    "repair is the GitHub connection (infra/aws/README.md)"
                )
            self.check_time(self.timeout, "the rollout did not finish", line, *notes)
            self.deploy.sleep(WATCH_POLL_SECS)

    def _check_rollout(self, facts: dict[str, Fact]) -> None:
        """Stop on a fact that ends this rollout. An earlier deploy leaves the
        same facts behind, so each must date from the target's own sync, except a
        rollback that is stuck: no deploy passes it."""
        branch, sync, stack = facts["branch"], facts["sync"], facts["stack"]
        sha, started = branch.values["sha"], sync.values.get("started")
        # As in `verdict`: a sync of an older commit is the target's when neither
        # watched file has changed since.
        ours = sync.values.get("sha") == sha or sync.values.get("watched_unchanged")
        t = facts["task"].values
        # A task of the target running well has got past any earlier refusal.
        running = (t.get("status") == "RUNNING" and t["health"] != "UNHEALTHY"
                   and t["image"].endswith(f":{self.target}"))  # fmt: skip
        if ours and not running:
            try:
                refusal = self.deploy.read_refusal()
            except ReadFailed as exc:
                # No cluster or no log yet is a rollout still under way.
                if exc.state != "missing":
                    raise
                refusal = None
            if (refusal and refusal["image"].endswith(f":{self.target}")
                    and _since(refusal["created"], started)):  # fmt: skip
                raise self.stop("the node refused the database's schema",
                                self.deploy.refusal_note(branch, refusal))  # fmt: skip
        if stack.state == "ok" and "ROLLBACK" in stack.values["status"]:
            raw = stack.raw["Stacks"][0]
            updated = raw.get("LastUpdatedTime") or raw.get("CreationTime")
            if stack.values["status"] == ROLLBACK_FAILED or (
                ours and _since(updated, started)
            ):
                raise self.stop(f"the stack is in {stack.values['status']}",
                                *self.deploy.notes(facts))  # fmt: skip
        if ours and sync.values["status"] == "FAILED":
            raise self.stop(f"the Git sync of {sha[:12]} reads FAILED",
                            *self.deploy.notes(facts))  # fmt: skip


def default_profile() -> str | None:
    """``aws.profile`` from the dev config, ``None`` when unset (the CLI's
    own resolution); an unreadable file raises ``DevConfigError``."""
    return str(dev_config.get("aws.profile") or "").strip() or None


def admin_profile() -> str:
    """``aws.admin_profile`` from the dev config, for a call that creates IAM;
    raises ``ValueError`` naming the key when it is unset."""
    value = str(dev_config.get("aws.admin_profile") or "").strip()
    if not value:
        raise ValueError("--admin needs aws.admin_profile set in the dev config")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("env", choices=ENVS)
        p.add_argument("--profile", help="default: aws.profile in the dev config")
        p.add_argument(
            "--admin",
            action="store_true",
            help="a call that creates IAM: aws.admin_profile in place of "
                 "aws.profile (--profile still wins)",
        )  # fmt: skip
        p.add_argument("--region")

    status = sub.add_parser("status", help="does the deploy agree end to end")
    common(status)
    status.add_argument("--json", action="store_true", help="every read in full")

    watch = sub.add_parser("watch", help="follow a release to the running task")
    common(watch)
    watch.add_argument("--expect", type=_tag, metavar="VERSION",
                       help="the version to wait for, as for a rollback "
                            "(default: the one the deploy file names)")  # fmt: skip
    watch.add_argument("--timeout", type=_minutes, metavar="MINUTES",
                       default=WATCH_ROLLOUT_MINS,
                       help="from the approval to the running task "
                            "(default: %(default)s)")  # fmt: skip

    run = sub.add_parser(
        "exec", help="run a node subcommand in the task",
        usage="%(prog)s {prod,staging} [--profile P] [--admin] [--region R] "
              "-- <subcommand> [args]",
    )  # fmt: skip
    common(run)

    revert = sub.add_parser(
        "revert", help="take the schema back with the newer image's down files"
    )
    common(revert)
    revert.add_argument(
        "--image",
        required=True,
        metavar="TAG",
        help="the newer image, the one holding the down files",
    )
    revert.add_argument("--to", required=True, type=_version, metavar="N",
                        help="the schema version to go back to")  # fmt: skip

    rehearse = sub.add_parser(
        "rehearse-revert", help="revert the staging clone to prod's version and back"
    )
    common(rehearse)
    return parser


def _version(text: str) -> int:
    if not text.isdigit():
        raise argparse.ArgumentTypeError(f"{text!r} is not a schema version")
    return int(text)


def _tag(text: str) -> str:
    if not _IMAGE_TAG_SHAPE.match(text):
        raise argparse.ArgumentTypeError(f"{text!r} is not an image tag")
    return text


def _minutes(text: str) -> int:
    if not text.isdigit() or not int(text):
        raise argparse.ArgumentTypeError(f"{text!r} is not a number of minutes")
    return int(text)


def main(argv: list[str] | None = None, deploy: Deploy | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    # Everything after the first `--` is the node's, so a node flag is never
    # taken for one of the tool's.
    node_args: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, node_args = argv[:cut], argv[cut + 1 :]
    args = _parser().parse_args(argv)
    profile = args.profile
    if profile is None:
        try:
            profile = admin_profile() if args.admin else default_profile()
        except ValueError as err:
            print(f"node-deploy: {err}; pass --profile", file=sys.stderr)
            return EXIT_ERROR
        except dev_config.DevConfigError as err:
            # Never call AWS under the default identity in place of the
            # configured one.
            print(f"node-deploy: {err}; pass --profile", file=sys.stderr)
            return EXIT_ERROR
    names = Names(args.env)
    deploy = deploy or Deploy(names)
    deploy.names, deploy.profile, deploy.region = names, profile, args.region

    if args.command == "exec":
        try:
            node_argv = check_node_command(node_args)
        except ValueError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return EXIT_REFUSED
        code, message = deploy.exec_node(node_argv)
        print(message, file=sys.stdout if code == EXIT_OK else sys.stderr)
        return code
    if args.command == "watch":
        return Watch(deploy, args.expect, args.timeout).follow()
    if args.command == "revert":
        return deploy.revert(args.image, args.to)
    if args.command == "rehearse-revert":
        if names.env != "staging":
            print(f"REFUSED: rehearse-revert runs on staging only, never "
                  f"{names.env}", file=sys.stderr)  # fmt: skip
            return EXIT_REFUSED
        return deploy.rehearse_revert()

    facts = deploy.status()
    line, code = verdict(facts)
    notes = deploy.notes(facts)
    if code == EXIT_OK:
        notes += deploy.first_deploy_notes()
    if args.json:
        print(json.dumps(
            {"env": names.env, "verdict": line, "notes": notes,
             "facts": {k: f.as_json() for k, f in facts.items()}},
            indent=2,
        ))  # fmt: skip
    else:
        for text in summary_lines(names, facts):
            print(text)
        print(f"verdict: {line}")
        for text in notes:
            print(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
