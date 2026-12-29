#!/usr/bin/env python3
# cspell:word defang
"""The model-free development-session startup pass — what the retired ``housekeeping`` skill
did, composed from the committed helpers it drove one call at a time. The
``dev`` pre-launch runs it; its approvals ride the auditor's one prune ask.

Usage (from the base repo root; a worktree is refused):

    python3 .claude/tools/startup.py run [--json] [--no-doc] [--if-stale] [--all]
    python3 .claude/tools/startup.py step <name> [--json]
    python3 .claude/tools/startup.py ran-today
    python3 .claude/tools/startup.py prune [--apply] [--json]
    python3 .claude/tools/startup.py fold-stamp --batches N [--folds M]
    python3 .claude/tools/startup.py fold-today

``prune`` runs steps 4–7 alone, a dry run unless ``--apply`` — the operator's
by-hand cleanup, and the auditor's unasked apply, applying the one
rule below rather than a second one that drifts.

``step`` runs one step alone (after the steps it reads from, ``STEP_NEEDS``),
writing no document section, no stamp and no item list — a ``failed`` item's
retry. It is a dry run as ``run`` is. It prints the full report.

``fold-stamp`` is the auditor's record that the day's lever fold ran, written
beside this pass's stamp; ``fold-today`` prints the scheduler's line for it
(``fold ran at HH:MM, N batches[, M folded into open issues]`` or
``no fold today``). Neither reads the network.

``run`` executes sixteen steps in order, each under its own timeout and each
**best-effort**: a failure is a report line, never an abort of later steps.
The one exception is step 1 — running from anywhere but the base checkout
refuses the whole pass, since every later step assumes it.

 1. confirm the base repo root;
 2. fast-forward main (on failure, continue on the checked-out commit);
 3. upgrade the Claude Code CLI cask;
 4. read the terminal PR set (merged AND closed — a PR closed early leaves its
    branch behind too) and the open set;
 5. intersect with the board: a worktree or local branch is cleanup-eligible
    when its issue's status TYPE is completed or canceled and no PR for its
    branch is open. PR-merged alone is never enough — a merged In Review
    session is still a live conversation the fleet launcher resumes.
    A canceled issue with an open PR is flagged; a branch whose issue cannot be
    resolved is reported; Linear unreachable cleans NOTHING;
 6. prune the eligible worktrees and stray local branches, passed to
    ``prune_worktrees`` as ``--closed`` names: only a live session lock holds
    one, and the report names each one's commits ahead of ``origin/main``. A
    worktree whose session the digest has not read yet — a transcript written
    at or after the last digest window's close, or one it cannot read
    (:func:`undigested`) — is held
    out of the set and reported ``held: not yet digested``; it goes at the next
    development session;
 7. dismiss every PR's notifications (``pr_notifications dismiss --all``) —
    the scheduler's startup sweep, open PRs included, whatever the issue's
    state: one ``DELETE`` per thread (never mark-all), a merged PR's thread
    ignored first and any other's subscription kept;
 8. the cargo lanes (``cargo_lanes``): each lane under the cargo target root
    and every non-lane entry there, sized, with whether a build is running on
    it; every idle one is wiped — the bound on the lanes' growth.
    A session's private target directory (``dropset-<issue>``) is the
    exception: held while its issue lives (or its status is unread), and an
    orphan — its issue completed or canceled, the step-5 rule — is a
    ``would remove`` row, removed only by its ``fix`` item's tick.
    Beside the other cleanup, so the report's length cap cannot cut it;
 9. the dev config file (``dev_config.py compare``) against its committed
    manifest: one line leading with any missing required row or untracked
    key, then the row, untracked and retired counts — never a model id or a
    secret reference. Each optional row the file omits is one item: a
    defaulted one a `fix` writing the default through ``dev_config.py set``,
    one with no default an `operator` item, so the file shows every row;
10. the open count of each parked milestone, with its direction since the
    previous stamp — the line the ``schedule`` bootstrap says; then (its own
    ``planning`` step) the Planning document's size in bytes per top-level
    section and in total, an over-limit line marked ``OVER`` against the
    limits ``planning_doc`` holds, never a failure;
11. convention-reference check, hook-wiring check, the MCP-server audit
    (``mcp_audit --json``), the skill-size watch line
    (``skill_size --utilization``), allowlist cruft (the shared project-local
    file, then the user-level one, every ``over-broad`` rule named), and the
    monthly refresh gate — mining the recent session digests when due and
    stamping the marker whatever the yield, writing no allow-rule;
12. the fleet cost: ``fleet_cost local`` first, the last seven local days and
    today so far, billed beside metered, and the Sessions table the stored
    digests give for the last dev day and the seven complete days; then
    ``fleet_cost reconcile``, one line per
    UTC day (billed and drift, with its flag), the friction left to the
    digest; then the DATABASE block, ``db_cost.py`` (the node database's
    dollars) with ``db_readings.py`` beneath it, one line with no AWS login;
13. the session digest (``session_metrics digest``) over every transcript since
    the last digest's window closed, its rate-calibration line fed by step 12's
    reconcile figure and the settled day's ``fleet_cost rates`` read, and its
    CI section (``--ci``) read from the merge queue over the same window. First
    that settled day's row goes to the true-up record (``true_up.py``,
    ``.claude/session-metrics/true-up.jsonl``), replacing any row for the day:
    the drift, each billed model's verdict and the rates its bill implies,
    with the rates line to paste for a model unrated or missed. A failed AWS
    read writes no row and says so;
14. the memory scan gate, then the memory audit when due — the mechanical
    pre-filter the auditor's staleness sub-agent reads — and ``MEMORY.md``'s
    line count every run;
15. the transcript-purge dry-run manifest;
16. the dependency advisories (``deps_audit --json``, over the Rust, JavaScript
    and pinned-action ecosystems): one line by severity, the delta against
    the previous run's ids (kept beside the stamp) and any pin mismatch or
    unchecked pin listed under it, and the advisory list written beside the
    stamp for the auditor's ``deps_bumps.py``. Report-only — never a CI gate.

Every rendered line, in either copy, wraps at ``line_width.WIDTH`` columns
(at spaces only, so a path too long for the room keeps one line whole).

**Auth preflight.** Before the first step, ``gh auth status --active``
(bounded by ``TIMEOUT_PREFLIGHT``, with ``GH_PROMPT_DISABLED`` set), the Linear
key's presence and, when the cost step runs, the AWS identity are checked
once. A failed or timed-out ``gh`` skips the ``gh``-backed steps
(``GH_STEPS``, and the digest's CI section), a missing key the Linear-backed
ones (``LINEAR_STEPS``), and an expired AWS session the fleet-cost reconcile
alone, each with a one-line reason, rather than hanging the pass on an
interactive prompt; the report's ``auth`` line names the re-authentication
once.

The same ``gh`` output's token scopes are checked against the one needed set
(`gh_scopes.py`, which the init-pr bootstrap reads too). Nothing missing adds
no line. A missing scope on a terminal runs ``gh auth refresh`` with every
missing scope, attached to the terminal for the browser step and bounded by
``TIMEOUT_REFRESH``; with no terminal, or when the refresh fails, is abandoned
or still leaves one missing, it is one ``operator`` item carrying the command,
and the pass carries on. A fine-grained token reports no scopes, so the auth
line calls them unknown, never missing.

**Applying.** ``run`` never removes a worktree, branch or private target
directory: step 6 is a dry run and touches nothing (the auditor's own
``prune --apply`` removes what it listed), and step 8's orphaned private
directories arrive as a ``fix`` item (``cargo_lanes``), run only on a tick.
Steps 7 and 8's other work is always applied in ``run``: with the board gate
gone, every PR's threads are dismissible on sight, and a dismissal destroys
nothing; the lane wipe is a cache clean, not a destructive item, and a lane
with a build on it is held by the process table. The open-PR guard holds
even under ``--apply``, and the purge never applies — its apply stays an
operator approval at the auditor's prune ask. ``prune`` applies steps 6 and 7
only under ``--apply``; it never runs step 8.

**Report.** The printed report is three bold blocks under the header, so the
operator need not read it: **Sign-ins** (AWS, GitHub, Linear, one line each,
a failure with its re-authentication command), **Models** (each role tier's
id and whether it is current) and **Cost** (the local-day table and the drift
line); the shell prints a fourth, **Handoffs**. The
Planning document's copy adds **For the auditor** — each row that needs something
as one or more typed items (:func:`auditor_items`): ``fix`` (a tick runs its
command), ``operator`` (only the operator can act), ``hand`` (a line for the
curator to file) or ``failed`` (a step that did not run; a tick re-runs it
with ``step``). A row a failed sign-in or a failed input skipped is marked
``gated`` and makes none: the cause's own item covers it. The list is in
``--json`` and, after a pass that was not ``--no-doc``, written beside the
stamp (``ITEMS_NAME``), each command an argument list. The ``disk`` step's
buckets (``disk_report.py --json``) are a ``fix`` each, its command the item
runner ``startup_fixes.py disk <id>`` over the item's ``fixes`` pairs, or an
``operator`` item for one with no runnable command. ``recheck ID...`` reads
that list and re-runs, never armed and writing nothing, the steps behind the
ticked items, printing each as ``open``, ``cleared`` or ``unchecked`` (a row
not recorded healthy: no step records it, or it crashed, failed or was gated).
``run --all`` prints the full
report instead: each step's kind — ``attention``, ``changed`` or ``clean`` —
grouped into NEEDS A LOOK, DONE, MODELS, COST and a CLEAN roll call; ``prune`` and
``step`` print that form. One section of the Planning document — from
``REPORT_HEADING`` through its ``REPORT_END`` line — is replaced wholesale each
run with those blocks, Markdown bold, each item's detail nested under it,
bounded to ``REPORT_CHAR_CAP``, which cuts from the bottom. The terminal copy
prints to stdout (the fallback when Linear is unreachable), each ``--note``
above its first block, and when any step failed the step log above it (every
step and its duration, each failed one's rows in full). Progress is two lines
on stderr, redrawn in place and only on a tty: the current step's elapsed time
against its last-run figure, and the whole pass's against the last total;
cleared when the pass ends. Before the first step the sign-in check draws one
line of its own, and a gh scope refresh prints its lines. Off a terminal
nothing is drawn or said. A
local stamp beside the allowlist refresh marker answers ``ran-today`` with no
network read, and carries the parked counts the next pass measures direction
against and each completed step's duration (a crashed or skipped step has
none); it is
written only when the report reached the document, so a ``--no-doc`` preview or
a failed write never answers it. ``run --if-stale`` consults that stamp first
and skips the pass when it already answers yes — the form the ``schedule`` launcher
calls, so a same-day relaunch costs no second pass. A refused splice (heading repeated, end line
gone) is permanent until the section is fixed by hand, and shows in the document
as a stale run timestamp.

Stdlib only; a skill-tool under ``.claude/tools/``, deliberately **not** a Cargo
workspace member. Tests live in ``tests/test_startup.py``.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import board_batch
import cargo_lanes
import dev_config
import digest_tables
import fleet_cost
import gh_scopes
import line_width
import linear_api
import models_check
import planning_doc
import prune_conversations
import prune_worktrees
import resolve_session
import session_digest
import store_check
import substrate_purge
import true_up

TOOLS = Path(__file__).resolve().parent
REPO = "DASMAC-com/dropset"
REPORT_HEADING = "Startup report — machine-written, latest run only"
# The section's closing line. Splicing only between the heading and this line is
# what keeps a note another session appended below the report from being
# swallowed as part of it on the next run.
REPORT_END = "End of startup report."
STAMP_NAME = ".startup-last-run.json"
# REMOVE-ALIAS(ENG-2989): the pre-rename names, read as fallbacks and never
# written, for a session launched before the rename. Drop them with the shims.
LEGACY_REPORT_HEADING = "Upkeep report — machine-written, latest run only"
LEGACY_REPORT_END = "End of upkeep report."
LEGACY_STAMP_NAME = ".upkeep-last-run.json"
LEGACY_ITEMS_NAME = ".upkeep-items.json"
FOLD_STAMP_NAME = ".fold-last-run.json"
# The last dependency audit's advisory ids, the deps line's delta baseline —
# machine-local beside the stamp, never the repo.
DEPS_STATE_NAME = ".deps-audit-last.json"
# The last audit's advisory list, which the auditor's `deps_bumps.py` files
# from — machine-local beside the stamp too.
DEPS_ADVISORIES_NAME = ".deps-advisories.json"

# Roughly 1.5k tokens. The section is replaced every run, so the cap bounds what
# every planning bootstrap pays to read it, not just this run's write.
REPORT_CHAR_CAP = 6000
LIST_CAP = 6
# The list keys rendered whole, never cut to `LIST_CAP` and an "and N more"
# count: an over-broad allow rule must reach the auditor's one ask by name,
# every Planning section's size the curator's close-out, and a step line's
# parts are the line itself.
UNCAPPED_KEYS = frozenset({"over_broad", "parts", "sections"})
# The `allowlist.py cruft` category for a blanket interpreter or runner rule.
OVER_BROAD = "over-broad"
# The user-level settings file, where a "don't ask again" prompt can also write.
USER_SETTINGS = Path.home() / ".claude" / "settings.json"

# The three kinds a step records, which the report groups by what the reader
# does with a line: `attention` failed or carries a finding to act on, `changed`
# did something this run, `clean` did neither and is one name in the roll call.
ATTENTION, CHANGED, CLEAN = "attention", "changed", "clean"
# The list keys that are findings: a non-empty one makes a step `attention`
# unless it names its kind. The rest (skipped, held, ahead, rows) are detail.
FINDING_KEYS = (
    "near",
    "flags",
    "unmatched",
    "dangling",
    "inert",
    "closed",
    "missing",
    "cruft",
    "over_broad",
    "candidates",
    "findings",
    "config_unset",
)
# The steps the Cost block draws as its table and drift line; a failed one is
# also a `failed` item (named under NEEDS A LOOK in the `--all` report).
COST_STEPS = ("local-cost", "fleet-cost")
# The credits step is the CREDITS block's alone: never a roll-call name, never
# a line to look at.
CREDITS_STEP = "credits"
# The database step is the DATABASE block's alone, on the same terms: the
# database's dollars (``db_cost.py``) and, beneath them, the readings
# (``db_readings.py``). Never a roll-call name, never a line to look at.
DATABASE_STEP = "database"
# What a live read's JSON must carry for the block to draw it.
CREDITS_KEYS = ("live", "left", "spent", "initial", "closed_left", "estimated")
# The auditor's item kinds (:func:`auditor_items`): a `fix` tick runs its one
# command; an `operator` item only the operator can act on, its tick meaning
# done; a `hand` tick sends the curator one line to file; a `failed` step's
# tick runs that step again (`startup.py step <name>`).
FIX, OPERATOR, HAND, FAILED = "fix", "operator", "hand", "failed"
# The rows whose failure is a sign-in, said in the Sign-ins block.
SIGN_IN_ROWS = ("auth", "gh_scopes")
# The rows that never become an item: the parked counts and the advisories are
# read elsewhere, and the memory findings feed the judged-memory question.
QUIET_ROWS = ("parked", "deps", "memory")
# The purge's apply is offered only once it would free at least this much.
PURGE_FLOOR_MB = 500.0
# The machine-readable item list, written beside the stamp each full pass.
ITEMS_NAME = ".startup-items.json"
# A live advisory at any of these bands makes the deps step `attention`; the
# rest carry no score.
UNRATED = ("unrated", "warning")
# The roll-call line's wrap width in the terminal.
WRAP = 78

TIMEOUT_GIT = 120
# Short on purpose: the preflight exists so a signed-out `gh` costs seconds,
# not a pass hung on a prompt.
TIMEOUT_PREFLIGHT = 15
# The attended scope refresh waits for the operator's browser step, but an
# abandoned one must not hold the development session's start: past this it is
# the `operator` item.
TIMEOUT_REFRESH = 300
# The two in-place progress lines redraw every BAR_TICK seconds on a tty; a bar
# spans BAR_CELLS cells.
BAR_TICK = 1.0
BAR_CELLS = 8
TIMEOUT_BREW = 60
TIMEOUT_GH = 60
TIMEOUT_TOOL = 120
# The transcript walk alone takes about a minute, before the Cost Explorer read.
TIMEOUT_COST = 300
# One call per thread (mark done); a backlog of a hundred-odd still drains in
# one pass.
TIMEOUT_DISMISS = 300
# The digest's transcript walk plus its CI read: a cold job cache is one
# `gh api` read per merge-queue run of the past week, a few hundred.
TIMEOUT_DIGEST = 600
# Both audits (300s each) plus the version probe; the pass never installs
# cargo-audit, so no source build sits under this bound.
TIMEOUT_DEPS = 900
# A `du` over each lane (a hundred-odd GiB is tens of seconds), then the
# removal of every idle one.
TIMEOUT_LANES = 900

# How many recent digests the refresh gate mines — an upper bound: the purge
# ages digests out on the transcripts' two-day rule, so once it is applied
# only the last few survive.
MINE_DIGESTS = 7

# PR list bounds. A full open page means the open set may be truncated, and the
# open-PR guard is only as good as that set, so a full page fails closed.
CLOSED_PR_LIMIT = 30
OPEN_PR_LIMIT = 100

RESOLVED_TYPES = ("completed", "canceled")
# The parking milestones, in report order. Session pending is short-lived by
# design: a count there is an advisor session that died mid-review. Curator pending
# is the curator's in-flight batch, stamped before each ask and cleared on the
# move, so a count with no live curator is a curator that stopped mid-day.
# Follow-ups is retired as a parking set: filers now land un-parked in the
# curator's pool, and issues still carrying it go uncounted until the
# milestone is deleted.
PARKED_MILESTONES = (
    "Session pending",
    "Curator pending",
)
# A branch tied to an ENG issue, by its NUMBER whatever the verb: `eng-<n>`,
# which every issue-keyed launch now creates, or a pre-scheme spelling — the
# `worktree-<n>` that `claude -w <n>` named it, and the `worktree-eng-` /
# `-ceo-` / `-exp-<n>` forms from before the bare-number rename. Tying them all
# to their issue is what makes an architect worktree eligible once
# its issue is completed or canceled; the pruner then gates it by tier. A
# worded name (`worktree-exp-<topic>`) names no issue, so it is reported as
# unresolvable and cleaned by hand — never guessed at.
BRANCH_RE = re.compile(
    r"^(?:worktree-)?(?:eng-|ceo-|exp-)?(\d+)$", re.IGNORECASE | re.ASCII
)

Runner = Callable[[list[str], float, "str | None"], "tuple[int, str, str]"]


def real_run(cmd: list[str], timeout: float, cwd: str | None = None):
    """``(rc, stdout, stderr)``; a timeout or a missing binary is an rc, not a
    raise, so one hung step reads as one report line."""
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd, check=False
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout:g}s"
    except OSError as e:
        return 127, "", str(e)
    return proc.returncode, proc.stdout, proc.stderr


def first_line(text: str) -> str:
    return (text.strip().splitlines() or [""])[0][:160]


@dataclass
class Ctx:
    base: Path
    armed: bool
    now: datetime
    # The notifications step's own arming: the daily pass dismisses for real
    # whatever `armed` says, `prune` only under `--apply`.
    dismiss: bool = False
    run: Runner = real_run
    # numbers -> {number: status type}; raises when Linear is unreachable.
    lookup: Callable[[list[int]], dict[int, str]] | None = None
    # () -> {milestone: open count}; raises when Linear is unreachable.
    parked: Callable[[], dict[str, int]] | None = None
    # () -> one line per orphaned Session pending row; raises when Linear is
    # unreachable. None reports no orphans.
    orphans: Callable[[], list[str]] | None = None
    # () -> the Planning document's body; raises when Linear is unreachable.
    planning: Callable[[], str] | None = None
    steps: list[dict] = field(default_factory=list)
    data: dict = field(default_factory=dict)
    # Where the preflight's scope-refresh lines go — stderr from the CLI on a
    # tty, None (silent) off one and under test — and the clock the progress
    # lines' elapsed seconds are read from.
    progress: Callable[[str], None] | None = None
    clock: Callable[[], float] = time.monotonic
    # The Claude projects tree the prune's digest hold reads transcripts from;
    # None is the Claude home's.
    projects: Path | None = None
    # The two in-place progress lines' writer (step, whole pass) — set by the
    # CLI only when stderr is a tty; two empty strings clear them. None draws
    # nothing.
    live: Callable[[str, str], None] | None = None
    # Whether `run_pass` checks the credentials first — the CLI's, off under
    # test so a fake runner need not answer `gh auth status`.
    preflight: bool = False
    # Runs the gh scope refresh attached to the operator's terminal, waiting
    # for the browser step, and returns its exit code — set by the CLI only
    # when stdin and stderr are ttys. None names the command and runs nothing.
    refresh: Callable[[list[str]], int] | None = None
    # The environment the lanes step reads the cargo target root from (its
    # `CARGO_HOME`, `HOME`); None is the process's.
    cargo_env: dict[str, str] | None = None
    # The user-level settings file the allowlist-user step reads; None is
    # `USER_SETTINGS`.
    user_settings: Path | None = None
    # The true-up record the digest step writes; None is the base repo's.
    true_up_path: Path | None = None

    def tool(self, name: str, *args: str, timeout: float = TIMEOUT_TOOL):
        return self.run(
            [sys.executable, str(TOOLS / name), *args], timeout, str(self.base)
        )

    def record(
        self, step: str, line: str, ok: bool = True, kind: str | None = None, **extra
    ) -> None:
        """One step's record. A failed step is ``attention`` whatever ``kind``
        it names; with no kind, a non-empty finding list is ``attention`` and
        anything else ``clean``."""
        if not ok:
            kind = ATTENTION
        elif kind is None:
            kind = ATTENTION if any(extra.get(k) for k in FINDING_KEYS) else CLEAN
        self.steps.append({"step": step, "ok": ok, "kind": kind, "line": line, **extra})


# --- eligibility -----------------------------------------------------------


def pr_state_by_branch(prs: list[dict]) -> dict[str, str]:
    """One state per head branch: OPEN beats MERGED beats CLOSED, so any open PR
    on a branch keeps it — the guard that holds even when armed."""
    rank = {"OPEN": 3, "MERGED": 2, "CLOSED": 1}
    out: dict[str, str] = {}
    for pr in prs:
        branch, state = pr.get("headRefName"), pr.get("state")
        if branch and rank.get(state, 0) > rank.get(out.get(branch), 0):
            out[branch] = state
    return out


def classify(pr_state: str | None, status_type: str | None) -> tuple[bool, str | None]:
    """``(eligible, flag)`` for one branch. Fail closed everywhere."""
    if pr_state == "OPEN":
        flag = "canceled issue with an open PR" if status_type == "canceled" else None
        return False, flag
    if status_type is None:
        return False, "issue unresolvable"
    return status_type in RESOLVED_TYPES, None


def eligible_branches(
    candidates: set[str],
    pr_states: dict[str, str],
    status_by_number: dict[int, str],
) -> tuple[set[str], list[str]]:
    """The cleanup-eligible subset of ``candidates`` plus ``branch: flag`` lines."""
    eligible: set[str] = set()
    flags: list[str] = []
    for branch in sorted(candidates):
        m = BRANCH_RE.match(branch)
        status = status_by_number.get(int(m.group(1))) if m else None
        ok, flag = classify(pr_states.get(branch), status)
        if ok:
            eligible.add(branch)
        if flag:
            flags.append(f"{branch}: {flag}")
    return eligible, flags


def linear_lookup(numbers: list[int]) -> dict[int, str]:
    """Status type per ENG number, through the bare-key GraphQL path."""
    key = linear_api.env_var("DROPSET_LINEAR_API_KEY")
    project = linear_api.project_id()
    out: dict[int, str] = {}
    for issue in board_batch.fetch_issues_by_number(key, project, numbers):
        # Numbers are per-team; only the ENG team's issue answers for eng-###.
        ident = str(issue.get("identifier") or "")
        if ident.startswith("ENG-"):
            out[int(issue["number"])] = (issue.get("state") or {}).get("type")
    return out


def linear_parked() -> dict[str, int]:
    """Open issues per parking milestone, in one read."""
    key = linear_api.env_var("DROPSET_LINEAR_API_KEY")
    project = linear_api.project_id()
    counts = dict.fromkeys(PARKED_MILESTONES, 0)
    for issue in board_batch.fetch_open_in_milestones(
        key, project, list(PARKED_MILESTONES)
    ):
        name = (issue.get("projectMilestone") or {}).get("name")
        if name in counts:
            counts[name] += 1
    return counts


#: The state a live plan session keeps its governing issue in; it moves the
#: issue to In Review only after its close gate found none of its rows parked.
LIVE_PLAN_STATE = "In Progress"


def orphan_lines(issues: list[dict]) -> list[str]:
    """One line per open ``Session pending`` row whose filing session is not a
    live plan session — no governing issue, or one not In Progress — for the
    curator's bootstrap to offer. Names the rows; promotes nothing."""
    lines = []
    for issue in sorted(issues, key=lambda i: int(i.get("number") or 0)):
        if (issue.get("projectMilestone") or {}).get("name") != "Session pending":
            continue
        parent = issue.get("parent") or {}
        state = (parent.get("state") or {}).get("name")
        if parent and state == LIVE_PLAN_STATE:
            continue
        why = (
            "no governing issue"
            if not parent
            else f"its plan session's issue ENG-{parent.get('number')} is {state}"
        )
        lines.append(f"ENG-{issue.get('number')}: orphaned in Session pending, {why}")
    return lines


