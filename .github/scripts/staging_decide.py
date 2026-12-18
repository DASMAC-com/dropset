#!/usr/bin/env python3
"""Decide who holds the node's staging environment, and keep its record.

This is the core of the `Node staging` workflow
(`.github/workflows/node-staging.yml`); the lease it keeps is docs/node/release.md's
("Staging"). It needs nothing beyond stdlib. Every read is an API read, so
no code of the PR is ever checked out or run here.

    staging_decide.py decide --pr <n> [--output <path>] [--summary <path>]
    staging_decide.py decide --force-release [--output ...] [--summary ...]
    staging_decide.py record --sha <commit> --pr <n> --tag <tag>
    staging_decide.py retire --id <deployment>

`staging` is a pointer branch. It is held when its tip is not a commit on
main and free when it is. The holder record is the newest deployment in the
`staging` environment whose task is `staging-lease` (see `TASK`), active
until a release marks it inactive; it names the PR and the candidate tag.

`decide` reads the state, never the event, so a lost or repeated event does
no harm, and picks one action: `stage`, `release`, `nothing` or `refuse`,
with `release_first` set when a dead holder is released before this PR
stages. A dead holder is released even when this PR's own stage is then
refused: the action is `release` with `refused` set, and the point job
ends the run red after the release. It writes the action and what the point job needs to `--output`
(`$GITHUB_OUTPUT`) and one line to `--summary` and stdout. The exit code is
0 on any action but a refusal, 1 on a refusal and 2 when a read fails.

`record` writes the holder record after a stage; `retire` marks one
inactive after a release.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

API = "https://api.github.com"
DOCKER_TAGS = "https://hub.docker.com/v2/repositories/dasmac/dropset-node/tags/"
LABEL = "staging"
ENVIRONMENT = "staging"
#: The deployment task the holder record carries. A job that names the
#: `staging` environment makes a deployment of its own (task `deploy`),
#: which this keeps out of the record.
TASK = "staging-lease"
STAGING_FILE = "infra/aws/deploy/node-staging.yml"
CRATE_MANIFEST = "node/Cargo.toml"

#: The `ImageTag` entry of a flat, single-quoted deployment file.
IMAGE_TAG = re.compile(r"^[ \t]+ImageTag:\s*'?([^'\s]*)'?\s*$", re.MULTILINE)


class Unreadable(Exception):
    """A read failed, so no decision can be made."""


@dataclass(frozen=True)
class Pr:
    number: int
    open: bool
    labelled: bool
    head: str
    fork: bool


@dataclass(frozen=True)
class Record:
    """The active holder record."""

    id: int
    sha: str
    pr: int
    tag: str
    created: str


@dataclass
class State:
    pr: Pr | None
    #: `ImageTag` in the staging file at the PR's head; `None` if absent.
    tag: str | None
    #: The crate's version at the PR's head.
    version: str | None
    staging: str | None
    main: str
    prod: str | None
    held: bool
    record: Record | None
    #: The PR the record names, when it is not this one.
    holder: Pr | None = None


@dataclass
class Probe:
    """The two checks a stage needs that a decision without one never pays."""

    image_exists: Callable[[str], bool]
    head_contains_prod: Callable[[], bool]


@dataclass
class Decision:
    action: str
    line: str
    release_first: bool = False
    #: Set on a release that ends the run red: a dead holder released
    #: before this PR's own stage was refused.
    refused: str = ""


def image_tag(text: str | None) -> str | None:
    if text is None:
        return None
    match = IMAGE_TAG.search(text)
    return match.group(1) if match else None


def crate_version(manifest: str | None) -> str | None:
    if manifest is None:
        return None
    try:
        version = tomllib.loads(manifest).get("package", {}).get("version")
    except tomllib.TOMLDecodeError as err:
        raise Unreadable(f"{CRATE_MANIFEST} does not parse: {err}") from err
    return version if isinstance(version, str) else None


def held_line(record: Record) -> str:
    return (
        f"staging is held by PR #{record.pr} since {record.created}, "
        f"at {record.sha[:12]} with {record.tag}"
    )


def stage_checks(state: State, probe: Probe) -> str | None:
    """Why this PR may not stage, or `None` when it may."""
    tag, version = state.tag or "", state.version
    if version is None:
        return f"{CRATE_MANIFEST} at the head states no version"
    if not re.fullmatch(re.escape(version) + r"-rc\.[1-9][0-9]*", tag):
        return f"the candidate tag {tag} is not {version}-rc.N, N a positive integer"
    if probe.image_exists(tag):
        return f"dasmac/dropset-node:{tag} is already on Docker Hub; raise N"
    if state.prod is not None and not probe.head_contains_prod():
        return f"the head does not contain prod's {state.prod[:12]}; merge main"
    return None


def decide(state: State, probe: Probe) -> Decision:
    """The outcomes of docs/node/release.md ("Staging"), in their order."""
    pr = state.pr
    assert pr is not None, "a force-release goes through force_release"

    def refuse(why: str) -> Decision:
        return Decision("refuse", f"refused: {why}")

    if pr.fork:
        return refuse(f"PR #{pr.number}'s branch is in another repository")
    record = state.record
    if state.held != (record is not None) or (
        record is not None and (record.sha != state.staging or not record.pr)
    ):
        return refuse(
            f"staging at {(state.staging or 'none')[:12]} and its holder record "
            "disagree; a force-release is needed"
        )
    release_first = False
    if record is not None and record.pr != pr.number:
        holder = state.holder
        if holder is None or not holder.open or not holder.labelled:
            release_first, record = True, None
        else:
            return refuse(held_line(record))
    if record is not None:
        if not state.tag or not pr.labelled or not pr.open:
            return Decision("release", f"released: PR #{pr.number} gave staging back")
        if state.tag == record.tag:
            return Decision("nothing", f"nothing to do: {held_line(record)}")
        return staged(state, probe, release_first=False)
    if pr.open and pr.labelled and state.tag:
        return staged(state, probe, release_first=release_first)
    if release_first:
        return Decision("release", "released: the holder's PR is closed or unlabelled")
    return Decision("nothing", "nothing to do: staging is free")


def staged(state: State, probe: Probe, *, release_first: bool) -> Decision:
    why = stage_checks(state, probe)
    if why is not None and release_first:
        # The dead holder is still released; the run then ends red.
        return Decision(
            "release",
            f"released the dead holder, then refused: {why}",
            refused=why,
        )
    if why is not None:
        return Decision("refuse", f"refused: {why}")
    pr = state.pr
    assert pr is not None
    return Decision(
        "stage",
        f"staging: PR #{pr.number} at {pr.head[:12]} with {state.tag}",
        release_first=release_first,
    )


def force_release(state: State) -> Decision:
    who = (
        f"PR #{state.record.pr} since {state.record.created}"
        if state.record
        else "no active record"
    )
    tip = (state.staging or "none")[:12]
    return Decision("release", f"force-released: staging at {tip} was held by {who}")


class Api:
    """GitHub's REST API for one repository, and Docker Hub's tag API."""

    def __init__(self, repo: str, token: str, opener=urllib.request.urlopen):
        self.repo, self.token, self.opener = repo, token, opener

    def call(self, method: str, url: str, body=None, *, raw=False, auth=True):
        """The decoded reply, or `None` on a 404."""
        if not url.startswith("https://"):
            url = f"{API}/repos/{self.repo}/{url}"
        headers = {
            "Accept": "application/vnd.github.raw+json"
            if raw
            else "application/vnd.github+json"
        }
        if auth:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data, headers, method=method)
        try:
            with self.opener(request, timeout=30) as reply:
                text = reply.read().decode()
        except urllib.error.HTTPError as err:
            if err.code == 404:
                return None
            raise Unreadable(f"{method} {url} answered HTTP {err.code}") from err
        except urllib.error.URLError as err:
            raise Unreadable(f"{method} {url} failed: {err.reason}") from err
        return text if raw else json.loads(text or "null")

    def tip(self, branch: str) -> str | None:
        ref = self.call("GET", f"git/ref/heads/{urllib.parse.quote(branch)}")
        return ref["object"]["sha"] if ref else None

    def on(self, base: str, sha: str) -> bool:
        """Whether `sha` is a commit on `base`'s history."""
        compare = self.call("GET", f"compare/{base}...{sha}")
        if compare is None:
            raise Unreadable(f"cannot compare {base[:12]} with {sha[:12]}")
        return compare["status"] in ("behind", "identical")

    def file(self, path: str, ref: str) -> str | None:
        return self.call("GET", f"contents/{path}?ref={ref}", raw=True)

    def pr(self, number: int) -> Pr:
        body = self.call("GET", f"pulls/{number}")
        if body is None:
            raise Unreadable(f"no PR #{number}")
        head_repo = (body["head"].get("repo") or {}).get("full_name")
        return Pr(
            number=number,
            open=body["state"] == "open",
            labelled=any(label["name"] == LABEL for label in body["labels"]),
            head=body["head"]["sha"],
            fork=head_repo != self.repo,
        )

    def record(self) -> Record | None:
        query = f"deployments?environment={ENVIRONMENT}&task={TASK}&per_page=1"
        deployments = self.call("GET", query) or []
        if not deployments:
            return None
        newest = deployments[0]
        statuses = self.call("GET", f"deployments/{newest['id']}/statuses?per_page=1")
        if not statuses or statuses[0]["state"] == "inactive":
            return None
        try:
            payload = newest.get("payload") or {}
            if isinstance(payload, str):
                payload = json.loads(payload or "{}")
            pr = int(payload.get("pr", 0))
        except (AttributeError, TypeError, ValueError) as err:
            raise Unreadable(f"holder record {newest['id']} is malformed") from err
        return Record(
            id=newest["id"],
            sha=newest["sha"],
            pr=pr,
            tag=str(payload.get("tag", "")),
            created=newest["created_at"],
        )

    def image_exists(self, tag: str) -> bool:
        url = DOCKER_TAGS + urllib.parse.quote(tag, safe="")
        return self.call("GET", url, auth=False) is not None

    def write_record(self, sha: str, pr: int, tag: str) -> int:
        deployment = self.call(
            "POST",
            "deployments",
            {
                "auto_merge": False,
                "description": f"PR #{pr} holds staging with {tag}",
                "environment": ENVIRONMENT,
                "payload": {"pr": pr, "tag": tag},
                "ref": sha,
                "required_contexts": [],
                "task": TASK,
                # Transient, so the success status the point job's own
                # environment deployment gets never auto-inactivates the
                # record; a release retires it explicitly.
                "transient_environment": True,
            },
        )
        self.call(
            "POST", f"deployments/{deployment['id']}/statuses", {"state": "success"}
        )
        return deployment["id"]

    def retire(self, deployment: int) -> None:
        self.call("POST", f"deployments/{deployment}/statuses", {"state": "inactive"})


