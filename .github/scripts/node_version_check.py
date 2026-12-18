#!/usr/bin/env python3
"""Hold the node's version to the prod deployment file, and a release to what was staged.

This is the core of the `Dropset node version` workflow
(`.github/workflows/node-version.yml`). The node's image is named by the
node's version, and the prod stack reads that name from
`infra/aws/deploy/node-prod.yml`. It needs nothing beyond stdlib and `git`.

    node_version_check.py --base <rev> --head <rev> [--pr <n>]
        [--queue-ref <ref> | --offline]
    node_version_check.py --inputs-changed --base <rev> --head <rev>

The base it compares with is the merge base of `--base` and `--head`. On a
pull request the workflow passes main's tip, so that is the merge base with
main. In the merge queue it passes the group commit's first parent, the
entry ahead in the queue and an ancestor of the head, so that is the base
itself, and the second of two release PRs that picked one version fails
there: in the queue a PR is a release too when its own head, read over the
API, states a version other than its fork point's.

A **release** is a change whose crate version at the head differs from the
version at the base. Most node changes are not one, and need no bump.

The rules, read at the head:

- Always: `ImageTag` in the prod deployment file equals the version in
  `node/Cargo.toml`.
- Always: `ImageTag` in the staging deployment file is empty, so a
  candidate tag never reaches main (docs/node/release.md, "Staging").
- On a release: the version parses as `MAJOR.MINOR.PATCH` with nothing after
  it and is greater than the version at the base. A base where the crate
  states no version of its own (it inherits the workspace's, or has no
  manifest) has none to beat.
- On a release, **the wall**: the PR's newest staging record, active or
  retired, exists, its candidate tag is `<version>-rc.N`, and none of the
  node's inputs (`input_change`) differs between the staged commit and the
  checked one. It compares content, not commits, so a squash or a rebase
  that changes no input passes. In the queue the checked commit is the
  group's head, so a node change queued ahead of the release fails it.

In the merge queue the workflow also passes `--queue-ref`, the queue
branch. While staging is held the check fails if no active holder record
exists, if the staging tip is in the group's history (a holder anywhere
in the group), if the record names the PR that branch is for, or if the
branch name yields no PR number: the holder must give staging back first.

The holder rule and the wall read the GitHub API (`staging_decide.Api`) with
the workflow's read-only token. The PR is `--pr`, else the queue branch's.
`--offline`, the local run, skips the wall and says so; without it, a
release whose record cannot be read is an error, never a pass.

`--inputs-changed` prints whether the change from the merge base to the head
changes the node's inputs, and exits like grep: 0 when it does, 1 when it
does not.

It prints one line: the verdict, what was compared and the rule that
failed. The exit code is 0 on a pass, 1 on a failed rule and 2 when git, a
file or a staging record cannot be read.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import staging_decide

CRATE_DIR = "node"
CRATE_MANIFEST = f"{CRATE_DIR}/Cargo.toml"
DEPLOY_FILE = "infra/aws/deploy/node-prod.yml"
STAGING_FILE = "infra/aws/deploy/node-staging.yml"
SERVICE_TEMPLATE = "infra/aws/node-service.yml"
LOCKFILE = "Cargo.lock"
ROOT_MANIFEST = "Cargo.toml"
TOOLCHAIN = "rust-toolchain.toml"

#: The node's inputs compared whole as files. The crate's directory, and the
#: directory of any workspace crate in its dependency closure, are compared
#: as trees; the root manifest and the lockfile have rules of their own.
INPUT_FILES = (TOOLCHAIN, SERVICE_TEMPLATE, DEPLOY_FILE)

#: The paths the image workflow builds on (`node-image.yml`, held to these by
#: the tests): the crate's tree and the workspace files it builds from.
NODE_CODE_PREFIXES = (f"{CRATE_DIR}/",)
NODE_CODE_FILES = frozenset({LOCKFILE, ROOT_MANIFEST, TOOLCHAIN})

#: The merge queue's branch for one PR: `gh-readonly-queue/<base>/pr-<n>-<sha>`.
QUEUE_REF = re.compile(r"(?:refs/heads/)?gh-readonly-queue/.+/pr-(\d+)-[0-9a-f]+")

#: A release version: three numbers, no leading zeros, nothing after. The
#: digits are ASCII only: `\d` would take any Unicode digit, and the version
#: names a git tag.
RELEASE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")

#: The `ImageTag` entry of the deployment file's `parameters` map. The file
#: is flat and single-quoted (the strict yamllint config), so a line match
#: is enough and keeps the script stdlib-only.
IMAGE_TAG = re.compile(r"^[ \t]+ImageTag:\s*'?([^'\s]*)'?\s*$", re.MULTILINE)

#: How many pages of staging records the wall reads looking for the PR's.
RECORD_PAGES = 10
RECORD_PAGE_SIZE = 100

#: Reads a file at a revision; `None` when it does not exist there.
Show = Callable[[str, str], "str | None"]
#: The paths under the pathspecs whose content differs between two revisions.
Diff = Callable[[str, str, Sequence[str]], "list[str]"]


class Unreadable(Exception):
    """Git, a file or a record could not be read, so no verdict can be given."""


@dataclass(frozen=True)
class Verdict:
    ok: bool
    line: str
    #: The version differs from the base's, so the wall applies.
    release: bool = False
    #: The head's version, set on a release for the wall.
    version: str = ""


@dataclass(frozen=True)
class Staged:
    """The PR's newest staging record: the commit staged, the candidate tag."""

    sha: str
    tag: str