def linear_orphans() -> list[str]:
    """The orphaned ``Session pending`` rows, in one read."""
    key = linear_api.env_var("DROPSET_LINEAR_API_KEY")
    project = linear_api.project_id()
    return orphan_lines(
        board_batch.fetch_open_in_milestones(key, project, ["Session pending"])
    )


def linear_planning() -> str:
    """The Planning document's stored body, through the bare-key path."""
    key = linear_api.env_var("DROPSET_LINEAR_API_KEY")
    _, content = planning_doc.fetch(key, linear_api.planning_doc_id())
    return content


# The Planning document's sizes are the document tool's: its byte figures
# against its own limits (``planning_doc.SECTIONS`` and the two knobs). An over
# line is marked for the curator's close-out to answer (a delete or a one-line
# reason); the report never fails on it.
def planning_sizes(content: str) -> tuple[int, int, list[tuple[str, int, int]]]:
    """``(total, total limit, [(heading, bytes, limit)])``, one row per
    top-level section (subsections included in its size)."""
    return planning_doc.byte_figures(content)


def size_line(name: str, size: int, limit: int) -> str:
    """``name: 9,120 B (limit 8,000) OVER`` — the mark on an over line."""
    mark = " OVER" if size > limit else ""
    return f"{name}: {size:,} B (limit {limit:,}){mark}"


# --- steps -----------------------------------------------------------------


def check_base(run: Runner, cwd: str) -> tuple[Path | None, list[dict], str]:
    """``(base, trees, why)``; ``base`` is None when cwd is not the base root."""
    rc, out, err = run(["git", "worktree", "list", "--porcelain"], 30, cwd)
    if rc != 0:
        return None, [], f"git worktree list failed: {first_line(err)}"
    trees = prune_worktrees.parse_worktrees(out)
    bases = [t for t in trees if prune_worktrees.is_base(t)]
    rc, top, _ = run(["git", "rev-parse", "--show-toplevel"], 30, cwd)
    if not bases or rc != 0:
        return None, trees, "main is not checked out in any worktree"
    base = Path(bases[0]["path"]).resolve()
    if Path(top.strip()).resolve() != base:
        return None, trees, f"run from the base repo root ({base}), not a worktree"
    return base, trees, ""


def step_pull(ctx: Ctx) -> None:
    rc, out, err = ctx.run(["git", "pull", "--ff-only"], TIMEOUT_GIT, str(ctx.base))
    if rc == 0:
        if "Already up to date" in out:
            ctx.record("pull", "main already current")
        else:
            ctx.record("pull", "main fast-forwarded", kind=CHANGED)
        return
    _, sha, _ = ctx.run(["git", "rev-parse", "--short", "HEAD"], 30, str(ctx.base))
    ctx.record(
        "pull", f"fast-forward failed ({first_line(err)}); on {sha.strip()}", False
    )


def step_cli(ctx: Ctx) -> None:
    rc, _, err = ctx.run(
        ["brew", "upgrade", "--cask", "claude-code@latest"], TIMEOUT_BREW, None
    )
    if rc == 0:
        ctx.record("cli", "CLI cask upgraded or already current")
    else:
        ctx.record("cli", f"CLI upgrade failed: {first_line(err)}", False)


def _gh_json(ctx: Ctx, args: list[str]):
    rc, out, err = ctx.run(["gh", *args], TIMEOUT_GH, str(ctx.base))
    if rc != 0:
        raise RuntimeError(first_line(err) or f"gh exited {rc}")
    return json.loads(out or "null")


def step_prs(ctx: Ctx) -> None:
    fields = "number,headRefName,state"
    try:
        closed = _gh_json(
            ctx,
            [
                "pr",
                "list",
                "--repo",
                REPO,
                "--state",
                "closed",
                "--json",
                fields,
                "--limit",
                str(CLOSED_PR_LIMIT),
            ],
        )
        opened = _gh_json(
            ctx,
            [
                "pr",
                "list",
                "--repo",
                REPO,
                "--state",
                "open",
                "--json",
                fields,
                "--limit",
                str(OPEN_PR_LIMIT),
            ],
        )
        if len(opened or []) >= OPEN_PR_LIMIT:
            raise RuntimeError(f"open PR list hit its {OPEN_PR_LIMIT} limit")
    except (RuntimeError, ValueError) as e:
        ctx.record("prs", f"PR list failed ({e}); nothing is cleanup-eligible", False)
        return
    ctx.data["prs"] = list(closed or []) + list(opened or [])
    ctx.data["open_branches"] = sorted(
        p["headRefName"] for p in opened or [] if p.get("headRefName")
    )
    ctx.record("prs", f"{len(closed or [])} terminal PR(s), {len(opened or [])} open")


def step_board(ctx: Ctx) -> None:
    ctx.data["eligible"] = set()
    if "prs" not in ctx.data:
        # Gated: the failed or skipped `prs` row carries the item, and its
        # retry re-runs this step too.
        ctx.record(
            "board", "no PR set, so nothing is cleanup-eligible", False, gated=True
        )
        return
    rc, refs, _ = ctx.run(
        ["git", "for-each-ref", "--format=%(refname:short)", "refs/heads"],
        30,
        str(ctx.base),
    )
    local = {b for b in refs.split() if BRANCH_RE.match(b)} if rc == 0 else set()
    flags = [] if rc == 0 else ["local branch list failed; strays not considered"]
    in_trees = {t["branch"] for t in ctx.data.get("trees", []) if t.get("branch")}
    candidates = (local | in_trees) - {"main"}
    numbers = sorted({int(m.group(1)) for b in candidates if (m := BRANCH_RE.match(b))})
    try:
        status = ctx.lookup(numbers) if numbers else {}
    except Exception as e:  # noqa: BLE001 — any lookup failure fails closed
        ctx.record(
            "board",
            f"Linear unreachable ({first_line(str(e))}); cleaned nothing",
            False,
        )
        return
    eligible, branch_flags = eligible_branches(
        candidates, pr_state_by_branch(ctx.data["prs"]), status
    )
    flags += branch_flags
    ctx.data["eligible"] = eligible
    ctx.data["local_traces"] = local | in_trees
    ctx.record(
        "board",
        f"{len(candidates)} candidate(s), {len(eligible)} cleanup-eligible",
        flags=flags,
    )


def undigested(ctx: Ctx, targets: list[str]) -> list[str]:
    """The targets whose worktree's session the digest has not read yet: a
    transcript written at or after the latest digest window's close (or any
    transcript, when no digest has run). A tree goes only once its session
    metrics are in a digest; a held one goes at the next development session. A branch with
    no tree has no transcript to read, so it is never held. An unreadable
    transcript holds the tree: the guard fails closed."""
    projects = ctx.projects or prune_conversations.projects_root()
    close = session_digest.last_close(ctx.base / session_digest.DIGEST_DIR)
    cutoff = close.timestamp() if close is not None else None
    # A projects root that is absent holds no session; one that exists but
    # cannot be listed might, so it holds every tree.
    unlisted = False
    try:
        dirs = [p for p in projects.iterdir() if p.is_dir()]
    except FileNotFoundError:
        dirs = []
    except OSError:
        dirs, unlisted = [], True
    held = []
    for tree in ctx.data.get("trees", []):
        if tree.get("branch") not in targets or prune_worktrees.is_base(tree):
            continue
        # The tree's own project, and a session started in a subdirectory of
        # it (`<slug>-<sub>`), which the digest's prefix discovery also reads.
        slug = prune_conversations.slugify(Path(tree["path"]))
        mtimes: list[float] = []
        unreadable = unlisted
        for project in dirs:
            if project.name != slug and not project.name.startswith(slug + "-"):
                continue
            # Top-level transcripts only, as the digest's discovery reads them.
            # Listed directly: a glob over an unreadable directory yields
            # nothing rather than raising.
            try:
                transcripts = [p for p in project.iterdir() if p.suffix == ".jsonl"]
            except OSError:
                unreadable = True
                continue
            for transcript in transcripts:
                try:
                    mtimes.append(transcript.stat().st_mtime)
                except OSError:
                    unreadable = True
        if unreadable or (mtimes and (cutoff is None or max(mtimes) >= cutoff)):
            held.append(tree["branch"])
    return sorted(held)


def prune_modules(ctx: Ctx) -> dict:
    """The idle worktrees' ``node_modules`` pass, in the prune row's fields: a
    dry run names what an apply would drop (``modules``, one `fix`), an armed
    run drops it (``modules_dropped``). A failed pass is a field, never a stop."""
    args = ["--drop-node-modules"] + ([] if ctx.armed else ["--dry-run"])
    rc, out, err = ctx.tool("prune_worktrees.py", *args)
    if rc != 0:
        return {"modules_failed": first_line(err)}
    try:
        result = json.loads(out)
        names = result["dropped"]
        failed = "; ".join(f["path"] for f in result["failed"]) or None
    except (ValueError, KeyError, TypeError):
        return {"modules_failed": "pruner printed no usable JSON"}
    return {
        "modules_dropped" if ctx.armed else "modules": names,
        "modules_failed": failed,
    }


def step_prune(ctx: Ctx) -> None:
    modules = prune_modules(ctx)
    # A failed pass is as much the operator's to look at as a pending drop.
    pending = len(modules.get("modules") or []) or bool(modules.get("modules_failed"))
    suffix = ""
    if modules.get("modules_failed"):
        suffix = f"; node_modules drop failed: {modules['modules_failed']}"
    elif pending:
        suffix = f"; {len(modules['modules'])} idle node_modules to drop"
    elif modules.get("modules_dropped"):
        suffix = f"; dropped {len(modules['modules_dropped'])} idle node_modules"
    eligible = sorted(
        ctx.data.get("eligible", set()) & ctx.data.get("local_traces", set())
    )
    held = undigested(ctx, eligible)
    held_lines = [f"{b}: held: not yet digested" for b in held]
    targets = [b for b in eligible if b not in held]
    if not targets:
        line = "no worktree or branch to clean"
        if held:
            line += f"; {len(held)} held: not yet digested"
        # A held tree is a deferral this run made, so it is named under DONE.
        changed = held or modules.get("modules_dropped")
        ctx.record(
            "prune",
            line + suffix,
            kind=ATTENTION if pending else CHANGED if changed else CLEAN,
            held=held_lines,
            **modules,
        )
        return
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write("\n".join(targets))
        closed_file = f.name
    try:
        # Every target's issue is completed or canceled, so it goes as a closed
        # name: the unpushed and no-upstream holds that kept a stray branch
        # forever are lifted, and only a live session lock holds.
        args = ["--closed-file", closed_file] + ([] if ctx.armed else ["--dry-run"])
        rc, out, err = ctx.tool("prune_worktrees.py", *args)
    finally:
        os.unlink(closed_file)
    if rc != 0:
        ctx.record("prune", f"pruner failed: {first_line(err)}", False)
        return
    result = json.loads(out)
    ctx.data["pruned"] = result
    verb = "removed" if ctx.armed else "would remove"
    removed = len(result["removed"]) + len(result.get("branches_removed", []))
    # A refusal (a live lock on a resolved issue's tree), an unmatched name or
    # a disarmed would-remove is the operator's to act on; a removal is done.
    look = result["skipped"] or result.get("unmatched") or (removed and not ctx.armed)
    ctx.record(
        "prune",
        f"{verb} {len(result['removed'])} worktree(s) and "
        f"{len(result.get('branches_removed', []))} stray branch(es); "
        f"{len(result['skipped'])} held back"
        + (f", {len(held)} held: not yet digested" if held else "")
        + suffix,
        kind=ATTENTION
        if look or pending
        else CHANGED
        if removed or held or modules.get("modules_dropped")
        else CLEAN,
        **modules,
        skipped=[f"{s['branch']}: {s['reason']}" for s in result["skipped"]],
        held=held_lines,
        ahead=[
            f"{b}: {a['ahead'] if a.get('ahead') is not None else '?'} ahead of "
            f"origin/main, tip {(a.get('tip') or '?')[:12]}"
            for b, a in sorted(result.get("ahead", {}).items())
        ],
        unmatched=[
            f"{b}: matches no worktree or branch" for b in result.get("unmatched", [])
        ],
    )


