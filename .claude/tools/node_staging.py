#!/usr/bin/env python3
"""Ask for, or give back, the node's staging environment for this branch's PR.

The one door through which a session changes the `staging` label
(docs/conventions/node-staging.md); the pointer-branch guard
(`.claude/hooks/no_pointer_branch_access.py`) refuses every other road.

    python3 .claude/tools/node_staging.py request [--pr N]
    python3 .claude/tools/node_staging.py withdraw [--pr N]

`request` adds the label, `withdraw` removes it. Both act only on the PR
whose head is the current branch: a `--pr` naming another branch's PR is
refused, and so is a branch with no open PR. A label already in the asked-for
state is a no-op that says so. The tool changes the label and nothing else —
committing the candidate tag, agreeing the turn with the scheduler and
emptying the tag at release are the session's steps, in the doc's order.

Exit status: 0 done or already so; 1 refused; 2 a git or gh failure.
"""

import argparse
import json
import subprocess
import sys

LABEL = "staging"


class Refused(Exception):
    """A request this tool will not carry out (exit 1)."""


class Failed(Exception):
    """A git or gh call that did not succeed (exit 2)."""


def _run(argv):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True)
    except OSError as exc:
        # A missing binary is a failure (exit 2), never a refusal.
        raise Failed("%s did not run: %s" % (argv[0], exc))
    return proc.returncode, proc.stdout, proc.stderr


def current_branch(run):
    code, out, err = run(["git", "rev-parse", "--abbrev-ref", "HEAD"])
    if code != 0:
        raise Failed("git rev-parse failed: %s" % err.strip())
    branch = out.strip()
    if not branch or branch == "HEAD":
        raise Refused("not on a branch (detached HEAD)")
    return branch


def find_pr(run, branch, number=None):
    """The open PR for `branch` as a dict; `number`, when given, must be it."""
    argv = ["gh", "pr", "view", str(number) if number else branch, "--json",
            "number,headRefName,state,labels"]  # fmt: skip
    code, out, err = run(argv)
    if code != 0:
        if (
            "no pull requests found" in err.lower()
            or "could not resolve to a pullrequest" in err.lower()
        ):
            raise Refused("no PR for %s" % (("#%s" % number) if number else branch))
        raise Failed("gh pr view failed: %s" % err.strip())
    try:
        pr = json.loads(out)
    except ValueError:
        raise Failed("gh pr view printed no JSON")
    if pr.get("headRefName") != branch:
        raise Refused(
            "PR #%s is for branch %s, not the current branch %s"
            % (pr.get("number"), pr.get("headRefName"), branch)
        )
    if pr.get("state") != "OPEN":
        raise Refused("PR #%s is %s, not open" % (pr.get("number"), pr.get("state")))
    return pr


def apply(run, command, number=None):
    """Carry out `command` ('request' or 'withdraw'); return the report line."""
    branch = current_branch(run)
    pr = find_pr(run, branch, number)
    labels = {label.get("name") for label in pr.get("labels") or []}
    want = command == "request"
    n = pr["number"]
    if (LABEL in labels) == want:
        state = "already has" if want else "already lacks"
        return "PR #%s %s the %s label: nothing to do" % (n, state, LABEL)
    flag = "--add-label" if want else "--remove-label"
    code, _, err = run(["gh", "pr", "edit", str(n), flag, LABEL])
    if code != 0:
        raise Failed("gh pr edit failed: %s" % err.strip())
    verb = "requested" if want else "withdrawn"
    return "PR #%s: staging %s (%s label %s)" % (
        n, verb, LABEL, "added" if want else "removed"
    )  # fmt: skip


def main(argv=None, run=_run):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("request", "withdraw"))
    parser.add_argument("--pr", type=int, help="must be the current branch's PR")
    args = parser.parse_args(argv)
    try:
        print(apply(run, args.command, args.pr))
        return 0
    except Refused as exc:
        print("REFUSED: %s" % exc, file=sys.stderr)
        return 1
    except Failed as exc:
        print("FAILED: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
