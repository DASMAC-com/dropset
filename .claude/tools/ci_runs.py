#!/usr/bin/env python3
"""Start a PR's one remote CI run, and cancel the runs a push superseded.

Every session commit carries the ``skip-checks: true`` trailer, so a push
starts no ``pull_request`` workflow and the required checks stay pending (a
trigger-level skip blocks the merge; a job-level ``if:`` would report
success). GitHub reads the trailer only after two empty lines, so the
commit paths write it with ``--cleanup=verbatim`` (with one blank line the
push runs every workflow; measured on PR 771). The remote run starts only
when this tool makes the one commit without it::

    python3 .claude/tools/ci_runs.py trigger --pr 771
    python3 .claude/tools/ci_runs.py cancel-stale --pr 771

``trigger`` checks the PR's head branch is the checked-out one, that the
remote tip is an ancestor of ``HEAD`` (never forcing over another session's
push) and that nothing is staged, then probes the signer
(``signing_probe.py``) and refuses with its ``LOCKED`` line when it does not
answer, so the merge gate can hold the run until the operator unlocks rather
than verify a head the re-sign will rewrite. Then it makes one empty signed
commit, :data:`TRIGGER_SUBJECT`, pushes it as a plain fast-forward (a failed
push drops the commit again), and runs ``cancel-stale``, whose failure is
reported on the line and never undoes the trigger.

``cancel-stale`` lists the branch's ``pull_request`` workflow runs, then reads
the PR's head, and cancels every run not yet completed whose head SHA differs
from it. The head is read **after** the runs, so a listed run can never sit
on a head newer than the one it is compared with: a run on the current head
is never cancelled (a cancelled run reads as a failure, and costs a
re-trigger). After a push the caller passes the pushed SHA, since the PR's
head can trail it: the head is re-read until it matches (bounded), and a run
on that SHA is kept either way. ``resign_branch.py resign`` calls it after
its force-push.

``gate`` is ``review-pr``'s merge gate in one call: ``resign_branch.py
resign``, then ``trigger``, then ``wait_for_checks.py --pr`` with its
``--snapshot`` and ``--verdict-out``, folded into one line::

    python3 .claude/tools/ci_runs.py gate --pr 771 --base main \\
      --snapshot <scratchpad>/pre-wait.diff --verdict-out <scratchpad>/ci.json

It exits 0 when the verdict's ``hint.gate`` is ``green``, 1 on any other
verdict (the ``--verdict-out`` file holds it, cleared before the wait so a
stale one is never read; a wait that wrote none says ``no verdict
written``), 2 when the verdict file cannot be cleared or the re-sign or the
trigger refuses (nothing waited on), and 3 when the signer is locked — held,
with no trigger made.

``job`` is the failed-job read, in place of a whole ``gh run view --log``
spilled and grepped::

    python3 .claude/tools/ci_runs.py job 1234567890 [--job tools] [--tail 30]
    python3 .claude/tools/ci_runs.py job --pr 771

It prints each step's name, duration and conclusion for the run's failed jobs
(or the one ``--job`` names), then each failing step's failure lines above
the tail (a failing batch can sit above any tail) and its last ``--tail`` log
lines, cut from the job log by the step's time window and its neighbors'
opening lines — and says so when the step printed nothing, which an empty
fetch never reads as. With no run id it reads the PR's newest
``merge_group`` run (``--event`` picks another), since ``main``'s push runs
skip the job a dequeue is diagnosed from. Exit 0 on a read, 1 on a refusal.

``trigger`` and ``cancel-stale`` print one verdict line starting ``ci-runs |``
and exit 0 on success, 1 on a refusal (a locked signer, another branch, a
failed read or push), 2 on a usage error.

Standard library only; not a Cargo workspace member (``CLAUDE.md`` → "Skill
tooling"). Tests: ``tests/test_ci_runs.py``, via ``make tools-tests``.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

PREFIX = "ci-runs |"
DEFAULT_REPO = "DASMAC-com/dropset"

#: The checks wait ``gate`` blocks on.
WAIT_TOOL = Path(__file__).resolve().parent / "wait_for_checks.py"

#: The trigger commit's subject. It carries no ``skip-checks`` trailer.
TRIGGER_SUBJECT = "ci: Run the remote checks"

#: A run in any other status is finished and has nothing to cancel.
DONE = "completed"

#: How often, and how far apart, a read waits for the PR head to show a push.
HEAD_WAIT_TRIES = 5
HEAD_WAIT_S = 2.0

#: One subprocess call: argv in, ``(returncode, stdout, stderr)`` out.
Runner = Callable[[list[str]], "tuple[int, str, str]"]


class Refused(Exception):
    """A refusal; the message is the verdict line's tail."""