def step_notifications(ctx: Ctx) -> None:
    # No board gate: every PR thread goes, an open PR's included (its
    # subscription kept), so none is left showing. Armed on its own flag,
    # since dismissal destroys nothing the way a prune can.
    args = ["dismiss", "--all"] + (["--apply"] if ctx.dismiss else [])
    rc, out, err = ctx.tool("pr_notifications.py", *args, timeout=TIMEOUT_DISMISS)
    try:
        result = json.loads(out)
    except ValueError:
        result = None
    if not isinstance(result, dict) or "summary" not in result:
        ctx.record(
            "notifications",
            f"dismissal tool failed: {first_line(err) or f'exit {rc}'}",
            False,
        )
        return
    ctx.record(
        "notifications",
        result["summary"],
        ok=rc == 0
        and not result.get("failed")
        and not result.get("unsubscribe_failed")
        and not result.get("notice"),
        kind=CHANGED if result.get("dismissed") else CLEAN,
    )


def direction(count: int, before: int | None) -> str:
    if before is None:
        return "no previous count"
    if count == before:
        return "unchanged"
    return f"{'up' if count > before else 'down'} {abs(count - before)}"


def step_parked(ctx: Ctx) -> None:
    if ctx.parked is None:
        ctx.record("parked", "no parked-count lookup configured", False)
        return
    try:
        counts = ctx.parked()
    except Exception as e:  # noqa: BLE001 — a failed read is a line, not a crash
        ctx.record("parked", f"Linear unreachable ({first_line(str(e))})", False)
        return
    previous = ctx.data.get("previous_parked") or {}
    ctx.data["parked"] = counts
    orphans: list[str] = []
    if ctx.orphans is not None:
        try:
            orphans = ctx.orphans()
        except (
            linear_api.LinearApiError,
            board_batch.BoardBatchError,
            OSError,
            LookupError,
            TypeError,
            ValueError,
        ) as e:
            orphans = [f"orphan read failed ({first_line(str(e))})"]
    ctx.record(
        "parked",
        "; ".join(
            f"{name} {counts.get(name, 0)} "
            f"({direction(counts.get(name, 0), previous.get(name))})"
            for name in PARKED_MILESTONES
        ),
        # Always under DONE, whatever the direction: every bootstrap says the
        # parked counts aloud (`linear-backlog.md` → "Backlog reviews, Todo
        # pulls"), so they are never one roll-call name.
        kind=CHANGED,
        flags=orphans,
    )


def step_planning(ctx: Ctx) -> None:
    """The Planning document's size per top-level section and in total. Never
    ``clean``: the lines are what the curator's close-out answers, so they
    print every run, under NEEDS A LOOK when one is over its target."""
    if ctx.planning is None:
        ctx.record("planning", "no Planning document read configured", False)
        return
    try:
        content = ctx.planning()
    except Exception as e:  # noqa: BLE001 — a failed read is a line, not a crash
        ctx.record("planning", f"Linear unreachable ({first_line(str(e))})", False)
        return
    total, total_limit, sections = planning_sizes(content)
    over = total > total_limit or any(size > limit for _, size, limit in sections)
    ctx.record(
        "planning",
        size_line("total", total, total_limit),
        kind=ATTENTION if over else CHANGED,
        sections=[size_line(*s) for s in sections],
    )


def _json_tool(
    ctx: Ctx,
    step: str,
    name: str,
    *args: str,
    ok_rcs=(0, 1),
    timeout: float = TIMEOUT_TOOL,
):
    rc, out, err = ctx.tool(name, *args, timeout=timeout)
    if rc not in ok_rcs:
        ctx.record(step, f"{name} failed: {first_line(err)}", False)
        return None
    try:
        return json.loads(out)
    except ValueError:
        ctx.record(step, f"{name} printed no JSON", False)
        return None


def recent_digests(base: Path, limit: int = MINE_DIGESTS) -> list[Path]:
    """The newest digest twins on disk, newest first (their names sort by
    date)."""
    directory = base / session_digest.DIGEST_DIR
    return sorted(directory.glob(session_digest.DIGEST_GLOB), reverse=True)[:limit]


def mine_refresh_candidates(ctx: Ctx) -> tuple[list[str], int]:
    """``(candidates, sessions_read)``: uncovered repeated Bash shapes across
    the sessions the digests on disk cover, most frequent first, and how many
    sessions that was. The digest already aggregated every transcript, so
    nothing is re-run per session. A session spanning digests counts once,
    from the newest, whose candidates are its whole session's. Read-only: the
    candidates go to the report, never into settings."""
    counts: dict[str, int] = {}
    seen: set[str] = set()
    for path in recent_digests(ctx.base):
        try:
            twin = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for session in twin.get("sessions", []) if isinstance(twin, dict) else []:
            sid = session.get("session_id")
            if not sid or sid in seen:
                continue
            seen.add(sid)
            for c in session.get("hardening_candidates", []):
                if c.get("cost_kind") == "prompt-churn":
                    counts[c["signature"]] = counts.get(c["signature"], 0) + c["count"]
    read = len(seen)
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [f"{sig} ({n} calls)" for sig, n in ranked], read


def over_broad_rules(cruft: dict) -> list[str]:
    """Every ``over-broad`` rule in a ``cruft`` result, by its text."""
    return [f["rule"] for f in cruft.get("flagged", []) if f["category"] == OVER_BROAD]


def home_path(path: Path) -> str:
    """``path`` with the home directory spelled ``~``, so the report written to
    the Planning document never carries the machine's user name."""
    home = str(Path.home())
    text = str(path)
    return "~" + text[len(home) :] if text.startswith(home + os.sep) else text


def user_settings_state(path: Path) -> str | None:
    """Why the user-level settings file cannot be audited, or ``None`` when it
    is a JSON object whose ``permissions`` and ``permissions.allow`` (where
    present) have the shapes Claude Code reads. ``allowlist.load_allow``
    refuses the same shapes, but checking them here names the file's state in
    the report line rather than in a tool's error."""
    try:
        if not path.exists():
            return "missing"
        if not path.is_file():
            return "not a file"
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return f"unreadable ({type(exc).__name__})"
    try:
        settings = json.loads(text)
    except ValueError:
        return "unparseable (not JSON)"
    if not isinstance(settings, dict):
        return "unparseable (not a JSON object)"
    permissions = settings.get("permissions", {})
    if not isinstance(permissions, dict):
        return "unparseable (permissions is not an object)"
    if not isinstance(permissions.get("allow", []), list):
        return "unparseable (permissions.allow is not a list)"
    return None


def step_user_allowlist(ctx: Ctx) -> None:
    """``cruft`` over the user-level settings, where a "don't ask again" prompt
    can also land a blanket interpreter rule. Only its ``over-broad`` rules are
    findings: the other categories are tuned for the shared project file.

    ``allowlist.py`` reads a missing file as an empty allowlist, which would
    record a clean line for a file that is not there — so the file's state is
    settled here first and named (:func:`user_settings_state`). Only a
    well-formed file reaches ``cruft``, and its non-zero exit is named too.
    None of these is ever clean."""
    path = ctx.user_settings or USER_SETTINGS
    state = user_settings_state(path)
    if state is not None:
        ctx.record(
            "allowlist-user", f"user-level settings {state}: {home_path(path)}", False
        )
        return
    rc, out, err = ctx.tool("allowlist.py", "--settings", str(path), "cruft")
    if rc != 0:
        ctx.record(
            "allowlist-user",
            f"user-level settings unparseable: {first_line(err) or home_path(path)}",
            False,
        )
        return
    try:
        cruft = json.loads(out)
    except ValueError:
        ctx.record("allowlist-user", "allowlist.py printed no JSON", False)
        return
    broad = over_broad_rules(cruft)
    ctx.record(
        "allowlist-user",
        f"{len(broad)} over-broad rule(s) of {cruft.get('count', 0)} in the "
        "user-level settings",
        over_broad=broad,
        # The file each item's removal names (`--settings`).
        settings=str(path),
    )


def step_checks(ctx: Ctx) -> None:
    refs = _json_tool(ctx, "convention-refs", "convention_refs.py", "--json")
    if refs is not None:
        budget = refs.get("budget", {})
        failures = [
            f"{f['citer']} {f['detail']} ({f['kind']})"
            for f in budget.get("faults", [])
        ] + [f"{s} (stale-entry)" for s in budget.get("stale", [])]
        ctx.record(
            "convention-refs",
            f"{refs['count']} dangling reference(s) of {refs['checked']}; "
            f"{len(failures)} pointer-budget failure(s)",
            dangling=[
                f"{d['citer']} -> {d['target']} ({d['kind']})" for d in refs["dangling"]
            ]
            + failures,
        )
    hooks = _json_tool(ctx, "hook-wiring", "hook_wiring.py", "--json")
    if hooks is not None:
        inert = sorted(
            set(hooks.get("unwired", []))
            | set(hooks.get("mismatched", {}))
            | set(hooks.get("misdirected", {}))
        )
        ctx.record("hook-wiring", f"{len(inert)} inert guard(s)", inert=inert)
        # A guard that fires but would block every call once its script is
        # gone (a removed worktree) bricks the closing session.
        closed = sorted(hooks.get("fail_closed", {}))
        ctx.record("fail-open", f"{len(closed)} fail-closed guard(s)", closed=closed)
        # The private-key deny rules are the guard's other layer; a missing one
        # is the same gap as an unwired guard, so it gets its own line.
        missing = hooks.get("deny_missing", [])
        ctx.record(
            "deny-rules",
            f"{len(missing)} missing private-key deny rule(s)",
            missing=missing,
        )
        # The inline-code deny rules, reported the same way: their own line.
        inline = hooks.get("inline_deny_missing", [])
        ctx.record(
            "inline-deny",
            f"{len(inline)} missing inline-code deny rule(s)",
            missing=inline,
        )

    # What still connects an MCP server beyond a session's launch set: the
    # auditor's item only when something is found.
    mcp = _json_tool(ctx, "mcp-servers", "mcp_audit.py", "--json")
    if mcp is not None:
        found = mcp.get("found") or []
        ctx.record(
            "mcp-servers",
            f"{len(found)} MCP server connection(s) beyond the launch set",
            found=found,
        )

    # Exit 1 is the watch line being crossed, a finding rather than a failure —
    # but only when the tool printed the rows that say so; an exit 1 with no
    # flagged row is a broken run, and must not read as "nothing near".
    rc, out, err = ctx.tool("skill_size.py", "--utilization")
    near = [ln[1:].strip() for ln in out.splitlines() if ln.startswith("!")]
    if rc == 0 or (rc == 1 and near):
        ctx.record(
            "skill-size",
            f"{len(near)} resident file(s) near their byte limit",
            near=near,
        )
    else:
        ctx.record("skill-size", f"skill-size check failed: {first_line(err)}", False)

    cruft = _json_tool(ctx, "allowlist", "allowlist.py", "cruft")
    if cruft is not None:
        rest = [f for f in cruft["flagged"] if f["category"] != OVER_BROAD]
        ctx.record(
            "allowlist",
            # `count` is the whole allowlist; the shortlist is `flagged`.
            f"{len(cruft['flagged'])} cruft entry(ies) of {cruft['count']} rule(s)",
            cruft=[f"{f['rule']} ({f['category']})" for f in rest],
            # The bare rules, which each item's removal names.
            cruft_rules=[f["rule"] for f in rest],
            over_broad=over_broad_rules(cruft),
        )
    step_user_allowlist(ctx)
    due = _json_tool(ctx, "allowlist-refresh", "allowlist.py", "refresh-due")
    if due is None:
        return
    if not due.get("due"):
        ctx.record("allowlist-refresh", f"refresh not due ({due.get('reason')})")
        return
    candidates, read = mine_refresh_candidates(ctx)
    if read == 0:
        # A miner that read nothing is broken, not a zero yield — stamping it
        # would hide the failure for a whole month.
        ctx.record(
            "allowlist-refresh",
            "refresh due; no digested session mined, not stamped",
            False,
        )
        return
    rc, _, err = ctx.tool("allowlist.py", "refresh-record", "--added", "0")
    stamped = "stamped" if rc == 0 else f"stamp failed: {first_line(err)}"
    ctx.record(
        "allowlist-refresh",
        f"refresh due; {len(candidates)} uncovered shape(s) mined from "
        f"{read} session(s); {stamped}",
        ok=rc == 0,
        # A zero finding count is clean, the stamp included.
        kind=ATTENTION if candidates else CLEAN,
        candidates=candidates,
    )


def cost_day_line(day: str, summary: dict) -> str:
    """One reconciled day, ``10-28: $463 billed, drift +4.5%``: the drift
    guard against the bill, and nothing more. The metered and
    subscription figures are the local-day table's, which leads the section,
    and the friction sentence is the digest's (`digest_calibration`), where
    the fold acts on it."""
    rec = summary.get("reconcile") or {}
    mark = (
        " (provisional)"
        if summary.get("provisional")
        else " FLAGGED"
        if rec.get("flagged")
        else ""
    )
    return (
        f"{day[5:]}: {fleet_cost.money(rec.get('billed_matched', 0.0))} billed, "
        f"drift {fleet_cost.pct(rec.get('drift'))}{mark}"
    )


def local_cost_rows(local: dict) -> list[str]:
    """The local-day table: one line a day, then the seven days'."""
    state = local.get("billed", "")
    rows = [fleet_cost.local_row(row, state) for row in local.get("days", [])]
    rows.append(fleet_cost.local_week(local))
    return rows


def step_cost(ctx: Ctx) -> None:
    # The operator's own day, midnight to midnight in the machine zone, leads
    # the section. A billed column the hourly preference leaves off is a
    # state, not a failed read.
    local = _json_tool(
        ctx,
        "local-cost",
        "fleet_cost.py",
        "local",
        "--json",
        ok_rcs=(0,),
        timeout=TIMEOUT_COST,
    )
    sessions = None
    if local is not None:
        rows = local_cost_rows(local)
        sessions = stored_sessions(ctx.base, local)
        ctx.record(
            "local-cost",
            fleet_cost.local_heading(local),
            ok=local.get("billed", "") in ("ok", fleet_cost.HOURLY_OFF)
            and not local.get("unreadable_transcripts"),
            days=rows,
            # The COST block's table is drawn from the structured days.
            table=local,
            sessions=sessions,
        )
    # Exit 1 is a settled day flagged: a finding the report carries, not a
    # failed read. Exit 2 (an AWS error, expired credentials included) is. A
    # failed AWS preflight skips the reconcile alone: the local-day table
    # above meters transcripts and only marks its billed column unread.
    aws_down = (ctx.data.get("auth") or {}).get("aws")
    if aws_down:
        ctx.record("fleet-cost", f"skipped — {aws_down}", False, gated=True)
        report = None
    else:
        report = _json_tool(
            ctx,
            "fleet-cost",
            "fleet_cost.py",
            "reconcile",
            "--json",
            timeout=TIMEOUT_COST,
        )
    if report is not None:
        ctx.data["fleet_cost"] = report
        days = sorted(report.get("days", {}).items())
        flagged = [
            d
            for d, s in days
            if not s.get("provisional") and (s.get("reconcile") or {}).get("flagged")
        ]
        # An unreadable transcript drops its spend from the meter, so a low
        # metered total would otherwise pass as a clean day.
        unreadable = report.get("unreadable_transcripts") or 0
        line = (
            f"{len(flagged)} settled day(s) flagged past "
            f"{report.get('tolerance', 0):.0%} drift"
        )
        if unreadable:
            line += f"; {unreadable} unreadable transcript(s) not metered"
        ctx.record(
            "fleet-cost",
            line if days else "reconcile reported no day",
            ok=bool(days) and not unreadable,
            kind=ATTENTION if flagged else CLEAN,
            days=[cost_day_line(d, s) for d, s in days],
            drift=drift_line(report, days, flagged, (sessions or {}).get("dev_day")),
        )
    step_credits(ctx, aws_down)
    step_database(ctx, aws_down)
    step_spend_guard(ctx, aws_down)


def credits_reply(out: str) -> dict:
    """The credits read's JSON when it has the balance's shape (or says no
    credit is live), else the block's one-row error."""
    unexpected = {"error": "unexpected credits response"}
    try:
        parsed = json.loads(out)
    except ValueError as exc:
        return {**unexpected, "detail": str(exc)}
    if isinstance(parsed, dict) and (
        parsed.get("live") == 0 or set(CREDITS_KEYS) <= parsed.keys()
    ):
        return parsed
    return unexpected


def step_credits(ctx: Ctx, aws_down: str | None) -> None:
    """The CREDITS block's read: the live AWS credits left. It never fails the
    pass and is never a finding: a read that fails is the block's one row, and
    the step is rendered nowhere else."""
    if aws_down:
        read = {"error": "not logged in to AWS"}
    else:
        rc, out, err = ctx.tool(
            "fleet_cost.py", "credits", "--json", timeout=TIMEOUT_COST
        )
        if rc == 0:
            read = credits_reply(out)
        else:
            why = first_line(err).removeprefix("fleet_cost: ")
            read = {"error": why or f"fleet_cost.py exited {rc}"}
    ctx.record(
        CREDITS_STEP,
        read.get("error") or f"{read.get('live', 0)} live credit(s)",
        credits=read,
    )


def step_database(ctx: Ctx, aws_down: str | None) -> None:
    """The DATABASE block's reads: the node database's dollars
    (``db_cost.py``), then the readings reader's report directly beneath them
    (``db_readings.py``). With no AWS login it is one line; it never fails the
    pass and is never a finding, and is rendered nowhere else."""
    lines: list[str] = []
    if aws_down:
        lines.append("not logged in to AWS")
    else:
        for tool in ("db_cost.py", "db_readings.py"):
            rc, out, err = ctx.tool(tool, timeout=TIMEOUT_COST)
            if rc == 0:
                lines += [ln.rstrip() for ln in out.splitlines() if ln.strip()]
            else:
                lines.append(first_line(err) or f"{tool} exited {rc}")
    ctx.record(
        DATABASE_STEP,
        lines[0] if lines else "no database lines",
        database=lines,
    )


def step_spend_guard(ctx: Ctx, aws_down: str | None) -> None:
    """The spend cap's two lines: yesterday's Bedrock gross before credits
    beside the estimate and the cap, and the rate-ceiling check against the
    configured models. Both read through `fleet_cost.py guard`; with no AWS
    login, each says it did not run. Neither writes anything."""
    if aws_down:
        for step in ("spend-cap", "rate-ceiling"):
            ctx.record(step, f"did not run — {aws_down}", False, gated=True)
        return
    guard = _json_tool(ctx, "spend-cap", "fleet_cost.py", "guard", "--json")
    if guard is None:
        # Gated: the spend-cap row's item retries the cost step, this row with it.
        ctx.record(
            "rate-ceiling",
            "did not run — the spend-cap read failed",
            False,
            gated=True,
        )
        return
    # A failed spend read fails its own row; the ceiling row below still reports.
    ctx.record(
        "spend-cap",
        guard.get("spend_line", "no spend line"),
        not guard.get("spend_error"),
    )
    ceiling = guard.get("ceiling") or {}
    ctx.record(
        "rate-ceiling",
        ceiling.get("line", "no ceiling line"),
        kind=ATTENTION if ceiling.get("flagged") else CLEAN,
        findings=ceiling.get("steps") or [],
        offers=ceiling.get("offers") or {},
        # Whether anything is left that a tick cannot write.
        by_hand=bool(
            ceiling.get("short")
            or ceiling.get("none")
            or not (ceiling.get("models") or ceiling.get("offers"))
        ),
    )


