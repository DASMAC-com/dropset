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

  ``--json`` prints every read in full instead.

* ``exec prod|staging -- <subcommand> [args]`` — runs ``dropset-node
  <subcommand> [args]`` in the running task through ECS Exec and prints its
  output. Only the names in ``NODE_SUBCOMMANDS`` pass: this is the manifest
  and reload path, not a shell. The guard is the tool's, not a security
  boundary, since AWS cannot limit which command an exec runs. It needs the
  Session Manager plugin installed locally.

Exit 0 on AGREE or a successful exec, 1 on DISAGREE or no task to exec into,
2 on a refused command, 3 when a read, a tool or the exec failed, 4 when AWS
denied a call: a denial is reported as such, never as a failure of the node.

The AWS calls take ``--profile`` (default ``DS_AWS_PROFILE``) and ``--region``.
See ``docs/node-deploy.md``.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Callable

REPO = "DASMAC-com/dropset"
ENVS = ("prod", "staging")
CONTAINER = "node"
BINARY = "dropset-node"

#: The node subcommands ``exec`` runs. Anything else is refused.
NODE_SUBCOMMANDS = ("manifest", "reload")

EXIT_OK, EXIT_DISAGREE, EXIT_REFUSED, EXIT_ERROR, EXIT_DENIED = 0, 1, 2, 3, 4

#: Stack statuses a settled, successful deploy leaves.
STACK_SETTLED = ("CREATE_COMPLETE", "UPDATE_COMPLETE")

#: Log events read from the head of the task's stream to find its start line.
START_LINE_SCAN = 50

_DENIED = re.compile(
    r"AccessDenied|UnauthorizedOperation|not authorized to perform|"
    r"explicit deny",
    re.IGNORECASE,
)
_MISSING = re.compile(
    r"does not exist|NotFound|ResourceNotFound|HTTP 404|Not Found",
    re.IGNORECASE,
)
_IMAGE_TAG = re.compile(r"^\s*ImageTag:\s*['\"]?([^'\"\s]*)['\"]?\s*$", re.M)
_PLAIN_START = re.compile(rf"^{BINARY} (\S+) (\S+) started$")
_SAFE_ARG = re.compile(r"^[A-Za-z0-9._=:,/@+-]+$")

Runner = Callable[[list[str]], "tuple[int, str, str]"]


def _run_command(argv: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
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


@dataclass
class Fact:
    """One read: ``state`` is ``ok``, ``missing``, ``denied`` or ``error``."""

    state: str = "ok"
    detail: str = ""
    values: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)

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

    def _call(self, argv: list[str], what: str) -> str:
        code, out, err = self.runner(argv)
        if code == 0:
            return out
        message = _last_line(err or out)
        if _DENIED.search(err or out):
            raise ReadFailed("denied", f"{what} denied: {message}")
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

    def read_branch(self) -> Fact:
        n = self.names
        sha = self._call(
            ["gh", "api", f"repos/{REPO}/commits/{n.branch}", "--jq", ".sha"],
            f"the {n.branch} branch read",
        ).strip()
        content = self._call(
            ["gh", "api", f"repos/{REPO}/contents/{n.deploy_file}?ref={sha}",
             "--jq", ".content"],
            f"{n.deploy_file} at {sha[:12]}",
        )  # fmt: skip
        try:
            text = base64.b64decode(content).decode()
        except ValueError:
            raise ReadFailed("error", f"{n.deploy_file} is not base64") from None
        match = _IMAGE_TAG.search(text)
        tag = match.group(1) if match else ""
        return Fact(values={"sha": sha, "image_tag": tag},
                    raw={"sha": sha, "file": text})  # fmt: skip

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

    def running_task(self) -> str | None:
        """The running task's ARN, or None when none runs."""
        n = self.names
        reply = self._aws(
            ["ecs", "list-tasks", "--cluster", n.cluster, "--service-name",
             n.service, "--desired-status", "RUNNING"],
            "the task listing",
        )  # fmt: skip
        arns = reply.get("taskArns") or []
        return arns[0] if arns else None

    def read_task(self) -> Fact:
        n = self.names
        arn = self.running_task()
        if not arn:
            return Fact("missing", f"no running task in {n.service}")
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
            return Fact(values=values, raw=raw, detail=str(exc))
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
        return facts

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
            arn = self.running_task()
            if not arn:
                return EXIT_DISAGREE, f"no running task in {n.service}"
            argv = ["aws", "ecs", "execute-command", "--cluster", n.cluster,
                    "--task", arn, "--container", CONTAINER, "--interactive",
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
                    f"{n.env} ({exc}). Exec on prod is the operator's: ask "
                    "them to run it."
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
    if s["sha"] != b["sha"] or s["status"] != "SUCCEEDED":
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
        line("task", lambda v: f"{v['status']}, health {v['health']}, "
             f"digest {v['digest'][:19] or '(none)'}, version "
             f"{v['version'] or '(no start line)'}, commit "
             f"{v['commit'][:12] or '(no start line)'}"),
        line("door", lambda v: f"{v['inbound']} inbound rule(s) on "
             f"{', '.join(v['groups'])}"),
    ]  # fmt: skip


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("env", choices=ENVS)
        p.add_argument("--profile", default=os.environ.get("DS_AWS_PROFILE"))
        p.add_argument("--region")

    status = sub.add_parser("status", help="does the deploy agree end to end")
    common(status)
    status.add_argument("--json", action="store_true", help="every read in full")

    run = sub.add_parser(
        "exec", help="run a node subcommand in the task",
        usage="%(prog)s {prod,staging} [--profile P] [--region R] -- "
              "<subcommand> [args]",
    )  # fmt: skip
    common(run)
    return parser


def main(argv: list[str] | None = None, deploy: Deploy | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    # Everything after the first `--` is the node's, so a node flag is never
    # taken for one of the tool's.
    node_args: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, node_args = argv[:cut], argv[cut + 1 :]
    args = _parser().parse_args(argv)
    names = Names(args.env)
    deploy = deploy or Deploy(names)
    deploy.names, deploy.profile, deploy.region = names, args.profile, args.region

    if args.command == "exec":
        try:
            node_argv = check_node_command(node_args)
        except ValueError as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return EXIT_REFUSED
        code, message = deploy.exec_node(node_argv)
        print(message, file=sys.stdout if code == EXIT_OK else sys.stderr)
        return code

    facts = deploy.status()
    line, code = verdict(facts)
    if args.json:
        print(json.dumps(
            {"env": names.env, "verdict": line,
             "facts": {k: f.as_json() for k, f in facts.items()}},
            indent=2,
        ))  # fmt: skip
    else:
        for text in summary_lines(names, facts):
            print(text)
        print(f"verdict: {line}")
    return code


if __name__ == "__main__":
    sys.exit(main())