def run(argv: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(
        argv, capture_output=True, text=True, errors="replace", check=False
    )
    return proc.returncode, proc.stdout, proc.stderr


def _ok(runner: Runner, argv: list[str]) -> str:
    code, out, err = runner(argv)
    if code != 0:
        lines = (err or out).strip().splitlines()
        raise Refused(f"`{' '.join(argv[:3])}` failed: {lines[-1] if lines else code}")
    return out


def _json(runner: Runner, argv: list[str]) -> object:
    try:
        return json.loads(_ok(runner, argv))
    except json.JSONDecodeError as exc:
        raise Refused(f"`{' '.join(argv[:3])}` returned no JSON") from exc


def read_pr(runner: Runner, repo: str, pr: int) -> tuple[str, str]:
    """The PR's head branch and head SHA."""
    data = _json(runner, ["gh", "api", f"repos/{repo}/pulls/{pr}"])
    head = data.get("head") if isinstance(data, dict) else None
    if not isinstance(head, dict) or not head.get("ref") or not head.get("sha"):
        raise Refused(f"PR {pr} has no head to read")
    return head["ref"], head["sha"]


def active_runs(runner: Runner, repo: str, branch: str) -> list[dict]:
    """The branch's ``pull_request`` workflow runs not yet completed."""
    data = _json(
        runner,
        [
            "gh",
            "api",
            "-X",
            "GET",
            f"repos/{repo}/actions/runs",
            "-f",
            f"branch={branch}",
            "-f",
            "event=pull_request",
            "-f",
            "per_page=100",
        ],
    )
    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    if not isinstance(runs, list):
        raise Refused("the runs list returned no `workflow_runs`")
    return [r for r in runs if isinstance(r, dict) and r.get("status") != DONE]


def stale(runs: list[dict], kept: set[str]) -> list[dict]:
    """The runs to cancel: every one whose commit is not a ``kept`` SHA."""
    return [r for r in runs if r.get("head_sha") not in kept]


def cancel_stale(
    runner: Runner,
    repo: str,
    pr: int,
    expect: str = "",
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Cancel the PR's active runs on any SHA but its head.

    ``expect`` is a SHA just pushed: the PR's head can trail a push for a
    moment, so the head is re-read until it matches (bounded), and a run on
    ``expect`` is kept even if it never does — a lagging read must not
    cancel the newest run.
    """
    branch, _ = read_pr(runner, repo, pr)
    runs = active_runs(runner, repo, branch)
    # Read after the runs, never before: see the module docstring.
    _, head = read_pr(runner, repo, pr)
    for _ in range(HEAD_WAIT_TRIES if expect else 0):
        if head == expect:
            break
        sleep(HEAD_WAIT_S)
        _, head = read_pr(runner, repo, pr)
    kept = {head, expect} - {""}
    doomed = stale(runs, kept)
    failed = []
    for r in doomed:
        code, _, err = runner(
            ["gh", "api", "-X", "POST", f"repos/{repo}/actions/runs/{r['id']}/cancel"]
        )
        # 409: the run finished between the list and the cancel.
        if code != 0 and "409" not in err:
            failed.append(str(r["id"]))
    line = (
        f"cancelled {len(doomed) - len(failed)} of {len(runs)} active "
        f"run(s), head {head[:12]} kept"
    )
    if expect and expect != head:
        line += f" (and pushed {expect[:12]}; the PR head had not caught up)"
    if failed:
        raise Refused(f"{line}; cancel failed for run(s) {', '.join(failed)}")
    return line


def trigger(
    runner: Runner, repo: str, pr: int, probe: Callable[[], tuple[int, str]]
) -> str:
    branch = _ok(runner, ["git", "symbolic-ref", "--short", "HEAD"]).strip()
    pr_branch, _ = read_pr(runner, repo, pr)
    if pr_branch != branch:
        raise Refused(f"PR {pr} heads `{pr_branch}`, not the checked-out `{branch}`")
    remote = _ok(runner, ["git", "ls-remote", "origin", f"refs/heads/{branch}"])
    remote = remote.split()[0] if remote.strip() else ""
    if not remote:
        raise Refused(f"origin/{branch} does not exist; push the branch first")
    # The push below is a plain fast-forward, so a remote holding commits
    # this checkout lacks refuses it; checking first keeps the commit unmade.
    code, _, _ = runner(["git", "merge-base", "--is-ancestor", remote, "HEAD"])
    if code != 0:
        raise Refused(
            f"origin/{branch} ({remote[:9]}) holds commits this checkout lacks; "
            "pull or rebase first"
        )
    if runner(["git", "diff", "--cached", "--quiet"])[0] != 0:
        raise Refused("the index holds staged changes; the trigger commit is empty")
    code, line = probe()
    if code != 0:
        raise Refused(line)
    _ok(
        runner,
        ["git", "commit", "--allow-empty", "-S", "-q", "-m", TRIGGER_SUBJECT],
    )
    sha = _ok(runner, ["git", "rev-parse", "HEAD"]).strip()
    try:
        _ok(runner, ["git", "push", "-q", "origin", branch])
    except Refused:
        # Drop the unpushed trigger commit so a re-run never stacks a second.
        runner(["git", "reset", "-q", "--soft", "HEAD~1"])
        raise
    try:
        cancelled = cancel_stale(runner, repo, pr, expect=sha)
    except Refused as exc:
        # The run started; a stale run left going only holds a runner.
        cancelled = f"cancel-stale failed: {exc}"
    return f"triggered {sha[:12]} on origin/{branch} | {cancelled}"


def wait_checks(
    repo: str, pr: int, base: str, snapshot: Path, verdict_out: Path
) -> dict:
    """Run ``wait_for_checks.py --pr`` to its verdict and return it parsed.

    A subprocess, not an import: the wait's own ``run`` also records the
    verdict for ``ci_verdicts.py``, and its stdout is the verdict JSON.
    """
    proc = subprocess.run(
        [
            sys.executable,
            str(WAIT_TOOL),
            "--pr",
            str(pr),
            "--repo",
            repo,
            "--snapshot",
            str(snapshot),
            "--base",
            base,
            "--verdict-out",
            str(verdict_out),
        ],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    try:
        verdict = json.loads(proc.stdout)
    except json.JSONDecodeError:
        verdict = None
    if not isinstance(verdict, dict):
        lines = (proc.stderr or proc.stdout).strip().splitlines()
        raise Refused(f"the wait returned no verdict ({lines[-1] if lines else ''})")
    return verdict


def gate(
    runner: Runner,
    repo: str,
    pr: int,
    base: str,
    snapshot: Path,
    verdict_out: Path,
    probe: Callable[[], tuple[int, str]],
    resign: Callable[[str, bool], tuple[int, str]] | None = None,
    wait: Callable[..., dict] = wait_checks,
) -> tuple[int, str]:
    """Re-sign, trigger, wait: ``review-pr``'s merge gate as one call.

    Returns ``(exit, line)``: 0 when the verdict's ``hint.gate`` is
    ``green``, 1 for any other verdict (``verdict_out`` holds it), 2 on a
    re-sign or trigger refusal (nothing waited on), 3 when the signer is
    locked (held: no trigger, so CI never verifies a head a later re-sign
    would rewrite).
    """
    import resign_branch

    resign = resign or resign_branch.resign
    # An earlier gate run's verdict at the same path must never be read as
    # this run's: with it gone, a missing file means the wait gave none.
    # Cleared before anything moves, so a failure here triggers nothing.
    try:
        Path(verdict_out).unlink(missing_ok=True)
    except OSError as exc:
        return 2, f"gate | cannot clear {verdict_out}, nothing moved | {exc}"
    try:
        code, signed = resign(base, True)
    except resign_branch.Refused as exc:
        return 2, f"gate | re-sign refused | {exc}"
    signed = signed.removeprefix(resign_branch.PREFIX).strip()
    if code == 1:
        return 3, f"gate | held, signer locked | {signed}"
    locked: list[str] = []

    def probing() -> tuple[int, str]:
        code, line = probe()
        if code == 1:
            locked.append(line)
        return code, line

    try:
        triggered = trigger(runner, repo, pr, probing)
    except Refused as exc:
        if locked:
            return 3, f"gate | {signed} | held, signer locked | {exc}"
        return 2, f"gate | {signed} | trigger refused | {exc}"
    try:
        verdict = wait(repo, pr, base, snapshot, verdict_out)
    except Refused as exc:
        return 1, f"gate | {signed} | {triggered} | no verdict written | {exc}"
    hint = verdict.get("hint") if isinstance(verdict.get("hint"), dict) else {}
    tone = hint.get("gate", "unverified")
    line = (
        f"gate | {signed} | {triggered} | checks {verdict.get('conclusion')} "
        f"-> {tone}: {hint.get('do', '')} | verdict: {verdict_out}"
    )
    return (0 if tone == "green" else 1), line


#: Lines of a failing step's log ``job`` prints by default.
JOB_TAIL = 30

#: The event ``job`` finds a run by when no run id is given: a failed queue
#: job is the one diagnosed, and a ``push`` run on main skips the job.
JOB_EVENT = "merge_group"

#: A terminal escape sequence (test runners color their output), stripped
#: so a printed tail never carries one into a tool result.
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

#: The line each kind of step's log opens with: a run or action step, a
#: post step, the job's own completion.
STEP_OPENERS = ("##[group]Run ", "Post job cleanup.", "Cleaning up orphan processes")

#: A line naming a failure: a unittest or nextest verdict, a `run_quiet.py`
#: cross, an Actions error annotation.
FAILURE_LINE_RE = re.compile(r"^\s*(FAIL:|ERROR:|FAILED\b|✗|##\[error\])")

#: Failure lines ``job`` lifts from above a step's tail, at most.
JOB_FAILURE_LINES = 10


def _when(stamp: object) -> datetime | None:
    """An API or log timestamp as an aware datetime, else ``None``. Log
    stamps carry seven fractional digits, which ``fromisoformat`` refuses
    before Python 3.11, so the fraction is cut to six."""
    if not isinstance(stamp, str) or not stamp:
        return None
    text = stamp.replace("Z", "+00:00")
    head, dot, rest = text.partition(".")
    if dot:
        digits = rest[: len(rest) - len(rest.lstrip("0123456789"))]
        text = f"{head}.{digits[:6]}{rest[len(digits) :]}"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _duration(start: object, end: object) -> str:
    began, ended = _when(start), _when(end)
    if began is None or ended is None:
        return "-"
    seconds = max(0, int((ended - began).total_seconds()))
    return f"{seconds // 60}m{seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


#: A step name's printed width; an action pinned by SHA runs past 80.
STEP_NAME_WIDTH = 56


def _step_name(step: dict) -> str:
    name = str(step.get("name", ""))
    return name if len(name) <= STEP_NAME_WIDTH else name[: STEP_NAME_WIDTH - 1] + "…"


def queue_run(runner: Runner, repo: str, pr: int, event: str = JOB_EVENT) -> dict:
    """The newest ``event`` run for ``pr``: a queue run's head branch is
    ``gh-readonly-queue/<base>/pr-<n>-<sha>``, any other's the PR's head."""
    branch = None if event == JOB_EVENT else read_pr(runner, repo, pr)[0]
    argv = ["gh", "api", "-X", "GET", f"repos/{repo}/actions/runs",
            "-f", f"event={event}", "-f", "per_page=100"]  # fmt: skip
    if branch:
        argv += ["-f", f"branch={branch}"]
    data = _json(runner, argv)
    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    if not isinstance(runs, list):
        raise Refused("the runs list returned no `workflow_runs`")
    mine = [
        r
        for r in runs
        if isinstance(r, dict)
        and (branch or f"/pr-{pr}-" in str(r.get("head_branch") or ""))
    ]
    if not mine:
        raise Refused(f"no {event} run for PR {pr} in the newest 100")
    return max(mine, key=lambda r: str(r.get("created_at") or ""))


def step_log(log: str, step: dict) -> list[str]:
    """The job-log lines inside ``step``'s time window, stamps stripped.

    A job log is one stream of ``<timestamp> <text>`` lines; a step's own
    lines are the ones stamped between its start and its end (the API's
    stamps are whole seconds, so the end is widened by one). A step with no times
    yields nothing.
    """
    began, ended = _when(step.get("started_at")), _when(step.get("completed_at"))
    if began is None or ended is None:
        return []
    ended += timedelta(seconds=1)
    lines: list[str] = []
    opened = False
    for raw in log.splitlines():
        # A job log opens with a byte-order mark.
        stamp, _, text = raw.lstrip("\N{BYTE ORDER MARK}").partition(" ")
        when = _when(stamp)
        if when is None or not began <= when < ended:
            continue
        text = ANSI_RE.sub("", text)
        # Whole-second stamps let neighbors share the window's first and
        # last seconds: the first opener starts this step (dropping the
        # previous step's tail), the next one ends it.
        if text.startswith(STEP_OPENERS):
            if opened:
                break
            opened, lines = True, []
        lines.append(text)
    return lines


def job_summary(
    runner: Runner,
    repo: str,
    run_id: str | None,
    pr: int | None,
    job: str | None,
    tail: int = JOB_TAIL,
    event: str = JOB_EVENT,
) -> str:
    """``job``: each step's name, duration and conclusion for the run's failed
    jobs (or the ``job`` whose name contains the given text), then each
    failing step's last ``tail`` log lines. With no ``run_id``, the newest
    ``event`` run for ``pr``."""
    if run_id is None:
        if pr is None:
            raise Refused("pass a run id, or --pr to find its newest queue run")
        found = queue_run(runner, repo, pr, event)
        run_id = str(found.get("id"))
    data = _json(
        runner,
        ["gh", "api", f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100"],
    )
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list) or not jobs:
        raise Refused(f"run {run_id} listed no jobs")
    if job is not None:
        chosen = [j for j in jobs if job.lower() in str(j.get("name", "")).lower()]
        if not chosen:
            names = ", ".join(str(j.get("name")) for j in jobs)
            raise Refused(f"no job matching {job!r} in run {run_id} ({names})")
    else:
        chosen = [j for j in jobs if j.get("conclusion") == "failure"] or jobs
    out = [
        f"{PREFIX} job | run {run_id} | {len(jobs)} job(s), "
        f"{sum(j.get('conclusion') == 'failure' for j in jobs)} failed | "
        f"showing {len(chosen)}"
    ]
    for j in chosen:
        steps = [s for s in j.get("steps") or [] if isinstance(s, dict)]
        out.append(
            f"== {j.get('name')} | {j.get('conclusion') or j.get('status')} | "
            f"{_duration(j.get('started_at'), j.get('completed_at'))}"
        )
        names = {id(s): _step_name(s) for s in steps}
        width = max((len(n) for n in names.values()), default=0)
        for s in steps:
            out.append(
                f"  {s.get('number', '?'):>2} {names[id(s)]:<{width}}  "
                f"{_duration(s.get('started_at'), s.get('completed_at')):>7}  "
                f"{s.get('conclusion') or s.get('status')}"
            )
        failing = [s for s in steps if s.get("conclusion") == "failure"]
        if not failing:
            continue
        # `gh api` refuses a body with terminal escapes unless allowed; the
        # tail strips them itself (`step_log`).
        code, log, err = runner(
            ["gh", "api", "--allow-escape-sequences",
             f"repos/{repo}/actions/jobs/{j.get('id')}/logs"]
        )  # fmt: skip
        if code != 0 or not log.strip():
            # Empty stdout is a failed fetch, never an empty step: a scan that
            # read it as "nothing printed" once inspected zero logs.
            why = (err or log).strip()[-160:] or "empty stdout"
            out.append(f"  (log read failed: {why}; no step is known empty)")
            continue
        for s in failing:
            lines = step_log(log, s)
            if not lines:
                out.append(
                    f"-- step {s.get('number')} {s.get('name')!r} printed nothing "
                    "in the job log"
                )
                continue
            shown = lines[-tail:]
            # A failing batch can sit above any tail (the last suite passing),
            # so the failure lines above it are lifted out first.
            above = [line for line in lines[: len(lines) - len(shown)]
                     if FAILURE_LINE_RE.search(line)]  # fmt: skip
            if above:
                out.append(
                    f"-- step {s.get('number')} {s.get('name')!r}, "
                    f"{min(len(above), JOB_FAILURE_LINES)} of {len(above)} "
                    "failure line(s) above the tail"
                )
                out.extend(f"   {line}" for line in above[:JOB_FAILURE_LINES])
            out.append(
                f"-- step {s.get('number')} {s.get('name')!r}, last {len(shown)} "
                f"of {len(lines)} line(s)"
            )
            out.extend(f"   {line}" for line in shown)
    return "\n".join(out)


def _probe() -> tuple[int, str]:
    from signing_probe import probe

    return probe()


def main(argv: list[str] | None = None, runner: Runner = run, probe=_probe) -> int:
    parser = argparse.ArgumentParser(
        prog="ci_runs.py", description=__doc__.splitlines()[0]
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("trigger", "cancel-stale", "gate"):
        p = sub.add_parser(name)
        p.add_argument("--pr", type=int, required=True, help="the PR number")
        p.add_argument("--repo", default=DEFAULT_REPO)
        if name == "gate":
            p.add_argument("--base", default="main", help="the PR's base branch")
            p.add_argument("--snapshot", type=Path, required=True)
            p.add_argument("--verdict-out", type=Path, required=True)
    p = sub.add_parser("job", help="a run's step timings and failing-step tail")
    p.add_argument("run_id", nargs="?", help="the workflow run id")
    p.add_argument("--pr", type=int, help="with no run id: the PR's newest run")
    p.add_argument("--job", help="the job whose name contains this text")
    p.add_argument("--tail", type=int, default=JOB_TAIL, help="log lines per step")
    p.add_argument(
        "--event",
        default=JOB_EVENT,
        help=f"with --pr: the run event to find (default {JOB_EVENT})",
    )
    p.add_argument("--repo", default=DEFAULT_REPO)
    args = parser.parse_args(argv)
    if args.cmd == "job":
        try:
            text = job_summary(
                runner, args.repo, args.run_id, args.pr, args.job,
                max(1, args.tail), args.event,
            )  # fmt: skip
        except Refused as exc:
            print(f"{PREFIX} job | refused | {exc}", file=sys.stderr)
            return 1
        print(text)
        return 0
    try:
        if args.cmd == "gate":
            code, line = gate(
                runner,
                args.repo,
                args.pr,
                args.base,
                args.snapshot,
                args.verdict_out,
                probe,
            )
        elif args.cmd == "trigger":
            code, line = 0, trigger(runner, args.repo, args.pr, probe)
        else:
            code, line = 0, cancel_stale(runner, args.repo, args.pr)
    except Refused as exc:
        code, line = 1, f"refused | {exc}"
    print(f"{PREFIX} {line}", file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