def drift_line(
    report: dict, days: list, flagged: list[str], dev_day: str | None = None
) -> str:
    """The COST block's one drift line: the flagged settled days, or the
    figure of ``dev_day`` (the table's last dev session; the newest day when
    the reconcile holds none such) when none is flagged, ``drift: no settled
    day past 15% (11-29 at -12.0%, provisional)``."""
    tolerance = f"{report.get('tolerance', 0):.0%}"
    drift = {d: (s.get("reconcile") or {}).get("drift") for d, s in days}
    if flagged:
        named = ", ".join(f"{d[5:]} at {fleet_cost.pct(drift[d])}" for d in flagged)
        text = f"drift: {len(flagged)} settled day(s) past {tolerance} ({named})"
    elif days:
        day, summary = next((d for d in days if d[0] == dev_day), days[-1])
        mark = ", provisional" if summary.get("provisional") else ""
        text = (
            f"drift: no settled day past {tolerance} "
            f"({day[5:]} at {fleet_cost.pct(drift[day])}{mark})"
        )
    else:
        text = "drift: reconcile reported no day"
    unreadable = report.get("unreadable_transcripts") or 0
    if unreadable:
        text += f"; {unreadable} unreadable transcript(s) not metered"
    return text


def digest_calibration(ctx: Ctx) -> dict:
    """The digest's rate-calibration input: the cost step's reconcile figure
    for the last settled day, and that day's billed per-million rates."""
    report = ctx.data.get("fleet_cost")
    if report is None:
        return {"error": "the fleet-cost read failed this pass"}
    days = report.get("days") or {}
    settled = sorted(d for d, s in days.items() if not s.get("provisional"))
    if not settled:
        return {"error": "the fleet-cost read reported no settled day"}
    day = settled[-1]
    out = {
        "day": day,
        "tolerance": report.get("tolerance", fleet_cost.DEFAULT_TOLERANCE),
        "reconcile": days[day].get("reconcile") or {},
        # The settled day's friction, which left the reconcile line for the
        # digest the fold reads. Only this day's: on a by-hand multi-day
        # catch-up the other days' friction is not carried.
        "friction": days[day].get("friction"),
    }
    # Exit 1 is a row that misses its bill: a finding the digest flags.
    rc, stdout, err = ctx.tool(
        "fleet_cost.py", "rates", day, "--json", timeout=TIMEOUT_COST
    )
    try:
        if rc not in (0, 1):
            raise ValueError(first_line(err) or f"exit {rc}")
        out["rates"] = json.loads(stdout)
    except ValueError as e:
        out["rates_error"] = f"fleet_cost rates failed: {first_line(str(e))}"
    return out


def record_true_up(ctx: Ctx, calibration: dict) -> None:
    """Append the settled day's row to the true-up record (``true_up.py``),
    with the rates line to paste for each billed model unrated or missed.

    Only this pass's own default settled day, which `digest_calibration`
    takes from the default reconcile window, and never a provisional one. A
    failed AWS read writes no row and says so."""
    why = calibration.get("error") or calibration.get("rates_error")
    reconcile = calibration.get("reconcile") or {}
    if not why and reconcile.get("billed_matched") is None:
        why = "the settled day carried no reconcile figure"
    day = calibration.get("day")
    settled_by = (ctx.now.date() - timedelta(days=2)).isoformat()
    if not why and not (isinstance(day, str) and day <= settled_by):
        why = f"{day} is not a settled day"
    if why:
        ctx.record("true-up", f"no row written — {why}", ok=False)
        return
    row = true_up.build_row(day, reconcile, calibration.get("rates") or {})
    path = ctx.true_up_path or true_up.record_path(ctx.base)
    try:
        true_up.upsert(path, row)
    except OSError as e:
        ctx.record("true-up", f"no row written — {first_line(str(e))}", ok=False)
        return
    paste = true_up.paste_lines(row)
    ctx.record(
        "true-up",
        f"{day} recorded, drift {fleet_cost.pct(row['drift'])}"
        + (" FLAGGED" if row["flagged"] else ""),
        kind=ATTENTION if paste else CLEAN,
        parts=paste,
    )


def step_digest(ctx: Ctx) -> None:
    """Write the day's session digest (``session_metrics.py digest``) over
    every transcript since the last digest closed its window; the previous
    stamped pass seeds the first one."""
    # Built before the file exists, so a raise here leaves nothing behind.
    calibration = digest_calibration(ctx)
    # Before the digest runs, which reads the record into its header.
    record_true_up(ctx, calibration)
    with tempfile.NamedTemporaryFile(
        "w", suffix=".json", prefix="startup-calibration-", delete=False
    ) as handle:
        json.dump(calibration, handle)
    # The CI section reads the merge queue through `gh`; a failed preflight
    # drops it rather than the whole digest.
    gh_down = (ctx.data.get("auth") or {}).get("gh")
    args = ["digest", "--base", str(ctx.base), "--calibration", handle.name]
    if not gh_down:
        args.append("--ci")
    if ctx.data.get("previous_run"):
        args += ["--since", ctx.data["previous_run"]]
    try:
        summary = _json_tool(
            ctx,
            "digest",
            "session_metrics.py",
            *args,
            ok_rcs=(0,),
            timeout=TIMEOUT_DIGEST,
        )
    finally:
        os.unlink(handle.name)
    if summary is None:
        return
    path = Path(summary.get("path") or "")
    if path.is_relative_to(ctx.base):
        path = path.relative_to(ctx.base)
    parts = [
        f"Bedrock {fleet_cost.money(summary.get('bedrock', 0.0))}",
        f"subscription {fleet_cost.money(summary.get('subscription', 0.0))}"
        f" {fleet_cost.sm.NOT_BILLED}",
        f"{summary.get('flagged', 0)} flagged line(s)",
        str(path),
    ]
    if gh_down:
        parts.append("CI section skipped (gh auth)")
    ctx.record(
        "digest",
        f"{summary.get('sessions', 0)} session(s)",
        ok=bool(summary.get("path")),
        kind=CHANGED,
        parts=parts,
    )


def index_lines(memory_dir: Path) -> str:
    """``MEMORY.md``'s non-blank line count, said every run: the memory posture
    is a minimal store, so the figure should fall run over run."""
    try:
        text = (memory_dir / "MEMORY.md").read_text(encoding="utf-8")
    except OSError:
        return "MEMORY.md unreadable"
    return f"MEMORY.md {sum(1 for ln in text.splitlines() if ln.strip())} line(s)"


def step_memory(ctx: Ctx) -> None:
    memory_dir = (
        (ctx.projects or prune_conversations.projects_root())
        / prune_conversations.slugify(ctx.base)
        / "memory"
    )
    count = index_lines(memory_dir)
    gate = _json_tool(
        ctx, "memory", "memory_scan_gate.py", "check", str(memory_dir), ok_rcs=(0,)
    )
    if gate is None:
        return
    if not gate.get("scan"):
        ctx.record("memory", f"audit not due ({gate.get('reason')}); {count}")
        return
    rc, out, err = ctx.tool(
        "memory_audit.py", str(memory_dir), "--repo-root", str(ctx.base)
    )
    if rc != 0:
        ctx.record("memory", f"audit failed: {first_line(err)}", False)
        return
    # The audit closes with its own `memory-audit | …` summary; only the lines
    # above it are findings.
    findings = [
        ln
        for ln in out.splitlines()
        if ln.strip() and not ln.startswith("memory-audit |")
    ]
    rc, _, err = ctx.tool("memory_scan_gate.py", "record", str(memory_dir))
    stamp = "" if rc == 0 else f"; gate stamp failed: {first_line(err)}"
    ctx.record(
        "memory",
        f"audit ran: {len(findings)} finding(s); {count}{stamp}",
        ok=rc == 0,
        # A zero finding count is clean, the audit's run included.
        kind=ATTENTION if findings else CLEAN,
        findings=findings,
    )


def step_purge(ctx: Ctx) -> None:
    args = ["--dropset-repo", str(ctx.base)]
    for branch in ctx.data.get("open_branches", []):
        args += ["--protected-branch", branch]
    # Only an ACTUAL removal frees a slug early; a dry run's worktrees still
    # exist, and the purge keeps any existing worktree's slug anyway.
    pruned = ctx.data.get("pruned") or {}
    if not pruned.get("dry_run", True):
        for r in pruned.get("removed", []):
            # One token with `=`: a slug of an absolute path starts with "-",
            # which argparse would read as a flag, not as this option's value.
            slug = prune_conversations.slugify(Path(r["path"]))
            args.append(f"--completed-slug={slug}")
    # A launch marker goes only once its issue is resolved, so an unread
    # status passes no number and keeps every marker.
    held = None
    numbers = substrate_purge.marker_numbers(ctx.base)
    try:
        status = ctx.lookup(numbers) if numbers else {}
    except Exception as e:  # noqa: BLE001 — any lookup failure keeps them
        status = {}
        held = f"launch markers held: Linear unreachable ({first_line(str(e))})"
    resolved = sorted(n for n, kind in status.items() if kind in RESOLVED_TYPES)
    if resolved:
        args.append("--resolved-issues=" + ",".join(map(str, resolved)))
    rc, out, err = ctx.tool("prune_conversations.py", *args)
    if rc != 0:
        ctx.record("purge", f"dry run failed: {first_line(err)}", False)
        return
    # The manifest's group lines (two-space indent, a count and MB), one part
    # each, so every bucket reaches the report by name.
    parts = []
    for ln in out.splitlines():
        if "TOTAL to free" in ln:
            break
        if ln.startswith("  ") and not ln.startswith("   "):
            parts.append(ln.strip())
    if held:
        parts.append(held)
    total = next(
        (
            ln.split(":", 1)[1].strip()
            for ln in out.splitlines()
            if "TOTAL to free" in ln
        ),
        "nothing",
    )
    try:
        free_mb = float(total.split()[0])
    except (ValueError, IndexError):
        free_mb = 0.0
    # Clean whatever it would free: the apply is the auditor's ask either way.
    ctx.record(
        "purge",
        f"{total} to free (apply is the auditor's ask)",
        # The figure the item's floor reads, and the dry run's own arguments,
        # which its apply repeats — offered only when the open-PR set was
        # read, since an unread one would drop every `--protected-branch`.
        free_mb=free_mb,
        apply_args=args,
        protected="open_branches" in ctx.data,
        parts=parts,
    )


def step_disk(ctx: Ctx) -> None:
    # After the prune, so a worktree it just removed is never a suspect bucket.
    report = _json_tool(
        ctx, "disk", "disk_report.py", "--repo", str(ctx.base), "--json", ok_rcs=(0,)
    )
    if report is None:
        return
    buckets = report.get("items") or []
    # A timed-out probe makes no item, so the count keeps a report whose probes
    # all ran out of time from reading as a clean disk.
    unavailable = report.get("unavailable") or 0
    line = (
        f"{report.get('headline', 'Disk: free space unknown')};"
        f" {len(buckets)} bucket(s) to clear"
    )
    if unavailable:
        line += f"; {unavailable} probe(s) unavailable"
    ctx.record(
        "disk",
        line,
        kind=ATTENTION if buckets or unavailable else CLEAN,
        buckets=buckets,
    )


def step_deps(ctx: Ctx) -> None:
    # Exit 1 is advisories found and 2 a failed scanner; both still print the
    # JSON, and on 2 its line names the failed scanner. No `--install`: an
    # absent cargo-audit is a failed-scanner line, never an unwatched build.
    data = _json_tool(
        ctx,
        "deps",
        "deps_audit.py",
        "--json",
        "--state",
        str(deps_state_path(ctx.base)),
        "--advisories-out",
        str(deps_advisories_path(ctx.base)),
        ok_rcs=(0, 1, 2),
        timeout=TIMEOUT_DEPS,
    )
    if data is None:
        return
    # A standing advisory nobody can score is noise; a new one, or a live one
    # with a rating, is the operator's to ignore or fix. The live rows of the
    # advisory list, since `--json` drops `findings` without `--full`; a tool
    # too old to print the list still falls back to `findings`.
    new = (data.get("delta") or {}).get("new")
    if "advisories" in data:
        live = [a for a in data["advisories"] or [] if not a.get("ignored")]
    else:
        live = data.get("findings", [])
    rated = [f for f in live if f.get("severity") not in UNRATED]
    # A pin whose comment is wrong, or unreadable, hides its advisories.
    # A stale base image is a newer build waiting, the image's advisory.
    pins = (
        data.get("mismatched_pins")
        or data.get("unchecked_pins")
        or data.get("stale_images")
    )
    # The head on the step line, the delta, ignores and failures listed under
    # it; a tool too old to split its line still prints it whole.
    ctx.record(
        "deps",
        data.get("head") or data["line"],
        ok=not data.get("errors"),
        kind=ATTENTION if new or rated or pins else CLEAN,
        parts=data.get("parts") if data.get("head") else [],
    )


def step_config(ctx: Ctx) -> None:
    # The dev config file against its manifest. Exit 1 is a missing required
    # row, a manifest name the shell profile sets or an unreadable file, which
    # still prints the JSON; the line leads with it. An untracked key also
    # exits 1 and leads the line, but is the operator's to track or delete,
    # so it is no failed read. Names only, never a
    # model id or a secret reference.
    data = _json_tool(ctx, "config", "dev_config.py", "compare", "--json")
    if data is None:
        return
    # The tool's line leads with its own name, which the report's column says.
    ctx.record(
        "config",
        data["line"].removeprefix("config: "),
        ok=not (data["missing"] or data.get("profile") or data.get("error")),
        # A missing row is the operator's to set in the file, not a failed read.
        config_missing=bool(data["missing"]),
        # Optional rows the file omits: the file should show every row.
        config_unset=data.get("unset") or [],
        profiles=aws_profiles(ctx, data.get("unset") or []),
    )


def _configured_models() -> dict[str, str] | None:
    """The dev config's id per tier; ``None`` when the file cannot be read."""
    try:
        return models_check.configured_ids()
    except dev_config.DevConfigError:
        return None


def tier_rows(configured: dict[str, str] | None, report: dict | None) -> list[dict]:
    """One row per role tier: the configured id and what the model check found.
    ``report`` is ``None`` when the check did not run or failed."""
    found = report or {}
    unreachable = {r["tier"] for r in found.get("failures") or []}
    newer = {r["tier"]: r.get("to", "?") for r in found.get("proposals") or []}
    disabled = {r["tier"] for r in found.get("not_enabled") or []}
    # A check that proves each tier can be called names those it could not.
    uncallable = {r["tier"] for r in found.get("uncallable") or []}
    unproven = {r["tier"] for r in found.get("unproven") or []}
    rows = []
    for tier in models_check.TIERS:
        model = (configured or {}).get(tier)
        if configured is None:
            status = "config unreadable"
        elif not model:
            status = "unset"
        elif report is None:
            status = "not checked"
        elif models_check.parse(model) is None:
            status = "not checked (an alias)"
        elif tier in unreachable:
            status = "unreachable"
        elif tier in newer:
            status = f"newer exists: {newer[tier]}"
            if tier in disabled:
                status += " (not enabled)"
        else:
            status = "current"
        if tier in uncallable:
            status += ", not callable"
        elif tier in unproven:
            status += ", not proven callable"
        rows.append({"tier": tier, "model": model or "-", "status": status})
    return rows


def model_lines(steps: list[dict], doc: bool) -> list[str]:
    """The model check's per-tier rows; empty when the step did not run."""
    step = next((s for s in steps if s["step"] == "models"), None)
    rows = (step or {}).get("tiers")
    if not rows:
        return []
    cells = [[r["tier"], r["model"], r["status"]] for r in rows]
    if doc:
        return [one_line(f"- {t}: {m}, {status}") for t, m, status in cells]
    return digest_tables.table(["Tier", "Model", "Status"], cells, 3)


# The role each unset AWS profile key is meant to resolve to (aws-infra.md →
# Agent Toolkit for AWS: the agent's own role, and the admin login).
PROFILE_ROLES = {
    "aws.profile": "PowerUserAccess",
    "aws.admin_profile": "AdministratorAccess",
}


def aws_profiles(ctx: Ctx, unset: list[dict]) -> dict[str, str]:
    """``{key: profile}`` for each unset AWS profile key exactly one of this
    machine's SSO profiles resolves to the role of. None or several is unclear,
    and offers nothing. Reads the CLI's local config only."""
    wanted = [u["key"] for u in unset if u.get("key") in PROFILE_ROLES]
    if not wanted:
        return {}
    rc, out, _ = ctx.run(["aws", "configure", "list-profiles"], TIMEOUT_PREFLIGHT)
    if rc != 0:
        return {}
    roles: dict[str, list[str]] = {}
    for name in filter(None, (line.strip() for line in out.splitlines())):
        rc, role, _ = ctx.run(
            ["aws", "configure", "get", "sso_role_name", "--profile", name],
            TIMEOUT_PREFLIGHT,
        )
        if rc == 0:
            roles.setdefault(role.strip(), []).append(name)
    return {
        key: roles[PROFILE_ROLES[key]][0]
        for key in wanted
        if len(roles.get(PROFILE_ROLES[key], [])) == 1
    }


def step_models(ctx: Ctx) -> None:
    # The dev config's model ids against the Bedrock account's inference
    # profiles. Exit 1 is an unreachable or uncallable configured id, which
    # still prints the JSON. Report-only: each proposal is a ticked item.
    aws_down = (ctx.data.get("auth") or {}).get("aws")
    if aws_down:
        ctx.record(
            "models",
            f"skipped — {aws_down}",
            False,
            gated=True,
            tiers=tier_rows(_configured_models(), None),
        )
        return
    data = _json_tool(
        ctx, "models", "models_check.py", "check", "--json", timeout=TIMEOUT_COST
    )
    if data is None:
        ctx.steps[-1]["tiers"] = tier_rows(_configured_models(), None)
        return
    keys = ("failures", "uncallable", "unproven", "proposals", "global")
    found = any(data[k] for k in keys)
    ctx.record(
        "models",
        data["line"],
        kind=ATTENTION if found else CLEAN,
        failures=data["failures"],
        uncallable=data["uncallable"],
        unproven=data["unproven"],
        proposals=data["proposals"],
        cheaper=data["global"],
        not_enabled=data["not_enabled"],
        tiers=tier_rows(_configured_models(), data),
    )