@dataclass(frozen=True)
class Closure:
    """The node's dependency set in a lockfile, and its workspace crates' dirs."""

    packages: frozenset[tuple[str, str, str, str]]
    dirs: frozenset[str]


def parse_toml(text: str, path: str) -> dict:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        raise Unreadable(f"{path} does not parse: {err}") from err


def package_field(manifest: str | None, path: str, key: str) -> str | None:
    """A manifest's own `package.<key>`, or `None` when it states none."""
    if manifest is None:
        return None
    value = parse_toml(manifest, path).get("package", {}).get(key)
    return value if isinstance(value, str) else None


def crate_version(manifest: str | None) -> str | None:
    return package_field(manifest, CRATE_MANIFEST, "version")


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


def check(
    base: str, head: str, show: Show, own: tuple[str, str] | None = None
) -> Verdict:
    """The tag, staging and bump rules on the change from `base` to `head`.

    `own` is the PR's own change in the merge queue (its fork point and its
    head): a PR that raised the version is a release there even when an
    entry ahead already states the same version, so the bump rule fails it.
    """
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
    prior = crate_version(show(base, CRATE_MANIFEST))
    raised = own is not None and crate_version(
        show(own[1], CRATE_MANIFEST)
    ) != crate_version(show(own[0], CRATE_MANIFEST))
    if prior == version and not raised:
        return Verdict(
            True, f"ok: {version}, ImageTag matches; the version is unchanged"
        )
    release = parse_release(version)
    if release is None:
        return Verdict(
            False,
            f"FAIL: the version changed to {version}, which is not a plain "
            "MAJOR.MINOR.PATCH",
        )
    if prior is None:
        return Verdict(
            True,
            f"ok: release {version}, ImageTag matches; the base {base[:12]} has "
            "no node version of its own",
            release=True,
            version=version,
        )
    prior_release = parse_release(prior)
    if prior_release is not None and release <= prior_release:
        return Verdict(
            False,
            f"FAIL: release {version} is not greater than {prior} at the "
            f"base {base[:12]}",
        )
    compared = (
        f"{version} > {prior}"
        if prior_release is not None
        else f"{version}, the base's {prior} not a plain release to beat"
    )
    return Verdict(
        True,
        f"ok: release {compared} at the base {base[:12]}, ImageTag matches",
        release=True,
        version=version,
    )


def member_dirs(rev: str, show: Show) -> dict[str, str]:
    """Each workspace member's package name, mapped to its directory."""
    root = show(rev, ROOT_MANIFEST)
    if root is None:
        return {}
    members = parse_toml(root, ROOT_MANIFEST).get("workspace", {}).get("members", [])
    out = {}
    for member in members:
        path = f"{member}/Cargo.toml"
        name = package_field(show(rev, path), path, "name")
        if name is not None:
            out[name] = member
    return out