def read_lease(api: Api) -> tuple[str | None, str, bool, Record | None]:
    """The staging tip, main's tip, whether staging is held, the record."""
    main = api.tip("main")
    if main is None:
        raise Unreadable("main has no tip")
    staging = api.tip("staging")
    held = staging is not None and not api.on(main, staging)
    return staging, main, held, api.record()


def read_state(api: Api, number: int | None) -> State:
    staging, main, held, record = read_lease(api)
    state = State(None, None, None, staging, main, api.tip("prod"), held, record)
    if number is None:
        return state
    state.pr = pr = api.pr(number)
    if not pr.fork:
        state.tag = image_tag(api.file(STAGING_FILE, pr.head))
        state.version = crate_version(api.file(CRATE_MANIFEST, pr.head))
    if record is not None and record.pr and record.pr != number:
        state.holder = api.pr(record.pr)
    return state


def probe_for(api: Api, state: State) -> Probe:
    def contains_prod() -> bool:
        assert state.pr is not None and state.prod is not None
        return api.on(state.pr.head, state.prod)

    return Probe(api.image_exists, contains_prod)


def outputs(decision: Decision, state: State) -> dict[str, str]:
    """What the build and point jobs read."""
    record = state.record
    retire = record is not None and (
        decision.action == "release" or decision.release_first
    )
    return {
        "action": decision.action,
        "head": state.pr.head if state.pr else "",
        "main": state.main,
        "pr": str(state.pr.number) if state.pr else "",
        "refused": decision.refused,
        "release_first": str(decision.release_first).lower(),
        "retire": str(record.id) if retire and record else "",
        "tag": state.tag or "",
        "tip": state.staging or "",
    }