def step_stores(ctx: Ctx) -> None:
    # Every local-state entry against the store manifest. Exit 1 is an unknown
    # entry, which still prints the JSON. Report-only: nothing it names is
    # deleted; each is the operator's to give a store or trace to its writer.
    args = ["--repo", str(ctx.base), "--json"]
    if ctx.projects is not None:
        args += ["--projects", str(ctx.projects)]
    data = _json_tool(ctx, "stores", "store_check.py", *args)
    if data is None:
        return
    unknown = [store_check.entry_text(row) for row in data.get("unknown") or []]
    ctx.record(
        "stores",
        data["line"],
        kind=ATTENTION if unknown else CLEAN,
        unknown=unknown,
    )


def step_lanes(ctx: Ctx) -> None:
    # Always applied, whatever `armed` says: the wipe is a cache clean, not a
    # destructive item — it costs the day's first build on
    # each lane a cold dependency build and destroys nothing else, and a lane
    # with a build running on it is held by the tool's own probe.
    #
    # A session's private target directory (`dropset-<issue>`) is the one
    # exception: it goes only once its issue's status type is completed or
    # canceled, the worktree rule, and only on a tick — the pass reports the
    # orphans and its `fix` item applies them. An unreadable status holds every
    # one.
    args = ["--json", "--apply"]
    orphans: list[int] = []
    root = cargo_lanes.target_root(
        ctx.cargo_env if ctx.cargo_env is not None else dict(os.environ)
    )
    numbers = cargo_lanes.private_numbers(root)
    status_note = None
    if not numbers:
        args += ["--closed-issues", ""]
    elif ctx.lookup is not None:
        try:
            status = ctx.lookup(numbers)
        except Exception as e:  # noqa: BLE001 — any lookup failure holds them
            status_note = f"private target dirs held: Linear unreachable ({e})"
        else:
            closed = [n for n in numbers if status.get(n) in RESOLVED_TYPES]
            args += ["--closed-issues", ",".join(map(str, closed))]
            orphans = sorted(closed)
    result = _json_tool(
        ctx, "lanes", "cargo_lanes.py", *args, ok_rcs=(0,), timeout=TIMEOUT_LANES
    )
    if result is None:
        return
    failed = [e for e in result["entries"] if e["action"].startswith("failed")]
    line = cargo_lanes.summary(result)
    if status_note:
        line += f"; {first_line(status_note)}"
    ctx.record(
        "lanes",
        line,
        ok=result.get("probe") == "ok" and not failed and status_note is None,
        kind=CHANGED if result.get("freed") else CLEAN,
        rows=cargo_lanes.rows(result),
        orphans=orphans,
    )


STEPS = (
    ("pull", step_pull),
    ("cli", step_cli),
    ("prs", step_prs),
    ("board", step_board),
    ("prune", step_prune),
    ("notifications", step_notifications),
    # Beside the cleanup it is, and early: the report is cut from the end at
    # its length cap, and a held lane is a line the operator must see.
    ("lanes", step_lanes),
    # Early for the same reason: a missing required knob refuses launches.
    ("config", step_config),
    ("stores", step_stores),
    ("models", step_models),
    ("parked", step_parked),
    ("planning", step_planning),
    ("checks", step_checks),
    ("cost", step_cost),
    ("digest", step_digest),
    ("memory", step_memory),
    ("purge", step_purge),
    ("disk", step_disk),
    ("deps", step_deps),
)

# What each step's progress line names, and the timeout bounding its slowest
# call — so a terminal sitting on one line for minutes says which wait it is.
STEP_LABELS = {
    "pull": ("fast-forward main", f"per-call timeout {TIMEOUT_GIT}s"),
    "cli": ("upgrade the Claude Code CLI", f"per-call timeout {TIMEOUT_BREW}s"),
    "prs": ("terminal and open PR sets", f"per-call timeout {TIMEOUT_GH}s"),
    "board": (
        "the board's verdict per branch",
        f"per-call timeout {linear_api.REQUEST_TIMEOUT}s",
    ),
    "prune": ("prune worktrees and branches", f"per-call timeout {TIMEOUT_TOOL}s"),
    "notifications": (
        "dismiss every PR's notifications",
        f"timeout {TIMEOUT_DISMISS}s",
    ),
    "parked": (
        "parked milestone counts",
        f"per-call timeout {linear_api.REQUEST_TIMEOUT}s",
    ),
    "planning": (
        "Planning document section sizes",
        f"per-call timeout {linear_api.REQUEST_TIMEOUT}s",
    ),
    "checks": ("convention and wiring checks", f"per-call timeout {TIMEOUT_TOOL}s"),
    "cost": (
        "fleet cost, settled and by local day, and the spend guard",
        f"per-call timeout {TIMEOUT_COST}s",
    ),
    "digest": ("session digest", f"per-call timeout {TIMEOUT_DIGEST}s"),
    "memory": ("memory scan gate and audit", f"per-call timeout {TIMEOUT_TOOL}s"),
    "purge": ("transcript-purge dry run", f"per-call timeout {TIMEOUT_TOOL}s"),
    "disk": ("claimable disk buckets", f"timeout {TIMEOUT_TOOL}s"),
    "deps": ("dependency advisories", f"timeout {TIMEOUT_DEPS}s"),
    "lanes": ("report and wipe the cargo lanes", f"timeout {TIMEOUT_LANES}s"),
    "config": ("runtime config vs its manifest", f"timeout {TIMEOUT_TOOL}s"),
    "stores": ("local state vs the store manifest", f"timeout {TIMEOUT_TOOL}s"),
    "models": ("model ids vs the Bedrock profiles", f"timeout {TIMEOUT_COST}s"),
}


# The cleanup half alone — the `prune` subcommand, so a by-hand prune and the
# daily pass apply ONE survival rule rather than two that drift.
PRUNE_STEPS = ("prs", "board", "prune", "notifications")


# The steps each credential gates. Two gates sit inside a step instead, since
# the rest of the step needs no credential: `gh` drops the digest's CI section
# (`step_digest`), and AWS drops the fleet-cost reconcile while the local-day
# table, read from transcripts, still prints (`step_cost`).
# `board` judges the PR set `prs` reads, so a gh failure skips it with gh's
# reason rather than letting it report a second, misleading failure.
GH_STEPS = ("prs", "board", "notifications", "deps")
# `prune` decides on the issue's status type read from Linear, so without the
# key it skips outright, fail closed, rather than reporting nothing to clean.
LINEAR_STEPS = ("board", "prune", "parked", "planning")
REAUTH = {
    "gh": "gh auth login",
    "linear": "set DROPSET_LINEAR_API_KEY in the shell that launches the pass",
    "aws": "aws sso login --use-device-code",
}


def _auth_reason(rc: int, out: str, err: str, what: str) -> str:
    if rc == 124:
        return f"{what} timed out after {TIMEOUT_PREFLIGHT}s"
    lines = [ln.strip() for ln in f"{err}\n{out}".splitlines() if ln.strip()]
    # `gh auth status` leads with a hostname line; the useful one names the
    # failure.
    telling = re.compile(r"invalid|not logged|expired|failed|error|token", re.I)
    why = next((ln for ln in lines if telling.search(ln)), lines[0] if lines else "")
    return f"{what} failed: {why[:160] or f'exit {rc}'}"


def auth_preflight(ctx: Ctx, aws: bool = True) -> dict[str, str | None]:
    """Why each credential family cannot be used this pass, or None when it can:
    ``gh`` (the active account only, so a stale secondary one does not skip
    steps the active one can run), ``linear`` (the key's presence) and, when
    ``aws``, the fleet-cost profile's identity — an expired SSO session is the
    failure that recurs. A pass with no cost step never probes AWS."""
    rc, out, err = ctx.run(
        ["gh", "auth", "status", "--active"], TIMEOUT_PREFLIGHT, str(ctx.base)
    )
    found: dict[str, str | None] = {
        "gh": None if rc == 0 else _auth_reason(rc, out, err, "gh auth status")
    }
    if rc == 0:
        # The scope check reads the same output rather than probing again.
        ctx.data["gh_status"] = f"{out}\n{err}"
    try:
        linear_api.env_var("DROPSET_LINEAR_API_KEY")
        found["linear"] = None
    except linear_api.LinearApiError as e:
        found["linear"] = first_line(str(e))
    if aws:
        try:
            profile = str(dev_config.get("aws.profile") or "").strip()
        except dev_config.DevConfigError as e:
            # Never probe without the profile the operator configured: a probe
            # under the default identity could pass for the wrong account.
            found["aws"] = first_line(str(e))
            return found
        cmd = ["aws", "sts", "get-caller-identity", "--output", "json"]
        if profile:
            cmd += ["--profile", profile]
        rc, out, err = ctx.run(cmd, TIMEOUT_PREFLIGHT, None)
        found["aws"] = (
            None
            if rc == 0
            else _auth_reason(rc, out, err, "aws sts get-caller-identity")
        )
    return found


def scope_check(ctx: Ctx, say: Callable[[str], None]) -> str | None:
    """The gh token's scopes against `gh_scopes.NEEDED`: None when nothing is
    missing (or gh is down, which the auth line already names), else the
    one NEEDS A LOOK line carrying the refresh command. On a terminal a
    missing scope runs the refresh and re-reads; a refresh that fails, is
    abandoned or still leaves a scope missing is the line, never a stop."""
    text = ctx.data.get("gh_status")
    if text is None:
        return None
    verdict, lacking = gh_scopes.check(text)
    ctx.data["gh_scopes"] = verdict
    if verdict != "missing":
        return None
    command = gh_scopes.refresh_command(lacking)
    if ctx.refresh is None:
        return f"gh token lacks {', '.join(lacking)}; run: {command}"
    say(f"startup: auth — gh token lacks {', '.join(lacking)}; running {command}")
    rc = ctx.refresh(gh_scopes.refresh_argv(lacking))
    if rc == 0:
        rc2, out, err = ctx.run(
            ["gh", "auth", "status", "--active"], TIMEOUT_PREFLIGHT, str(ctx.base)
        )
        if rc2 != 0:
            return (
                f"gh scope refresh ran, but the re-read failed (exit {rc2}); "
                f"if still needed, run: {command}"
            )
        verdict, still = gh_scopes.check(f"{out}\n{err}")
        ctx.data["gh_scopes"] = verdict
        if verdict in ("present", "unknown"):
            say("startup: auth — gh scopes refreshed")
            return None
        lacking = still or lacking
        command = gh_scopes.refresh_command(lacking)
        return (
            f"gh token still lacks {', '.join(lacking)} after the refresh; "
            f"run: {command}"
        )
    return (
        f"gh token lacks {', '.join(lacking)}; the refresh exited {rc}; run: {command}"
    )


def interactive_refresh(argv: list[str]) -> int:
    """Run ``argv`` on the inherited terminal, prompts enabled, and wait. An
    interrupt or a missing binary is a non-zero exit, never a raise."""
    env = {k: v for k, v in os.environ.items() if k != "GH_PROMPT_DISABLED"}
    try:
        return subprocess.run(
            argv, env=env, timeout=TIMEOUT_REFRESH, check=False
        ).returncode
    except subprocess.TimeoutExpired:
        return 124
    except KeyboardInterrupt:
        return 130
    except OSError:
        return 127


def preflight_skips(auth: dict[str, str | None]) -> dict[str, str]:
    """Each gated step's skip line, keyed by step name."""
    skips: dict[str, str] = {}
    for family, steps in (("gh", GH_STEPS), ("linear", LINEAR_STEPS)):
        if auth.get(family):
            for name in steps:
                skips[name] = f"skipped — {auth[family]}"
    return skips


def auth_line(auth: dict[str, str | None]) -> tuple[str, bool]:
    down = [f for f in ("gh", "linear", "aws") if auth.get(f)]
    if not down:
        checked = ", AWS identity resolves" if "aws" in auth else ""
        return f"gh signed in, Linear key present{checked}", True
    parts = [f"{auth[f]} (re-authenticate: {REAUTH[f]})" for f in down]
    return "; ".join(parts) + "; what each gates is skipped", False


def clock_text(seconds: float) -> str:
    """``71s`` under a minute, ``4m10s`` past one."""
    whole = int(round(seconds))
    return f"{whole // 60}m{whole % 60:02d}s" if whole >= 60 else f"{whole}s"


def _cells(elapsed: float, expected: float) -> str:
    # A started cell counts (32s of 71s is four cells, the spec's example), but
    # the last one only fills once last time's figure is reached.
    filled = math.ceil(BAR_CELLS * elapsed / expected)
    filled = min(filled, BAR_CELLS if elapsed >= expected else BAR_CELLS - 1)
    return "▓" * filled + "░" * (BAR_CELLS - filled)


def bar_line(
    index: int, total: int, name: str, elapsed: float, expected: float | None
) -> str:
    """The first in-place line, the current step: elapsed against last time,
    the bar full and the counter still running once past it; a bare counter
    with no figure."""
    head = f"startup: [{index}/{total}] {name}"
    if not expected:
        return f"{head} {elapsed:.0f}s"
    return f"{head} {_cells(elapsed, expected)} {elapsed:.0f}s / ~{expected:.0f}s"


def overall_line(elapsed: float, expected: float | None) -> str:
    """The second in-place line: the whole pass against the last one's total."""
    if not expected:
        return f"startup: overall {clock_text(elapsed)}"
    return (
        f"startup: overall {_cells(elapsed, expected)} "
        f"{clock_text(elapsed)} / ~{clock_text(expected)}"
    )


class Live:
    """The two in-place lines — the current step and the whole pass — redrawn
    on a side thread every ``BAR_TICK`` and cleared once the pass ends. Inert
    without ``ctx.live``, which the CLI sets only on a terminal."""

    def __init__(self, ctx: Ctx, total: int, expected: float | None, began: float):
        self.ctx, self.total, self.expected, self.began = ctx, total, expected, began
        self.state: tuple[int, str, float, float | None] | None = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None

    def draw(self) -> None:
        with self.lock:
            if self.ctx.live is None or self.state is None:
                return
            index, name, start, last = self.state
            now = self.ctx.clock()
            self.ctx.live(
                bar_line(index, self.total, name, now - start, last),
                overall_line(now - self.began, self.expected),
            )

    def step(self, index: int, name: str, last: float | None) -> None:
        with self.lock:
            self.state = (index, name, self.ctx.clock(), last)
        self.draw()
        if self.ctx.live is not None and self.thread is None:
            self.thread = threading.Thread(target=self._tick, daemon=True)
            self.thread.start()

    def _tick(self) -> None:
        while not self.stop.wait(BAR_TICK):
            self.draw()

    def close(self) -> None:
        self.stop.set()
        if self.thread is not None:
            self.thread.join()
        if self.ctx.live is not None and self.state is not None:
            self.ctx.live("", "")


def run_pass(ctx: Ctx, only: tuple[str, ...] | None = None) -> dict:
    # Progress is the two in-place lines (`Live`) on stderr, and only on a
    # terminal; stdout stays the report or its JSON twin byte for byte.
    say = ctx.progress or (lambda _line: None)
    chosen = [(n, fn) for n, fn in STEPS if only is None or n in only]
    previous = ctx.data.get("previous_durations") or {}
    # The stamped total is the whole pass's, so only a whole pass compares
    # against it; a `prune` subset names per-step figures alone.
    last_total = ctx.data.get("previous_elapsed") if only is None else None
    skips: dict[str, str] = {}
    if ctx.preflight:
        # Drawn first: the probes can take a timeout each before any step,
        # and cleared before a scope refresh writes its own lines.
        if ctx.live is not None:
            ctx.live("startup: checking the gh, Linear and AWS sign-ins", "")
        try:
            auth = auth_preflight(ctx, aws=any(n == "cost" for n, _ in chosen))
        finally:
            if ctx.live is not None:
                ctx.live("", "")
        ctx.data["auth"] = auth
        line, ok = auth_line(auth)
        scopes = scope_check(ctx, say)
        if ctx.data.get("gh_scopes") == "unknown":
            line += "; gh token scopes unknown (a fine-grained token reports none)"
        ctx.record("auth", line, ok)
        if scopes:
            ctx.record("gh_scopes", scopes, False)
        skips = preflight_skips(auth)
    began = ctx.clock()
    live = Live(ctx, len(chosen), last_total, began)
    durations: dict[str, float] = {}
    log: list[dict] = []
    try:
        for index, (name, fn) in enumerate(chosen, 1):
            # `first`/`last` bound the step's rows in `steps`, which the step
            # log prints for a failed one.
            entry = {
                "index": index,
                "step": name,
                "elapsed": None,
                "crashed": False,
                "first": len(ctx.steps),
            }
            log.append(entry)
            if name in skips:
                ctx.record(name, skips[name], False, gated=True)
                entry["last"] = len(ctx.steps)
                continue
            live.step(index, name, previous.get(name))
            start = ctx.clock()
            try:
                fn(ctx)
            except Exception as e:  # noqa: BLE001 — best-effort: a crash is a line
                entry["crashed"] = True
                ctx.record(
                    name,
                    f"step crashed: {type(e).__name__}: {first_line(str(e))}",
                    False,
                )
            elapsed = ctx.clock() - start
            entry["elapsed"] = round(elapsed, 1)
            entry["last"] = len(ctx.steps)
            # A crashed step's figure would mislead the next bar; it has none.
            if not entry["crashed"]:
                durations[name] = round(elapsed, 1)
    finally:
        live.close()
    total = ctx.clock() - began
    for entry in log:
        rows = ctx.steps[entry["first"] : entry.get("last", len(ctx.steps))]
        # A step the sign-in preflight skipped did not fail: its sign-in did.
        # Nor did one reporting a missing config row, the operator's to set.
        entry["failed"] = entry["crashed"] or any(
            not r.get("ok", True) and not r.get("gated") and not r.get("config_missing")
            for r in rows
        )
    result = {
        "ran_at": ctx.now.isoformat(),
        "armed": ctx.armed,
        "steps": ctx.steps,
        "durations": durations,
        "elapsed": round(total, 1),
        "log": log,
    }
    if last_total is not None:
        result["last_elapsed"] = last_total
    if "auth" in ctx.data:
        result["auth"] = ctx.data["auth"]
    if "parked" in ctx.data:
        result["parked"] = ctx.data["parked"]
    return result


# --- report ----------------------------------------------------------------

_BASENAME_DOT = re.compile(r"(?<=[\w-])\.(?=[A-Za-z][\w-]*)")


def defang(text: str) -> str:
    """Make a line safe for the Planning document's write-mangle rules.

    Linear linkifies a hostname-valid ``name.ext`` and pairs stray asterisks into
    emphasis, so the doc copy swaps the dot for a one-dot leader (U+2024) and the
    asterisk for an operator asterisk (U+2217) — visually the same, inert to the
    markdown. Backticks are dropped (no code spans). Stdout keeps the real text.
    A line that is wholly one of the brief's bold headings keeps its asterisks.
    """
    return "\n".join(
        line if _BOLD_HEADING.match(line) else _defang_line(line)
        for line in text.split("\n")
    )


