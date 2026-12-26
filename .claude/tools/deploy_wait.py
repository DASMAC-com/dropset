#!/usr/bin/env python3
"""Trigger a Git sync deploy and wait for it to land, one line per phase.

A deploy check through CloudFormation Git sync was a three-call loop run by
hand: dispatch the workflow that moves the watched branch, watch its run, then
poll the stack's resource sync status until it settles. One session ran it
five times (31 sync polls, 9 run watches). This is that loop as one call.

Subcommands:

* ``run --workflow FILE --field k=v ... --stack NAME`` — dispatch the workflow
  on ``--ref`` (default ``main``), find the run the dispatch started, wait for
  it to complete, resolve the watched branch's tip (``--branch``, else the
  ``branch`` field) and refuse one the run did not move (or, for a sha
  ``commit`` field, one not at that commit), then poll the stack's sync until
  its latest sync targets that commit and is terminal. ``--expect-sha`` names
  the commit outright, skipping the lookup and both tip checks.
* ``sync --stack NAME --expect-sha SHA`` — the last phase alone, for a branch
  moved some other way.

Output is one line per phase (``TRIGGERED``, ``RUN``, ``TARGET``, ``SYNC``);
polls print nothing. Exit 0 when the sync succeeded, 1 when the run or the
sync failed or the tip was refused, 2 on a timeout, 3 when a command the tool
drives failed.

The AWS calls take ``--profile`` (default ``aws.profile`` in the dev config,
``dev_config.py``; an unreadable file is exit 3 before any call) and
``--region``; ``--admin`` selects ``aws.admin_profile`` for a deploy that
creates IAM (refused when unset, ``--profile`` still wins). A session cannot
log itself in, so an expired SSO session fails the first sync read with exit 3
rather than polling a credential error.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Callable

import dev_config

REPO = "DASMAC-com/dropset"

EXIT_OK, EXIT_FAILED, EXIT_TIMEOUT, EXIT_ERROR = 0, 1, 2, 3

#: Runs listed per read, before and after the dispatch. The dispatch's run is
#: the one id absent from the snapshot taken before it.
RUN_LIST_LIMIT = 20

#: The shortest commit prefix accepted as the sync's target: an empty or
#: one-character prefix would match the previous deploy's sync.
MIN_SHA_PREFIX = 7

#: Re-reads of an unchanged branch tip before the run is called a no-op, one
#: poll interval apart, for a commits read that lags the run's push.
TIP_REREADS = 2

#: `ResourceSyncAttempt.Status` values a sync stops at.
SYNC_TERMINAL = ("SUCCEEDED", "FAILED")

Runner = Callable[[list[str]], "tuple[int, str, str]"]


class WaitError(Exception):
    """A command the tool drives failed; ``code`` is the exit to return."""

    def __init__(self, message: str, code: int = EXIT_ERROR) -> None:
        super().__init__(message)
        self.code = code


def _run_command(argv: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout, proc.stderr


def _last_line(text: str) -> str:
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    return lines[-1] if lines else "(no output)"


def _parse_json(out: str, what: str):
    """``out`` as JSON, or a :class:`WaitError` (exit 3) naming ``what`` —
    never a traceback, whose exit 1 would read as a failed deploy."""
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        raise WaitError(f"{what} printed non-JSON: {_last_line(out)}") from None


def _is_sha_prefix(text: str) -> bool:
    return len(text) >= MIN_SHA_PREFIX and all(c in "0123456789abcdef" for c in text)


def _elapsed(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m{secs:02d}s" if minutes else f"{secs}s"


@dataclass
class Waiter:
    """The three phases, with the shell, the clock and the sleep injectable."""

    runner: Runner = _run_command
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    emit: Callable[[str], None] = print
    interval: float = 15.0
    timeout: float = 1800.0

    def _call(self, argv: list[str], what: str) -> str:
        code, out, err = self.runner(argv)
        if code != 0:
            raise WaitError(f"{what} failed (exit {code}): {_last_line(err or out)}")
        return out

    def _deadline_passed(self, started: float) -> bool:
        return self.clock() - started >= self.timeout

    # --- phase 1: dispatch -------------------------------------------------

    def _run_ids(self, workflow: str) -> list[int]:
        out = self._call(
            [
                "gh", "run", "list", "--repo", REPO, "--workflow", workflow,
                "--event", "workflow_dispatch", "--limit", str(RUN_LIST_LIMIT),
                "--json", "databaseId",
            ],
            "gh run list",
        )  # fmt: skip
        runs = _parse_json(out or "[]", "gh run list")
        try:
            return [int(run["databaseId"]) for run in runs]
        except (KeyError, TypeError, ValueError):
            raise WaitError(f"gh run list returned no run ids: {out[:80]}") from None

    def dispatch(self, workflow: str, ref: str, fields: list[str]) -> int:
        """Dispatch ``workflow`` and return the id of the run it started.

        The run is the one id absent from a listing taken just before the
        dispatch, so a run another session dispatched earlier is never taken
        for this one (a time window would admit it). A dispatch racing ours
        after the snapshot is still possible; the tip check in `main` then
        refuses a branch the run did not move.
        """
        before = set(self._run_ids(workflow))
        argv = ["gh", "workflow", "run", workflow, "--repo", REPO, "--ref", ref]
        # `--raw-field`, not `--field`: the typed form reads an `@path` value
        # from disk, which no workflow input here means.
        for pair in fields:
            argv += ["--raw-field", pair]
        self._call(argv, "gh workflow run")
        shown = ", ".join(fields) or "no inputs"
        self.emit(f"TRIGGERED {workflow} on {ref} ({shown})")
        started = self.clock()
        while True:
            fresh = [rid for rid in self._run_ids(workflow) if rid not in before]
            if fresh:
                # Run ids ascend, so the lowest new one is the earliest.
                return min(fresh)
            if self._deadline_passed(started):
                raise WaitError(
                    f"RUN none: no {workflow} run appeared after the dispatch",
                    EXIT_TIMEOUT,
                )
            self.sleep(self.interval)

    # --- phase 2: the run --------------------------------------------------

    def wait_run(self, run_id: int) -> None:
        """Wait for the run to complete; raise unless it concluded success."""
        started = self.clock()
        while True:
            out = self._call(
                [
                    "gh", "run", "view", str(run_id), "--repo", REPO,
                    "--json", "status,conclusion,url",
                ],
                "gh run view",
            )  # fmt: skip
            run = _parse_json(out, "gh run view")
            if run.get("status") == "completed":
                conclusion = run.get("conclusion") or "unknown"
                took = _elapsed(self.clock() - started)
                line = f"RUN {run_id} {conclusion} ({took}) {run.get('url', '')}"
                if conclusion != "success":
                    raise WaitError(line.rstrip(), EXIT_FAILED)
                self.emit(line.rstrip())
                return
            if self._deadline_passed(started):
                raise WaitError(
                    f"RUN {run_id} still {run.get('status')} at the timeout",
                    EXIT_TIMEOUT,
                )
            self.sleep(self.interval)

    def branch_tip(self, branch: str) -> str:
        out = self._call(
            ["gh", "api", f"repos/{REPO}/commits/{branch}", "--jq", ".sha"],
            "gh api commits",
        )
        sha = out.strip()
        if not sha:
            raise WaitError(f"gh api commits returned no sha for {branch}")
        return sha

    def moved_tip(self, branch: str, before: str, commit: str | None) -> str:
        """The branch's tip after the run, refused unless the run moved it.

        A run can conclude success without moving the branch (already at the
        commit, a lagging read), and then the latest sync is the previous
        deploy's: polling it would report that old result as this one. So an
        unchanged tip fails here, as does a tip that is not the ``commit``
        input when that input is a sha (a revision name is not compared).
        An unchanged tip is re-read ``TIP_REREADS`` times first, so a commits
        read lagging the push does not fail a deploy that moved.
        """
        sha = self.branch_tip(branch)
        for _ in range(TIP_REREADS):
            if sha != before:
                break
            self.sleep(self.interval)
            sha = self.branch_tip(branch)
        if sha == before:
            raise WaitError(
                f"TARGET {branch} still at {sha[:12]}: the run did not move it, "
                "so no new sync will start",
                EXIT_FAILED,
            )
        if (
            commit
            and _is_sha_prefix(commit.lower())
            and not sha.startswith(commit.lower())
        ):
            raise WaitError(
                f"TARGET {branch} at {sha[:12]}, not at commit {commit[:12]}",
                EXIT_FAILED,
            )
        self.emit(f"TARGET {branch} at {sha[:12]}")
        return sha

    # --- phase 3: the sync -------------------------------------------------

    def wait_sync(
        self, stack: str, sha: str, profile: str | None, region: str | None
    ) -> None:
        """Poll the stack's sync until its latest sync targets ``sha`` and is
        terminal; raise unless it succeeded.

        A latest sync at another commit is the previous deploy, so it is
        polled past rather than read as this one's result, whatever its status.
        """
        argv = [
            "aws", "codeconnections", "get-resource-sync-status",
            "--resource-name", stack, "--sync-type", "CFN_STACK_SYNC",
            "--output", "json",
        ]  # fmt: skip
        if profile:
            argv += ["--profile", profile]
        if region:
            argv += ["--region", region]
        started = self.clock()
        seen = "no sync yet"
        while True:
            code, out, err = self.runner(argv)
            if code != 0 and "Throttling" not in err:
                raise WaitError(
                    f"get-resource-sync-status failed (exit {code}): "
                    f"{_last_line(err or out)}"
                )
            # An empty reply with exit 0 is what the CLI prints for a resource
            # with no sync on record (measured against the live probe), so it
            # reads as "no sync yet"; anything else unparsable is an error.
            try:
                reply = json.loads(out) if code == 0 and out.strip() else {}
            except json.JSONDecodeError:
                raise WaitError(
                    f"get-resource-sync-status printed non-JSON: {_last_line(out)}"
                ) from None
            latest = reply.get("LatestSync") or {}
            target = (latest.get("TargetRevision") or {}).get("Sha") or ""
            status = latest.get("Status") or "UNKNOWN"
            if target:
                seen = f"{status} at {target[:12]}"
            if target and target.startswith(sha) and status in SYNC_TERMINAL:
                took = _elapsed(self.clock() - started)
                line = f"SYNC {stack} {status} at {target[:12]} ({took})"
                if status != "SUCCEEDED":
                    events = latest.get("Events") or []
                    detail = events[-1].get("Event", "") if events else ""
                    raise WaitError(f"{line}: {detail}".rstrip(": "), EXIT_FAILED)
                self.emit(line)
                return
            if self._deadline_passed(started):
                raise WaitError(
                    f"SYNC {stack} timeout: no terminal sync at {sha[:12]} "
                    f"(latest {seen}; did the move change a watched file?)",
                    EXIT_TIMEOUT,
                )
            self.sleep(self.interval)


def default_profile() -> str | None:
    """``aws.profile`` from the dev config, ``None`` when unset (the CLI's
    own resolution). An unreadable file refuses before any call, never a
    call under the default identity in place of the configured one."""
    try:
        profile = str(dev_config.get("aws.profile") or "").strip()
    except dev_config.DevConfigError as err:
        raise WaitError(f"{err}; pass --profile") from None
    return profile or None


def admin_profile() -> str:
    """``aws.admin_profile`` from the dev config, for a deploy that creates
    IAM; refuses naming the key when it is unset."""
    try:
        profile = str(dev_config.get("aws.admin_profile") or "").strip()
    except dev_config.DevConfigError as err:
        raise WaitError(f"{err}; pass --profile") from None
    if not profile:
        raise WaitError("--admin needs aws.admin_profile set in the dev config")
    return profile


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--stack", required=True, help="the Git-synced stack")
        p.add_argument("--profile", help="default: aws.profile in the dev config")
        p.add_argument(
            "--admin",
            action="store_true",
            help="a deploy that creates IAM: aws.admin_profile in place of "
                 "aws.profile (--profile still wins)",
        )  # fmt: skip
        p.add_argument("--region")
        p.add_argument("--interval", type=float, default=15.0)
        p.add_argument("--timeout", type=float, default=1800.0, help="per phase")

    run = sub.add_parser("run", help="dispatch, wait for the run, wait for sync")
    run.add_argument("--workflow", required=True)
    run.add_argument("--ref", default="main")
    run.add_argument("--field", action="append", default=[], metavar="K=V")
    run.add_argument("--branch", help="watched branch (default: branch field)")
    run.add_argument("--expect-sha", help="skip the branch-tip lookup")
    common(run)

    sync = sub.add_parser("sync", help="wait for the sync alone")
    sync.add_argument("--expect-sha", required=True)
    common(sync)
    return parser


def main(argv: list[str] | None = None, waiter: Waiter | None = None) -> int:
    args = _parser().parse_args(argv)
    waiter = waiter or Waiter()
    waiter.interval, waiter.timeout = args.interval, args.timeout
    try:
        if args.profile is not None:
            profile = args.profile
        else:
            profile = admin_profile() if args.admin else default_profile()
        expect = (args.expect_sha or "").lower()
        if args.expect_sha is not None and not _is_sha_prefix(expect):
            raise WaitError(
                f"--expect-sha needs at least {MIN_SHA_PREFIX} hex characters, "
                f"got {args.expect_sha!r}"
            )
        if args.command == "run":
            for pair in args.field:
                if "=" not in pair:
                    raise WaitError(f"--field needs k=v, got {pair!r}")
            fields = dict(pair.split("=", 1) for pair in args.field)
            branch = args.branch or fields.get("branch")
            if not (expect or branch):
                raise WaitError("name the watched branch: --branch or a branch field")
            # Read before the dispatch, so `moved_tip` can refuse a run that
            # left the branch where it was.
            before = None if expect else waiter.branch_tip(branch)
            run_id = waiter.dispatch(args.workflow, args.ref, args.field)
            waiter.wait_run(run_id)
            sha = expect or waiter.moved_tip(branch, before, fields.get("commit"))
        else:
            sha = expect
        waiter.wait_sync(args.stack, sha, profile, args.region)
    except WaitError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
