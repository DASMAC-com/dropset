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

``gate`` is ``review-pr``'s merge gate in one call: with ``--body-file``, the
PR body's attribution scan, revert rehearsal and write (:func:`body_checks`,
the body edited before the capture below); the reviewed-fingerprint
capture (``review_diff.py --gate-only``) and, with ``--mergeable-out``, the
mergeability read (``wait_for_checks.py --mergeable``), either refusing with
nothing moved unless green (:func:`entry_checks`); then ``resign_branch.py
resign``, ``trigger``, the local gate (``verify_head.py --full``) and
``wait_for_checks.py --pr`` with its ``--snapshot`` and ``--verdict-out``,
folded into one line that opens with the full fingerprint::

    python3 .claude/tools/ci_runs.py gate --pr 771 --base main --ready \\
      --body-file <scratch>/body.md --mergeable-out <scratch>/mergeable.json \\
      --snapshot <scratch>/pre-wait.diff --verdict-out <scratch>/ci.json

A fleet wind-down's terminal session adds ``--terminal``: the ``fresh:``
segment then reads a stale base that interacts but leaves the PR
conflict-free as ``terminal: enqueue`` (the merge queue is the freshness
check) rather than ``NOT ready``. Without it, a busy base (fingerprint still
the entry capture's, no overlap or a prose-only one) reads ``busy base:
enqueue`` the same way (:func:`freshness`).

The line ends with the wait verdict's decisive fields (:func:`decisive`: the
counts, the failing checks and each failed step's ``next_command``) and, on a
green, a ``fresh:`` segment from a post-wait ``review_diff.py --gate-only``
re-check (:func:`freshness`: base freshness, the fingerprint against the
entry capture's), so neither a read of the verdict file nor a re-diff
follows the gate. The final line also lands in ``<verdict-out>.line`` (with the
exit code), which ``review_summary.py --ci`` heads its summary with.

**The order is read at each gate** from ``gate.start_together`` (the dev
config, so a change needs no relaunch). ``true`` or unset: re-sign,
trigger, then the local gate races the remote run on the trigger commit
(``--remote-started``). ``false``: the local gate first, then re-sign,
trigger, wait. A locked signer takes the ``false`` order for that gate
whatever the flag says: the local gate runs, and the trigger holds. An
unreadable dev config refuses the gate before anything moves. **Any
required red ends it on both sides**: a local red, or a remote red the race
read, cancels every
unfinished run on the trigger commit (:func:`cancel_head`, every workflow,
the failed job's own run included); a failed cancel is reported on the line,
never a refusal. A local green waits for the remote, as before; a remote
that settles every raced check first ends the race with nothing more run
locally. A red the ruleset does not require never ends it: the race reads
only the CI-mirror manifest's contexts, the required set, and the wait
leaves a non-required red out of its conclusion, so the gate stays green
and its line names the check (``red, non-required: <name>``).

**A busy GitHub falls back to local first.** Under the together order, with
``gate.max_queued_remote_runs`` above 0, the gate reads how many of
the repository's workflow runs have been queued :data:`QUEUED_MIN_AGE_S` or
more (one ``gh api`` read, :func:`queued_runs`); at or above the threshold
this one gate takes the local-first order. The choice is made once, before
anything moves; a failed read counts as zero queued. The threshold picks an
order and never holds a gate. Each gate that ran anything appends one
``gate`` record to ``ci_verdicts.py``'s log (:func:`record_gate`): the order
and whether it fell back, the queued count, wall and local time, the remote
run's facts (:func:`remote_facts`) and the race's sides, which
``gate_tuning.py`` turns into the digest's tuning block.

``--ready`` marks the draft ready (``gh pr ready``) after the trigger lands
and the local gate is green, before the wait, the flip ``review-pr`` used to
make over the MCP a turn earlier, so it can no longer run ahead of the gate.
Beside the flip the gate writes the branch's issue In Review (the session's
terminal state, named on its line) and, at entry, In Progress when the issue
reads In Review; both are best-effort and never change the exit.

It exits 0 when the verdict's ``hint.gate`` is ``green``, 1 on any other
verdict (the ``--verdict-out`` file holds it, cleared before the wait so a
stale one is never read; a wait that wrote none says ``no verdict
written``), 2 when an entry check refuses, the verdict file cannot be
cleared, a knob is refused, the re-sign or the trigger refuses, or the
trigger commit never registered a check (nothing waited on), 3 when the
signer is locked — held, with no
trigger made — and 4 when the local gate ended anything but ``GREEN``,
or ``GREEN`` for a head other than the branch's (the line carries its
verdict; nothing waited on).

``job`` is the failed-job read, in place of a whole ``gh run view --log``
spilled and grepped::

    python3 .claude/tools/ci_runs.py job 1234567890 [--job tools] [--tail 30]
    python3 .claude/tools/ci_runs.py job --pr 771

It prints each step's name, duration and conclusion for the run's failed jobs
(or the one ``--job`` names), then each failing step's failure lines above
the tail (a failing batch can sit above any tail) and its last ``--tail`` log
lines, cut from the job log by the step's time window and its neighbors'
opening lines — and says so when the step printed nothing, which an empty
fetch never reads as. With nothing failed and no ``--job`` it prints one
line a job. With no run id it reads every ``merge_group`` run on the PR's
newest queue commit, one per workflow (``--event`` picks another event),
since ``main``'s push runs skip the job a dequeue is diagnosed from. Exit 0
on a read, 1 on a refusal.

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
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import ci_verdicts
import dev_config
import machine_load

PREFIX = "ci-runs |"
DEFAULT_REPO = "DASMAC-com/dropset"

#: The checks wait ``gate`` blocks on.
WAIT_TOOL = Path(__file__).resolve().parent / "wait_for_checks.py"

#: The local gate ``gate`` runs.
LOCAL_TOOL = Path(__file__).resolve().parent / "verify_head.py"

#: The gate-only capture ``gate`` takes before anything moves.
REVIEW_TOOL = Path(__file__).resolve().parent / "review_diff.py"

#: The two checks a PR body passes before ``--body-file`` writes it: the
#: attribution scan and the node-migration revert rehearsal's line.
SCAN_TOOL = Path(__file__).resolve().parent.parent / "hooks" / "no_ai_attribution.py"
REHEARSE_TOOL = Path(__file__).resolve().parent / "rehearse_revert_check.py"

#: The dev config knob choosing the gate's order, and the queued-run
#: fallback's bound.
START_KEY = "gate.start_together"
QUEUED_KEY = "gate.max_queued_remote_runs"

#: A run queued at least this long counts toward the fallback, so a
#: neighbor's just-created runs are not read as a busy GitHub.
QUEUED_MIN_AGE_S = 30

#: The job steps a cold remote run is read from: a toolchain install this
#: long or longer missed its cache, and a Rust cache restore this short
#: restored nothing. A composite or ``uses:`` step's API name is ``Run``
#: plus its path, so the names match by substring.
TOOLCHAIN_STEP, COLD_TOOLCHAIN_S = "install-toolchain", 120
CACHE_STEP, COLD_CACHE_S = "rust-cache", 5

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


def start_together() -> bool:
    """``gate.start_together``: ``True`` (the default) for re-sign, trigger,
    race; ``False`` for the local gate first. The reader refuses a value
    that is not a toggle, and an unreadable dev config is refused here."""
    try:
        return bool(dev_config.get("gate.start_together"))
    except dev_config.DevConfigError as err:
        raise Refused(f"{START_KEY} unreadable ({err})") from None


def max_queued_remote_runs() -> int:
    """``gate.max_queued_remote_runs``: a whole number, default 12, ``0``
    meaning never fall back. Anything else is refused by name."""
    try:
        raw = dev_config.get("gate.max_queued_remote_runs")
    except dev_config.DevConfigError as err:
        raise Refused(f"{QUEUED_KEY} unreadable ({err})") from None
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    raise Refused(f"{QUEUED_KEY}={raw!r} is refused: set a whole number")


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


def cancel_head(runner: Runner, repo: str, pr: int, sha: str) -> str:
    """Cancel every unfinished ``pull_request`` run on ``sha``, every
    workflow's: the gate's answer to a red on either side. The one cancel
    that touches the head; :func:`cancel_stale` never does.

    Never raises: a failed list or cancel leaves the run to finish, bounded
    by the next push's stale cancel and the per-PR concurrency group, and
    the returned line says so."""
    try:
        branch, _ = read_pr(runner, repo, pr)
        runs = [
            r for r in active_runs(runner, repo, branch) if r.get("head_sha") == sha
        ]
    except Refused as exc:
        return f"head cancel failed ({exc}); the runs finish"
    failed = []
    for r in runs:
        code, _, err = runner(
            ["gh", "api", "-X", "POST", f"repos/{repo}/actions/runs/{r['id']}/cancel"]
        )
        if code != 0 and "409" not in err:
            failed.append(str(r["id"]))
    line = f"cancelled {len(runs) - len(failed)} head run(s) on {sha[:12]}"
    if failed:
        line += f"; head cancel failed for run(s) {', '.join(failed)}, they finish"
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


def run_local(repo: str, pr: int, remote_started: bool) -> tuple[int, str]:
    """Run the local gate (``verify_head.py --full``) to its verdict line.

    ``remote_started`` passes ``--remote-started``: the head is the trigger
    commit, so a head that registers no check is refused, and the slot wait
    ends when the remote settles first. Returns the exit code and the one
    ``verify-head:`` verdict line (stderr's last line when it printed none).
    """
    argv = [sys.executable, str(LOCAL_TOOL), "--full", "--pr", str(pr), "--repo", repo]
    if remote_started:
        argv.append("--remote-started")
    proc = subprocess.run(
        argv, capture_output=True, text=True, errors="replace", check=False
    )
    verdicts = [
        line for line in proc.stdout.splitlines() if line.startswith("verify-head: ")
    ]
    if verdicts:
        return proc.returncode, verdicts[-1]
    lines = (proc.stderr or proc.stdout).strip().splitlines()
    return (
        proc.returncode or 1,
        f"verify-head: no verdict ({lines[-1] if lines else ''})",
    )


#: The local verdict a head that never registered a check ends on.
NO_CHECKS = "NO-CHECKS"


def outcome(verdict: str) -> str:
    """A ``verify-head:`` line's outcome word (``GREEN``, ``RED``, …)."""
    words = verdict.split()
    return words[1] if len(words) > 1 else ""


def uncovered_head(runner: Runner, verdict: str, triggered: str = "") -> str:
    """Why a local ``GREEN`` does not cover the branch head, or ``""``.

    The verdict's ``sha=`` must name HEAD as read now, after the verdict, and
    the ``triggered`` head when the run is already started. The local side can
    end on CI alone while it waits for a slot, reading no HEAD of its own.
    """
    words = (w for w in verdict.split() if w.startswith("sha="))
    sha = next(words, "").removeprefix("sha=")
    try:
        now = _ok(runner, ["git", "rev-parse", "HEAD"]).strip()
    except Refused as exc:
        return f"cannot read HEAD after the verdict: {exc}"
    for head in (triggered, now):
        if head and not (sha and head.startswith(sha)):
            return f"GREEN is for {sha or 'no sha'}, not head {head[:12]}"
    return ""


def wait_checks(
    repo: str, pr: int, base: str, snapshot: Path, verdict_out: Path
) -> dict:
    """Run ``wait_for_checks.py --pr`` to its verdict and return it parsed.

    A subprocess, not an import: the wait's own ``run`` also records the
    verdict for ``ci_verdicts.py``, and its stdout is the verdict JSON.
    """
    argv = ["--pr", str(pr), "--repo", repo, "--snapshot", str(snapshot)]
    argv += ["--base", base, "--verdict-out", str(verdict_out)]
    return tool_json(WAIT_TOOL, argv, "the wait")


def tool_json(tool: Path, argv: list[str], what: str) -> dict:
    """Run a sibling tool whose stdout is one JSON object, on any exit; a
    reply with none is refused, naming the tool's last stderr line."""
    proc = subprocess.run(
        [sys.executable, str(tool), *argv],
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
        raise Refused(f"{what} returned no verdict ({lines[-1] if lines else ''})")
    return verdict


def gate_line_path(verdict_out: Path) -> Path:
    """Where ``gate`` leaves its final line, beside its verdict file."""
    return Path(f"{verdict_out}.line")


def body_checks(runner: Runner, repo: str, pr: int, body_file: Path) -> str:
    """The PR-body steps ``review-pr`` ran as three turns before the gate:
    the attribution ``--scan`` of ``body_file``, the revert rehearsal's
    check of it, then ``gh pr edit --body-file``. Each refuses before the
    next runs, so a body that fails either check is never written and
    nothing after it moves. Returns the segment naming the rehearsal's
    verdict word (a ``skipped`` one still needs the body to say it merges
    under the skip, which this cannot judge)."""

    def last(out: str, err: str) -> str:
        lines = (err or out).strip().splitlines()
        return lines[-1] if lines else "no output"

    code, out, err = runner([sys.executable, str(SCAN_TOOL), "--scan", str(body_file)])
    if code != 0:
        raise Refused(
            f"body scan exit {code} (1 is attribution found): {last(out, err)}"
        )
    code, out, err = runner(
        [sys.executable, str(REHEARSE_TOOL), "--body", str(body_file)]
    )
    if code != 0:
        raise Refused(f"revert rehearsal exit {code}: {last(out, err)}")
    parts = out.split("|")
    word = parts[1].strip() if len(parts) > 1 else "?"
    _ok(
        runner,
        ["gh", "pr", "edit", str(pr), "--repo", repo, "--body-file", str(body_file)],
    )
    return f"body scanned, rehearsal {word}, written"


def entry_checks(
    repo: str,
    pr: int,
    base: str,
    mergeable_out: Path | None,
    seen: dict | None = None,
) -> str:
    """The reads ``review-pr`` made as turns of their own before the gate.

    The ``review_diff.py --base <base> --gate-only`` capture whose fingerprint
    the enqueue compares, refused unless ``ready``; then, with
    ``mergeable_out``, ``wait_for_checks.py --mergeable`` writing its verdict
    there for ``review_summary.py``, refused unless ``hint.gate`` is
    ``green``. Returns the line segment naming the full fingerprint and head,
    which also lands in ``seen["fingerprint"]`` for :func:`freshness`.

    A read whose PR head is not the local HEAD is refused first, whatever it
    says: it describes a head the gate would not run (a resolved rebase not
    yet pushed reads ``dirty``), so the refusal names the push, not the hint.
    """
    captured = tool_json(REVIEW_TOOL, ["--base", base, "--gate-only"], "the capture")
    if not captured.get("ready"):
        blockers = captured.get("blockers") or ["not ready"]
        raise Refused(f"capture not ready: {blockers[0]}")
    if seen is not None:
        seen["fingerprint"] = captured.get("fingerprint")
    local = captured.get("head") or ""
    head = local[:12]
    line = f"reviewed fingerprint {captured.get('fingerprint')} at {head}"
    if mergeable_out is None:
        return line
    argv = ["--mergeable", str(pr), "--repo", repo, "--verdict-out", str(mergeable_out)]
    verdict = tool_json(WAIT_TOOL, argv, "the mergeable read")
    remote = verdict.get("head") or ""
    if local and remote and remote != local:
        raise Refused(
            f"local HEAD {head} is not the PR head {remote[:12]}: push it, or "
            f"pull the PR head when it is ahead (step 12), then re-run; the "
            f"mergeable read "
            f"({verdict.get('conclusion')}) describes the PR head"
        )
    hint = verdict.get("hint") if isinstance(verdict.get("hint"), dict) else {}
    if hint.get("gate") != "green":
        raise Refused(
            f"mergeable {verdict.get('conclusion')} -> "
            f"{hint.get('gate', 'unverified')}: {hint.get('do', '')}"
        )
    return f"{line} | mergeable"


def queued_runs(runner: Runner, repo: str, now: datetime | None = None) -> int | None:
    """How many of ``repo``'s workflow runs have waited for a runner
    :data:`QUEUED_MIN_AGE_S` or more, from one ``gh api`` read; ``None``
    when the read failed, which the gate counts as zero. A run reads as
    queued only until its first job starts."""
    try:
        data = _json(
            runner,
            ["gh", "api", "-X", "GET", f"repos/{repo}/actions/runs",
             "-f", "status=queued", "-f", "per_page=100"],
        )  # fmt: skip
    except Refused:
        return None
    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    if not isinstance(runs, list):
        return None
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(seconds=QUEUED_MIN_AGE_S)
    return sum(
        1
        for r in runs
        if isinstance(r, dict)
        and (made := _when(r.get("created_at"))) is not None
        and made <= cutoff
    )


def _seconds(start: object, end: object) -> float | None:
    began, ended = _when(start), _when(end)
    return (
        None
        if began is None or ended is None
        else max(0.0, (ended - began).total_seconds())
    )


def _cold(job: dict) -> bool:
    """A job whose toolchain install ran long or whose Rust cache restore
    restored nothing (see :data:`TOOLCHAIN_STEP`)."""
    for step in job.get("steps") or []:
        if not isinstance(step, dict) or step.get("conclusion") in ("skipped", None):
            continue
        name = str(step.get("name", ""))
        took = _seconds(step.get("started_at"), step.get("completed_at"))
        if took is None or name.startswith("Post "):
            continue
        if TOOLCHAIN_STEP in name and took >= COLD_TOOLCHAIN_S:
            return True
        if CACHE_STEP in name and took < COLD_CACHE_S:
            return True
    return False


def remote_facts(
    runner: Runner, repo: str, sha: str, now: datetime | None = None
) -> dict:
    """The gate record's remote facts for the ``pull_request`` runs on
    ``sha``: ``runner_wait_s``, the median of start minus creation over the
    jobs a runner picked up; ``runner_min``, the runner-minutes those jobs
    spent (a running one counted to ``now``); ``remote_s``, first creation to
    last completion over the jobs completed, with ``pending_jobs`` naming
    how many were not (a check the wait does not block on can still run);
    ``cold`` (:func:`_cold`). A queued job already carries a ``started_at``
    but no ``runner_name``, so only a named runner counts as picked up; a
    job cancelled before pickup is in no wait, which biases a wait read
    right after a head cancel low. A failed read is ``{}``, never a raise:
    the record is best-effort."""
    try:
        data = _json(
            runner,
            ["gh", "api", "-X", "GET", f"repos/{repo}/actions/runs",
             "-f", f"head_sha={sha}", "-f", "event=pull_request",
             "-f", "per_page=100"],
        )  # fmt: skip
        runs = [r for r in data.get("workflow_runs") or [] if isinstance(r, dict)]
        jobs: list[dict] = []
        for r in runs:
            page = _json(
                runner,
                ["gh", "api", "-X", "GET",
                 f"repos/{repo}/actions/runs/{r['id']}/jobs", "-f", "per_page=100"],
            )  # fmt: skip
            jobs += [j for j in page.get("jobs") or [] if isinstance(j, dict)]
    except (Refused, AttributeError, KeyError, TypeError):
        return {}
    ran = [j for j in jobs if j.get("conclusion") != "skipped"]
    if not ran:
        return {}
    now = now or datetime.now(timezone.utc)
    picked = [j for j in ran if j.get("runner_name")]
    waits = [
        w for j in picked
        if (w := _seconds(j.get("created_at"), j.get("started_at"))) is not None
    ]  # fmt: skip
    spent = sum(
        _seconds(j.get("started_at"), j.get("completed_at") or now.isoformat()) or 0.0
        for j in picked
    )
    made = [t for j in ran if (t := _when(j.get("created_at")))]
    ended = [t for j in ran if (t := _when(j.get("completed_at")))]
    facts: dict = {
        "runner_min": round(spent / 60, 1),
        "cold": any(map(_cold, ran)),
        "pending_jobs": len(ran) - len(ended),
    }
    if waits:
        facts["runner_wait_s"] = round(statistics.median(waits))
    if made and ended:
        facts["remote_s"] = round((max(ended) - min(made)).total_seconds())
    return facts


#: A gate record's ``outcome``: green, a red the local side found, a red the
#: remote found (raced, or the wait's), and anything else that ended it.
GREEN, RED_LOCAL, RED_REMOTE, OTHER = "green", "red-local", "red-remote", "other"


def _red_side(verdict: str) -> str:
    """Which side a ``verify-head: RED`` line's red is on."""
    return RED_LOCAL if "=local:red[" in verdict else RED_REMOTE


def record_gate(facts: dict, since: str, state_dir: Path | None = None) -> None:
    """Append ``facts`` as a ``gate`` record keyed by ``HEAD``'s tree, with
    the ``sides`` and ``slot_abandoned`` of the latest race record on that
    tree stamped at or after ``since``, the gate's start (which side settled
    each check, and whether the local side never ran because the remote
    settled while it waited for a slot)."""
    tree = ci_verdicts.head_tree()
    race = ci_verdicts.latest_race(tree, since, state_dir) if tree else None
    record = {"tool": ci_verdicts.GATE, **facts}
    if race:
        record["sides"] = race.get("sides") or {}
        record["slot_abandoned"] = bool(race.get("slot_abandoned"))
        # The local run's wait and cores; a race with none leaves them out.
        record.update({k: race[k] for k in ci_verdicts.MEASURE_KEYS if k in race})
    ci_verdicts.append(record, tree, state_dir)


TERMINAL = "In Review"
WORKING = "In Progress"


class IssueMark:
    """The branch's Linear issue as the gate marks it: In Review at the local
    green (terminal), In Progress at an entry that finds it In Review.

    Every method is best-effort: it returns a note for the gate's line and
    never raises, so a Linear outage never changes the gate's exit.
    ``reader`` and ``writer`` default to the live Linear calls.
    """

    def __init__(
        self,
        issue: str,
        reader: Callable[[str], str | None] | None = None,
        writer: Callable[[str, str], None] | None = None,
    ) -> None:
        self.issue = issue
        self.reader = reader or self._read
        self.writer = writer or self._write

    @staticmethod
    def _read(issue: str) -> str | None:
        import board_batch
        import linear_issue

        return linear_issue.issue_state(
            board_batch.env_var("DROPSET_LINEAR_API_KEY"), issue
        )

    @staticmethod
    def _write(issue: str, state: str) -> None:
        import close_session

        close_session.write_state(issue, state, False)

    def leave(self) -> str:
        """At entry: In Progress when the issue reads In Review, so a later
        commit racing the gate again is not shown as terminal."""
        try:
            if self.reader(self.issue) != TERMINAL:
                return ""
            self.writer(self.issue, WORKING)
        except Exception as exc:  # noqa: BLE001 — a mark never changes the gate
            return f"left terminal: not written ({exc})"
        return f"left terminal: {WORKING}"

    def terminal(self) -> str:
        """After the local green and the ready flip: write In Review."""
        try:
            self.writer(self.issue, TERMINAL)
        except Exception as exc:  # noqa: BLE001 — a mark never changes the gate
            return f"terminal: {TERMINAL} not written ({exc})"
        return f"terminal: {TERMINAL}"


def branch_mark(runner: Runner) -> IssueMark | None:
    """The mark for the checked-out ``eng-###`` branch, or ``None``."""
    import close_session

    try:
        branch = _ok(runner, ["git", "rev-parse", "--abbrev-ref", "HEAD"]).strip()
    except Refused:
        return None
    m = close_session.ISSUE_BRANCH_RE.match(branch)
    return IssueMark(f"ENG-{int(m.group(1))}") if m else None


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
    ready: bool = False,
    local: Callable[[str, int, bool], tuple[int, str]] = run_local,
    record: Callable[[dict, str], None] = record_gate,
    clock: Callable[[], float] = time.monotonic,
    entry_check: Callable[[], str] | None = None,
    recheck: Callable[[], str] | None = None,
    mark: IssueMark | None = None,
) -> tuple[int, str]:
    """``review-pr``'s merge gate as one call, in the order
    ``gate.start_together`` names (read from the dev config here, every
    call): re-sign, trigger, then the local gate racing the remote run; or,
    under ``false``, a busy GitHub (:func:`queued_runs` at or above
    ``gate.max_queued_remote_runs``) or a locked signer, the local gate
    first.

    A gate that ran the local side or triggered ends by calling ``record``
    with its facts (``order``, ``fallback``, ``flag``, ``threshold``,
    ``queued``, ``outcome``, ``wall_s``, ``local_s``, the remote facts once
    triggered, ``cancelled_runner_min`` for a run a local red cancelled)
    and the gate's start stamp; a refusal before anything ran records
    nothing.

    Returns ``(exit, line)``: 0 when the verdict's ``hint.gate`` is
    ``green``, 1 for any other verdict (``verdict_out`` holds it), 2 on a
    refused knob, a re-sign or trigger refusal, or a trigger commit that
    registered no check (nothing waited on), 3 when the signer is locked
    (held: no trigger, so CI never verifies a head a later re-sign would
    rewrite), 4 when the local gate ended anything but ``GREEN``, or ``GREEN``
    for a ``sha=`` that is not the head (:func:`uncovered_head`). A line
    after the wait carries ``| red, non-required: <names>`` before its
    verdict path when the verdict's ``nonrequired_failing`` holds any;
    they never change the exit.

    ``ready`` marks the draft ready for review (``gh pr ready``) once the
    trigger has landed and the local gate is green, so the flip can never
    precede them, and a refusal or a red before it leaves the PR a draft.
    No workflow
    listens on ``ready_for_review``, so the flip starts no second run. A
    failed flip is exit 2 with the run started and nothing waited on.

    ``entry_check`` (:func:`entry_checks` from the CLI) runs first; its refusal is
    exit 2 with nothing moved and nothing recorded, and its segment (the
    reviewed fingerprint, the mergeable read) leads every later line.

    ``mark`` (:func:`branch_mark` from the CLI) keeps the branch's issue in
    step with the session's terminal state: at entry an In Review issue is
    written In Progress; with ``ready``, after the flip, In Review is written
    and the line names it (``terminal: In Review``). A failed Linear write is
    a note on the line and never changes the exit; a red before the flip
    writes nothing.

    After the wait the line carries the verdict's decisive fields
    (:func:`decisive`), so no read of ``verdict_out`` follows it; on a green,
    ``recheck`` (:func:`freshness` from the CLI) adds the freshness
    re-check's segment, which never changes the exit.
    """
    pre = ""
    if entry_check is not None:
        try:
            pre = entry_check()
        except Refused as exc:
            return 2, f"gate | {exc}, nothing moved"
    if mark is not None and ready and (left := mark.leave()):
        pre = f"{pre} | {left}" if pre else left
    since = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    began = clock()
    facts: dict = {}
    code, line = _gate(
        runner, repo, pr, base, snapshot, verdict_out, probe, resign, wait,
        ready, local, facts, clock, recheck, mark,
    )  # fmt: skip
    if pre:
        line = line.replace("gate | ", f"gate | {pre} | ", 1)
    if "outcome" in facts:
        facts["wall_s"] = round(clock() - began)
        try:
            record({"pr": pr, **facts}, since)
        except Exception as exc:  # noqa: BLE001 — a record never changes a verdict
            print(f"gate: could not record the gate: {exc}", file=sys.stderr)
    return code, line


def _gate(
    runner: Runner,
    repo: str,
    pr: int,
    base: str,
    snapshot: Path,
    verdict_out: Path,
    probe: Callable[[], tuple[int, str]],
    resign: Callable[[str, bool], tuple[int, str]] | None,
    wait: Callable[..., dict],
    ready: bool,
    local: Callable[[str, int, bool], tuple[int, str]],
    facts: dict,
    clock: Callable[[], float],
    recheck: Callable[[], str] | None = None,
    mark: IssueMark | None = None,
) -> tuple[int, str]:
    """:func:`gate`'s body; it fills ``facts`` as the gate moves."""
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
        together = start_together()
        threshold = max_queued_remote_runs()
    except Refused as exc:
        return 2, f"gate | {exc}, nothing moved"
    # Chosen once, before anything moves; a failed read counts as zero.
    queued = queued_runs(runner, repo) if together and threshold else None
    fallback = (queued or 0) >= threshold > 0
    facts.update(
        flag=int(together), threshold=threshold, queued=queued, fallback=fallback
    )
    facts.update(machine_load.load_sample())
    together = together and not fallback
    facts["order"] = "together" if together else "local-first"
    ran: list[str] = []  # the local verdict, once the local gate has run

    def local_first(why: str) -> tuple[int, str] | None:
        """Run the local gate before any trigger; a non-green ends the gate."""
        facts["order"] = "local-first"
        began = clock()
        code, verdict = local(repo, pr, False)
        facts["local_s"] = round(clock() - began)
        ran.append(f"{why} | {verdict}")
        if code != 0 or outcome(verdict) != "GREEN":
            word = outcome(verdict)
            facts["outcome"] = _red_side(verdict) if word == "RED" else OTHER
            return 4, f"gate | {ran[-1]} | nothing triggered"
        facts["outcome"] = OTHER  # until the gate settles
        if why_not := uncovered_head(runner, verdict):
            return 4, f"gate | {ran[-1]} | {why_not}, refused | nothing triggered"
        return None

    if not together:
        why = f"{queued} queued >= {threshold}, local first" if fallback else ""
        if stop := local_first(why or "local first"):
            return stop

    def held(line: str) -> tuple[int, str]:
        # A locked signer never holds local work: the local gate runs now,
        # and only the trigger waits for the unlock.
        if not ran and (stop := local_first("signer locked, local first")):
            return stop[0], f"{stop[1]}, held | {line}"
        return 3, f"gate | {ran[-1]} | held, signer locked | {line}"

    try:
        code, signed = resign(base, True)
    except resign_branch.Refused as exc:
        return 2, f"gate | re-sign refused | {exc}"
    signed = signed.removeprefix(resign_branch.PREFIX).strip()
    if code == 1:
        return held(signed)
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
            return held(f"{signed} | {exc}")
        return 2, f"gate | {signed} | trigger refused | {exc}"
    head = ""

    def remote(cancelled_on_local_red: bool = False) -> None:
        """Fold the head's remote run into ``facts``, best-effort."""
        if not head:
            return
        found = remote_facts(runner, repo, head)
        if cancelled_on_local_red and "runner_min" in found:
            found["cancelled_runner_min"] = found["runner_min"]
        facts.update(found)

    if together:
        try:
            head = _ok(runner, ["git", "rev-parse", "HEAD"]).strip()
        except Refused as exc:
            facts["outcome"] = OTHER  # triggered, so recorded
            return 2, f"gate | {signed} | {triggered} | cannot read HEAD | {exc}"
        began = clock()
        code, verdict = local(repo, pr, True)
        facts["local_s"] = round(clock() - began)
        facts["outcome"] = OTHER
        raced = f"gate | {signed} | {triggered} | raced | {verdict}"
        word = outcome(verdict)
        if word == NO_CHECKS:
            # A run queued with no check run yet is stopped too.
            cancelled = cancel_head(runner, repo, pr, head)
            return 2, f"{raced} | registered no check, refused | {cancelled}"
        if word == "RED":
            # Either side's red stops the other: the local side is already
            # down, so every unfinished run on the head goes too.
            cancelled = cancel_head(runner, repo, pr, head)
            facts["outcome"] = _red_side(verdict)
            remote(facts["outcome"] == RED_LOCAL)
            return 4, f"{raced} | {cancelled}"
        if code != 0 or word != "GREEN":
            return 4, f"{raced} | nothing cancelled"
        if why_not := uncovered_head(runner, verdict, head):
            return 4, f"{raced} | {why_not}, refused | nothing cancelled"
        triggered += f" | raced | {verdict}"
    else:
        try:
            head = _ok(runner, ["git", "rev-parse", "HEAD"]).strip()
        except Refused:
            head = ""  # the record goes without the remote facts
        triggered += f" | {ran[-1]}"
    if ready:
        # After the local gate's green, so a red leaves the PR a draft.
        try:
            _ok(runner, ["gh", "pr", "ready", str(pr), "--repo", repo])
        except Refused as exc:
            return 2, f"gate | {signed} | {triggered} | ready flip failed | {exc}"
        triggered += " | marked ready"
        if mark is not None:
            triggered += f" | {mark.terminal()}"
    try:
        verdict = wait(repo, pr, base, snapshot, verdict_out)
    except Refused as exc:
        return 1, f"gate | {signed} | {triggered} | no verdict written | {exc}"
    hint = verdict.get("hint") if isinstance(verdict.get("hint"), dict) else {}
    tone = hint.get("gate", "unverified")
    if tone == "green":
        facts["outcome"] = GREEN
    elif verdict.get("conclusion") == "fail":
        facts["outcome"] = RED_REMOTE
    remote()
    # Named on the line, never gating: the wait read them outside the
    # ruleset's required set.
    nonrequired = verdict.get("nonrequired_failing") or []
    named = f" | red, non-required: {', '.join(nonrequired)}" if nonrequired else ""
    held = verdict.get("nonrequired_pending") or []
    if held:
        named += f" | pending, non-required: {', '.join(held)}"
    line = (
        f"gate | {signed} | {triggered} | checks {verdict.get('conclusion')} "
        f"-> {tone}: {hint.get('do', '')}{named}{decisive(verdict)} "
        f"| verdict: {verdict_out}"
    )
    if tone == "green" and recheck is not None:
        try:
            line += f" | {recheck()}"
        except Exception as exc:  # noqa: BLE001 — a re-check never moves the exit
            line += f" | fresh: unread, {exc}"
    return (0 if tone == "green" else 1), line


#: Failed steps :func:`decisive` names, each with its ``next_command``.
FAILED_STEPS_SHOWN = 3


def decisive(verdict: dict) -> str:
    """The wait verdict's fields a caller used to read from the file with
    ``read_result.py`` straight after the gate: the counts, the failing
    checks, each failed step's ``next_command`` (capped), any required
    context that never registered and a ``conflicting`` verdict's
    ``base_gained_total``. Empty fields add nothing; the external links and
    the commit list stay in the file."""
    out = ""
    counts = verdict.get("counts")
    if isinstance(counts, dict) and counts:
        out += " | " + ", ".join(f"{k} {v}" for k, v in counts.items())
    failing = [f.get("name", "?") for f in verdict.get("failing") or []]
    if failing:
        out += f" | failing: {', '.join(failing)}"
    steps = verdict.get("failed_steps") or []
    for step in steps[:FAILED_STEPS_SHOWN]:
        then = step.get("next_command") or "no command, read the job"
        out += f" | {step.get('check')} / {step.get('step')}: {then}"
    if len(steps) > FAILED_STEPS_SHOWN:
        out += f" | {len(steps) - FAILED_STEPS_SHOWN} more failed step(s) in the file"
    unregistered = verdict.get("unregistered_required") or []
    if unregistered:
        out += f" | never registered: {', '.join(unregistered)}"
    if verdict.get("base_gained_total"):
        out += f" | base gained {verdict['base_gained_total']} commit(s)"
    return out


#: The phrase ``review_diff.py`` puts in the blocker for a stale base whose
#: delta interacts with the branch; a terminal read drops exactly that one.
INTERACTING_BASE_BLOCKER = "interact with this branch"


def freshness(base: str, reviewed: str | None, terminal: bool = False) -> str:
    """The ``review_diff.py --gate-only`` re-check step 20 made as a turn of
    its own after a green gate, as one segment: base freshness (a stale
    base's behind count, ``may_enqueue_unverified`` and the triage's other
    re-runs), whether the fingerprint is still ``reviewed`` (the entry
    capture's; with none, the fingerprint itself) and any blocker. A failed
    read says so; it never moves the gate's exit. ``commit_push.py --fresh``
    ends its line with it too.

    ``terminal`` is the fleet wind-down's terminal session: the merge queue
    is its freshness check, so a stale base, interacting or not, reads
    ``terminal: enqueue`` and its interacting-base blocker is not a
    ``NOT ready``. Every other blocker still shows.

    A live session gets the same reading on a **busy base**: the fingerprint is
    still ``reviewed``, the triage says ``may_enqueue_unverified`` (no file
    overlap, or a prose-only one) and no capped file overlaps. The branch is
    what the gate passed, and re-rebasing only invites the base to move again
    during the next CI wait, so the segment reads ``busy base: enqueue``. With
    no ``reviewed`` there was no green to stand on."""
    try:
        v = tool_json(REVIEW_TOOL, ["--base", base, "--gate-only"], "the re-check")
    except Refused as exc:
        return f"fresh: unread, {exc}"
    blockers = list(v.get("blockers") or [])
    busy = False
    if v.get("base_fresh"):
        parts = ["base fresh"]
    else:
        parts = [f"base STALE, {len(v.get('base_ahead') or [])} commit(s) behind"]
        rerun = dict((v.get("rebase_overlap") or {}).get("rerun") or {})
        may = (rerun.pop("may_enqueue_unverified", None) or {}).get("run")
        parts.append(f"may enqueue unverified: {'yes' if may else 'no'}")
        runs = [name for name, r in rerun.items() if (r or {}).get("run")]
        if runs:
            parts.append("re-run: " + " ".join(runs))
        busy = (
            bool(reviewed)
            and v.get("fingerprint") == reviewed
            and bool(may)
            and "skill_size" not in runs
        )
        if terminal or busy:
            blockers = [b for b in blockers if INTERACTING_BASE_BLOCKER not in b]
            if not blockers:
                who = "terminal" if terminal else "busy base"
                parts.append(f"{who}: enqueue, the merge queue is the freshness check")
    fingerprint = v.get("fingerprint")
    if reviewed and fingerprint == reviewed:
        parts.append("fingerprint unchanged")
    elif reviewed:
        parts.append(f"fingerprint CHANGED to {fingerprint}")
    else:
        parts.append(f"fingerprint {fingerprint}")
    if blockers:
        parts.append("NOT ready: " + blockers[0])
    elif not v.get("ready") and not (terminal or busy):
        parts.append("NOT ready: not ready")
    return "fresh: " + ", ".join(parts)


#: Lines of a failing step's log ``job`` prints by default.
JOB_TAIL = 30

#: The event ``job`` finds a run by when no run id is given: a failed queue
#: job is the one diagnosed, and a ``push`` run on main skips the job.
JOB_EVENT = "merge_group"

#: A terminal escape sequence (test runners color their output), stripped
#: so a printed tail never carries one into a tool result.
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

#: The line a run or action step's log opens with, followed by its command
#: or action (the step's name, unless the workflow renamed it).
RUN_OPENER = "##[group]Run "

#: The lines a post step's and the job's own completion open with; either
#: ends a failed step's window.
STEP_ENDERS = ("Post job cleanup.", "Cleaning up orphan processes")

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


def queue_runs(
    runner: Runner, repo: str, pr: int, event: str = JOB_EVENT
) -> list[dict]:
    """Every ``event`` run on ``pr``'s newest head commit, one per workflow.

    One queue entry starts a run in **each** workflow that triggers on
    ``merge_group``, all within seconds, so the newest single run is
    usually not the one whose job failed: every run sharing the newest
    run's ``head_sha`` is returned. A queue run's head branch is
    ``gh-readonly-queue/<base>/pr-<n>-<sha>``; any other run's is the PR's
    head branch. A PR queued inside a group headed by another PR has no
    ``pr-<n>`` run of its own, so the refusal says to pass the group run's id.
    """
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
        raise Refused(
            f"no {event} run for PR {pr} in the newest 100 (a PR queued inside "
            "another PR's group has none of its own: pass the group run's id)"
        )
    newest = max(mine, key=lambda r: str(r.get("created_at") or ""))
    return [r for r in mine if r.get("head_sha") == newest.get("head_sha")]


def step_log(log: str, step: dict) -> list[str]:
    """The job-log lines inside ``step``'s time window, stamps stripped.

    A job log is one stream of ``<timestamp> <text>`` lines; a step's own
    lines are the ones stamped between its start and its end. The API's
    stamps are whole seconds (truncated or rounded, unstated), so the window
    is widened a second each way, and neighbors sharing its edge seconds are
    cut by their opening lines:

    - a ``##[group]Run`` stamped in the window's first two seconds starts
      the step again, dropping what came before; the one matching the step's
      own name wins, so a sub-second neighbor's opener cannot displace it;
    - a ``##[group]Run`` later in the window is a composite action's inner
      step (or a neighbor in the last second) and is kept, never a cut;
    - a post step's or the job's closing line (:data:`STEP_ENDERS`) ends it,
      since a failed step is followed by skipped steps and the post steps.

    A step with no times yields nothing.
    """
    began, ended = _when(step.get("started_at")), _when(step.get("completed_at"))
    if began is None or ended is None:
        return []
    floor, reset_until = began - timedelta(seconds=1), began + timedelta(seconds=1)
    ended += timedelta(seconds=1)
    own = f"{RUN_OPENER}{str(step.get('name', '')).removeprefix('Run ')}"
    lines: list[str] = []
    found_own = False
    for raw in log.splitlines():
        # A job log opens with a byte-order mark.
        stamp, _, text = raw.lstrip("\N{BYTE ORDER MARK}").partition(" ")
        when = _when(stamp)
        if when is None or not floor <= when < ended:
            continue
        text = ANSI_RE.sub("", text)
        if text.startswith(STEP_ENDERS):
            if lines:
                break
        elif text.startswith(RUN_OPENER) and when < reset_until and not found_own:
            lines = []
            found_own = text.strip() == own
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
    """``job``: each step's name, duration and conclusion for the failed jobs
    (or the ``job`` whose name contains the given text), then each failing
    step's failure lines above the tail and its last ``tail`` log lines.
    With no ``run_id``, every ``event`` run on ``pr``'s newest head commit
    (:func:`queue_runs`), their jobs read together and each named by its
    workflow, and the header names the branch and commit picked."""
    picked = ""
    if run_id is None:
        if pr is None:
            raise Refused("pass a run id, or --pr to find its newest queue run")
        runs = queue_runs(runner, repo, pr, event)
        run_ids = [str(r.get("id")) for r in runs]
        workflow = {str(r.get("id")): str(r.get("name") or "") for r in runs}
        picked = (
            f" | {runs[0].get('head_branch')} @ "
            f"{str(runs[0].get('head_sha') or '')[:12]}"
        )
    else:
        run_ids, workflow = [str(run_id)], {}
    jobs: list[dict] = []
    for rid in run_ids:
        data = _json(
            runner,
            ["gh", "api", f"repos/{repo}/actions/runs/{rid}/jobs?per_page=100"],
        )
        listed = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(listed, list):
            raise Refused(f"run {rid} returned no `jobs`")
        jobs += [
            {**j, "_workflow": workflow.get(rid, "")}
            for j in listed
            if isinstance(j, dict)
        ]
    label = ", ".join(run_ids)
    if not jobs:
        raise Refused(f"run {label} listed no jobs")
    if job is not None:
        chosen = [j for j in jobs if job.lower() in str(j.get("name", "")).lower()]
        if not chosen:
            names = ", ".join(str(j.get("name")) for j in jobs)
            raise Refused(f"no job matching {job!r} in run {label} ({names})")
    else:
        chosen = [j for j in jobs if j.get("conclusion") == "failure"]
    failed = sum(j.get("conclusion") == "failure" for j in jobs)
    out = [
        f"{PREFIX} job | run {label}{picked} | {len(jobs)} job(s), "
        f"{failed} failed | showing {len(chosen)}"
    ]
    if not chosen:
        # Nothing failed and no job named: one line a job, never every step
        # of a green run (`--job` asks for one job's steps).
        out += [
            f"   {j['_workflow'] + ' / ' if j.get('_workflow') else ''}"
            f"{j.get('name')} | {j.get('conclusion') or j.get('status')} | "
            f"{_duration(j.get('started_at'), j.get('completed_at'))}"
            for j in jobs
        ]
    for j in chosen:
        steps = [s for s in j.get("steps") or [] if isinstance(s, dict)]
        where = f"{j['_workflow']} / " if j.get("_workflow") else ""
        out.append(
            f"== {where}{j.get('name')} | {j.get('conclusion') or j.get('status')} | "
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
            p.add_argument(
                "--terminal",
                action="store_true",
                help="the fleet wind-down's terminal session: a stale but "
                "conflict-free base reads `terminal: enqueue` (the merge queue "
                "is the freshness check), not a blocker",
            )
            p.add_argument(
                "--ready",
                action="store_true",
                help="mark the draft ready once the trigger lands, before the wait",
            )
            p.add_argument(
                "--body-file",
                type=Path,
                help="the PR body: scanned for AI attribution, checked by the "
                "revert rehearsal, then written to the PR; a failure refuses "
                "before anything moves",
            )
            p.add_argument(
                "--mergeable-out",
                type=Path,
                help="read mergeability first (wait_for_checks.py --mergeable), "
                "writing its verdict here; anything but green moves nothing",
            )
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
            # An earlier run's line must never head this run's summary.
            gate_line_path(args.verdict_out).unlink(missing_ok=True)
            seen: dict = {}
            code, line = gate(
                runner,
                args.repo,
                args.pr,
                args.base,
                args.snapshot,
                args.verdict_out,
                probe,
                ready=args.ready,
                entry_check=lambda: " | ".join(
                    (
                        [body_checks(runner, args.repo, args.pr, args.body_file)]
                        if args.body_file
                        else []
                    )
                    + [
                        entry_checks(
                            args.repo, args.pr, args.base, args.mergeable_out, seen
                        )
                    ]
                ),  # fmt: skip
                recheck=lambda: freshness(
                    args.base, seen.get("fingerprint"), args.terminal
                ),
                mark=branch_mark(runner),
            )
        elif args.cmd == "trigger":
            code, line = 0, trigger(runner, args.repo, args.pr, probe)
        else:
            code, line = 0, cancel_stale(runner, args.repo, args.pr)
    except Refused as exc:
        code, line = 1, f"refused | {exc}"
    print(f"{PREFIX} {line}", file=sys.stdout if code == 0 else sys.stderr)
    if args.cmd == "gate":
        # Beside the verdict, where review_summary.py --ci finds it, so the
        # summary heads with this line with no read of the run's output.
        try:
            gate_line_path(args.verdict_out).write_text(
                f"{PREFIX} {line}\n[exited with code {code}]\n", encoding="utf-8"
            )
        except OSError:
            pass  # a convenience for the summary, never a verdict
    return code


if __name__ == "__main__":
    raise SystemExit(main())
