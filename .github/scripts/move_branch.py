#!/usr/bin/env python3
"""Move a branch that CloudFormation Git sync watches to a named commit.

This is the core of the `point` job in `.github/workflows/node-image.yml`,
which moves `prod`. It is kept as a tested script rather than inline shell,
and needs nothing beyond stdlib and `git`. The ordinary workflow token,
persisted by `actions/checkout`, authenticates the push.

    move_branch.py --branch prod --commit <rev> --allowed prod \
        [--reachable-from refs/remotes/origin/main] [--force true] \
        [--lease <sha>] [--summary <path>]

The rules:

- `main` is always refused, and so is any branch not on `--allowed`. The
  allow-list is held in the workflow, never taken from an input.
- `--commit` takes any revision and is resolved to a full commit id before
  anything else happens. With `--reachable-from`, a commit that ref cannot
  reach is refused.
- The remote tip is read once, at the start, and every push carries a lease
  against it. A branch that does not exist yet is created under a lease that
  it is still absent. `--lease` names the tip the caller read earlier (empty:
  absent). A forced move is refused if the branch has moved off it since; a
  plain one only if it moved other than forward (a rollback in between).
- A move to the branch's current tip is refused: there is nothing to move.
- A plain move is a fast-forward push. Without `--force true`, a move that
  is not a fast-forward is refused (a commit the branch is already past is
  refused as such).
- A forced move is pushed with `--force-with-lease` against the tip read at
  the start. If anything moved the branch since then, the push is refused and
  the run fails cleanly.

A Markdown report (old tip, new tip, whether the move was forced, the
outcome) goes to `--summary`, which the workflow points at
`$GITHUB_STEP_SUMMARY`, and to stdout. The exit code is 0 on a move and 1 on
any refusal.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

PROTECTED = frozenset({"main"})

#: What `move` calls to run git: `Git` in the workflow, a wrapper in tests.
GitRunner = Callable[..., subprocess.CompletedProcess]


class Refused(Exception):
    """Any reason no move was made: a rule, an unreadable remote, a rejection.

    `state` holds the tips read before the refusal, for the report.
    """

    def __init__(self, message: str):
        super().__init__(message)
        self.state: dict[str, str | None] = {}


@dataclass
class Result:
    branch: str
    old: str | None
    new: str
    forced: bool
    outcome: str


class Git:
    """Runs `git` in one checkout."""

    def __init__(self, cwd: Path | str | None = None):
        self.cwd = cwd

    def __call__(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args],
            cwd=self.cwd,
            capture_output=True,
            text=True,
            check=False,
        )


def check_branch(branch: str, allowed: set[str]) -> None:
    if branch in PROTECTED:
        raise Refused(f"`{branch}` is never moved here")
    if branch not in allowed:
        names = ", ".join(f"`{name}`" for name in sorted(allowed)) or "none"
        raise Refused(f"`{branch}` is not on the allow-list ({names})")


def resolve(git: GitRunner, commit: str) -> str:
    proc = git(
        "rev-parse", "--verify", "--quiet", "--end-of-options", f"{commit}^{{commit}}"
    )
    if proc.returncode != 0:
        raise Refused(f"`{commit}` does not name a commit in this checkout")
    return proc.stdout.strip()


def remote_tip(git: GitRunner, remote: str, branch: str) -> str | None:
    proc = git("ls-remote", "--heads", remote, f"refs/heads/{branch}")
    if proc.returncode != 0:
        raise Refused(f"cannot read `{branch}` on {remote}: {proc.stderr.strip()}")
    for line in proc.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if ref == f"refs/heads/{branch}":
            return sha
    return None


def is_ancestor(git: GitRunner, remote: str, branch: str, old: str, new: str) -> bool:
    # The old tip is absent locally when the branch moved after the checkout
    # fetched, so fetch it before asking. A failed fetch leaves it absent, and
    # merge-base then exits 128, which refuses below.
    if git("cat-file", "-e", f"{old}^{{commit}}").returncode != 0:
        git("fetch", "--no-tags", "--quiet", remote, f"refs/heads/{branch}")
    proc = git("merge-base", "--is-ancestor", old, new)
    if proc.returncode not in (0, 1):
        raise Refused(f"cannot compare {old} with {new}: {proc.stderr.strip()}")
    return proc.returncode == 0


def reachable(git: GitRunner, commit: str, ref: str) -> bool:
    """Whether `ref` reaches `commit`; refused if git cannot tell."""
    proc = git("merge-base", "--is-ancestor", commit, ref)
    if proc.returncode not in (0, 1):
        raise Refused(f"cannot compare {commit} with `{ref}`: {proc.stderr.strip()}")
    return proc.returncode == 0


def push(git: GitRunner, remote: str, branch: str, new: str, lease: str) -> None:
    """Push `new` to the branch, only while the remote holds `lease`.

    An empty `lease` means the branch must not exist.
    """
    proc = git(
        "push",
        "--porcelain",
        f"--force-with-lease=refs/heads/{branch}:{lease}",
        remote,
        f"{new}:refs/heads/{branch}",
    )
    if proc.returncode != 0:
        detail = (proc.stderr.strip() or proc.stdout.strip()).splitlines()
        raise Refused(f"the push to `{branch}` was rejected: {' / '.join(detail[-3:])}")


def move(
    git: GitRunner,
    branch: str,
    commit: str,
    *,
    allowed: set[str],
    force: bool = False,
    lease: str | None = None,
    reachable_from: str | None = None,
    remote: str = "origin",
) -> Result:
    state: dict[str, str | None] = {}
    try:
        check_branch(branch, allowed)
        new = state["new"] = resolve(git, commit)
        if reachable_from and not reachable(git, new, reachable_from):
            raise Refused(f"{new} is not reachable from `{reachable_from}`")
        old = state["old"] = remote_tip(git, remote, branch)
        if lease is not None and (old or "") != lease:
            # A plain move tolerates a branch that only moved forward since
            # (another run's approved merge); a forced one never does.
            forward = (
                not force
                and bool(lease and old)
                and is_ancestor(git, remote, branch, lease, old)
            )
            if not forward:
                was = lease or "absent"
                raise Refused(f"`{branch}` moved since the run read it (it was {was})")
        if old is None:
            push(git, remote, branch, new, lease="")
            return Result(branch, None, new, False, "created")
        if old == new:
            raise Refused(f"`{branch}` is already at {new}")
        if is_ancestor(git, remote, branch, old, new):
            # The ancestry check makes this a fast-forward; the lease keeps
            # the reported old tip exact if the branch moved meanwhile.
            push(git, remote, branch, new, lease=old)
            return Result(branch, old, new, False, "fast-forwarded")
        if not force and is_ancestor(git, remote, branch, new, old):
            raise Refused(f"`{branch}` at {old} is already past {new}")
        if not force:
            raise Refused(
                f"`{branch}` at {old} is not an ancestor of {new}; "
                "a non-fast-forward move needs the force input"
            )
        push(git, remote, branch, new, lease=old)
        return Result(branch, old, new, True, "force-moved")
    except Refused as err:
        err.state = state
        raise


def report(branch: str, state: dict, forced: str, outcome: str, moved: bool) -> str:
    """The run summary. `state` maps `old` / `new` to a tip, absent if unread."""
    if "old" not in state:
        old = "(not read)"
    elif state["old"]:
        old = f"`{state['old']}`"
    else:
        old = "(none: the branch did not exist)"
    new = f"`{state['new']}`" if moved else "(unchanged)"
    return "\n".join(
        [
            f"## Branch move: `{branch}`",
            "",
            "| | |",
            "| --- | --- |",
            f"| Old tip | {old} |",
            f"| New tip | {new} |",
            f"| Forced | {forced} |",
            f"| Outcome | {outcome} |",
            "",
        ]
    )


def parse_allowed(raw: str) -> set[str]:
    return {name for name in raw.replace(",", " ").split() if name}


def main(argv: list[str] | None = None, git: GitRunner | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--branch", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument(
        "--allowed",
        required=True,
        help="space- or comma-separated branch names that may be moved",
    )
    parser.add_argument("--force", choices=("true", "false"), default="false")
    parser.add_argument(
        "--lease",
        help="the tip the caller read earlier (empty: absent); refused if moved",
    )
    parser.add_argument(
        "--reachable-from",
        help="a ref that must reach the commit, such as refs/remotes/origin/main",
    )
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--summary", type=Path)
    args = parser.parse_args(argv)
    git = git or Git()
    force = args.force == "true"
    try:
        result = move(
            git,
            args.branch,
            args.commit,
            allowed=parse_allowed(args.allowed),
            force=force,
            lease=args.lease,
            reachable_from=args.reachable_from,
            remote=args.remote,
        )
        state = {"old": result.old, "new": result.new}
        moved = result.old != result.new
        forced = "yes" if result.forced else "no"
        text = report(result.branch, state, forced, result.outcome, moved)
        status = 0
    except Refused as err:
        forced = "requested; no move was made" if force else "no"
        text = report(args.branch, err.state, forced, f"refused: {err}", moved=False)
        status = 1
    print(text)
    if args.summary is not None:
        with args.summary.open("a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return status


if __name__ == "__main__":
    sys.exit(main())
