#!/usr/bin/env python3
"""Hold the node's version to its code and to the prod deployment file.

This is the core of the `Dropset node version` workflow
(`.github/workflows/node-version.yml`). The node's image is named by the
node's version, and the prod stack reads that name from
`infra/aws/deploy/node-prod.yml`, so a change to the node's code must come
with a new version. It needs nothing beyond stdlib and `git`.

    node_version_check.py --base <rev> --head <rev> [--queue-ref <ref>]

The base it compares with is the merge base of `--base` and `--head`. On a
pull request the workflow passes main's tip, so that is the merge base with
main. In the merge queue it passes the group commit's first parent, the
entry ahead in the queue and an ancestor of the head, so that is the base
itself, and the second of two PRs that picked the same version fails there.

The rules, both read at the head:

- Always: `ImageTag` in the prod deployment file equals the version in
  `node/Cargo.toml`.
- If the change touches a node code path (`is_node_code`), the version
  parses as `MAJOR.MINOR.PATCH` with nothing after it and is greater than
  the version at the base. A base where the crate states no version of its
  own (it inherits the workspace's, or has no manifest) has none to beat.
- Always: `ImageTag` in the staging deployment file is empty, so a
  candidate tag never reaches main (docs/node.md, "Staging").

In the merge queue the workflow also passes `--queue-ref`, the queue
branch. While staging is held the check fails if no active holder record
exists, if the staging tip is in the group's history (a holder anywhere
in the group), if the record names the PR that branch is for, or if the
branch name yields no PR number: the holder must give staging back first.
This one rule reads the GitHub API (`staging_decide.py`'s reads), with the
workflow's read-only token.

The lockfile and root manifest count whole, by decision: no comparison of
the dependency set. The service template and the deployment files are not
node code, so changing them needs no bump.

It prints one line: the verdict, what was compared and the rule
that failed. The exit code is 0 on a pass, 1 on a failed rule and 2 when git
or a file cannot be read.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass

import staging_decide

CRATE_MANIFEST = "node/Cargo.toml"
DEPLOY_FILE = "infra/aws/deploy/node-prod.yml"
STAGING_FILE = "infra/aws/deploy/node-staging.yml"

#: The merge queue's branch for one PR: `gh-readonly-queue/<base>/pr-<n>-<sha>`.
QUEUE_REF = re.compile(r"(?:refs/heads/)?gh-readonly-queue/.+/pr-(\d+)-[0-9a-f]+")

#: A change to any of these needs a version bump: the crate's own tree, and
#: the workspace files that change what it builds from.
NODE_CODE_PREFIXES = ("node/",)
NODE_CODE_FILES = frozenset({"Cargo.lock", "Cargo.toml", "rust-toolchain.toml"})

#: A release version: three numbers, no leading zeros, nothing after.
RELEASE = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")

#: The `ImageTag` entry of the deployment file's `parameters` map. The file
#: is flat and single-quoted (the strict yamllint config), so a line match
#: is enough and keeps the script stdlib-only.
IMAGE_TAG = re.compile(r"^[ \t]+ImageTag:\s*'?([^'\s]*)'?\s*$", re.MULTILINE)

#: Reads a file at a revision; `None` when it does not exist there.
Show = Callable[[str, str], "str | None"]


class Unreadable(Exception):
    """Git or a file could not be read, so no verdict can be given."""


@dataclass(frozen=True)
class Verdict:
    ok: bool
    line: str


def is_node_code(path: str) -> bool:
    return path in NODE_CODE_FILES or path.startswith(NODE_CODE_PREFIXES)


def crate_version(manifest: str | None) -> str | None:
    """The crate's own `package.version`, or `None` when it states none."""
    if manifest is None:
        return None
    try:
        package = tomllib.loads(manifest).get("package", {})
    except tomllib.TOMLDecodeError as err:
        raise Unreadable(f"{CRATE_MANIFEST} does not parse: {err}") from err
    version = package.get("version")
    return version if isinstance(version, str) else None


def image_tag(deploy: str | None) -> str | None:
    if deploy is None:
        return None
    match = IMAGE_TAG.search(deploy)
    return match.group(1) if match else None


