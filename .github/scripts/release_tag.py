#!/usr/bin/env python3
"""Mark a node release: the Git tag `dropset-node-v<version>` at its commit.

The `tag` job of `.github/workflows/node-image.yml` runs this once the
release image is pushed and before the `node-prod` approval wait, so the tag
marks what was released whether or not prod ever moves to it. No staging
candidate gets one. The release-tag App's token, minted in that job and
persisted by `actions/checkout`, authenticates the push, so the tag ruleset
can restrict creating such a tag to its bypass list, which the App can join
and the ordinary workflow token cannot.

    release_tag.py --commit <rev> --version <MAJOR.MINOR.PATCH> \
        [--remote origin] [--summary <path>]

The rules:

- `--version` must be a plain `MAJOR.MINOR.PATCH`, read with the version
  check's own parser; `--commit` is resolved to a full commit id.
- The tag is written once. Absent on the remote, it is created as a
  lightweight tag, pushed under a lease that it is still absent. Already at
  the commit (a re-run of the failed jobs, or a racing run that pushed
  first), nothing is pushed. At any other commit, it is refused and the run
  fails: a released version never moves.

A Markdown report goes to stdout and `--summary`. Exit 0 on a tag created
or already in place, 1 on any refusal.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from move_branch import Git, GitRunner, Refused, resolve
from node_version_check import parse_release

PREFIX = "dropset-node-v"


def remote_tag(git: GitRunner, remote: str, ref: str) -> str | None:
    """The commit the remote tag names, `None` when it is absent.

    An annotated tag lists twice, the tag object and its peeled `^{}` line;
    the peeled line names the commit.
    """
    proc = git("ls-remote", "--tags", remote, ref)
    if proc.returncode != 0:
        raise Refused(f"cannot read `{ref}` on {remote}: {proc.stderr.strip()}")
    found = None
    for line in proc.stdout.splitlines():
        sha, _, name = line.partition("\t")
        if name == f"{ref}^{{}}":
            return sha
        if name == ref:
            found = sha
    return found


@dataclass
class Written:
    tag: str
    commit: str
    outcome: str


def check(tag: str, sha: str, existing: str | None) -> bool:
    """Whether the tag is already at the commit; refused at another one."""
    if existing is not None and existing != sha:
        raise Refused(f"`{tag}` already names {existing}, not {sha}")
    return existing == sha


def write_tag(
    git: GitRunner, commit: str, version: str, *, remote: str = "origin"
) -> Written:
    """Create the tag at the commit, or find it already there."""
    if parse_release(version) is None:
        raise Refused(f"version {version!r} is not MAJOR.MINOR.PATCH")
    tag = f"{PREFIX}{version}"
    ref = f"refs/tags/{tag}"
    sha = resolve(git, commit)
    if check(tag, sha, remote_tag(git, remote, ref)):
        return Written(tag, sha, "already in place")
    proc = git(
        "push", "--porcelain", f"--force-with-lease={ref}:", remote, f"{sha}:{ref}"
    )
    if proc.returncode != 0:
        # A run racing this one may have created it meanwhile: at this
        # commit that is the same outcome, at another a refusal.
        if check(tag, sha, remote_tag(git, remote, ref)):
            return Written(tag, sha, "already in place")
        detail = (proc.stderr.strip() or proc.stdout.strip()).splitlines()
        raise Refused(f"the push of `{tag}` was rejected: {' / '.join(detail[-3:])}")
    return Written(tag, sha, "created")


def report(rows: list[tuple[str, str]]) -> str:
    lines = ["## Release tag", "", "| | |", "| --- | --- |"]
    lines += [f"| {key} | {value} |" for key, value in rows]
    return "\n".join([*lines, ""])


def main(argv: list[str] | None = None, git: GitRunner | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--commit", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--summary", type=Path)
    args = parser.parse_args(argv)
    try:
        found = write_tag(git or Git(), args.commit, args.version, remote=args.remote)
        text = report(
            [
                ("Tag", f"`{found.tag}`"),
                ("Commit", f"`{found.commit}`"),
                ("Outcome", found.outcome),
            ]
        )
        status = 0
    except Refused as err:
        text = report([("Commit", f"`{args.commit}`"), ("Refused", str(err))])
        status = 1
    print(text)
    if args.summary is not None:
        with args.summary.open("a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return status


if __name__ == "__main__":
    sys.exit(main())
