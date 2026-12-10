#!/usr/bin/env python3
"""Mark a node release: the Git tag `dropset-node-v<version>` at its commit.

The `tag` job of `.github/workflows/node-image.yml` runs this once the
release image is pushed and before the `node-prod` approval wait, so the tag
marks what was released whether or not prod ever moves to it. No staging
candidate gets one. The ordinary workflow token, persisted by
`actions/checkout`, authenticates the push.

    release_tag.py --commit <rev> --version <MAJOR.MINOR.PATCH> \
        [--remote origin] [--summary <path>]

The rules:

- `--version` must be a plain `MAJOR.MINOR.PATCH`, read with the version
  check's own parser; `--commit` is resolved to a full commit id.
- The tag is written once. Absent on the remote, it is created as a
  lightweight tag, pushed under a lease that it is still absent. Already at
  the commit (a re-run), nothing is pushed. At any other commit, it is
  refused and the run fails: a released version never moves.

A Markdown report goes to stdout and `--summary`. Exit 0 on a tag created
or already in place, 1 on any refusal.
"""

from __future__ import annotations

import argparse
import sys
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


def release_tag(
    git: GitRunner, commit: str, version: str, *, remote: str = "origin"
) -> tuple[str, str, str]:
    """(tag, commit, outcome): `created` or `already in place`."""
    if parse_release(version) is None:
        raise Refused(f"version {version!r} is not MAJOR.MINOR.PATCH")
    tag = f"{PREFIX}{version}"
    ref = f"refs/tags/{tag}"
    sha = resolve(git, commit)
    existing = remote_tag(git, remote, ref)
    if existing == sha:
        return tag, sha, "already in place"
    if existing is not None:
        raise Refused(f"`{tag}` already names {existing}, not {sha}")
    proc = git(
        "push", "--porcelain", f"--force-with-lease={ref}:", remote, f"{sha}:{ref}"
    )
    if proc.returncode != 0:
        detail = (proc.stderr.strip() or proc.stdout.strip()).splitlines()
        raise Refused(f"the push of `{tag}` was rejected: {' / '.join(detail[-3:])}")
    return tag, sha, "created"


def main(argv: list[str] | None = None, git: GitRunner | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--commit", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--summary", type=Path)
    args = parser.parse_args(argv)
    try:
        tag, sha, outcome = release_tag(
            git or Git(), args.commit, args.version, remote=args.remote
        )
        rows = [("Tag", f"`{tag}`"), ("Commit", f"`{sha}`"), ("Outcome", outcome)]
        status = 0
    except Refused as err:
        rows = [("Commit", f"`{args.commit}`"), ("Refused", str(err))]
        status = 1
    lines = ["## Release tag", "", "| | |", "| --- | --- |"]
    text = "\n".join([*lines, *(f"| {key} | {value} |" for key, value in rows), ""])
    print(text)
    if args.summary is not None:
        with args.summary.open("a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return status


if __name__ == "__main__":
    sys.exit(main())