def closure(rev: str, show: Show) -> Closure:
    """The packages reachable from the node crate in `rev`'s lockfile, by
    name, version, source and checksum, and the directories of the workspace
    crates among them (the node's own excepted)."""
    name = package_field(show(rev, CRATE_MANIFEST), CRATE_MANIFEST, "name")
    if name is None:
        raise Unreadable(f"{CRATE_MANIFEST} at {rev[:12]} names no package")
    lock = show(rev, LOCKFILE)
    if lock is None:
        raise Unreadable(f"no {LOCKFILE} at {rev[:12]}")
    by_name: dict[str, list[dict]] = {}
    for package in parse_toml(lock, LOCKFILE).get("package", []):
        deps = package.get("dependencies", []) if isinstance(package, dict) else 0
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            raise Unreadable(f"{LOCKFILE} at {rev[:12]} has a malformed package")
        by_name.setdefault(str(package.get("name", "")), []).append(package)
    roots = [p for p in by_name.get(name, []) if "source" not in p]
    if not roots:
        raise Unreadable(f"{LOCKFILE} at {rev[:12]} does not list {name}")
    seen: dict[tuple[str, str, str, str], dict] = {}
    todo = roots[:]
    while todo:
        package = todo.pop()
        key = (
            str(package.get("name", "")),
            str(package.get("version", "")),
            str(package.get("source", "")),
            str(package.get("checksum", "")),
        )
        if key in seen:
            continue
        seen[key] = package
        for dep in package.get("dependencies", []):
            todo.extend(resolve_dep(dep, by_name, rev))
    local = {key[0] for key in seen if not key[2] and key[0] != name}
    dirs = member_dirs(rev, show) if local else {}
    missing = sorted(local - dirs.keys())
    if missing:
        raise Unreadable(
            f"the node depends on workspace crate {missing[0]}, which no member "
            f"at {rev[:12]} declares"
        )
    return Closure(frozenset(seen), frozenset(dirs[crate] for crate in local))


def resolve_dep(dep: str, by_name: dict[str, list[dict]], rev: str) -> list[dict]:
    """The lockfile packages a `dependencies` entry names: `name`, `name
    version` or `name version (source)`. Every match counts when it is not
    one, which errs toward a change."""
    parts = dep.split(" ", 2)
    found = [
        package
        for package in by_name.get(parts[0], [])
        if (len(parts) < 2 or package.get("version") == parts[1])
        and (len(parts) < 3 or package.get("source") == parts[2].strip("()"))
    ]
    if not found:
        raise Unreadable(f"{LOCKFILE} at {rev[:12]} lists no package for {dep}")
    return found


def workspace_settings(rev: str, show: Show) -> dict | None:
    """The root manifest apart from its `members` list."""
    text = show(rev, ROOT_MANIFEST)
    if text is None:
        return None
    data = parse_toml(text, ROOT_MANIFEST)
    workspace = data.get("workspace")
    if isinstance(workspace, dict):
        data["workspace"] = {k: v for k, v in workspace.items() if k != "members"}
    return data


def input_change(a: str, b: str, show: Show, diff: Diff) -> str | None:
    """The first of the node's inputs whose content differs between `a` and
    `b`, or `None` when none does."""
    left, right = closure(a, show), closure(b, show)
    dirs = sorted({CRATE_DIR} | left.dirs | right.dirs)
    paths = diff(a, b, [*(f"{d}/" for d in dirs), *INPUT_FILES])
    if paths:
        return sorted(paths)[0]
    if workspace_settings(a, show) != workspace_settings(b, show):
        return f"{ROOT_MANIFEST} (outside its members list)"
    changed = sorted(left.packages ^ right.packages)
    if changed:
        package, version, _, _ = changed[0]
        return f"{LOCKFILE} package {package} {version}"
    return None