_BOLD_HEADING = re.compile(r"^\*\*[A-Za-z][A-Za-z -]*\*\*$")


def _defang_line(text: str) -> str:
    text = text.replace("`", "")
    text = text.replace("*", "∗")
    return _BASENAME_DOT.sub("․", text)


# `parts` first: it is the step line itself broken into one item per line (the
# deps and digest steps), so it reads directly under its short head.
LIST_KEYS = (
    "parts",
    "near",
    "flags",
    "skipped",
    "held",
    "ahead",
    "unmatched",
    "dangling",
    "inert",
    "closed",
    "missing",
    "cruft",
    "over_broad",
    "candidates",
    "findings",
    "rows",
    "sections",
)


def one_line(text: object) -> str:
    """Collapse whitespace, so a multi-line git error cannot inject a line that
    reads as a heading — or as the section's end marker — into the report."""
    return " ".join(str(text).split())


def step_kind(step: dict) -> str:
    """The step's recorded kind; a record from before kinds falls back to the
    rule :meth:`Ctx.record` applies."""
    if not step.get("ok", True):
        return ATTENTION
    if step.get("kind"):
        return step["kind"]
    return ATTENTION if any(step.get(k) for k in FINDING_KEYS) else CLEAN


def header_line(result: dict) -> str:
    """``Startup 11-30 07:12, armed, 3m40s (last 3m55s)``, in the machine zone."""
    when = str(result["ran_at"])
    try:
        when = datetime.fromisoformat(when).astimezone().strftime("%m-%d %H:%M")
    except ValueError:
        pass
    parts = [f"Startup {when}", "armed" if result["armed"] else "dry run (disarmed)"]
    if result.get("elapsed") is not None:
        took = clock_text(result["elapsed"])
        if result.get("last_elapsed") is not None:
            took += f" (last {clock_text(result['last_elapsed'])})"
        parts.append(took)
    return ", ".join(parts)


def entry_lines(steps: list[dict], doc: bool) -> list[str]:
    """One line per step, its name in an aligned column (a bullet in the
    document, where Linear collapses the alignment), and its capped lists —
    but a cost step's line alone, its days being the COST block's."""
    width = max((len(s["step"]) for s in steps), default=0)
    out = []
    for s in steps:
        mark = "" if s.get("ok", True) else " (failed)"
        line = one_line(s["line"]) + mark
        out.append(
            f"- {s['step']}: {line}" if doc else f"  {s['step']:<{width}}  {line}"
        )
        if s["step"] in COST_STEPS:
            continue
        lead = "  - " if doc else "      "
        for key in LIST_KEYS:
            items = s.get(key) or []
            cap = len(items) if key in UNCAPPED_KEYS else LIST_CAP
            out += [f"{lead}{one_line(item)}" for item in items[:cap]]
            if len(items) > cap:
                out.append(f"{lead}and {len(items) - LIST_CAP} more")
    return out


# Named days keep their own row whatever they spent: the operator reads them by
# name, and a zero today early in the morning is the usual case. The last dev
# day (the newest complete day with a recorded session) is the other.
NAMED_DAYS = ("today so far",)
DEV_DAY_LABEL = "last dev session"


def _is_zero(row: dict, dev_day: str | None = None) -> bool:
    """A day that folds into a range row: no spend on any column (an unread
    billed figure counts as none), and not a named day or the last dev day."""
    if row.get("label") in NAMED_DAYS or row.get("day") == dev_day:
        return False
    return not (row.get("billed") or row.get("metered") or row.get("subscription"))


def cost_rows(
    table: dict, dev_day: str | None = None
) -> list[tuple[str, list[str], dict]]:
    """``(label, cells, row)`` per local day, a run of zero-spend days one
    range row of dashes; the last row is the seven-day total. The row of
    ``dev_day`` is labelled ``last dev session`` beside its date, never a
    second copy of it."""
    money = fleet_cost.money
    out: list[tuple[str, list[str], dict]] = []
    run: list[dict] = []

    def flush():
        if run:
            first, last = run[0]["day"], run[-1]["day"]
            if first == last:
                label = f"{run[0]['label']} {first[5:]}"
            else:
                tail = last[8:] if first[:7] == last[:7] else last[5:]
                label = f"{first[5:]} to {tail}"
            out.append((label, ["—"] * 3, {}))
            run.clear()

    for row in table.get("days", []):
        if _is_zero(row, dev_day):
            run.append(row)
            continue
        flush()
        label = row["label"]
        if row["day"] == dev_day:
            label = f"{DEV_DAY_LABEL} {row['day'][5:]}"
        elif label not in NAMED_DAYS:
            label = f"{label} {row['day'][5:]}"
        billed = money(row["billed"]) if row["billed"] is not None else "n/a"
        cells = [billed, money(row["metered"]), money(row["subscription"])]
        out.append((label, cells, row))
    flush()
    week = table.get("week") or {}
    billed = money(week["billed"]) if week.get("billed") is not None else "n/a"
    cells = [
        billed,
        money(week.get("metered", 0.0)),
        money(week.get("subscription", 0.0)),
    ]
    # The week's own row, so its by-verb row rides under it.
    out.append((f"{fleet_cost.LOCAL_DAYS} days", cells, {**week, "label": "week"}))
    return out


def cost_caption(table: dict | None, title: str = "COST") -> str:
    """The block's title, which says once what the subscription column is;
    with no ``title``, the bare parenthetical the brief's heading sits over."""
    parts = ["local days"]
    if table:
        state = table.get("billed", "")
        if state == "ok":
            through = table.get("billed_through")
            state = f"billed through {through[5:]}" if through else "nothing billed yet"
        parts = [f"local days, {table.get('zone')}", state]
    return f"{title} ({'; '.join(parts)})".lstrip()


def cost_lines(steps: list[dict], doc: bool, title: str = "COST") -> list[str]:
    """The COST block: the local-day table, then the drift line."""
    by_name = {s["step"]: s for s in steps if s["step"] in COST_STEPS}
    if not by_name:
        return []
    local = by_name.get("local-cost") or {}
    table = local.get("table")
    lines = [cost_caption(table, title)]
    lead = "- " if doc else "  "
    if table:
        dev_day = (local.get("sessions") or {}).get("dev_day")
        rows = cost_rows(table, dev_day)
        heads = ["Day", "Billed", "Metered", "Subscription"]
        if doc:
            for label, cells, _ in rows:
                lines.append(
                    f"- {label}: "
                    + ", ".join(f"{h.lower()} {c}" for h, c in zip(heads[1:], cells))
                )
        else:
            lines += digest_tables.table(heads, [[r[0], *r[1]] for r in rows], 1)
        lines += ["", f"{lead}{SUBSCRIPTION_NOTE}"]
    elif "local-cost" in by_name:
        lines.append(lead + "no local-day table this run")
    fleet = by_name.get("fleet-cost")
    if fleet:
        drift = fleet.get("drift") or f"drift: {one_line(fleet['line'])}"
        lines.append(lead + drift.replace("drift:", "Drift:", 1))
    sessions = local.get("sessions")
    if sessions:
        lines += [""] + session_lines(sessions, doc)
    elif table:
        lines += ["", lead + "Sessions: none recorded in the last 7 days"]
    return lines


SUBSCRIPTION_NOTE = "Subscription is priced at Bedrock rates and is not billed."


def session_lines(sessions: dict, doc: bool) -> list[str]:
    """The Sessions table over the recorded day and week, the digest renderer's
    (:func:`digest_tables.day_lines`); in the document copy each row is one
    list item."""
    lines = digest_tables.day_lines(
        sessions["date"],
        sessions["day"],
        week=sessions["week"],
        week_label=sessions.get("week_label", "7 days"),
    )
    share = digest_tables.claude_share(
        sessions["date"],
        sessions["day"],
        sessions["week"],
        week_label=sessions.get("week_label", "7 days"),
    )
    if not doc:
        return [*lines, *([""] + share if share else [])]

    # The title and the column heads stay plain; each row is one item.
    def items(block: list[str]) -> list[str]:
        return [*block[:2], *(f"- {line.strip()}" for line in block[2:])]

    return [*items(lines), *([""] + items(share) if share else [])]


SESSION_FIELDS = (
    "session_id",
    "role",
    "kind",
    "model",
    "substrate",
    "turns",
    "window_dollars",
)


# Far past the cycles any one day reaches.
MAX_DAILY_CYCLES = 64


def daily_runs(days: list[str]) -> dict[str, str]:
    """``{session id: run}`` for every cycle a cycling daily role could have
    taken on a launch day in ``days`` or the two before (a run may outlive its
    day). A daily role's id is a hash of role, launch day and cycle
    (:func:`resolve_session.daily_session_id`), so each cycle of one run maps
    to the same ``<role>-<YYYYMMDD>``. The display name cannot do this: it
    holds only the day of the month and the digest does not store it."""
    dates = {datetime.fromisoformat(d).date() for d in days}
    dates |= {d - timedelta(days=n) for d in dates for n in (1, 2)}
    runs = {}
    for date in (f"{d:%Y%m%d}" for d in dates):
        for role in resolve_session.CYCLING_KINDS:
            for cycle in range(MAX_DAILY_CYCLES):
                sid = resolve_session.daily_session_id(role, date, cycle)
                runs[sid] = f"{role}-{date}"
    return runs


def stored_sessions(base: Path, table: dict) -> dict | None:
    """The sessions of the last dev day (the newest complete day whose digest
    holds a session, named ``dev_day``) and of the seven complete days, read
    from the stored digests; ``None`` when no digest holds any. A digest from
    before the role-and-model record leaves no fields, which read as a plain
    task."""
    days = [r["day"] for r in table.get("days", []) if r.get("label") != "today so far"]
    if not days:
        return None
    directory = base / session_digest.DIGEST_DIR
    runs = daily_runs(days)
    by_day: dict[str, list[dict]] = {}
    week, loaded = [], 0
    for date in days:
        try:
            twin = session_digest.load_twin(directory / f"digest-{date}.json")
            found = twin.get("sessions") or []
        except (OSError, ValueError, AttributeError, TypeError):
            continue
        loaded += 1
        for s in found:
            if not isinstance(s, dict):
                continue
            record = {k: s.get(k) for k in SESSION_FIELDS}
            # An older digest names the verb only: the role, without a kind.
            verb = s.get("verb")
            if record["role"] is None and verb in session_digest.ROLES:
                record["role"] = verb
            record["run"] = runs.get(record["session_id"])
            week.append(record)
            by_day.setdefault(date, []).append(record)
    if not week:
        return None
    dev_day = max(by_day)
    label = "7 days" if loaded == len(days) else f"7 days ({loaded} of {len(days)})"
    return {
        "date": dev_day[5:],
        "dev_day": dev_day,
        "day": by_day[dev_day],
        "week": week,
        "week_label": label,
    }


def database_lines(rows: list[str], doc: bool) -> list[str]:
    """The DATABASE block; ``doc`` swaps the indent for bullets, where Linear
    collapses the alignment."""
    if doc:
        return ["DATABASE"] + [f"- {r.strip()}" for r in rows]
    return ["DATABASE"] + [f"  {r}" for r in rows]


def render(
    result: dict,
    cap: int = REPORT_CHAR_CAP,
    doc: bool = False,
    notes: tuple[str, ...] | list[str] = (),
) -> str:
    """The report, grouped by what the reader does with a line: NEEDS A LOOK,
    DONE, COST, CLEAN. One renderer for both copies; ``doc`` swaps the aligned
    columns for bullets and the cost table for one line per day, since Linear
    collapses the alignment. ``notes`` (the pre-launch's own lines) sit above
    the first block. The cap cuts from the bottom, so the order is the
    priority."""
    steps = result["steps"]
    lines = [header_line(result), ""]
    if notes:
        lines += [one_line(n) for n in notes] + [""]
    look = [s for s in steps if step_kind(s) == ATTENTION]
    rest = [
        s for s in steps if s["step"] not in (*COST_STEPS, CREDITS_STEP, DATABASE_STEP)
    ]
    done = [s for s in rest if step_kind(s) == CHANGED]
    clean = [s["step"] for s in rest if step_kind(s) == CLEAN]
    if look:
        lines.append(f"NEEDS A LOOK ({len(look)})")
        lines += entry_lines(look, doc)
        lines.append("")
    if done:
        lines.append(f"DONE ({len(done)})")
        lines += entry_lines(done, doc)
        lines.append("")
    # Above COST: the cap cuts from the bottom.
    models = model_lines(steps, doc)
    if models:
        lines += ["MODELS", *models, ""]
    cost = cost_lines(steps, doc)
    if cost:
        lines += cost + [""]
    credits = next((s for s in steps if s["step"] == CREDITS_STEP), None)
    if credits:
        lines += fleet_cost.render_credits(credits.get("credits") or {}, doc) + [""]
    database = next((s for s in steps if s["step"] == DATABASE_STEP), None)
    if database and database.get("database"):
        lines += database_lines(database["database"], doc) + [""]
    roll = f"CLEAN ({len(clean)}): " + (", ".join(clean) or "none")
    if doc:
        lines.append(roll)
    else:
        lines += textwrap.wrap(
            roll, WRAP, subsequent_indent="  ", break_on_hyphens=False
        )
    # The backstop under the short layouts above: a path or an error no layout
    # bounds still wraps at the column cap, in either copy, never mid-word.
    text = "\n".join(line_width.fit_all(lines)).rstrip("\n")
    if len(text) > cap:
        text = text[: cap - 40].rsplit("\n", 1)[0] + "\n(report truncated at the cap)"
    return text


# --- auditor items ---------------------------------------------------------

# The step a row's `failed` item runs again: a check or cost row is one of
# several its step records, and the true-up row is the digest step's.
ROW_STEP = {
    **dict.fromkeys(
        (
            "convention-refs",
            "hook-wiring",
            "fail-open",
            "deny-rules",
            "inline-deny",
            "mcp-servers",
            "skill-size",
            "allowlist",
            "allowlist-user",
            "allowlist-refresh",
        ),
        "checks",
    ),
    **dict.fromkeys(
        (
            "local-cost",
            "fleet-cost",
            "credits",
            "database",
            "spend-cap",
            "rate-ceiling",
        ),
        "cost",
    ),
    "true-up": "digest",
    # The PR set and the board's verdict feed the prune, which runs them first
    # (`STEP_NEEDS`), so a retry of either sees its effect through.
    **dict.fromkeys(("prs", "board"), "prune"),
}


def tool_argv(name: str, *args: str) -> list[str]:
    """A committed tool's command, run from the base repo root."""
    return ["python3", f".claude/tools/{name}", *args]


def _item(row: str, kind: str, text: str, command=None, detail=None) -> dict:
    out = {"row": row, "kind": kind, "text": one_line(text)}
    if command is not None:
        out["command"] = command
    if detail:
        out["detail"] = [one_line(d) for d in detail]
    return out


def _rerun(row: str) -> list[str]:
    # The document write is the whole pass's last act, so its retry is a pass.
    if row == "planning document":
        return tool_argv("startup.py", "run")
    return tool_argv("startup.py", "step", ROW_STEP.get(row, row))


def _listed(kind: str, key: str, suffix: str = ""):
    """One ``kind`` item for a row whose ``key`` list is non-empty, the list
    as its detail; ``suffix`` says why it matters and the one action."""

    def rule(s: dict) -> list[dict]:
        if not s.get(key):
            return []
        text = f"{s['step']}: {s['line']}{suffix}"
        return [_item(s["step"], kind, text, detail=s[key])]

    return rule


def _allowlist(s: dict) -> list[dict]:
    """One `fix` per cruft rule, each the rule's removal from its file. An
    over-broad rule is never one: its removal waits on the order guard
    (`startup_fixes.py plan`), which the auditor's ask reads directly."""
    where = ["--settings", s["settings"]] if s.get("settings") else []
    rules = list(s.get("cruft_rules") or [])
    return [
        _item(
            s["step"],
            FIX,
            f"{s['step']}: remove {rule}",
            tool_argv("allowlist.py", *where, "remove", rule),
        )
        for rule in rules
    ]


def _allowlist_refresh(s: dict) -> list[dict]:
    """One `fix` per mined shape, its allow-rule's add; `add` itself refuses
    an interpreter wildcard."""
    out = []
    for candidate in s.get("candidates") or []:
        shape = candidate.rsplit(" (", 1)[0]
        rule = f"Bash({shape}:*)"
        out.append(
            _item(
                s["step"],
                FIX,
                f"allowlist-refresh: add {rule}",
                tool_argv("allowlist.py", "add", rule),
            )
        )
    return out


def _fix_all(tool: str, verb: str, key: str, what: str):
    """One `fix` running ``tool verb`` over every name in ``key``."""

    def rule(s: dict) -> list[dict]:
        names = s.get(key) or []
        if not names:
            return []
        text = f"{s['step']}: {len(names)} {what}"
        return [_item(s["step"], FIX, text, tool_argv(tool, verb, *names), names)]

    return rule


def _purge(s: dict) -> list[dict]:
    """The apply past the floor — never when the dry run ran without the
    open-PR set, whose branches its arguments would then fail to protect."""
    if (s.get("free_mb") or 0.0) < PURGE_FLOOR_MB or "apply_args" not in s:
        return []
    if not s.get("protected"):
        return []
    command = tool_argv("prune_conversations.py", *s["apply_args"], "--apply")
    return [_item("purge", FIX, f"purge: {s['line']}", command)]


def _attention(
    kind: str, key: str | None = None, suffix: str = "", text_key: str | None = None
):
    """One ``kind`` item for a row recorded ``attention``; its text is the
    row's ``text_key`` field when it has one."""

    def rule(s: dict) -> list[dict]:
        if step_kind(s) != ATTENTION:
            return []
        text = (s.get(text_key) if text_key else None) or (
            f"{s['step']}: {s['line']}{suffix}"
        )
        return [_item(s["step"], kind, text, detail=s.get(key) if key else None)]

    return rule


def _disk(s: dict) -> list[dict]:
    """One item per bucket the disk step reported: a `fix` carries the fixed
    table's pairs (its command, naming its id, is set at numbering), an
    `operator` the exact step."""
    out = []
    for b in s.get("buckets") or []:
        if b.get("kind") == FIX and b.get("fixes"):
            out.append(
                {**_item("disk", FIX, f"disk: {b['text']}"), "fixes": b["fixes"]}
            )
        else:
            out.append(_item("disk", OPERATOR, f"disk: {b['text']}"))
    return out


def _stores(s: dict) -> list[dict]:
    """One `operator` item per entry no store names: a new store to give a
    manifest row and a purge rule, or a leak whose writer to fix."""
    step = (
        "a path a tool wrote that .claude/config/stores.manifest.json does"
        " not list, so nothing purges it; add a row and a purge rule for it"
        " there, or fix the tool that wrote it and delete it"
    )
    return [
        _item("stores", OPERATOR, f"stores: {entry} is {step}")
        for entry in s.get("unknown") or []
    ]