def printable(line: str) -> str:
    """Control characters escaped, so a crafted tag cannot start a log line
    the runner reads as a command."""
    return "".join(ch if ch.isprintable() else repr(ch)[1:-1] for ch in line)


def append(path: Path | None, text: str) -> None:
    if path is not None:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(text + "\n")


def main(argv: list[str] | None = None, api: Api | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("decide")
    run.add_argument("--pr", type=int)
    run.add_argument("--force-release", action="store_true")
    run.add_argument("--output", type=Path)
    run.add_argument("--summary", type=Path)
    rec = sub.add_parser("record")
    rec.add_argument("--sha", required=True)
    rec.add_argument("--pr", type=int, required=True)
    rec.add_argument("--tag", required=True)
    ret = sub.add_parser("retire")
    ret.add_argument("--id", type=int, required=True)
    args = parser.parse_args(argv)
    api = api or Api(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    try:
        if args.command == "record":
            print(f"holder record {api.write_record(args.sha, args.pr, args.tag)}")
            return 0
        if args.command == "retire":
            api.retire(args.id)
            print(f"holder record {args.id} marked inactive")
            return 0
        if args.force_release == (args.pr is not None):
            parser.error("decide takes exactly one of --pr and --force-release")
        state = read_state(api, args.pr)
        if args.force_release:
            decision = force_release(state)
        else:
            decision = decide(state, probe_for(api, state))
    except Unreadable as err:
        line = printable(f"ERROR: {err}")
        print(line)
        append(getattr(args, "summary", None), line)
        return 2
    line = printable(decision.line)
    print(line)
    append(args.summary, line)
    for key, value in outputs(decision, state).items():
        append(args.output, f"{key}={printable(value)}")
    return 1 if decision.action == "refuse" else 0


if __name__ == "__main__":
    sys.exit(main())