def wall(
    version: str, pr: int, staged: Staged | None, head: str, show: Show, diff: Diff
) -> Verdict | None:
    """The release wall: a failing verdict, or `None` to pass."""
    if staged is None:
        return Verdict(
            False,
            f"FAIL: release {version}, and PR #{pr} has no staging record; stage "
            "it, or rebase onto main if this PR did not raise the version",
        )
    if not re.fullmatch(re.escape(version) + r"-rc\.[1-9][0-9]*", staged.tag):
        return Verdict(
            False,
            f"FAIL: release {version}, and PR #{pr} was staged as {staged.tag}, "
            f"not {version}-rc.N",
        )
    changed = input_change(staged.sha, head, show, diff)
    if changed is not None:
        return Verdict(
            False,
            f"FAIL: release {version}: {changed} differs between the staged "
            f"{staged.sha[:12]} and the checked {head[:12]}; stage it again",
        )
    return None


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
    number = queue_pr(queue_ref)
    if number is None:
        return Verdict(
            False,
            f"FAIL: staging is held, and the queue branch {queue_ref} names no "
            "PR number to compare with its holder",
        )
    if holder == number:
        return Verdict(
            False,
            f"FAIL: PR #{holder} still holds staging; release it before the "
            "merge queue",
        )
    return None


def queue_pr(queue_ref: str | None) -> int | None:
    match = QUEUE_REF.fullmatch(queue_ref or "")
    return int(match.group(1)) if match else None


def api() -> staging_decide.Api:
    try:
        return staging_decide.Api(
            os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
        )
    except KeyError as err:
        raise Unreadable(f"{err.args[0]} is not set; the API cannot be read") from err


def read_lease(head: str) -> tuple[bool, int | None, bool]:
    """Whether staging is held, the PR its active record names, and whether
    the staging tip is in `head`'s history."""
    try:
        tip, _, held, record = staging_decide.read_lease(api())
    except staging_decide.Unreadable as err:
        raise Unreadable(str(err)) from err
    # A tip absent locally is not in the head's history (exit 128).
    in_head = (
        bool(tip) and git("merge-base", "--is-ancestor", tip, head).returncode == 0
    )
    return held, record.pr if record else None, in_head


#: A full commit id, so a value read off the API never reaches git as an option.
COMMIT_ID = re.compile(r"[0-9a-f]{40}")


def commit_id(sha: str, what: str) -> str:
    if not COMMIT_ID.fullmatch(sha):
        raise Unreadable(f"{what} {sha[:40]!r} is not a commit id")
    return sha


def read_pr_head(pr: int) -> str:
    try:
        head = api().pr(pr).head
    except staging_decide.Unreadable as err:
        raise Unreadable(str(err)) from err
    return commit_id(str(head), f"PR #{pr}'s head")


def find_record(pages: Callable[[int], list | None], pr: int) -> Staged | None:
    """The newest staging record naming `pr`, active or retired, from the
    newest-first `pages`. One that cannot be read is an error."""
    for page in range(1, RECORD_PAGES + 1):
        deployments = pages(page)
        if deployments is None:
            raise Unreadable("the staging records cannot be listed")
        for deployment in deployments:
            try:
                payload = deployment.get("payload") or {}
                if isinstance(payload, str):
                    payload = json.loads(payload or "{}")
                if int(payload.get("pr", 0)) == pr:
                    sha = commit_id(str(deployment["sha"]), "the staged commit")
                    return Staged(sha, str(payload.get("tag", "")))
            except (AttributeError, KeyError, TypeError, ValueError) as err:
                where = (
                    deployment.get("id", "?") if isinstance(deployment, dict) else "?"
                )
                raise Unreadable(f"staging record {where} is malformed") from err
        if len(deployments) < RECORD_PAGE_SIZE:
            return None
    raise Unreadable(
        f"PR #{pr}'s staging record is not among the newest "
        f"{RECORD_PAGES * RECORD_PAGE_SIZE}"
    )


def read_record(pr: int) -> Staged | None:
    client = api()
    query = (
        f"deployments?environment={staging_decide.ENVIRONMENT}"
        f"&task={staging_decide.TASK}&per_page={RECORD_PAGE_SIZE}&page="
    )
    try:
        return find_record(lambda page: client.call("GET", f"{query}{page}"), pr)
    except staging_decide.Unreadable as err:
        raise Unreadable(str(err)) from err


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