def _config_unset(s: dict) -> list[dict]:
    """One item per optional dev-config row the file omits, so the operator's
    file shows every row. A defaulted row is a `fix`: the tool's `set` writes
    the default explicitly. A row with no default is an `operator` item, its
    value the operator's to supply, never written."""
    out = []
    for u in s.get("config_unset") or []:
        key, default, desc = u["key"], u.get("default"), u.get("desc", "")
        if default is None and key in (s.get("profiles") or {}):
            # The text names the role, never the profile: a profile name can
            # carry an account id, and the text is copied into the report.
            text = (
                f"config: {key} is unset, {desc}; write the one profile that"
                f" resolves to the {PROFILE_ROLES[key]} role"
            )
            value = dev_config.toml_value(s["profiles"][key])
            command = tool_argv("dev_config.py", "set", key, value)
            out.append(_item("config", FIX, text, command))
            continue
        if default is None:
            text = f"config: {key} is unset and has no default, {desc}; set it"
            out.append(_item("config", OPERATOR, text))
            continue
        shown = dev_config.toml_value(default)
        text = f"config: {key} is unset, default {shown}, {desc}; write it"
        out.append(
            _item(
                "config",
                FIX,
                text,
                tool_argv("dev_config.py", "set", key, shown),
            )
        )
    return out


def _model_blocked(tier: str, model: str, state: str) -> dict:
    """The item for a model not proven callable: the enable walk-through, or
    for a state no agreement is known to cure, the operator's own item."""
    reasons = {
        "refused": "Bedrock refuses it under the session's policy, or the id is"
        " bad; an agreement would not help",
        "pending": "its agreement is pending; wait a few minutes and re-run the check",
        "unknown": "no read could settle it; re-run the check",
    }
    why = reasons.get(state)
    if why:
        return _item(
            "models",
            OPERATOR,
            f"models: the {tier} tier's {model} is not callable: {why}",
        )
    return _item(
        "models",
        FIX,
        f"models: walk the operator through enabling {model} for the {tier} tier:"
        " they sign in (`! aws sso login --profile <admin profile>`); the command,"
        " with --profile added, shows price and license and accepts nothing; only"
        " on their yes re-run it with --accept. Calls answer after about 4"
        " minutes",
        tool_argv("models_check.py", "enable", model),
    )


def _models(s: dict) -> list[dict]:
    """The model check's items. An unreachable or unproven id is an `operator`
    item, an uncallable one the enable walk-through. A proposal is a `fix`
    whose command is `models_check.py set` (the tick is the only write, and it
    refuses an uncallable model); one whose model is not proven callable gets
    the blocked item **instead of** the update, which a later run offers. A
    global-profile move is its own tick, the saving and the lost portability
    named."""
    out = []
    for f in s.get("failures") or []:
        out.append(
            _item(
                "models",
                OPERATOR,
                f"models: {f['tier']} is set to {f['id']}, which the account has"
                " no inference profile for; fix the id in the dev config",
            )
        )
    for u in s.get("uncallable") or []:
        out.append(_model_blocked(u["tier"], u["model"], u["state"]))
    for u in s.get("unproven") or []:
        out.append(
            _item(
                "models",
                OPERATOR,
                f"models: could not prove the {u['tier']} tier's {u['id']} is"
                f" callable ({u['detail']}); re-run the check",
            )
        )
    enable = {r["tier"]: r for r in s.get("not_enabled") or []}
    for p in s.get("proposals") or []:
        blocked = enable.get(p["tier"])
        if blocked:
            # The update waits for a later run, after the enable: a tier must
            # never name an id a session cannot yet call.
            state = blocked.get("state", "unsubscribed")
            out.append(_model_blocked(p["tier"], blocked["model"], state))
            continue
        out.append(
            _item(
                "models",
                FIX,
                f"models: update the {p['tier']} tier from {p['from']} to {p['to']}",
                tool_argv("models_check.py", "set", p["tier"], p["to"]),
            )
        )
    for g in s.get("cheaper") or []:
        out.append(
            _item(
                "models",
                FIX,
                f"models: move the {g['tier']} tier from {g['from']} to {g['to']},"
                " the global profile: about 10% cheaper per AWS's cross-Region"
                " inference page, but any region may process the request and the"
                " Bedrock-form id is not portable to the subscription",
                tool_argv("models_check.py", "set", g["tier"], g["to"]),
            )
        )
    return out


def _rate_ceiling(s: dict) -> list[dict]:
    """One `fix` per unrated model the bill prices, writing its rates line, and
    the `operator` item only for what no tick writes."""
    out = [
        _item(
            "rate-ceiling",
            FIX,
            f"rate-ceiling: add the models.rates line for {model}, billed on"
            f" {offer['day']}: "
            + ", ".join(f"{k} {v:g}" for k, v in offer["rates"].items()),
            tool_argv(
                "dev_config.py",
                "set",
                f"models.rates.{model}",
                dev_config.toml_value(offer["rates"]),
            ),
        )
        for model, offer in (s.get("offers") or {}).items()
    ]
    if s.get("by_hand", True):
        out += _attention(OPERATOR, "findings")(s)
    return out


def _board(s: dict) -> list[dict]:
    return [_item("board", HAND, f"board: {f}") for f in s.get("flags") or []]


def _prune(s: dict) -> list[dict]:
    # The dry run's would-remove worktree set rides no item: the auditor's own
    # unasked `prune --apply` (operator ruling) removes it; an idle
    # node_modules drop does ride one `fix` item. What that cannot clear: a
    # live lock or a name that matches nothing. A digest hold goes at the next
    # pass by itself.
    left = list(s.get("skipped") or []) + list(s.get("unmatched") or [])
    items = [_item("prune", HAND, f"prune: {x}") for x in left]
    # An idle tree's node_modules: one `fix`, applied only on a tick; a later
    # resume reinstalls it.
    modules = s.get("modules") or []
    if modules:
        items.append(
            _item(
                "prune",
                FIX,
                f"prune: drop {len(modules)} idle node_modules",
                tool_argv("prune_worktrees.py", "--drop-node-modules"),
                modules,
            )
        )
    if s.get("modules_failed"):
        items.append(
            _item("prune", HAND, f"prune: node_modules drop: {s['modules_failed']}")
        )
    return items


def _lanes(s: dict) -> list[dict]:
    """One ``fix`` applying the private target directories of closed issues,
    the wipe the lanes step only reports until it is ticked."""
    orphans = s.get("orphans") or []
    if not orphans:
        return []
    command = tool_argv(
        "cargo_lanes.py",
        "--json",
        "--apply",
        "--private-apply",
        "--closed-issues",
        ",".join(map(str, orphans)),
    )
    text = "lanes: remove the private target directories of closed issues"
    return [_item("lanes", FIX, text, command, [f"dropset-{n}" for n in orphans])]


# What each operator-routed row adds to its line: why it matters, then the one
# action that clears it. None of these is a tick, since each edits a file the
# operator owns (the dev config, a settings file) or needs a browser.
TRUE_UP_WHY = (
    "; the spend cap prices these models at rates the bill does not match;"
    " paste each listed line under `models.rates` in the dev config"
    " (.claude/config/dev.toml)"
)
DENY_WHY = (
    "; without them a session could read the mainnet keys; add each listed"
    " rule to `permissions.deny` in your user settings (~/.claude/settings.json)"
)
CONFIG_WHY = (
    "; a tool that reads a missing row fails; add each MISSING key to the dev"
    " config (.claude/config/dev.toml), its type and meaning in"
    " .claude/config/dev.manifest.json"
)
SCOPE_WHY = "; the steps that need the scope are skipped until it is granted"
# Each healthy row's items; a row not named here makes none. A failed row is a
# `failed` item before any rule runs.
ROW_RULES: dict[str, Callable[[dict], list[dict]]] = {
    "board": _board,
    "prune": _prune,
    "lanes": _lanes,
    "fleet-cost": _attention(HAND, text_key="drift"),
    "rate-ceiling": _rate_ceiling,
    "true-up": _listed(OPERATOR, "parts", TRUE_UP_WHY),
    "deny-rules": _attention(OPERATOR, "missing", DENY_WHY),
    "hook-wiring": _fix_all(
        "startup_fixes.py", "wire", "inert", "guard(s) cannot fire"
    ),
    "inline-deny": _fix_all(
        "startup_fixes.py", "deny", "missing", "inline-code deny rule(s) missing"
    ),
    "allowlist": _allowlist,
    "allowlist-user": _allowlist,
    "allowlist-refresh": _allowlist_refresh,
    "purge": _purge,
    "disk": _disk,
    "stores": _stores,
    "models": _models,
    "convention-refs": _listed(HAND, "dangling"),
    "fail-open": _listed(HAND, "closed"),
    "mcp-servers": _listed(HAND, "found"),
    "skill-size": _listed(HAND, "near"),
    "planning": _attention(HAND, "sections", ", to the curator's close"),
}


def row_items(s: dict) -> list[dict]:
    """The items one recorded row makes — none when it needs nothing."""
    row, ok = s["step"], s.get("ok", True)
    # A step the sign-in preflight skipped is the sign-in's item, not its own.
    if s.get("gated") or row in QUIET_ROWS:
        return []
    if row in SIGN_IN_ROWS:
        if ok:
            return []
        tail = SCOPE_WHY if row == "gh_scopes" else ""
        return [_item(row, OPERATOR, s["line"] + tail)]
    if row == "config":
        required = []
        if s.get("config_missing"):
            required = [_item(row, OPERATOR, f"config: {s['line']}{CONFIG_WHY}")]
        return required + _config_unset(s)
    if not ok:
        return [_item(row, FAILED, f"{row}: {s['line']}", _rerun(row))]
    rule = ROW_RULES.get(row)
    return rule(s) if rule else []


def auditor_items(steps: list[dict]) -> list[dict]:
    """Every row's items in record order, numbered from 1 — the id a tick
    names. A disk `fix` runs through the item runner, which takes that id."""
    items = [i for s in steps for i in row_items(s)]
    out = []
    for n, i in enumerate(items, 1):
        if i["row"] == "disk" and "fixes" in i:
            i = {**i, "command": tool_argv("startup_fixes.py", "disk", str(n))}
        out.append({"id": n, **i})
    return out


def item_lines(items: list[dict], doc: bool) -> list[str]:
    """``1.  fix       hook-wiring: …`` on a terminal; in the document a
    numbered list, each item's detail nested under it for the auditor."""
    if not items:
        return ["- nothing" if doc else "nothing"]
    out = []
    for it in items:
        if not doc:
            out.append(f"{str(it['id']) + '.':<4}{it['kind']:<10}{it['text']}")
            continue
        out.append(f"{it['id']}. {it['kind']}: {it['text']}")
        detail = it.get("detail") or []
        out += [f"   - {d}" for d in detail[:LIST_CAP]]
        if len(detail) > LIST_CAP:
            out.append(f"   - and {len(detail) - LIST_CAP} more")
    return out


def tick_labels(items: list[dict]) -> list[dict]:
    """``{"id", "label"}`` per item, for the auditor's one ask: the label is
    the item's row name alone, never the report's item number (which the
    dialog's own numbering would contradict); ``id`` stays beside it so a tick
    maps back to its item. Items sharing a row name read ``name (1 of 3)``."""
    names = [i["row"] for i in items]
    seen: dict[str, int] = {}
    out = []
    for it, name in zip(items, names):
        seen[name] = seen.get(name, 0) + 1
        label = name
        if names.count(name) > 1:
            label = f"{name} ({seen[name]} of {names.count(name)})"
        out.append({"id": it["id"], "label": label})
    return out


# The Sign-ins block's rows, in the operator's order.
SIGN_INS = (("aws", "AWS"), ("gh", "GitHub"), ("linear", "Linear"))


def sign_in_lines(result: dict) -> list[str]:
    """One line per credential, always: ``Ok``, ``not checked`` (a pass with
    no cost step never probes AWS), or the failure with its re-authentication
    command; a missing gh scope rides the GitHub line."""
    auth = result.get("auth") or {}
    scopes = next((s for s in result["steps"] if s["step"] == "gh_scopes"), None)
    out = []
    for family, name in SIGN_INS:
        if family not in auth:
            state = "not checked"
        elif auth[family]:
            state = f"{auth[family]}; run: {REAUTH[family]}"
        else:
            state = "Ok"
        if family == "gh" and scopes and not scopes.get("ok", True):
            state += f"; {scopes['line']}"
        out.append(f"- {name}: {one_line(state)}")
    return out


def terminal_bold(text: str) -> str:
    """The terminal's own bold, with no asterisks shown."""
    return f"\033[1m{text}\033[0m"


def markdown_bold(text: str) -> str:
    # Kept by `defang`, which spares a line that is wholly one such heading.
    return f"**{text}**"


def render_brief(
    result: dict,
    cap: int = REPORT_CHAR_CAP,
    doc: bool = False,
    notes: tuple[str, ...] | list[str] = (),
    bold: Callable[[str], str] | None = None,
) -> str:
    """The brief report: the header, then Sign-ins, Models and Cost, and in
    the document copy For the auditor — the item block, which the terminal print
    leaves out (the auditor reads the items file and the document). Each
    heading is Markdown bold in the document copy and ``bold`` on a terminal
    (plain text when None). The cap cuts from the bottom, as :func:`render`'s
    does."""
    strong = markdown_bold if doc else bold or (lambda h: h)
    items = result["items"] if "items" in result else auditor_items(result["steps"])
    lines = [header_line(result), ""]
    if notes:
        lines += [one_line(n) for n in notes] + [""]
    lines += [strong("Sign-ins"), ""] + sign_in_lines(result) + [""]
    models = model_lines(result["steps"], doc)
    if models:
        lines += [strong("Models"), ""] + models + [""]
    cost = cost_lines(result["steps"], doc, title="")
    if cost:
        lines += [strong("Cost"), ""] + cost + [""]
    credits = next((s for s in result["steps"] if s["step"] == CREDITS_STEP), None)
    if credits:
        lines += fleet_cost.render_credits(credits.get("credits") or {}, doc) + [""]
    if doc:
        lines += [strong("For the auditor"), ""] + item_lines(items, doc)
    text = "\n".join(line_width.fit_all(lines)).rstrip("\n")
    if len(text) > cap:
        text = text[: cap - 40].rsplit("\n", 1)[0] + "\n(report truncated at the cap)"
    return text


def render_log(result: dict) -> str:
    """The step log printed above the report when any step failed — every
    step with its duration, and each failed one's rows in full — else empty."""
    log = result.get("log") or []
    if not any(e.get("failed") for e in log):
        return ""
    width = max(len(e["step"]) for e in log)
    lines = [f"Step log ({sum(1 for e in log if e.get('failed'))} failed)"]
    for e in log:
        took = "skipped" if e["elapsed"] is None else f"{e['elapsed']:.1f}s"
        verdict = "crashed" if e["crashed"] else "failed" if e["failed"] else "ok"
        head = f"  [{e['index']}/{len(log)}] {e['step']:<{width}}"
        lines.append(f"{head}  {took:>8}  {verdict}")
        if e.get("failed"):
            what, bound = STEP_LABELS.get(e["step"], (e["step"], "no timeout"))
            lines.append(f"      {what} ({bound})")
            rows = result["steps"][e["first"] : e["last"]]
            lines += ["    " + ln for ln in entry_lines(rows, doc=False)]
    return "\n".join(line_width.fit_all(lines))


_HEADING2 = re.compile(r"^##\s+(.*?)\s*$")


def _key(text: str) -> str:
    """A comparison key that survives the rewrites a stored document may apply —
    an escaped character, a dash variant, changed spacing. Matching the raw
    string instead would miss the stored heading and append a duplicate section
    on every run."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


class SpliceError(Exception):
    """The report section is not in a shape this tool can replace safely."""


def splice_section(content: str, heading: str, body: str, end: str = REPORT_END) -> str:
    """``content`` with the section from the level-2 ``heading`` through the
    ``end`` line replaced, or the section appended when the heading is absent.

    Bounded by an explicit end line rather than by the next heading, so text
    appended below the report — a note, a paragraph, a deeper heading — is never
    swallowed. Refuses rather than guesses when the heading repeats or its end
    line is missing."""
    lines = content.split("\n")
    starts = [
        i
        for i, ln in enumerate(lines)
        if (m := _HEADING2.match(ln)) and _key(m.group(1)) == _key(heading)
    ]
    if len(starts) > 1:
        raise SpliceError(f"the report heading appears {len(starts)} times")
    section = [f"## {heading}", "", body, "", end]
    if not starts:
        return content.rstrip("\n") + "\n\n" + "\n".join(section) + "\n"
    start = starts[0]
    stop = None
    for j in range(start + 1, len(lines)):
        # The end line matches near-exactly (escapes and spacing only), unlike the
        # heading: a loose key would let a report item that merely reads like the
        # marker end the section early.
        if lines[j].replace("\\", "").strip() == end:
            stop = j
            break
        if _HEADING2.match(lines[j]):
            # The next section began first: the end line is gone, and searching
            # past here would delete whatever lies between.
            break
    if stop is None:
        raise SpliceError("the report heading has no end line; not replacing")
    new = lines[:start] + section + lines[stop + 1 :]
    return "\n".join(new).rstrip("\n") + "\n"


def adopt_legacy_heading(content: str) -> str:
    """``content`` with a pre-rename report heading rewritten to
    ``REPORT_HEADING``, so the splice replaces the old section rather than
    appending a second. REMOVE-ALIAS(ENG-2989): drop with the other holdover
    aliases once no session launched before the rename is live."""
    legacy = _key(LEGACY_REPORT_HEADING)
    lines = content.split("\n")
    heads = [
        i
        for i, ln in enumerate(lines)
        if (m := _HEADING2.match(ln)) and _key(m.group(1)) == legacy
    ]
    if len(heads) != 1:
        return content
    lines[heads[0]] = f"## {REPORT_HEADING}"
    for j in range(heads[0] + 1, len(lines)):
        if lines[j].replace("\\", "").strip() == LEGACY_REPORT_END:
            lines[j] = REPORT_END
            break
        if _HEADING2.match(lines[j]):
            break
    return "\n".join(lines)


_DOC_UPDATE = """
mutation Update($id: String!, $content: String!) {
  documentUpdate(id: $id, input: { content: $content }) { success }
}
"""


def write_report(report: str) -> None:
    """Replace the report heading in the Planning document. Read and write sit
    back to back to keep the window for a concurrent edit as small as possible;
    Linear offers no conditional write to close it outright."""
    key = linear_api.env_var("DROPSET_LINEAR_API_KEY")
    doc_id = linear_api.planning_doc_id()
    _, content = planning_doc.fetch(key, doc_id)
    content = adopt_legacy_heading(content)
    updated = splice_section(content, REPORT_HEADING, defang(report))
    data = linear_api.post(key, _DOC_UPDATE, {"id": doc_id, "content": updated})
    if not (data.get("documentUpdate") or {}).get("success"):
        raise linear_api.LinearApiError("documentUpdate reported no success")


# --- stamp -----------------------------------------------------------------


def _read_path(base: Path, name: str, legacy: str) -> Path:
    """Where to READ a store: ``name``, else the pre-rename ``legacy`` file when
    only it exists (a pass a live session ran before the rename). Writes always
    go to ``name``."""
    new = base / ".claude" / name
    old = base / ".claude" / legacy
    return old if not new.exists() and old.exists() else new


def stamp_path(base: Path) -> Path:
    return _read_path(base, STAMP_NAME, LEGACY_STAMP_NAME)


def write_stamp(
    base: Path,
    now: datetime,
    armed: bool,
    parked: dict | None = None,
    durations: dict | None = None,
    elapsed: float | None = None,
) -> None:
    stamp = {"last_run": now.isoformat(), "armed": armed}
    if parked is not None:
        stamp["parked"] = parked
    if durations is not None:
        stamp["durations"] = durations
    if elapsed is not None:
        stamp["elapsed"] = elapsed
    (base / ".claude" / STAMP_NAME).write_text(
        json.dumps(stamp) + "\n", encoding="utf-8"
    )


def previous_timing(path: Path) -> tuple[dict[str, float], float | None]:
    """``(durations, elapsed)`` from the last stamped pass — each completed
    step's seconds and the whole pass's — empty and None before the first."""
    try:
        stamp = json.loads(path.read_text("utf-8"))
        durations, elapsed = stamp.get("durations"), stamp.get("elapsed")
    except (OSError, ValueError, AttributeError):
        return {}, None
    number = (int, float)
    steps = (
        {
            k: float(v)
            for k, v in durations.items()
            if isinstance(v, number) and not isinstance(v, bool)
        }
        if isinstance(durations, dict)
        else {}
    )
    whole = (
        float(elapsed)
        if isinstance(elapsed, number) and not isinstance(elapsed, bool)
        else None
    )
    return steps, whole


def previous_parked(path: Path) -> dict | None:
    """The parked counts the last stamped pass saw, or None before the first."""
    try:
        parked = json.loads(path.read_text("utf-8")).get("parked")
    except (OSError, ValueError, AttributeError):
        return None
    return parked if isinstance(parked, dict) else None


def previous_run(path: Path) -> str | None:
    """When the last stamped pass ran — where the next digest starts."""
    try:
        last = json.loads(path.read_text("utf-8")).get("last_run")
    except (OSError, ValueError, AttributeError):
        return None
    return last if isinstance(last, str) and last else None


def items_path(base: Path) -> Path:
    """Where the auditor's item list is written, beside the stamp."""
    return _read_path(base, ITEMS_NAME, LEGACY_ITEMS_NAME)