def parse_release(version: str) -> tuple[int, int, int] | None:
    match = RELEASE.fullmatch(version)
    if not match:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def check(base: str, head: str, changed: Iterable[str], show: Show) -> Verdict:
    """Apply both rules to the change from `base` to `head`."""
    version = crate_version(show(head, CRATE_MANIFEST))
    if version is None:
        return Verdict(False, f"FAIL: {CRATE_MANIFEST} states no version of its own")
    tag = image_tag(show(head, DEPLOY_FILE))
    if tag is None:
        return Verdict(False, f"FAIL: {DEPLOY_FILE} has no ImageTag")
    if tag != version:
        return Verdict(
            False,
            f"FAIL: ImageTag {tag} in {DEPLOY_FILE} is not the crate's "
            f"version {version}",
        )
    staging = image_tag(show(head, STAGING_FILE))
    if staging:
        return Verdict(
            False,
            f"FAIL: ImageTag {staging} in {STAGING_FILE} is not empty; empty it "
            "and let the staging release run end green before merging",
        )
    touched = sorted(path for path in changed if is_node_code(path))
    if not touched:
        return Verdict(
            True, f"ok: {version}, ImageTag matches; no node code path touched"
        )
    where = touched[0] + (f" and {len(touched) - 1} more" if len(touched) > 1 else "")
    release = parse_release(version)
    if release is None:
        return Verdict(
            False,
            f"FAIL: node code changed ({where}), and {version} is not a plain "
            "MAJOR.MINOR.PATCH",
        )
    prior = crate_version(show(base, CRATE_MANIFEST))
    if prior is None:
        return Verdict(
            True,
            f"ok: {version}, ImageTag matches; node code changed ({where}), and "
            f"the base {base[:12]} has no node version of its own",
        )
    prior_release = parse_release(prior)
    if prior_release is not None and release <= prior_release:
        return Verdict(
            False,
            f"FAIL: node code changed ({where}), and {version} is not greater "
            f"than {prior} at the base {base[:12]}",
        )
    compared = (
        f"{version} > {prior}"
        if prior_release is not None
        else f"{version}, the base's {prior} not a plain release to beat"
    )
    return Verdict(
        True,
        f"ok: {compared} at the base {base[:12]}, ImageTag matches; "
        f"node code changed ({where})",
    )


def queue_check(
    queue_ref: str, held: bool, holder: int | None, tip_in_head: bool = False
) -> Verdict | None:
    """The merge-queue staging rule: a failing verdict, or `None` to pass.

    `holder` is the PR the active holder record names, `None` without one;
    `tip_in_head` is whether the staging tip is in the group's history, which
    catches a holder earlier in a group of several PRs.
    """
    if not held:
        return None
    if holder is None:
        return Verdict(
            False,
            "FAIL: staging is held with no active holder record; a "
            "force-release is needed before the merge queue",
        )
    if tip_in_head:
        return Verdict(
            False,
            f"FAIL: PR #{holder}'s staged commit is in this merge group; "
            "release staging before the merge queue",
        )
    match = QUEUE_REF.fullmatch(queue_ref)
    if match is None:
        return Verdict(
            False,
            f"FAIL: staging is held, and the queue branch {queue_ref} names no "
            "PR number to compare with its holder",
        )
    if holder == int(match.group(1)):
        return Verdict(
            False,
            f"FAIL: PR #{holder} still holds staging; release it before the "
            "merge queue",
        )
    return None


def read_lease(head: str) -> tuple[bool, int | None, bool]:
    """Whether staging is held, the PR its active record names, and whether
    the staging tip is in `head`'s history."""
    api = staging_decide.Api(
        os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
    )
    try:
        tip, _, held, record = staging_decide.read_lease(api)
    except staging_decide.Unreadable as err:
        raise Unreadable(str(err)) from err
    # A tip absent locally is not in the head's history (exit 128).
    in_head = (
        bool(tip) and git("merge-base", "--is-ancestor", tip, head).returncode == 0
    )
    return held, record.pr if record else None, in_head


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False)


def git_show(rev: str, path: str) -> str | None:
    result = git("show", f"{rev}:{path}")
    if result.returncode == 0:
        return result.stdout
    # A path absent at that revision; any other failure is unreadable.
    exists = git("cat-file", "-e", f"{rev}^{{commit}}")
    if exists.returncode != 0:
        raise Unreadable(f"no commit {rev}")
    return None


def resolve(base: str, head: str) -> tuple[str, str, list[str]]:
    """The merge base, the full head id and the paths changed between them."""
    head_id = git("rev-parse", "--verify", f"{head}^{{commit}}")
    if head_id.returncode != 0:
        raise Unreadable(f"no commit {head}")
    merge_base = git("merge-base", base, head)
    if merge_base.returncode != 0:
        raise Unreadable(f"no merge base of {base} and {head}")
    base_id, head_sha = merge_base.stdout.strip(), head_id.stdout.strip()
    # NUL-separated, so a path is never C-quoted or split on a space.
    diff = git("diff", "--name-only", "-z", "--no-renames", base_id, head_sha)
    if diff.returncode != 0:
        raise Unreadable(f"git diff failed: {diff.stderr.strip()}")
    return base_id, head_sha, [path for path in diff.stdout.split("\0") if path]


def printable(line: str) -> str:
    """The line with control characters escaped, so a crafted version in a
    manifest cannot start a new log line the runner reads as a command."""
    return "".join(ch if ch.isprintable() else repr(ch)[1:-1] for ch in line)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True, help="main's tip, or the group's base")
    parser.add_argument(
        "--head", required=True, help="the PR head, or the group's head"
    )
    parser.add_argument(
        "--queue-ref", help="the merge queue branch, in the merge queue only"
    )
    args = parser.parse_args(argv)
    try:
        base, head, changed = resolve(args.base, args.head)
        verdict = check(base, head, changed, git_show)
        if verdict.ok and args.queue_ref:
            verdict = queue_check(args.queue_ref, *read_lease(head)) or verdict
    except Unreadable as err:
        print(printable(f"ERROR: {err}"))
        return 2
    print(printable(verdict.line))
    return 0 if verdict.ok else 1


if __name__ == "__main__":
    sys.exit(main())
