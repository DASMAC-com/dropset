#!/usr/bin/env python3
"""Name the commit and image tag a `prod` move targets, before the wait.

The `target` job of `.github/workflows/node-image.yml` runs this before the
`node-prod` approval, so a bad target fails the run before anyone is asked.

    node_prod_target.py --commit <rev> [--rollback true] [--main <ref>] \
        [--output <path>] [--summary <path>]

- `--commit` (any revision) is resolved to a full commit id.
- The tag is `ImageTag` in `infra/aws/deploy/node-prod.yml` at that commit,
  read with the version check's own parser; it must be `MAJOR.MINOR.PATCH`.
- Docker Hub's tag API, anonymously, says whether
  `dasmac/dropset-node:<tag>` has an image: only a 200 with a digest is
  present (the digest must be `sha256:` and 64 hex digits) and only a 404
  absent; anything else refuses (fails closed).
- A merge (`--rollback false`): an absent image is a release, which sets
  `build=true` and `point=true`. A present one is nothing to release: the
  version is unchanged, so it builds nothing, points nothing (no approval is
  asked) and the report is one line.
- `--rollback true`: the commit must be reachable from `--main`, and its image
  must already exist; there is no rebuild, and `point=true`.

It also reads the `prod` tip once, before the wait, which the move takes as
its lease. The outputs (`commit`, `tag`, `build`, `point`, `digest`,
`prod_tip`) go to `--output` as `key=value` lines (the workflow points it at
`$GITHUB_OUTPUT`), the report to stdout and `--summary`. Exit 0 on a target
or nothing to release, 1 on any refusal.

`--dry-run` only changes the report's heading: every check is read-only, so a
local run (`--rollback true --commit <sha> --dry-run`) shows what a rollback would
be refused for.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from move_branch import Git, GitRunner, Refused, reachable, remote_tip, resolve
from node_version_check import DEPLOY_FILE, image_tag, parse_release

IMAGE = "dasmac/dropset-node"
TAGS_URL = f"https://hub.docker.com/v2/repositories/{IMAGE}/tags/{{tag}}"
BRANCH = "prod"
#: The full remote-tracking ref, so a tag named `origin/main` cannot shadow it.
MAIN = "refs/remotes/origin/main"
#: An image digest; checked before it reaches `$GITHUB_OUTPUT`.
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")

#: Fetches a URL: (HTTP status, body). `hub_lookup` outside tests.
Fetch = Callable[[str], "tuple[int, str]"]


@dataclass
class Target:
    commit: str
    tag: str
    build: bool
    digest: str
    prod_tip: str
    #: Whether the run goes on to the approval and the move: a rollback, or
    #: a release (a merge whose image is absent).
    point: bool


def hub_lookup(url: str) -> tuple[int, str]:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            return reply.status, reply.read().decode()
    except urllib.error.HTTPError as err:
        return err.code, ""
    # URLError, a timeout, a dropped connection, a body that is not UTF-8.
    except (OSError, UnicodeDecodeError) as err:
        raise Refused(f"Docker Hub could not be reached: {err}") from err


def published_digest(fetch: Fetch, tag: str) -> str | None:
    """The image's digest at the tag, `None` when the tag has no image."""
    image = f"{IMAGE}:{tag}"
    code, body = fetch(TAGS_URL.format(tag=tag))
    if code == 404:
        return None
    if code != 200:
        raise Refused(f"Docker Hub answered HTTP {code} for {image}")
    try:
        digest = json.loads(body).get("digest")
    except (ValueError, AttributeError):
        digest = None
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise Refused(f"{image} exists but its digest could not be read")
    return digest


def read_tag(git: GitRunner, commit: str) -> str:
    proc = git("show", f"{commit}:{DEPLOY_FILE}")
    if proc.returncode != 0:
        raise Refused(f"{DEPLOY_FILE} is absent at {commit}")
    tag = image_tag(proc.stdout)
    if not tag:
        raise Refused(f"{DEPLOY_FILE} at {commit} has no ImageTag")
    if parse_release(tag) is None:
        raise Refused(f"ImageTag {tag!r} at {commit} is not MAJOR.MINOR.PATCH")
    return tag


def target(
    git: GitRunner,
    fetch: Fetch,
    commit: str,
    *,
    rollback: bool,
    main: str = MAIN,
    remote: str = "origin",
) -> Target:
    sha = resolve(git, commit)
    if rollback and not reachable(git, sha, main):
        raise Refused(f"{sha} is not reachable from `{main}`")
    tag = read_tag(git, sha)
    digest = published_digest(fetch, tag)
    if rollback and digest is None:
        raise Refused(f"{IMAGE}:{tag}, named at {sha}, has no image on Docker Hub")
    prod_tip = remote_tip(git, remote, BRANCH) or ""
    build = digest is None
    return Target(sha, tag, build, digest or "", prod_tip, point=rollback or build)


def report(heading: str, rows: list[tuple[str, str]]) -> str:
    lines = [f"## {heading}", "", "| | |", "| --- | --- |"]
    lines += [f"| {key} | {value} |" for key, value in rows]
    return "\n".join([*lines, ""])


def main(
    argv: list[str] | None = None,
    git: GitRunner | None = None,
    fetch: Fetch | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--commit", required=True)
    parser.add_argument("--rollback", choices=("true", "false"), default="false")
    parser.add_argument("--main", default=MAIN)
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    rollback = args.rollback == "true"
    kind = "rollback" if rollback else "merge"
    heading = f"`prod` target ({kind}{', dry run' if args.dry_run else ''})"
    try:
        found = target(
            git or Git(),
            fetch or hub_lookup,
            args.commit,
            rollback=rollback,
            main=args.main,
            remote=args.remote,
        )
    except Refused as err:
        text = report(heading, [("Commit", f"`{args.commit}`"), ("Refused", str(err))])
        status = 1
    else:
        if not found.point:
            text = (
                f"Nothing to release: `{IMAGE}:{found.tag}` already has an "
                "image, so nothing is built and no approval is asked.\n"
            )
        else:
            image = "to build" if found.build else f"`{found.digest}`"
            tip = f"`{found.prod_tip}`" if found.prod_tip else "absent"
            text = report(
                heading,
                [
                    ("Commit", f"`{found.commit}`"),
                    ("Tag", f"`{found.tag}`"),
                    ("Image", image),
                    ("`prod` now", tip),
                ],
            )
        if args.output is not None:
            outputs = {
                "build": "true" if found.build else "false",
                "commit": found.commit,
                "digest": found.digest,
                "point": "true" if found.point else "false",
                "prod_tip": found.prod_tip,
                "tag": found.tag,
            }
            with args.output.open("a", encoding="utf-8") as fh:
                fh.writelines(f"{key}={value}\n" for key, value in outputs.items())
        status = 0
    print(text)
    if args.summary is not None:
        with args.summary.open("a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return status


if __name__ == "__main__":
    sys.exit(main())