def write_items(base: Path, result: dict) -> None:
    """The auditor's machine-readable item list, beside the stamp: when the
    pass ran and each item (id, row, kind, text, and a `fix` or `failed`
    item's command as an argument list)."""
    body = {"ran_at": result["ran_at"], "items": result.get("items", [])}
    (base / ".claude" / ITEMS_NAME).write_text(
        json.dumps(body, indent=2) + "\n", encoding="utf-8"
    )


# The steps a step reads from, run before it when it runs alone: the board
# judges the PR set, the prune the board's verdict, and the purge protects the
# open PRs' branches. A dependency itself runs as it would in the pass.
STEP_NEEDS = {
    "board": ("prs",),
    "prune": ("prs", "board"),
    "purge": ("prs",),
}


def step_with_needs(name: str) -> tuple[str, ...]:
    """``name`` after the steps it reads from, in pass order."""
    return (*STEP_NEEDS.get(name, ()), name)


def item_step(row: str) -> str | None:
    """The step whose run re-checks ``row``'s items; None for a row no step
    records (a sign-in, the document write)."""
    name = ROW_STEP.get(row, row)
    return name if name in {n for n, _ in STEPS} else None


def recheck_steps(items: list[dict]) -> tuple[str, ...]:
    """Every step the ticked ``items`` need, each with what it reads from, in
    pass order."""
    wanted = {
        s for i in items if (st := item_step(i["row"])) for s in step_with_needs(st)
    }
    return tuple(n for n, _ in STEPS if n in wanted)


# The rows whose item text carries a count or a size, which moves as a fix
# half-lands while the item stays the same. Elsewhere a figure names the item
# (an issue, a branch, a versioned rule), so the text must match whole.
FIGURE_ROWS = frozenset({"hook-wiring", "inline-deny", "disk", "purge"})


def _shape(text: str) -> str:
    return re.sub(r"[\d.]+", "#", text)


def _same_item(fresh: dict, ticked: dict) -> bool:
    if fresh["text"] == ticked["text"]:
        return True
    if ticked["row"] in FIGURE_ROWS and _shape(fresh["text"]) == _shape(ticked["text"]):
        return True
    return bool(set(fresh.get("detail") or ()) & set(ticked.get("detail") or ()))


def recheck_verdicts(ticked: list[dict], rows: list[dict]) -> list[dict]:
    """Each ticked item against the rows the re-run recorded: ``open`` when its
    row still makes it (same text, a count or size row's text but for its
    figures, or a shared detail name) or a ticked `failed` row fails again,
    ``cleared`` when a healthy row no longer does, and ``unchecked`` when no row
    for it was recorded healthy — no step records it, the step crashed before
    recording it, the sign-in preflight gated it, or it failed."""
    out = []
    for t in ticked:
        verdict = {"id": t["id"], "row": t["row"], "kind": t["kind"], "text": t["text"]}
        recorded = [r for r in rows if r["step"] == t["row"]]
        failing = [r for r in recorded if not r.get("ok", True) and not r.get("gated")]
        if t["kind"] == FAILED and failing:
            line = f"{t['row']}: {failing[0].get('line', '')}"
            out.append({**verdict, "status": "open", "now": one_line(line)})
            continue
        healthy = recorded and not any(
            r.get("gated") or not r.get("ok", True) for r in recorded
        )
        if item_step(t["row"]) is None or not healthy:
            out.append({**verdict, "status": "unchecked"})
            continue
        same = [f for f in auditor_items(recorded) if _same_item(f, t)]
        if same:
            out.append({**verdict, "status": "open", "now": same[0]["text"]})
        else:
            out.append({**verdict, "status": "cleared"})
    return out


def recheck_lines(verdicts: list[dict]) -> list[str]:
    """``3.  open       hook-wiring: 1 guard(s) cannot fire``, the open item's
    current text; the still-open count last."""
    out = [
        f"{str(v['id']) + '.':<4}{v['status']:<11}{v.get('now', v['text'])}"
        for v in verdicts
    ]
    still = sum(v["status"] != "cleared" for v in verdicts)
    return out + [f"{still} of {len(verdicts)} still open or unchecked"]


def with_log(result: dict, report: str) -> str:
    """``report`` with the step log above it when any step failed."""
    log = render_log(result)
    return f"{log}\n\n{report}" if log else report


def deps_state_path(base: Path) -> Path:
    return base / ".claude" / DEPS_STATE_NAME


def deps_advisories_path(base: Path) -> Path:
    return base / ".claude" / DEPS_ADVISORIES_NAME


def fold_stamp_path(base: Path) -> Path:
    return base / ".claude" / FOLD_STAMP_NAME


def write_fold_stamp(base: Path, now: datetime, batches: int, folds: int) -> None:
    """The auditor's record that the day's lever fold ran — beside the pass's
    own stamp, read by the scheduler's bootstrap instead of a fold report."""
    stamp = {"ran_at": now.isoformat(), "batches": batches, "folds": folds}
    fold_stamp_path(base).write_text(json.dumps(stamp) + "\n", encoding="utf-8")


def fold_today(path: Path, now: datetime) -> str:
    """The bootstrap's one line: ``fold ran at HH:MM, N batches`` (local time,
    with ``, M folded into open issues`` when M > 0), or ``no fold today`` for
    a missing or unreadable stamp, or one not from today's local date."""
    try:
        stamp = json.loads(path.read_text("utf-8"))
        ran = datetime.fromisoformat(stamp["ran_at"]).astimezone()
        batches = int(stamp["batches"])
        folds = int(stamp.get("folds", 0))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "no fold today"
    if ran.date() != now.astimezone().date():
        return "no fold today"
    line = f"fold ran at {ran:%H:%M}, {batches} batches"
    return line + (f", {folds} folded into open issues" if folds else "")


def ran_today(path: Path, now: datetime) -> dict:
    """Whether the stamp's local calendar date is ``now``'s."""
    try:
        last = datetime.fromisoformat(json.loads(path.read_text("utf-8"))["last_run"])
    except (OSError, ValueError, KeyError, TypeError):
        return {"ran_today": False, "last_run": None}
    return {
        "ran_today": last.astimezone().date() == now.astimezone().date(),
        "last_run": last.isoformat(),
    }


# --- CLI -------------------------------------------------------------------


def to_stderr(line: str) -> None:
    # Flushed per line: a terminal is watching, not a log file.
    print(line, file=sys.stderr, flush=True)


def to_tty_lines(first: str, second: str) -> None:
    """Redraw the two progress lines in place, the cursor left at the first
    one's start for the next redraw; two empty lines clear them. Each line is
    cut to stderr's terminal width, since a wrapped one breaks the cursor-up."""
    try:
        columns = os.get_terminal_size(sys.stderr.fileno()).columns
    except (OSError, ValueError):
        columns = shutil.get_terminal_size().columns
    room = max(columns - 1, 20)
    sys.stderr.write(f"\r\033[K{first[:room]}\n\r\033[K{second[:room]}\033[1A\r")
    sys.stderr.flush()


def wire_terminal(ctx: Ctx, base: Path) -> None:
    """The CLI's half of a pass: the preflight on, progress on a tty only
    (none at all off one), and the last stamped pass's timings for the
    lines to compare against."""
    ctx.preflight = True
    tty = sys.stderr.isatty()
    ctx.live = to_tty_lines if tty else None
    ctx.progress = to_stderr if tty else None
    # The refresh's browser step needs the operator: a terminal on both ends.
    attended = sys.stdin.isatty() and sys.stderr.isatty()
    ctx.refresh = interactive_refresh if attended else None
    durations, elapsed = previous_timing(stamp_path(base))
    ctx.data["previous_durations"] = durations
    ctx.data["previous_elapsed"] = elapsed


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="startup.py", description=__doc__.split("\n")[0]
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run", help="run the startup pass")
    p_run.add_argument(
        "--json", action="store_true", help="print the structured result"
    )
    p_run.add_argument(
        "--no-doc", action="store_true", help="skip the Planning document write"
    )
    p_run.add_argument(
        "--if-stale",
        action="store_true",
        help="skip the pass when today's run is already stamped",
    )
    p_run.add_argument(
        "--note",
        action="append",
        default=[],
        help="a pre-launch line for above the report's first block (repeatable)",
    )
    p_run.add_argument(
        "--all",
        action="store_true",
        help="print the full report (every block) instead of the brief one",
    )
    p_step = sub.add_parser(
        "step",
        help="run one step alone, after the steps it reads from; "
        "no document write and no stamp",
    )
    p_step.add_argument("name", choices=[n for n, _ in STEPS])
    p_step.add_argument(
        "--json", action="store_true", help="print the structured result"
    )
    p_recheck = sub.add_parser(
        "recheck",
        help="re-run, never armed, the steps behind the ticked items of the "
        "day's list and say which still hold",
    )
    p_recheck.add_argument("ids", nargs="+", type=int, help="the ticked item ids")
    p_recheck.add_argument(
        "--json", action="store_true", help="print the structured verdicts"
    )
    sub.add_parser("ran-today", help="did a pass run today? (no network read)")
    p_fold = sub.add_parser(
        "fold-stamp", help="record that the auditor's lever fold ran (no network)"
    )
    p_fold.add_argument("--batches", type=int, required=True, help="batches filed")
    p_fold.add_argument(
        "--folds", type=int, default=0, help="parts folded into open issues"
    )
    sub.add_parser("fold-today", help="the scheduler's fold line (no network read)")
    sub.add_parser(
        "tick-labels",
        help="each stored item's id and its ask label, the row name alone "
        "(no network read)",
    )
    p_prune = sub.add_parser(
        "prune",
        help="only the cleanup steps (PR set, board, prune, notifications); "
        "a dry run unless --apply",
    )
    p_prune.add_argument(
        "--apply", action="store_true", help="remove and dismiss for real"
    )
    p_prune.add_argument(
        "--json", action="store_true", help="print the structured result"
    )
    p_prune.add_argument(
        "--no-notifications",
        action="store_true",
        help="skip the notifications dismissal (the development session's pass already ran it)",
    )
    args = parser.parse_args(argv[1:])

    base, trees, why = check_base(real_run, os.getcwd())
    if base is None:
        print(f"startup: refused — {why}", file=sys.stderr)
        return 2
    now = datetime.now(timezone.utc)
    # Inherited by every `gh` the pass spawns: a credential problem fails fast
    # instead of waiting on a prompt no one is watching.
    os.environ.setdefault("GH_PROMPT_DISABLED", "1")

    if args.cmd == "ran-today":
        print(json.dumps(ran_today(stamp_path(base), now)))
        return 0
    if args.cmd == "fold-stamp":
        write_fold_stamp(base, now, args.batches, args.folds)
        print(fold_today(fold_stamp_path(base), now))
        return 0
    if args.cmd == "fold-today":
        print(fold_today(fold_stamp_path(base), now))
        return 0
    if args.cmd == "tick-labels":
        try:
            listed = json.loads(items_path(base).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(
                f"startup: refused — no item list: {first_line(str(e))}",
                file=sys.stderr,
            )
            return 2
        print(json.dumps(tick_labels(listed.get("items", [])), indent=2))
        return 0
    if args.cmd == "run" and args.if_stale:
        seen = ran_today(stamp_path(base), now)
        if seen["ran_today"]:
            # No report to sit above, so the pre-launch's lines print bare.
            for note in args.note:
                print(one_line(note))
            print(f"startup: already ran today ({seen['last_run']}); skipped")
            return 0

    if args.cmd == "prune":
        # Armed by the flag, not the environment: the caller is the operator,
        # whose `--apply` is the approval. The gates that make that safe are
        # the board rule (completed or canceled, no open PR) and the pruner's
        # live-lock hold, not a prompt: a closed name's dirty or unpushed work
        # no longer holds it. No document write and no stamp — this is not the
        # day's pass.
        ctx = Ctx(
            base=base,
            armed=args.apply,
            now=now,
            dismiss=args.apply,
            lookup=linear_lookup,
            progress=to_stderr,
        )
        ctx.data["trees"] = trees
        wire_terminal(ctx, base)
        # The auditor's prune follows the development session's pass, which already
        # dismissed: re-walking every PR's threads there cost minutes for a
        # 0.2s prune, so it opts the step out.
        steps = tuple(
            s
            for s in PRUNE_STEPS
            if not (args.no_notifications and s == "notifications")
        )
        result = run_pass(ctx, steps)
        print(
            json.dumps(result, indent=2)
            if args.json
            else with_log(result, render(result))
        )
        return 0

    ticked: list[dict] = []
    if args.cmd == "recheck":
        try:
            listed = json.loads(items_path(base).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(
                f"startup: refused — no item list: {first_line(str(e))}",
                file=sys.stderr,
            )
            return 2
        by_id = {i["id"]: i for i in listed.get("items", [])}
        missing = [n for n in args.ids if n not in by_id]
        if missing:
            print(f"startup: refused — no item {missing} in the list", file=sys.stderr)
            return 2
        ticked = [by_id[n] for n in args.ids]

    # A re-check reads; it never prunes, dismisses or writes the day's list.
    checking = args.cmd == "recheck"
    ctx = Ctx(
        base=base,
        armed=False,
        now=now,
        dismiss=not checking,
        lookup=linear_lookup,
        parked=linear_parked,
        orphans=linear_orphans,
        planning=linear_planning,
        progress=to_stderr,
    )
    ctx.data["trees"] = trees
    ctx.data["previous_parked"] = previous_parked(stamp_path(base))
    ctx.data["previous_run"] = previous_run(stamp_path(base))
    wire_terminal(ctx, base)
    if checking:
        steps = recheck_steps(ticked)
        rows = run_pass(ctx, steps)["steps"] if steps else []
        verdicts = recheck_verdicts(ticked, rows)
        print(
            json.dumps(verdicts, indent=2)
            if args.json
            else "\n".join(recheck_lines(verdicts))
        )
        return 0
    if args.cmd == "step":
        # A failed item's retry: the step and what it reads from, nothing
        # written beyond what the step itself does.
        result = run_pass(ctx, step_with_needs(args.name))
        result["items"] = auditor_items(result["steps"])
        print(
            json.dumps(result, indent=2)
            if args.json
            else with_log(result, render(result))
        )
        return 0
    result = run_pass(ctx)
    if not args.no_doc:
        try:
            result["items"] = auditor_items(result["steps"])
            write_report(render_brief(result, doc=True, notes=args.note))
            result["doc"] = "written"
        except Exception as e:  # noqa: BLE001 — stdout is the fallback
            result["doc"] = f"not written: {first_line(str(e))}"
        # Recorded after the write, so only the terminal copy names it: a
        # clean write is one roll-call name, a failed one a line to look at.
        written = result["doc"] == "written"
        result["steps"].append(
            {
                "step": "planning document",
                "ok": written,
                "kind": CLEAN if written else ATTENTION,
                "line": result["doc"],
            }
        )
    # Recounted after the write's own row, which a failed write adds.
    result["items"] = auditor_items(result["steps"])
    if args.all:
        report = render(result, notes=args.note)
    else:
        bold = terminal_bold if sys.stdout.isatty() else None
        report = render_brief(result, notes=args.note, bold=bold)
    # Print before stamping: stdout is the fallback when the document write
    # failed, so nothing after this point may be able to lose it.
    print(json.dumps(result, indent=2) if args.json else with_log(result, report))
    # A `--no-doc` preview leaves the day's list alone, as it does the stamp:
    # the auditor ticks against the ids the document copy shows.
    if not args.no_doc:
        try:
            write_items(base, result)
        except OSError as e:
            print(f"startup: item list not written: {e}", file=sys.stderr)
    # Stamp only a pass whose report reached the document. "Ran today" gates the
    # day's pass, so a preview or a failed write must not answer it.
    if result.get("doc") == "written":
        try:
            # A failed count carries the last good one forward, so one Linear
            # blip does not cost the next pass its direction.
            parked = result.get("parked") or ctx.data["previous_parked"]
            write_stamp(
                base,
                now,
                ctx.armed,
                parked,
                result.get("durations"),
                result.get("elapsed"),
            )
        except OSError as e:
            print(f"startup: run stamp not written: {e}", file=sys.stderr)
    return 0


def main() -> int:
    return run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