def git_diff(a: str, b: str, specs: Sequence[str]) -> list[str]:
    # NUL-separated, so a path is never C-quoted or split on a space.
    diff = git("diff", "--name-only", "-z", "--no-renames", a, b, "--", *specs)
    if diff.returncode != 0:
        raise Unreadable(f"git diff failed: {diff.stderr.strip()}")
    return [path for path in diff.stdout.split("\0") if path]


def ensure_commit(sha: str) -> None:
    """Fetch the staged commit when the checkout lacks it (a PR rebased since
    it was staged); one that cannot be fetched is unreadable."""
    if git("cat-file", "-e", f"{sha}^{{commit}}").returncode == 0:
        return
    git("fetch", "--quiet", "--no-tags", "origin", sha)
    if git("cat-file", "-e", f"{sha}^{{commit}}").returncode != 0:
        raise Unreadable(f"the staged commit {sha[:12]} cannot be fetched")


def resolve(base: str, head: str) -> tuple[str, str]:
    """The merge base and the full head id."""
    head_id = git("rev-parse", "--verify", f"{head}^{{commit}}")
    if head_id.returncode != 0:
        raise Unreadable(f"no commit {head}")
    merge_base = git("merge-base", base, head)
    if merge_base.returncode != 0:
        raise Unreadable(f"no merge base of {base} and {head}")
    return merge_base.stdout.strip(), head_id.stdout.strip()


def printable(line: str) -> str:
    """The line with control characters escaped, so a crafted version in a
    manifest cannot start a new log line the runner reads as a command."""
    return "".join(ch if ch.isprintable() else repr(ch)[1:-1] for ch in line)


def run(args: argparse.Namespace) -> tuple[int, str]:
    base, head = resolve(args.base, args.head)
    if args.inputs_changed:
        changed = input_change(base, head, git_show, git_diff)
        if changed is None:
            return 1, f"no: the node's inputs are unchanged since {base[:12]}"
        return 0, f"yes: {changed} changed since {base[:12]}"
    pr = int(args.pr) if args.pr else queue_pr(args.queue_ref)
    own = None
    if args.queue_ref and pr is not None:
        pr_head = read_pr_head(pr)
        ensure_commit(pr_head)
        own = (resolve(base, pr_head)[0], pr_head)
    verdict = check(base, head, git_show, own)
    if verdict.ok and args.queue_ref:
        verdict = queue_check(args.queue_ref, *read_lease(head)) or verdict
    if verdict.ok and verdict.release:
        if args.offline:
            return 0, f"{verdict.line}; the staging wall is not checked offline"
        if pr is None:
            raise Unreadable("a release needs --pr or a queue branch for the wall")
        staged = read_record(pr)
        if staged is not None:
            ensure_commit(staged.sha)
        failed = wall(verdict.version, pr, staged, head, git_show, git_diff)
        if failed is not None or staged is None:
            return 1, failed.line if failed else "FAIL: no staging record"
        return 0, (
            f"{verdict.line}; staged at {staged.sha[:12]} as {staged.tag}, "
            "with the same inputs"
        )
    return (0 if verdict.ok else 1), verdict.line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True, help="main's tip, or the group's base")
    parser.add_argument(
        "--head", required=True, help="the PR head, or the group's head"
    )
    parser.add_argument("--pr", help="the PR number; in the queue, the branch's")
    parser.add_argument(
        "--queue-ref", help="the merge queue branch, in the merge queue only"
    )
    parser.add_argument(
        "--offline", action="store_true", help="skip the wall (the local run)"
    )
    parser.add_argument(
        "--inputs-changed",
        action="store_true",
        help="only say whether the change touches the node's inputs",
    )
    args = parser.parse_args(argv)
    if args.pr and not args.pr.isdigit():
        parser.error(f"--pr {args.pr} is not a PR number")
    if args.offline and args.queue_ref:
        parser.error("--offline is the local run, which has no queue branch")
    if args.inputs_changed and (args.pr or args.queue_ref or args.offline):
        parser.error("--inputs-changed takes only --base and --head")
    try:
        code, line = run(args)
    except Unreadable as err:
        print(printable(f"ERROR: {err}"))
        return 2
    print(printable(line))
    return code


if __name__ == "__main__":
    sys.exit(main())
