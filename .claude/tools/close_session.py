#!/usr/bin/env python3
# cspell:word ppid
# cspell:word gmtime
# cspell:word NOCTTY
# cspell:word NONBLOCK
# cspell:word getsid
# cspell:word setsid
# cspell:word RDWR
# cspell:word waitpid
"""Atomic session close — write the issue's closing state, then remove the
worktree, as one act a session runs as its **last** tool call on the operator's
explicit ratification in its own tab.

The ordering is the whole point (operator ruling, 2026-10-12): the state write
lands **first** and the worktree goes **second**, never the reverse. A worktree
removed before its issue leaves In Progress / In Review strands the session — a
later resume lands in a different checkout, or cannot resume at all — and the
issue still reads as live work. Before this tool every close was a two-step the
operator finished by hand, in whichever order they happened to reach for.

Usage (run from inside the worktree being closed):

    python3 .claude/tools/close_session.py --state Done --leftovers-file L.json
    python3 .claude/tools/close_session.py --state Done --leftovers-file L.json \
        --issue ENG-1571
    python3 .claude/tools/close_session.py --state 'In Review' --keep-worktree
    python3 .claude/tools/close_session.py --state Done --leftovers-file L.json \
        --dry-run
    python3 .claude/tools/close_session.py --state Done --leftovers-file L.json \
        --dry-run --mark-done-ask
    python3 .claude/tools/close_session.py --state Done --leftovers-file L.json \
        --dry-run --checklist "fully ticked" --tree "clean and pushed" \
        --issue-state "In Review" --verdict-file wait-for-queue-456.json
    python3 .claude/tools/close_session.py --park
    python3 .claude/tools/close_session.py --end --state Done --issue ENG-1571
    python3 .claude/tools/close_session.py --end

``--state`` is required (unless ``--park``) and never guessed: an
implementation session closes to Done, an ``architect`` session hands off at In Review. The issue
is read from an ``eng-###`` or ``worktree-###`` branch; any other branch (a
pre-rename ``worktree-ceo-…``) must pass ``--issue``. ``--keep-worktree`` is the report-only ending — the same gates
and state write, with the removal left to the operator. It is **required** for
any state other than Done / Canceled: removing a worktree whose issue still
reads as live is the stranding this tool exists to prevent, and ``startup``
would never collect it.

``--park`` ends a session whose reviewed PR is **held** — behind another PR or
a CI break (``review-pr``'s park, ``schedule``'s hold message) — so its fleet slot
frees while the PR stays open; it is also the fleet wind-down's stand-down
(``fleet_winddown.py``), for a pauser with no PR yet as much as a finisher.
It takes no ``--state`` and writes none (the
issue keeps the state it has), keeps the worktree and branch for the resume,
and appends the cost line when ``--session-id`` is given. Then, at the
stand-down, it marks the held PR's notification threads done with the
subscription kept (``pr_notifications``' ``--pr`` path, best-effort — a
failure is a note), so a parked PR leaves no thread showing while new activity
still re-creates one. Its gates replace the open-PR one: the tree is
clean and pushed (the same check as below), and the issue body carries a
resume brief. When the branch has an open PR, the paragraph holding the last
``resume brief`` mention must name that PR after it (``#N``, ``PR N`` or a
``/pull/N`` link), so a brief left by an earlier park of another PR does not
count; with none open, the brief must be the body's last paragraph, so a
stale one cannot vouch. Each refuses with
the missing precondition named. The open-PR refusal
is unchanged for every other mode, Done and Canceled included.

**Every session kind ends through one shared last step** (:func:`last_step`),
run by a park, a Done or Canceled close and ``--end`` alike, after the cost
line (and the open PR's dismissal, if any): the session ends itself, the tab
stays, the operator closes it. No tool closes a tab. In order:

1. Signal the tab: the green parked attend mark, then the move to the
   first position in its window (``iterm_api.signal_parked``). A close
   that removed its worktree signals from the main checkout's copy of
   ``iterm_api`` with that checkout as its working directory, since the
   attend script and the driver file of the session's own tree went with it.
2. Record the outcome: ``tab`` in the result (``{marked, moved, misses}``),
   the closing note composed from it — green and first only when
   both calls succeeded — and one JSON line appended to the git-ignored
   close log in the main checkout, ``.claude/scratch/close-log.jsonl``
   (time, session, issue, mode, state, marked, moved, misses,
   ``client_exited``). A log that cannot be written is a note.
3. End the client: the bounded SIGTERM below. The tool dies with its client,
   so a detached child (its own session, streams on ``/dev/null``) waits for
   the exit, fills ``client_exited`` into the log line, and writes one line
   onto the tab, bold and followed by an empty line — ``<n> marked Done, tab
   marked green`` (``session ended, tab marked green`` when no Done was
   written), or the misses by name, or that the client outlived the
   SIGTERM — only while the tab's own
   shell still holds the tty. With no tty, a closed tab or a reused tty the
   line is skipped and the log alone carries the outcome.

A failed color or move is recorded and never stops the client from ending;
a removal that fails (exit 2) keeps the client and sends no signal.

A park then **ends its own client**, so the slot frees with no operator hand.
The client is the pid in the harness's worktree lock, proven an ancestor as
for a removal **and** named ``claude`` (an ancestor alone could be the shell
or the terminal above it); a missing, foreign or misnamed lock refuses before
anything is written. It gets SIGTERM with a bounded wait as the tool's
**last** act, re-proven an ancestor immediately before (a client that died
meanwhile frees its pid for reuse). The kill follows the cost line because a
kill any earlier could cut the session off before its durable record is
written; the printed result is best-effort, since the killed client seldom
reads it, so a failed cost-line append exits 1 and keeps the client alive to
see why. A resume works from the transcript and the brief, so the kill is
reversible. ``--no-exit`` is the human-driven park that keeps the tab, and
the refusal for a missing lock names it in the full call shape. A **stale**
lock — its pid not an ancestor and not running, left behind by an exited
client — is no refusal: the park releases it after the cost line, says so, and ends
no client (the lock's is gone), as ``--no-exit`` does.

A **Done or Canceled close ends its client the same way**: the operator's
final yes is the session's end, so the operator presses nothing. The client is
named at the gates (the lock's pid, or with no lock or a stale one the nearest
``claude`` ancestor running in the tree), an unknown one refusing before any
write; after the removal (or ``--keep-worktree``'s write) the tab gets the
green mark and the client the bounded SIGTERM. A failed cost-line append keeps
it alive with a note, and an exit 2 never ends it. An In Review handoff ends
nothing. ``--no-exit`` keeps the client.

``--end`` is the same end with **no worktree** — a chore or a daily role in the
base checkout, which every other mode refuses; it refuses a worktree, whose
clean, pushed, ledger and PR gates it would skip. It takes an optional
``--state`` (with ``--issue``) and no ledger: it names the client (the nearest
``claude`` ancestor running in this checkout, refusing before any write), writes
the state, appends the cost line to the issue (with no issue, it is only
printed), then runs the last step — the chore's close (and, with no
``--state``, its pause), and the auditor's, scheduler's and curator's end with
no issue. A failed write exits 1, so the client stays to show why; a failed
append (the state landed) keeps the client too, with the tab still signalled
and the close logged. A park, and a chore's stateless ``--end`` at a pause, are
ended to be resumed, so a pause, like a park with no open PR, refuses unless the
issue body's last paragraph is a resume brief; every other ``--end`` and a Done
close end a finished session.

Every gate runs **before** any write, and each fails closed:

* the tree is clean and every commit is pushed — the pruner's own
  :func:`prune_worktrees.unsafe_reason`, except that a branch with no upstream
  passes when it carries nothing beyond ``origin/main`` (an architect worktree
  never pushes) or when HEAD is the recorded head of its merged PR (a
  squash-merged branch whose remote was deleted on merge and pruned). One
  more carve-out, in every mode: an **advisor-tier** worktree (its recorded
  ``.tier`` marker, ``prune_worktrees.tier_of``) whose only uncommitted
  changes are untracked files at its root — the spec file a read-only
  ``architect`` session never commits — is admitted, the files
  named in ``admitted``, provided the issue says where the spec lives in
  Linear: the resume brief on a park, any body paragraph on any other
  state. A removing (Done / Canceled) close then deletes those files by
  name, after the unlock and before the ``--force``-free removal. A
  tracked change, a subdirectory path, a quoted (unusual) name or an
  unpushed commit still refuses, and a ``task`` tree never gets it;
* no PR on the branch is open (``gh pr list``; an unreadable list refuses);
* the worktree's lock, when removing, is **this** session's: the harness locks
  a live session's worktree as ``claude session <name> (pid N …)``, and the
  pid must be an ancestor of this process. Another live session's lock is never
  lifted; a stale one (its pid not running) is released by the removal's own
  unlock, and the result's ``stale_lock`` and a note say so.

Then the state is written through ``board_batch`` (zero-echo GraphQL); only on
a confirmed write are the branch's PR notification threads dismissed
(``pr_notifications``, best-effort — a failure is a note; every thread goes,
those the queue watcher held for a reply included, since the ``post-merge``
skill answered them before its close) and, when removing, ``make clean`` run in
the tree so its build trees free their disk now rather than at the next startup
pass (best-effort too; ``reclaimed`` says whether it ran clean), then the
worktree unlocked, removed **without** ``--force``, and its branch deleted. A
removal that fails after the write re-locks the tree and exits 2. The issue
is resolved by then (a removal follows only a Done or
Canceled write), so ``startup`` passes the tree to the pruner as a closed name:
no upstream and unpushed work no longer hold it, and the restored lock goes
stale once this session exits, so the next pass collects it. The exit-2 note
says so, and how to remove it by hand sooner.

A Done or Canceled close also **removes the session's private cargo target
directory** — the cargo home's ``target/dropset-<n>`` for the closing issue's
number, which a session gives itself when the cargo pool misbehaves — when one
exists, after the state write and before the worktree removal, ``--keep-worktree``
or not (operator ruling: always done, never offered). It is sized first;
``private_target`` reports ``{path, bytes, action}`` (``None`` when there is
none) and a note names the bytes freed. A dry run only sizes it. An In Review
handoff and a park keep it, since their session is still live. A failed
removal is a note; its tombstone goes at the next lane wipe.

``--leftovers-file <path>`` is the **leftover ledger**, and a Done or Canceled
close requires it: a JSON array with one ``{"item", "disposition", "ref"}``
object per warning, nit or "left for human review" item the session surfaced
and did not do — ``[]`` when there were none. Each disposition is ``filed``
(``ref`` the follow-up's ``ENG-###``), ``handed`` (``ref`` the live session it
was messaged to, never the operator) or ``dropped`` (``ref`` the reason). The
word may carry its reason after a dash or colon (``dropped — superseded``),
which fills an empty ``ref``, and a refusal prints the expected shape with an
example so the retry is one call. Anything else refuses
before any write — "noted in the PR body" above all, which is a record, not a
disposition: once the worktree goes the session has no shell left to file
with. The gate is mechanical so the close question can run it first, as a
``--dry-run``, and ask only once it passes. An In Review handoff carries its
leftovers on the live issue and needs no ledger.

``--session-id <uuid>`` (default ``$CLAUDE_SESSION_ID``, which every launch verb
exports, so the close needs no ``printenv`` turn; after a resume left it
empty, the one transcript this directory's project wrote in the last few
minutes, via ``session_metrics.resolve_session_id``; when that is absent or
ambiguous, the line is skipped and ``notes`` says so) adds the session's cost block, a
headline over a list (``session_metrics.cost_line``), to the issue body, appended zero-echo once the
state write is confirmed and before the removal. It is priced before the write,
so a session that cannot be priced is known before anything changes. A session id that
resolves to no transcript skips the line and says so in ``notes``; a failed
append is a note too, never a refusal, since the state has landed. In the
result, ``cost_line`` is the line appended — or, on a dry run, the line that
would be. A re-run after an exit 2 appends a second line; remove the tree by
hand instead. Beside it, ``brief`` is the ``session_metrics.py --brief``
paragraph for the same id (``None`` when unpriced), set once the gates pass on
any run, the dry run included, so the close needs no separate metrics call.

Prints one JSON object ``{issue, state, worktree, branch, pr, dry_run,
keep_worktree, park, refused, leftovers, state_written, notifications,
reclaimed, private_target, removed, cost_line, brief, client_pid, end,
tab, close_log, main_checkout, admitted, notes}`` (``client_pid``
the client a park, a Done close or ``--end`` ends, or on a dry run would;
``end`` whether a finished session's end signals the tab; ``tab`` the
last step's outcome and ``close_log`` the log written, ``None`` when none
ran or the write failed; ``main_checkout`` the first
``git worktree list`` entry, which a removal's tab signal runs from and the
close log lives under (``None`` before the tree is located); ``admitted`` the untracked
root files the advisor carve-out let through, ``[]`` when none; ``state`` is ``None`` and ``keep_worktree`` true on a park;
``leftovers`` the ledger's item count, ``None`` when none
was read; ``notifications`` the dismissal's one-line summary, ``None`` when no
PR, no write, or a park with no PR open). Exit 0 on a complete
close; 1 on a refusal or error before any removal — a gate refusal changes
nothing, while a write reported "unconfirmed" may have landed; 2 when the state
landed but the removal did not.

The harness's ``ExitWorktree`` is deliberately not the mechanism: it documents
itself as operating only on worktrees made by ``EnterWorktree`` in the same
session, and whether a ``claude --worktree`` launch counts is unverified — the
only non-destructive probe would itself move the session out of its checkout.

Stdlib only; a Python skill-tool under ``.claude/tools/`` — deliberately
**not** a Cargo workspace member (see ``CLAUDE.md`` → "Skill tooling").
"""

from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Callable, Sequence

import board_batch
import cargo_lanes
import close_summary
import iterm_api
import linear_issue
import pr_notifications
import prune_worktrees
import session_metrics

REPO = "DASMAC-com/dropset"
TIMEOUT = 60
# `eng-<n>` (the launch helper's branch, or `init-pr`'s rename), or the
# CLI's `worktree-<n>` where the helper could not pre-create it — the same
# set `startup.BRANCH_RE` ties to an issue.
ISSUE_BRANCH_RE = re.compile(
    r"^(?:worktree-)?(?:eng-)?(\d+)$", re.IGNORECASE | re.ASCII
)
ISSUE_RE = re.compile(r"^ENG-\d+$")
LOCK_PID_RE = re.compile(r"\(pid (\d+)\b")
BRIEF_RE = re.compile(r"resume brief", re.IGNORECASE)
# Where an admitted spec file's durable copy lives: the text must mention the
# spec and one of these Linear homes (a mention rewritten to a linear.app link
# still reads as `linear`).
# Five architect sessions were refused for natural wordings ("this issue's
# body", "the Design spec section of this issue"), three reading this source
# to learn the words, so the issue-body forms are spelled several ways and the
# refusal lists the canonical ones (SPEC_HOME_FORMS). "this issue" needs a
# placement word or a field colon ("**Spec**: this issue"): bare, it passes
# "write a design spec for this issue", the unwritten body the gate exists to
# stop. The gate is lexical, so a body phrased as an instruction ("record the
# spec in this issue") still passes; it narrows the hole, never closes it.
SPEC_RE = re.compile(r"\bspecs?\b", re.IGNORECASE)
SPEC_HOME_RE = re.compile(
    r"(?:\b(?:linear|comment|document|issue(?:['’]s)? (?:body|description)"
    r"|(?:in|on|of) this issue|design spec section)|:\s*this issue)\b",
    re.IGNORECASE,
)
SPEC_HOME_FORMS = (
    "Linear",
    "a comment",
    "a document",
    "the issue body",
    "this issue's body",
    "in this issue",
    "the Design spec section",
)
# The park's bounded wait for its client to exit after SIGTERM, in seconds.
EXIT_WAIT = 10.0
EXIT_POLL = 0.25
# The harness client's command name, as `ps -o comm=` reports it (basename).
CLIENT_COMM = "claude"
# The remedy every unknown-client refusal names, in the full call shape.
NO_EXIT_RERUN = (
    "the same call with `--no-exit` (`close_session.py --park --no-exit` for a "
    "park) and close the tab by hand"
)
#: The close log, under the main checkout (git-ignored): one JSON line per
#: live park, Done / Canceled close and ``--end``.
CLOSE_LOG = Path(".claude") / "scratch" / "close-log.jsonl"
#: How long the after-exit child waits for the client: the SIGTERM's own
#: bounded wait, plus a margin for the client's teardown.
AFTER_WAIT = EXIT_WAIT + 5.0
#: The tty line of a clean end with no Done written; a Done close leads with
#: the issue number instead (:func:`clean_line`).
CLEAN_LINE = "session ended, tab marked green"
# The note a failed cost-line append leaves when it spares the client.
KEPT_ALIVE = "client left running so this is seen; close the tab by hand"
NO_UPSTREAM_PREFIX = "no upstream"
MAX_ANCESTRY = 64
# Matched by name, lowercased: an unrecognized name fails closed into
# requiring --keep-worktree.
REMOVABLE_STATES = ("done", "canceled", "cancelled")
# A leftover's disposition, and what its `ref` must be: a filed follow-up's
# number, the session it was handed to, or the reason it was dropped.
DISPOSITIONS = ("filed", "handed", "dropped")
# A disposition may carry its reason after the word and a dash or colon (prose
# merely opening with the word is no disposition): `dropped — superseded`,
# `handed: the scheduler`. The word is kept, and the reason fills an empty ref.
DISPOSITION_RE = re.compile(
    rf"^({'|'.join(DISPOSITIONS)})\s*(?:[—–:-]+\s*(.*))?$", re.I | re.S
)
# The shape a refusal prints, so its retry is one call.
LEDGER_EXAMPLE = (
    '[{"item": "flaky retry test", "disposition": "filed", "ref": "ENG-123"}, '
    '{"item": "rename nit", "disposition": "dropped — superseded by the '
    'rewrite"}]'
)
# Handing a leftover to the operator is the ending the ledger exists to stop.
NOT_A_SESSION = ("operator", "human", "user", "you")

Runner = Callable[[list[str], "str | None"], "tuple[int, str, str]"]


class Refusal(Exception):
    """A gate failed; nothing has been written or removed."""


def real_run(cmd: list[str], cwd: str | None = None) -> tuple[int, str, str]:
    """``(rc, stdout, stderr)``; a timeout or a missing binary is an rc."""
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=TIMEOUT, cwd=cwd, check=False
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {TIMEOUT}s"
    except OSError as e:
        return 127, "", str(e)
    return proc.returncode, proc.stdout, proc.stderr


def first_line(text: str) -> str:
    return (text.strip().splitlines() or [""])[0][:200]


# --- pure helpers ----------------------------------------------------------


def issue_for(branch: str, explicit: str | None) -> str:
    """The ``ENG-###`` to close: the branch name, or ``--issue`` where the
    branch names none. Both present and disagreeing is a refusal."""
    m = ISSUE_BRANCH_RE.match(branch)
    from_branch = f"ENG-{int(m.group(1))}" if m else None
    if explicit:
        ident = explicit.strip().upper()
        if not ISSUE_RE.match(ident):
            raise Refusal(f"--issue must look like ENG-###, got {explicit!r}")
        if from_branch and ident != from_branch:
            raise Refusal(f"--issue {ident} disagrees with branch {branch!r}")
        return ident
    if not from_branch:
        raise Refusal(f"branch {branch!r} names no eng-### issue — pass --issue")
    return from_branch


def lock_reasons(porcelain: str) -> dict[str, str | None]:
    """``{worktree path: lock reason}`` from ``git worktree list --porcelain``;
    an unlocked tree maps to ``None``, a reasonless lock to ``""``."""
    out: dict[str, str | None] = {}
    current: str | None = None
    for line in porcelain.splitlines():
        if line.startswith("worktree "):
            # Resolved, like the cwd it is looked up by: a symlinked path
            # (/tmp, /var) must not read as unlocked.
            current = str(Path(line[len("worktree ") :].strip()).resolve())
            out[current] = None
        elif current is not None and (line == "locked" or line.startswith("locked ")):
            out[current] = line[len("locked") :].strip()
    return out


def pid_alive(pid: int) -> bool:
    """Whether ``pid`` names a running process (a permission error counts)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stale_pid(
    reason: str | None, ancestors: set[int], alive: Callable[[int], bool] = pid_alive
) -> int | None:
    """The pid of a session lock whose owner is gone — not this process's
    ancestor and not running — or ``None``. Such a lock outlived its client
    (the CLI can leave one behind when its session exits;
    :func:`prune_worktrees.stale_lock`), so no session owns the tree and the
    close releases it rather than refusing."""
    m = LOCK_PID_RE.search(reason or "")
    if not m:
        return None
    pid = int(m.group(1))
    return None if pid in ancestors or alive(pid) else pid


def stale_note(pid: int, dry_run: bool) -> str:
    verb = "would be released" if dry_run else "released"
    return f"stale session lock from pid {pid}, which is not running: {verb}"


def lock_verdict(
    reason: str | None, ancestors: set[int], alive: Callable[[int], bool] = pid_alive
) -> bool:
    """Whether removal must unlock first. Raises :class:`Refusal` on a lock this
    process cannot prove is its own session's — a stale lock included, which
    is reported as stale rather than lifted."""
    if reason is None:
        return False
    m = LOCK_PID_RE.search(reason)
    if not m:
        raise Refusal(f"worktree is locked with no session pid ({reason!r})")
    pid = int(m.group(1))
    if pid not in ancestors:
        if alive(pid):
            raise Refusal(
                f"worktree is locked by another live process (pid {pid}), "
                "not this session"
            )
        raise Refusal(
            f"worktree carries a stale lock from pid {pid}, which is not "
            "running; unlock it by hand if no session owns this tree"
        )
    return True


def leftover_gaps(ledger: object) -> list[str]:
    """Why each leftover in a parsed ledger lacks a disposition; ``[]`` when
    every item has one. A ledger that is not a list is one gap."""
    if not isinstance(ledger, list):
        return ["the ledger is not a JSON array"]
    gaps: list[str] = []
    for n, entry in enumerate(ledger, 1):
        if not isinstance(entry, dict):
            gaps.append(f"#{n} is not an object")
            continue
        item = str(entry.get("item") or "").strip()
        label = f"#{n} ({item[:60]!r})" if item else f"#{n}"
        raw = str(entry.get("disposition") or "").strip()
        ref = str(entry.get("ref") or "").strip()
        split = DISPOSITION_RE.match(raw)
        disposition = split.group(1).lower() if split else raw.lower()
        if split and not ref:
            ref = (split.group(2) or "").strip()
        if not item:
            gaps.append(f"{label} names no item")
        elif disposition not in DISPOSITIONS:
            gaps.append(
                f"{label} has disposition {raw or 'none'!r}; "
                f"want one of {', '.join(DISPOSITIONS)}"
            )
        elif disposition == "filed" and not ISSUE_RE.match(ref.upper()):
            gaps.append(f"{label} is filed but its ref {ref!r} is no ENG-###")
        elif not ref:
            gaps.append(f"{label} is {disposition} with no ref")
        elif disposition == "handed" and set(re.findall(r"[a-z]+", ref.lower())) & set(
            NOT_A_SESSION
        ):
            gaps.append(f"{label} is handed to {ref!r}, not a live session")
    return gaps


def read_leftovers(path: str | None, state: str) -> int | None:
    """The ledger's item count, after its gate. Raises :class:`Refusal` on a
    removable state with no ledger, an unreadable one, or any item without a
    disposition; a live state reads no ledger and returns ``None``."""
    if path is None:
        if state.strip().lower() in REMOVABLE_STATES:
            raise Refusal(
                f"a {state} close needs --leftovers-file (a JSON array, [] when "
                "nothing was left over): every leftover filed, handed or "
                "dropped before the close"
            )
        return None
    try:
        ledger = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise Refusal(f"unreadable --leftovers-file {path}: {e}") from e
    gaps = leftover_gaps(ledger)
    if gaps:
        raise Refusal(
            f"{len(gaps)} leftover(s) have no disposition — file, hand off or "
            f"drop each before the close: {'; '.join(gaps)}. Expected shape "
            f"(a reason may follow the word, filling an empty ref): "
            f"{LEDGER_EXAMPLE}"
        )
    return len(ledger)


def pr_verdict(prs: list[dict]) -> dict | None:
    """The PR to report (an open one beats the rest); raises on an open one."""
    open_prs = [p for p in prs if p.get("state") == "OPEN"]
    if open_prs:
        raise Refusal(f"PR #{open_prs[0].get('number')} is still open")
    return prs[0] if prs else None


def park_pr(prs: list[dict]) -> dict | None:
    """The open PR a park holds, or ``None`` for a pauser with none open (an
    In Progress session before its PR, a chore by design)."""
    open_prs = [p for p in prs if p.get("state") == "OPEN"]
    return open_prs[0] if open_prs else None


def brief_verdict(
    body: str,
    number: int | None,
    admitted: Sequence[str] = (),
    mode: str = "--park",
) -> None:
    """Raises unless ``body`` carries a resume brief, and — when a PR is held
    — the paragraph holding the last ``resume brief`` mention names PR
    ``number`` after it, as ``#N``, ``PR N`` or a ``/pull/N`` link, so a
    stored autolink still reads. Bounded at the next blank line, so a later
    checklist naming the PR cannot vouch for a stale brief. With no PR there
    is no number to bind the brief to, so it must be the body's **last**
    paragraph — the one just appended — or an earlier park's brief (followed
    by its cost line) or spec prose mentioning a resume brief would pass.

    With ``admitted`` spec files (:func:`admitted_untracked`) the brief must
    also say where the spec lives in Linear (:func:`names_spec_home`)."""
    marks = list(BRIEF_RE.finditer(body))
    if not marks:
        raise Refusal(
            f"{mode} needs a resume brief on the issue (linear_issue.py append "
            "a '**Resume brief**: …' naming the next step, and the PR when "
            "one is open)"
        )
    start = marks[-1].start()
    end = body.find("\n\n", start)
    if number is None and end != -1 and body[end:].strip():
        raise Refusal(
            "with no open PR, the resume brief must be the issue body's "
            "last paragraph — append a fresh one naming the next step"
        )
    brief = body[start : end if end != -1 else len(body)]
    if number is not None and not re.search(rf"(?:#|\bPR |/pull/){number}\b", brief):
        raise Refusal(f"the issue's resume brief does not name PR #{number}")
    if admitted and not names_spec_home(brief):
        raise spec_home_refusal("the resume brief", list(admitted))


# --- probes ----------------------------------------------------------------


def ancestor_chain(run: Runner, start: int) -> list[int]:
    """This process and every parent up to init, nearest first, through ``ps``."""
    chain: list[int] = []
    pid = start
    while pid > 1 and pid not in chain and len(chain) < MAX_ANCESTRY:
        chain.append(pid)
        rc, out, _ = run(["ps", "-o", "ppid=", "-p", str(pid)], None)
        text = out.strip()
        if rc != 0 or not text.isdigit():
            break
        pid = int(text)
    return chain


def ancestor_pids(run: Runner, start: int) -> set[int]:
    """This process and every parent up to init, read through ``ps``."""
    return set(ancestor_chain(run, start))


def admitted_untracked(run: Runner, tier: str | None, path: str) -> list[str]:
    """The untracked root files an advisor-tier worktree may close or park
    with — its spec file, which a read-only session never commits — or ``[]``
    when the carve-out does not apply. It applies only when the recorded tier
    is ``advisor`` and **every** uncommitted change (bytecode caches aside) is
    an untracked file at the worktree root: one tracked modification, a path
    in a subdirectory, an untracked directory or a quoted (unusual) name, and
    the whole tree gets the ordinary dirty gate. Fails closed on an unread
    status."""
    if tier != prune_worktrees.ADVISOR:
        return []
    rc, out, _ = run(["git", "-C", path, "status", "--porcelain"], None)
    if rc != 0:
        return []
    names: list[str] = []
    # Split on "\n" alone: porcelain ends records there, while splitlines()
    # would also break an unquoted name at U+2028 and its kin.
    for line in out.split("\n"):
        if not line.strip() or prune_worktrees.is_bytecode_cache(line):
            continue
        entry = line[3:]
        if not line.startswith("?? ") or not entry or '"' in entry or "/" in entry:
            return []
        names.append(entry)
    return names


def names_spec_home(text: str) -> bool:
    """Whether ``text`` says where the spec lives in Linear: a mention of the
    spec beside one of :data:`SPEC_HOME_FORMS`. An
    admitted spec file is about to be left behind or removed with the tree,
    so the file must never be the only copy."""
    return bool(SPEC_RE.search(text) and SPEC_HOME_RE.search(text))


#: The paragraph a refused close appends verbatim: a test holds it to
#: :func:`names_spec_home`, so the refusal's example always passes the gate.
SPEC_HOME_EXAMPLE = "**Spec**: the Design spec section of this issue's body."


def spec_home_refusal(where: str, names: list[str]) -> Refusal:
    # The body gate reads every paragraph, so one appended line passes it; the
    # park's reads only the brief, so the line must sit inside a fresh brief.
    if where == "the issue body":
        remedy = (
            "append it with `linear_issue.py append --id ENG-### --text "
            f'"{SPEC_HOME_EXAMPLE}"`'
        )
    else:
        remedy = "append a fresh resume brief whose paragraph carries it"
    return Refusal(
        f"the worktree holds untracked {', '.join(names)}, so {where} must say "
        "where the spec lives in Linear: one paragraph (no blank line inside "
        f"it) naming the spec and one of "
        f"{', '.join(repr(f) for f in SPEC_HOME_FORMS)} — the file is never "
        f"the only copy. Accepted verbatim: {SPEC_HOME_EXAMPLE!r}; {remedy}, "
        "then re-run"
    )


def body_spec_home(body: str, names: list[str]) -> None:
    """The In Review / Done gate: some paragraph of the issue body names the
    spec's Linear home. Raises otherwise."""
    if not any(names_spec_home(p) for p in body.split("\n\n")):
        raise spec_home_refusal("the issue body", names)


def git_safety(
    run: Runner,
    path: str,
    branch: str,
    prs: list[dict],
    admitted: Sequence[str] = (),
) -> None:
    """The pruner's uncommitted/unpushed gate, plus the two no-upstream
    carve-outs: nothing to push, or HEAD already recorded as a merged PR's
    head (its remote branch deleted on merge, then pruned by a fetch). With
    ``admitted`` files (:func:`admitted_untracked`) the dirty half is already
    proven to be only those, so only the unpushed half runs."""

    def git(args: list[str]) -> tuple[int, str, str]:
        return run(["git", *args], None)

    if admitted:
        reason = prune_worktrees.unpushed_reason(branch, git, ["-C", path])
    else:
        reason = prune_worktrees.unsafe_reason(path, branch, git)
    if reason is not None and reason.startswith(NO_UPSTREAM_PREFIX):
        rc, head, _ = git(["-C", path, "rev-parse", "HEAD"])
        merged_heads = {p.get("headRefOid") for p in prs if p.get("state") == "MERGED"}
        if rc == 0 and head.strip() and head.strip() in merged_heads:
            return
        rc, out, _ = git(["-C", path, "rev-list", "--count", "origin/main..HEAD"])
        count = out.strip()
        if rc == 0 and count == "0":
            return
        reason = (
            f"no upstream and {count} commit(s) beyond origin/main"
            if rc == 0 and count.isdigit()
            else reason
        )
    if reason is not None:
        raise Refusal(reason)


def read_prs(run: Runner, branch: str) -> list[dict]:
    rc, out, err = run(
        [
            "gh", "pr", "list", "--repo", REPO, "--head", branch,
            "--state", "all", "--json", "number,state,headRefOid",
        ],
        None,
    )  # fmt: skip
    if rc != 0:
        raise Refusal(f"could not read the branch's PRs: {first_line(err)}")
    try:
        prs = json.loads(out or "[]")
    except json.JSONDecodeError as e:
        raise Refusal(f"unreadable gh pr list output: {e}") from e
    if not isinstance(prs, list):
        raise Refusal("unreadable gh pr list output")
    return prs


def locate(run: Runner) -> tuple[str, str, str, str]:
    """``(worktree, branch, base, worktree-list porcelain)`` for the cwd."""
    rc, top, err = run(["git", "rev-parse", "--show-toplevel"], None)
    if rc != 0:
        raise Refusal(f"not inside a git worktree: {first_line(err)}")
    rc, porcelain, err = run(["git", "worktree", "list", "--porcelain"], None)
    if rc != 0:
        raise Refusal(f"git worktree list failed: {first_line(err)}")
    trees = prune_worktrees.parse_worktrees(porcelain)
    bases = [t for t in trees if prune_worktrees.is_base(t)]
    if not bases:
        raise Refusal("main is not checked out in any worktree")
    worktree = str(Path(top.strip()).resolve())
    base = str(Path(bases[0]["path"]).resolve())
    if worktree == base:
        raise Refusal("run from the session's worktree, not the base checkout")
    mine = [t for t in trees if str(Path(t["path"]).resolve()) == worktree]
    if not mine or not mine[0].get("branch"):
        raise Refusal("this worktree has no branch checked out")
    return worktree, mine[0]["branch"], base, porcelain


# --- the act ---------------------------------------------------------------


def write_state(issue: str, state: str, dry_run: bool) -> None:
    """One state write through ``board_batch``; a dry run resolves the state
    name without writing. Raises on any failure."""
    api_key = board_batch.env_var("DROPSET_LINEAR_API_KEY")
    project = board_batch.linear_project()
    updates = {issue: {"state": state}}
    by_number = board_batch.index_by_number(
        board_batch.fetch_issues_by_number(
            api_key, project, board_batch.referenced_numbers(updates)
        )
    )
    board_batch.apply_fields(
        api_key, updates, by_number, dry_run=dry_run, emit=lambda _line: None
    )


def dismiss_threads(run: Runner, prs: list[dict], result: dict) -> None:
    """Dismiss the branch's PR threads, before the removal. Best-effort: the
    state already landed (or, on a park, the cost line did) and the gates
    passed, so a failure is a note — and the scheduler's repo-wide sweep
    collects whatever is left at shutdown or the next startup."""
    numbers = {int(p["number"]) for p in prs if p.get("number") is not None}
    if not numbers:
        return
    # Unsubscribe only on merge: a closed PR can be reopened.
    keep = {
        int(p["number"])
        for p in prs
        if p.get("number") is not None and p.get("state") != "MERGED"
    }
    try:
        rc, out = pr_notifications.dismiss(
            lambda gh_args: run(["gh", *gh_args], None),
            numbers,
            apply=True,
            keep_subscription=keep,
        )
    except Exception as e:  # noqa: BLE001 — the state landed; never lose the removal
        result["notifications"] = f"dismissal failed: {type(e).__name__}: {e}"
        result["notes"].append(f"notifications: {result['notifications']}")
        return
    result["notifications"] = pr_notifications.summary(out)
    if rc != 0 or out["failed"] or out["unsubscribe_failed"] or out["notice"]:
        result["notes"].append(f"notifications: {result['notifications']}")


def reclaim(run: Runner, worktree: str, result: dict) -> None:
    """``make clean`` in the tree being removed, so its multi-GB ``target/``
    and ``node_modules`` go now rather than at the next startup pass — a
    removal that then fails (exit 2) still leaves the disk reclaimed. The
    target deletes only ignored build trees (never ``cargo clean``, which would
    wipe the shared pool). Best-effort: a failure is a note, never a lost
    removal."""
    rc, _, err = run(["make", "-C", worktree, "clean"], None)
    result["reclaimed"] = rc == 0
    if rc != 0:
        result["notes"].append(f"make clean failed: {first_line(err)}")


def reclaim_private(
    issue: str, apply: bool, result: dict, root: Path | None = None
) -> None:
    """Remove the closing issue's private cargo target directory (the cargo
    home's ``target/dropset-<n>``), when one exists — never offered, always
    done (operator ruling): a session gives itself one only when the cargo pool
    misbehaves, it is several GB, and no other session uses it. The digest
    keeps the evidence that it existed (``session_digest``'s private-target
    flag). Best-effort: a failure is a note, and its tombstone is a non-lane
    entry the next lane wipe collects."""
    env = dict(os.environ)
    if root is None:
        root = cargo_lanes.target_root(env)
    number = int(issue.split("-")[1])
    # A number that could name a lane never has a private dir.
    if number < max(cargo_lanes.PRIVATE_MIN, cargo_lanes.lane_count()):
        return
    try:
        out = cargo_lanes.remove_private(root, number, apply)
    except (OSError, ValueError) as e:
        result["notes"].append(f"private target dir not checked: {e}")
        return
    result["private_target"] = out
    if out is None:
        return
    size = cargo_lanes.human(out["bytes"])
    if out["action"] == "removed":
        result["notes"].append(f"private target dir {out['path']} removed ({size})")
    elif out["action"] == "would remove":
        result["notes"].append(f"dry run: would remove {out['path']} ({size})")
    else:
        result["notes"].append(
            f"private target dir {out['path']} not removed: {out['action']}"
        )


def remove(
    run: Runner,
    base: str,
    worktree: str,
    branch: str,
    lock: str | None,
    notes: list[str],
    admitted: Sequence[str] = (),
):
    """Unlock (when ours), delete the ``admitted`` untracked files by name,
    remove without ``--force``, delete the branch. Returns ``None`` once the
    tree is gone, else the reason it is still there; a failed file delete,
    branch delete or prune is appended to ``notes``.

    ``git worktree remove`` without ``--force`` refuses an untracked file, so
    the admitted ones go by name, after the unlock (a failed unlock keeps
    them) — never a ``--force``, which would also discard anything that
    changed since the gate. A failed delete leaves the file, so the removal
    below refuses and re-locks."""

    def git(*args: str) -> tuple[int, str, str]:
        return run(["git", "-C", base, *args], None)

    if lock is not None:
        rc, _, err = git("worktree", "unlock", worktree)
        if rc != 0:
            return f"unlock failed: {first_line(err)}"
    if admitted:
        rc, _, err = run(
            ["rm", "--", *(str(Path(worktree) / n) for n in admitted)], None
        )
        if rc != 0:
            notes.append(f"admitted file removal failed: {first_line(err)}")
    rc, _, err = git("worktree", "remove", worktree)
    if rc != 0:
        why = f"worktree remove refused: {first_line(err)}"
        if lock is not None:
            # Restore the session's protection; the tree is still live.
            l_rc, _, l_err = git("worktree", "lock", "--reason", lock, worktree)
            if l_rc != 0:
                why += f"; re-lock FAILED, tree left unlocked: {first_line(l_err)}"
        return why
    # A squash-merged tip is not an ancestor of main, so -d would refuse; the
    # gates above proved every commit pushed.
    for args in (("branch", "-D", branch), ("worktree", "prune")):
        a_rc, _, a_err = git(*args)
        if a_rc != 0:
            notes.append(f"git {' '.join(args[:2])} failed: {first_line(a_err)}")
    return None


def append_line(issue: str, line: str) -> None:
    """The cost line, through the zero-echo body append. Raises on failure."""
    linear_issue.append_body(
        board_batch.env_var("DROPSET_LINEAR_API_KEY"), issue, line, dry_run=False
    )


def read_body(issue: str) -> str:
    """The issue body, fetched zero-echo, for the park's brief gate."""
    found = linear_issue.fetch_issue_body(
        board_batch.env_var("DROPSET_LINEAR_API_KEY"), issue
    )
    return found.get("description") or ""


def price_session(session_id: str | None, notes: list[str]) -> str | None:
    """The session's cost line, or ``None`` with a note saying why it is
    skipped. Priced before any write, so the close never waits on a
    transcript read between the state landing and the removal."""
    if not session_id:
        notes.append(
            "cost line skipped, no session id (pass --session-id or export "
            f"{session_metrics.SESSION_ID_ENV})"
        )
        return None
    try:
        return session_metrics.session_cost_line(session_id)
    except Exception as e:  # noqa: BLE001 — a skipped line never stops a close
        notes.append(f"cost line skipped, session {session_id} not priced: {e}")
        return None


def brief_session(session_id: str | None) -> str | None:
    """The ``session_metrics.py --brief`` paragraph, or ``None`` when the
    session cannot be priced — silently, since ``price_session`` already
    notes why for the same id."""
    if not session_id:
        return None
    try:
        return session_metrics.session_brief(session_id)
    except Exception:  # noqa: BLE001 — a skipped brief never stops a close
        return None


def read_issue_state(issue: str) -> str | None:
    """The issue's workflow state name, one Linear read."""
    return linear_issue.issue_state(
        board_batch.env_var("DROPSET_LINEAR_API_KEY"), issue
    )


def leave_terminal(
    result: dict,
    writer: Callable[[str, str, bool], None],
    state_reader: Callable[[str], str | None] | None,
) -> None:
    """A park with an open PR ends the session's terminal state: an In Review
    issue is written In Progress, so the board shows a paused session, not a
    handed-off one. Best-effort: a failure is a note, the park goes on."""
    read = state_reader or read_issue_state
    try:
        if read(result["issue"]) != "In Review":
            return
        writer(result["issue"], "In Progress", False)
    except Exception as e:  # noqa: BLE001 — a park never stops on a mark
        result["notes"].append(f"terminal state not left (In Review kept): {e}")
        return
    result["notes"].append("left terminal: In Review -> In Progress")


def parked(
    args: argparse.Namespace,
    result: dict,
    coster: Callable[[str | None, list[str]], str | None],
    appender: Callable[[str, str], None],
    run: Runner = real_run,
    base: str = "",
    tier: str | None = None,
    writer: Callable[[str, str, bool], None] = write_state,
    state_reader: Callable[[str], str | None] | None = None,
) -> tuple[int, dict]:
    """The park's act, once its gates passed: the cost line, then, for an open
    PR whose issue reads In Review, In Progress (:func:`leave_terminal`; an
    advisor ``tier`` is exempt), then the held PR's threads marked done with
    the subscription kept (best-effort), then a stale lock released
    (best-effort) — no removal."""
    line = coster(args.session_id, result["notes"])
    stale = result.get("stale_lock")
    if args.dry_run:
        result["cost_line"] = line
        if stale is not None:
            result["notes"].append(stale_note(stale, True))
        result["notes"].append("dry run: park gates passed")
        return 0, result
    if line is not None:
        try:
            appender(result["issue"], line)
            result["cost_line"] = line
        except Exception as e:  # noqa: BLE001 — nothing to undo; keep the client
            # A killed client never reads this result, so a failed append
            # must keep it alive to see the note: exit 1, and no kill.
            result["notes"].append(
                f"cost line not appended: {e}; client left running so this is "
                "seen — re-run --park (with --session-id to retry the append, "
                "without it once the line is in by hand)"
            )
            return 1, result
    held = result["pr"]
    if held and tier != prune_worktrees.ADVISOR:
        leave_terminal(result, writer, state_reader)
    if held:
        # The stand-down's own-PR dismissal: the PR is open, so the
        # subscription stays and new activity re-creates the thread.
        dismiss_threads(run, [held], result)
    if stale is not None:
        rc, _, err = run(
            ["git", "-C", base, "worktree", "unlock", result["worktree"]], None
        )
        result["notes"].append(
            stale_note(stale, False)
            if rc == 0
            else f"stale session lock from pid {stale} not released: {first_line(err)}"
        )
        result["notes"].append(
            "the lock's client is gone, so none is ended — close the tab by hand"
        )
    what = f"PR #{held.get('number')} open" if held else "no PR open"
    result["notes"].append(f"parked: {what}, worktree and branch kept for the resume")
    if result["client_pid"] is not None:
        result["notes"].append(
            f"ending the client (pid {result['client_pid']}) once this prints; "
            "resume from the brief in a fresh session"
        )
    return 0, result


def command_name(run: Runner, pid: int) -> str:
    """The basename of ``pid``'s command, through ``ps``; ``""`` if unread."""
    rc, out, _ = run(["ps", "-o", "comm=", "-p", str(pid)], None)
    return Path(out.strip()).name if rc == 0 else ""


def process_cwd(run: Runner, pid: int) -> str | None:
    """``pid``'s working directory through ``lsof``, or ``None`` if unread."""
    rc, out, _ = run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], None)
    if rc != 0:
        return None
    return next((ln[1:] for ln in out.splitlines() if ln.startswith("n")), None)


def within(path: str, root: str) -> bool:
    """Whether ``path`` is ``root`` or beneath it, both resolved."""
    p, r = Path(path).resolve(), Path(root).resolve()
    return p == r or r in p.parents


def client_pid(
    reason: str | None,
    ancestors: set[int],
    alive: Callable[[int], bool],
    run: Runner,
    chain: list[int] | None = None,
    worktree: str | None = None,
) -> int:
    """The session's own client, read from the harness's worktree lock,
    proven an ancestor by :func:`lock_verdict` and named ``CLIENT_COMM`` — an
    ancestor alone could be a shell or the terminal above the client. Raises
    when it cannot be.

    With no lock, the client is the **nearest** ancestor in ``chain`` named
    ``CLIENT_COMM``. A resumed session runs in a worktree the harness locked
    for the first client only (``claude --resume`` locks nothing), so the
    resumed park would otherwise refuse and leave the tab for a human. The
    nearest is this session's own client, never one above it that launched
    a nested session. With no lock tying it to the tree, it must also be
    running **in** ``worktree`` (:func:`process_cwd`): a session whose shell
    merely ``cd``'d into another, unlocked worktree would otherwise end its
    own client while parking someone else's tree."""
    if reason is None:
        own = next(
            (p for p in (chain or [])[1:] if command_name(run, p) == CLIENT_COMM),
            None,
        )
        if own is None:
            raise Refusal(
                "worktree carries no session lock and no ancestor runs "
                f"{CLIENT_COMM!r}, so the client to end is unknown — re-run "
                f"{NO_EXIT_RERUN}"
            )
        cwd = process_cwd(run, own)
        if worktree is None or cwd is None or not within(cwd, worktree):
            raise Refusal(
                f"worktree carries no session lock, and the nearest {CLIENT_COMM!r} "
                f"ancestor (pid {own}) runs in {cwd or 'an unreadable directory'}, "
                f"not this worktree — re-run {NO_EXIT_RERUN}"
            )
        return own
    lock_verdict(reason, ancestors, alive)
    m = LOCK_PID_RE.search(reason)
    assert m is not None  # lock_verdict refused a pid-less lock
    pid = int(m.group(1))
    name = command_name(run, pid)
    if name != CLIENT_COMM:
        raise Refusal(
            f"the lock's pid {pid} runs {name or 'nothing readable'!r}, not "
            f"{CLIENT_COMM!r}, so it is not ended — pass --no-exit"
        )
    return pid


def still_ours(pid: int, run: Runner = real_run, start: int | None = None) -> bool:
    """Re-proves, just before the kill, that ``pid`` is still an ancestor named
    ``CLIENT_COMM``: a client that died after the gates leaves its pid free for
    reuse, and the cost-line write between the two can take seconds."""
    ancestors = ancestor_pids(run, os.getpid() if start is None else start)
    return pid in ancestors and command_name(run, pid) == CLIENT_COMM


def end_client(
    pid: int,
    kill: Callable[[int, int], None] = os.kill,
    alive: Callable[[int], bool] = pid_alive,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """SIGTERM the client, then wait up to ``EXIT_WAIT`` seconds for it to go.
    Whether it went; this process is its descendant, so a ``True`` is seldom
    seen."""
    try:
        kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    for _ in range(int(EXIT_WAIT / EXIT_POLL)):
        if not alive(pid):
            return True
        sleep(EXIT_POLL)
    return not alive(pid)


def close(
    args: argparse.Namespace,
    run: Runner = real_run,
    writer: Callable[[str, str, bool], None] = write_state,
    pid: int | None = None,
    alive: Callable[[int], bool] = pid_alive,
    coster: Callable[[str | None, list[str]], str | None] = price_session,
    appender: Callable[[str, str], None] = append_line,
    body_reader: Callable[[str], str] = read_body,
    tier_reader: Callable[[str, str], str | None] = prune_worktrees.tier_of,
    target_root: Path | None = None,
    briefer: Callable[[str | None], str | None] = brief_session,
    state_reader: Callable[[str], str | None] | None = None,
) -> tuple[int, dict]:
    park = getattr(args, "park", False)
    result: dict = {
        "issue": None,
        "state": args.state,
        "worktree": None,
        "branch": None,
        "pr": None,
        "dry_run": args.dry_run,
        "keep_worktree": args.keep_worktree or park,
        "park": park,
        "refused": None,
        "leftovers": None,
        "state_written": False,
        "notifications": None,
        "reclaimed": False,
        "private_target": None,
        "removed": False,
        "cost_line": None,
        "brief": None,
        "client_pid": None,
        "end": False,
        "tab": None,
        "close_log": None,
        "main_checkout": None,
        "stale_lock": None,
        "admitted": [],
        "notes": [],
    }
    if getattr(args, "end", False):
        return ended(
            args,
            result,
            run,
            writer,
            pid,
            alive,
            coster,
            appender,
            briefer,
            body_reader,
        )
    try:
        worktree, branch, base, porcelain = locate(run)
        result.update(worktree=worktree, branch=branch)
        # The first entry is always the main checkout: the tab signal after a
        # removal runs from there, the session's own tree being gone.
        first = prune_worktrees.parse_worktrees(porcelain)[0]["path"]
        result["main_checkout"] = str(Path(first).resolve())
        result["issue"] = issue_for(branch, args.issue)
        closing = (args.state or "").strip().lower() in REMOVABLE_STATES
        if park:
            if args.state is not None:
                raise Refusal("--park writes no state; drop --state")
        elif getattr(args, "no_exit", False) and not closing:
            raise Refusal("--no-exit applies only to --park or a Done / Canceled close")
        try:
            tier = tier_reader(base, worktree)
        except (OSError, ValueError):  # an unreadable marker is no advisor
            tier = None
        admitted = admitted_untracked(run, tier, worktree)
        result["admitted"] = admitted
        if admitted:
            result["notes"].append(
                "advisor tier: admitted untracked root file(s) "
                f"{', '.join(admitted)} (the spec's Linear home is checked)"
            )

        def issue_body() -> str:
            try:
                return body_reader(result["issue"])
            except Exception as e:  # noqa: BLE001 — an unread brief is no brief
                raise Refusal(f"could not read the issue body: {e}") from e

        if park:
            prs = read_prs(run, branch)
            git_safety(run, worktree, branch, prs, admitted)
            result["pr"] = park_pr(prs)
            held = result["pr"]
            brief_verdict(issue_body(), int(held["number"]) if held else None, admitted)
            reason = lock_reasons(porcelain).get(worktree)
            chain = ancestor_chain(run, os.getpid() if pid is None else pid)
            ancestors = set(chain)
            result["stale_lock"] = stale_pid(reason, ancestors, alive)
            # A stale lock's client is gone, so there is none to end: the park
            # releases the lock and leaves the tab, as --no-exit does. Any
            # other lock must be this session's, --no-exit or not.
            if result["stale_lock"] is None:
                if getattr(args, "no_exit", False):
                    lock_verdict(reason, ancestors, alive)
                else:
                    result["client_pid"] = client_pid(
                        reason, ancestors, alive, run, chain, worktree
                    )
                    if reason is None:
                        result["notes"].append(
                            "no session lock (a resumed session); the client "
                            f"is the nearest {CLIENT_COMM!r} ancestor, pid "
                            f"{result['client_pid']}"
                        )
            result["brief"] = briefer(args.session_id)
            return parked(
                args, result, coster, appender, run, base, tier, writer, state_reader
            )
        if args.state is None:
            raise Refusal("--state is required unless --park")
        if (
            not args.keep_worktree
            and args.state.strip().lower() not in REMOVABLE_STATES
        ):
            raise Refusal(
                f"state {args.state!r} leaves the issue live, so the worktree "
                "must stay — pass --keep-worktree"
            )
        result["leftovers"] = read_leftovers(args.leftovers_file, args.state)
        prs = read_prs(run, branch)
        git_safety(run, worktree, branch, prs, admitted)
        result["pr"] = pr_verdict(prs)
        if admitted:
            body_spec_home(issue_body(), admitted)
        lock = None
        if not args.keep_worktree:
            reason = lock_reasons(porcelain).get(worktree)
            ancestors = ancestor_pids(run, os.getpid() if pid is None else pid)
            stale = stale_pid(reason, ancestors, alive)
            if stale is not None:
                # Released by the removal's own unlock, after the state write;
                # said only once the removal confirms it (a failed one re-locks).
                result["stale_lock"] = stale
                if args.dry_run:
                    result["notes"].append(stale_note(stale, True))
                lock = reason
            elif lock_verdict(reason, ancestors, alive):
                lock = reason
        # Every Done or Canceled close runs the last step; --no-exit only
        # keeps the client, as on a park.
        result["end"] = closing
        if closing and not getattr(args, "no_exit", False):
            # The operator's Done yes is the session's end: name the client
            # now, before any write, so an unknown one refuses with nothing
            # changed. A stale lock's client is gone, so the nearest is used.
            reason = lock_reasons(porcelain).get(worktree)
            chain = ancestor_chain(run, os.getpid() if pid is None else pid)
            if stale_pid(reason, set(chain), alive) is not None:
                reason = None
            result["client_pid"] = client_pid(
                reason, set(chain), alive, run, chain, worktree
            )
    except Refusal as e:
        result["refused"] = str(e)
        return 1, result

    line = coster(args.session_id, result["notes"])
    result["brief"] = briefer(args.session_id)
    try:
        writer(result["issue"], args.state, args.dry_run)
    except Exception as e:  # noqa: BLE001 — any failure must stop the removal
        result["refused"] = f"state write failed or unconfirmed, nothing removed: {e}"
        return 1, result
    # A closed issue's private target dir goes whether or not the worktree
    # does; an In Review handoff's session is still live, so it stays.
    if args.dry_run:
        result["cost_line"] = line
        if closing:
            reclaim_private(result["issue"], False, result, target_root)
        result["notes"].append("dry run: gates passed, state name resolved")
        return 0, result
    result["state_written"] = True
    if line is not None:
        try:
            appender(result["issue"], line)
            result["cost_line"] = line
        except Exception as e:  # noqa: BLE001 — the state landed; go on
            result["notes"].append(f"cost line not appended: {e}")
            if result["client_pid"] is not None:
                result["notes"].append(KEPT_ALIVE)
                # The client stays to show why; the tab is still signalled
                # and the close still logged.
                result["client_pid"] = None
    dismiss_threads(run, prs, result)
    if closing:
        reclaim_private(result["issue"], True, result, target_root)

    if args.keep_worktree:
        result["notes"].append("worktree kept; the operator removes it")
        return 0, ending_note(result)
    reclaim(run, worktree, result)
    why = remove(run, base, worktree, branch, lock, result["notes"], admitted)
    if why is not None:
        result["notes"].append(
            f"{why}; startup's next pass collects it once this session exits "
            "(the issue is closed, so only a live lock holds it), or remove it "
            f"by hand from the base checkout (git worktree remove {worktree})"
        )
        return 2, result
    if result["stale_lock"] is not None:
        result["notes"].append(stale_note(result["stale_lock"], False))
    result["removed"] = True
    return 0, ending_note(result)


def ending_note(result: dict) -> dict:
    """Names the client a finished session's success ends, if any. The tab's
    outcome is the last step's note (:func:`last_step`), composed once the
    calls have run, never claimed ahead of them."""
    if result["client_pid"] is not None:
        result["notes"].append(
            f"ending the client (pid {result['client_pid']}) once this prints"
        )
    return result


def ended(
    args: argparse.Namespace,
    result: dict,
    run: Runner,
    writer: Callable[[str, str, bool], None],
    pid: int | None,
    alive: Callable[[int], bool],
    coster: Callable[[str | None, list[str]], str | None],
    appender: Callable[[str, str], None],
    briefer: Callable[[str | None], str | None],
    body_reader: Callable[[str], str] = read_body,
) -> tuple[int, dict]:
    """``--end``: a finished session with no worktree to remove (a chore or a
    daily role in the base checkout) ends on its last yes; with no ``--state``
    it is also a chore's pause, the issue keeping its state, which ends only
    when the issue body's last paragraph is a resume brief (the rule ``--park``
    applies with no open PR). The gates name the
    client — the nearest ``claude`` ancestor running in this checkout — then
    the optional state lands, then the cost line, and ``main`` ends the client.
    A failed write exits 1, so the client stays to show why; a failed append
    keeps the client, the last step still running."""
    result["keep_worktree"] = True
    try:
        if getattr(args, "park", False) or args.keep_worktree or args.leftovers_file:
            raise Refusal("--end takes no --park, --keep-worktree or --leftovers-file")
        issue = args.issue
        if issue is not None and not ISSUE_RE.match(issue):
            raise Refusal(f"--issue must be ENG-###, not {issue!r}")
        if args.state is not None and issue is None:
            raise Refusal("--end with --state needs --issue ENG-###")
        if (
            args.state is not None
            and args.state.strip().lower() not in REMOVABLE_STATES
        ):
            raise Refusal("--end ends a finished session: --state is Done or Canceled")
        result["issue"] = issue
        rc, top, err = run(["git", "rev-parse", "--show-toplevel"], None)
        if rc != 0:
            raise Refusal(f"not inside a git checkout: {first_line(err)}")
        result["worktree"] = str(Path(top.strip()).resolve())
        rc, porcelain, err = run(["git", "worktree", "list", "--porcelain"], None)
        if rc != 0:
            raise Refusal(f"git worktree list failed: {first_line(err)}")
        # The first entry is always the main checkout, whatever it has checked
        # out; the rest are worktrees, whose gates --end would skip (clean,
        # pushed, ledger, PR, removal).
        trees = [
            str(Path(t["path"]).resolve())
            for t in prune_worktrees.parse_worktrees(porcelain)
        ]
        if not trees or result["worktree"] != trees[0]:
            raise Refusal(
                "--end runs only in the base checkout; a worktree closes with "
                "--state Done (or --park)"
            )
        result["main_checkout"] = trees[0]
        if issue is not None and args.state is None:
            # A pause is resumed from its brief, so it needs one, as a park does.
            try:
                body = body_reader(issue)
            except Exception as e:  # noqa: BLE001 — an unread brief is no brief
                raise Refusal(f"could not read the issue body: {e}") from e
            try:
                brief_verdict(body, None, mode="a pause (--end --issue, no --state)")
            except Refusal as e:
                raise Refusal(f"{e}; then run --end again") from e
        # The last step runs with --no-exit too; it only keeps the client.
        result["end"] = True
        if not getattr(args, "no_exit", False):
            chain = ancestor_chain(run, os.getpid() if pid is None else pid)
            own = client_pid(None, set(chain), alive, run, chain, result["worktree"])
            # Every worktree sits under the base, so a worktree client whose
            # shell cd'd here would pass the check above: refuse it by its cwd.
            cwd = process_cwd(run, own) or ""
            if any(within(cwd, t) for t in trees[1:]):
                raise Refusal(
                    f"the client (pid {own}) runs in the worktree {cwd}; close "
                    "it there with --state Done (or --park)"
                )
            result["client_pid"] = own
    except Refusal as e:
        result["refused"] = str(e)
        return 1, result
    line = coster(args.session_id, result["notes"])
    result["brief"] = briefer(args.session_id)
    if args.state is not None:
        try:
            writer(issue, args.state, args.dry_run)
        except Exception as e:  # noqa: BLE001 — keep the client to show it
            result["refused"] = f"state write failed or unconfirmed: {e}"
            result["client_pid"], result["end"] = None, False
            return 1, result
        result["state_written"] = not args.dry_run
    if args.dry_run:
        result["cost_line"] = line
        result["notes"].append("dry run: end gates passed")
        return 0, result
    if line is not None and issue is not None:
        try:
            appender(issue, line)
        except Exception as e:  # noqa: BLE001 — nothing to undo; keep the client
            # As in a Done close: the client stays to show why, while the
            # tab is still signalled and the close still logged.
            result["notes"].extend([f"cost line not appended: {e}", KEPT_ALIVE])
            result["client_pid"] = None
            return 0, result
    result["cost_line"] = line
    return 0, ending_note(result)


def parse_args(
    argv: list[str], environ: dict[str, str] | None = None
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="close_session.py")
    parser.add_argument(
        "--state", default=None, help="closing state name, e.g. Done or 'In Review'"
    )
    parser.add_argument(
        "--park",
        action="store_true",
        help="end a held session: PR open, no state write, worktree kept",
    )
    parser.add_argument(
        "--no-exit",
        action="store_true",
        help="leave the client running (a human-driven park, close or end)",
    )
    parser.add_argument(
        "--end",
        action="store_true",
        help="end a base-checkout session (finished, or a chore's pause)",
    )
    parser.add_argument("--issue", default=None, help="ENG-### when the branch is not")
    parser.add_argument(
        "--keep-worktree",
        action="store_true",
        help="write the state but leave the worktree for the operator",
    )
    parser.add_argument(
        "--leftovers-file",
        default=None,
        help="JSON leftover ledger; required for a Done or Canceled close",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="run every gate, write nothing"
    )
    parser.add_argument(
        "--mark-done-ask",
        action="store_true",
        help="with --dry-run: after a clean dry run, mark the tab as asking "
        "the Done question (iterm_api.py done-ask); an --end close skips it",
    )
    parser.add_argument(
        "--checklist",
        default=None,
        help="with --dry-run: the checklist's state; also prints the close "
        "summary (close_summary.py) as `summary`. Needs --tree and --issue-state",
    )
    parser.add_argument("--tree", default=None, help="summary: git safety, in words")
    parser.add_argument(
        "--issue-state", default=None, help="summary: the issue's state, as read"
    )
    parser.add_argument(
        "--verdict-file",
        default=None,
        help="summary: the queue watch's wait-for-queue-<pr>.json",
    )
    parser.add_argument(
        "--session-id",
        default=None,
        help=(
            "the session UUID: append its cost line to the issue after the "
            f"state; defaults to ${session_metrics.SESSION_ID_ENV}"
        ),
    )
    args = parser.parse_args(argv[1:])
    if args.mark_done_ask and not args.dry_run:
        parser.error("--mark-done-ask needs --dry-run: it marks after the gates pass")
    summary = (args.checklist, args.tree, args.issue_state)
    if any(v is not None for v in (*summary, args.verdict_file)):
        if None in summary or not args.dry_run or args.park:
            parser.error(
                "the close summary needs --dry-run (no --park) with --checklist, "
                "--tree and --issue-state together"
            )
    args.session_id, _ = session_metrics.resolve_session_id(args.session_id, environ)
    return args


def main() -> int:
    args = parse_args(sys.argv)
    # A real call follows the Done question's answer, whatever its own verdict,
    # so it drops the tab's asking mark. Best effort: the report is discarded.
    if not args.dry_run:
        iterm_api.clear_done_ask()
    rc, result = close(args)
    if args.mark_done_ask and args.state == "Done" and rc == 0 and not args.end:
        result["done_ask"] = iterm_api.mark_done_ask()
    if isinstance(getattr(args, "checklist", None), str) and rc == 0:
        result["summary"] = summary_for(args, result)
    live = rc == 0 and not result["dry_run"]
    step = None
    if live and (result.get("park") or result.get("end")):
        sid = getattr(args, "session_id", None)
        step = last_step(result, sid if isinstance(sid, str) else None)
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    sys.stdout.flush()
    # Last, after every write: a kill any earlier could land before the cost
    # line, the session's durable record. The printed result is best-effort —
    # the killed client seldom reads it — which is why a failed append exits 1
    # above and never reaches here.
    pid = result["client_pid"]
    if not live or pid is None:
        return rc
    if not still_ours(pid):
        return _warn(f"client pid {pid} is no longer this session's; not ended")
    if step is not None:
        # The tool dies with its client, so what reaches the tab after the
        # exit is a detached child's to write.
        spawn_after(step, pid)
    if not end_client(pid):
        return _warn(
            f"client pid {pid} still running after SIGTERM and {EXIT_WAIT}s; "
            "close the tab by hand"
        )
    return rc


def summary_for(args: argparse.Namespace, result: dict) -> str:
    """The close summary for a passed dry run: the PR and its ending come from
    the gates' own read, the metrics word from whether they priced a brief."""
    pr = result.get("pr")
    outcome = "none"
    if pr is not None:
        outcome = "merged" if pr.get("state") == "MERGED" else "closed"
    return close_summary.render(
        issue=result["issue"],
        pr=int(pr["number"]) if pr else None,
        outcome=outcome,
        state=args.issue_state,
        verdict=close_summary.read_json(args.verdict_file),
        verdict_given=bool(args.verdict_file),
        ledger=close_summary.read_json(args.leftovers_file),
        ledger_given=bool(args.leftovers_file),
        checklist=args.checklist,
        tree=args.tree,
        metrics="captured" if result.get("brief") else "not captured",
    )


def last_step(
    result: dict,
    session_id: str | None,
    tty_reader: Callable[[], str | None] | None = None,
    now: Callable[[], float] = time.time,
) -> dict:
    """The shared last step every live park, Done / Canceled close and
    ``--end`` runs before the client ends: signal the tab (the green parked
    mark, then the move to first), then record what happened — ``result["tab"]``,
    the closing note composed from that outcome, and one close-log line.
    A failed signal or log write is recorded, never a stop. Returns what the
    detached after-exit child needs: the log record, its path and the tty."""
    # A removal took this tool's own tree, and with it the attend script and
    # the driver file the signal runs: those come from the main checkout
    # instead. A kept tree signals from itself.
    removed = result.get("removed")
    misses = signal_tab(main_checkout=result.get("main_checkout") if removed else None)
    tab = tab_outcome(misses if isinstance(misses, list) else [])
    try:
        tty = (tty_reader or iterm_api.caller_tty)()
    except Exception:  # noqa: BLE001 — no tty only skips the after-exit line
        tty = None
    result["tab"] = tab
    result["notes"].append(tab_note(tab))
    record = {
        "id": f"{os.getpid()}-{now():.6f}",
        "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now())),
        "session": session_id,
        "issue": result.get("issue"),
        "mode": close_mode(result),
        "state": result.get("state"),
        "marked": tab["marked"],
        "moved": tab["moved"],
        "misses": tab["misses"],
        "client_exited": None,
        "role": session_role(result),
        "tty_held": None,
    }
    main_checkout = result.get("main_checkout")
    log = Path(main_checkout) / CLOSE_LOG if main_checkout else None
    if log is None:
        result["notes"].append("close log not written: no main checkout resolved")
    else:
        try:
            append_close_log(log, record)
            result["close_log"] = str(log)
        except OSError as e:
            result["notes"].append(f"close log not written: {e}")
            log = None
    return {"record": record, "log": None if log is None else str(log), "tty": tty}


def session_role(result: dict) -> str | None:
    """The ending session's role (``task``, ``chore``, ``architect``) from the
    launch's recorded marker, ``None`` when none is recorded (a daily verb,
    an unreadable marker): the log line never blocks on it."""
    match = re.fullmatch(r"ENG-(\d+)", str(result.get("issue") or ""), re.IGNORECASE)
    main_checkout = result.get("main_checkout")
    if not match or not main_checkout:
        return None
    try:
        import session_dispatch  # deferred: the log line is the only user

        directory = Path(main_checkout) / ".claude" / "session-substrate"
        return session_dispatch.recorded_role(directory, match.group(1))
    except Exception:  # noqa: BLE001 — a role is a log field, never a stop
        return None


def tab_outcome(misses: list[str]) -> dict:
    """``{marked, moved, misses}`` from ``iterm_api.signal_parked``'s misses.
    A miss that names neither call (no tty, a raised signal) misses both."""
    mark = [m for m in misses if m.startswith("could not mark")]
    move = [m for m in misses if m.startswith("could not move")]
    other = len(misses) > len(mark) + len(move)
    return {
        "marked": not (mark or other),
        "moved": not (move or other),
        "misses": list(misses),
    }


def tab_note(tab: dict) -> str:
    """The closing note's tab half: green and first only when both
    calls succeeded, else each miss by name."""
    if tab["marked"] and tab["moved"]:
        return "the tab is green and first, for the operator to close"
    return (
        f"the tab is not fully signalled ({'; '.join(tab['misses'])}); "
        "the operator closes it"
    )


def close_mode(result: dict) -> str:
    """``park``, ``end`` (no worktree) or ``close`` (a worktree's Done or
    Canceled close) for the log."""
    if result.get("park"):
        return "park"
    if result.get("worktree") and result.get("worktree") == result.get("main_checkout"):
        return "end"
    return "close"


def append_close_log(path: Path, record: dict) -> None:
    """One JSON line per close, appended under an exclusive lock (closes
    across sessions can land together at the day's end)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(record, sort_keys=True) + "\n")


def mark_exit(
    path: Path, record_id: str, exited: bool, tty_held: bool | None = None
) -> bool:
    """Fill ``client_exited`` (and ``tty_held``, when computed) into the
    close's own log line, under the same lock as the append. Whether the line
    was found."""
    with open(path, "r+", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        lines = f.read().splitlines()
        found = False
        for i, line in enumerate(lines):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("id") == record_id:
                entry["client_exited"] = exited
                entry["tty_held"] = tty_held
                lines[i] = json.dumps(entry, sort_keys=True)
                found = True
        if found:
            f.seek(0)
            f.truncate()
            f.write("".join(line + "\n" for line in lines))
        return found


def clean_line(record: dict) -> str:
    """The clean end's line: the issue's state as the close wrote it, then the
    tab, never assumed — ``<n> marked Done`` only for a recorded Done."""
    match = re.fullmatch(r"ENG-(\d+)", str(record.get("issue") or ""), re.IGNORECASE)
    if match and str(record.get("state") or "").lower() == "done":
        return f"{match.group(1)} marked Done, tab marked green"
    return CLEAN_LINE


def tty_line(record: dict, exited: bool, pid: int) -> str:
    """The line left on the tab once the client is gone: the clean end, or
    what missed by name."""
    if exited and record["marked"] and record["moved"] and not record["misses"]:
        return clean_line(record)
    head = (
        "session ended"
        if exited
        else f"session not ended: client pid {pid} still running after SIGTERM"
    )
    if record["misses"]:
        return f"{head}; tab: {'; '.join(record['misses'])}"
    return f"{head}; tab marked green"


def holds_tty(
    leader: int,
    tty: str,
    alive: Callable[[int], bool] = pid_alive,
    ps: Callable[[int], tuple[int, str] | None] | None = None,
) -> bool:
    """Whether the tab's session leader (its shell) is still running on
    ``tty``: a closed tab took it, and a reused tty belongs to another."""
    if not alive(leader):
        return False
    row = (ps or iterm_api._ps_row)(leader)
    return row is not None and row[1].removeprefix("/dev/") == tty.removeprefix("/dev/")


def after_exit(
    step: dict,
    pid: int,
    leader: int | None,
    alive: Callable[[int], bool] = pid_alive,
    sleep: Callable[[float], None] = time.sleep,
    ps: Callable[[int], tuple[int, str] | None] | None = None,
    write: Callable[[str, str], None] | None = None,
) -> bool:
    """The detached child's body: wait for the client to exit (bounded), add
    the exit to the close's log line, then write the tty line while the
    tab's own shell still holds the tty. Whether the line was written; no
    tty, a leader that died with the client, or a reused tty skip it, and
    the log alone carries the outcome."""
    for _ in range(int(AFTER_WAIT / EXIT_POLL)):
        if not alive(pid):
            break
        sleep(EXIT_POLL)
    exited = not alive(pid)
    tty = step.get("tty")
    checkable = bool(tty) and leader is not None and leader != pid
    try:
        held = holds_tty(leader, tty, alive, ps) if checkable else None
    except Exception:  # noqa: BLE001 — an unreadable tty never skips the exit log
        held = None
    if step.get("log"):
        try:
            mark_exit(Path(step["log"]), step["record"]["id"], exited, held)
        except OSError:
            pass
    if not held:
        return False
    (write or write_tty)(tty, tty_line(step["record"], exited, pid))
    return True


def write_tty(tty: str, line: str) -> None:
    """One line onto the tab, bold (plain under ``NO_COLOR``) and followed by
    an empty line, opened without becoming its controlling terminal and
    without blocking on a stopped tty."""
    if not os.environ.get("NO_COLOR"):
        line = f"{session_metrics.BOLD}{line}{session_metrics.RESET}"
    fd = os.open(tty, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        os.write(fd, f"\r\n{line}\r\n\r\n".encode())
    finally:
        os.close(fd)


def spawn_after(
    step: dict,
    pid: int,
    fork: Callable[[], int] | None = None,
    wait: Callable[[int, int], object] | None = None,
) -> bool:
    """Start the after-exit child by a double fork: the intermediate takes
    its own session and exits at once, so init adopts the child,
    outside this process's group, session and descendant tree before the
    client is signalled — a teardown that kills either cannot reach it. The
    parent reaps the intermediate before going on, which closes the race
    with the SIGTERM. The child's standard streams go to ``/dev/null`` so
    the caller's pipe closes with this process. Whether a child started."""
    try:
        leader = os.getsid(pid)
    except OSError:
        leader = None
    try:
        middle = (fork or os.fork)()
    except OSError as e:
        _warn(f"no after-exit line: fork failed: {e}")
        return False
    if middle:
        try:
            (wait or os.waitpid)(middle, 0)
        except OSError:
            pass
        return True
    code = 0  # pragma: no cover - the forked processes
    try:  # pragma: no cover
        os.setsid()
        if os.fork():
            os._exit(0)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        after_exit(step, pid, leader)
    except BaseException:  # noqa: BLE001 — a forked process must exit, never return
        code = 1
    finally:
        os._exit(code)


def iterm_from(main_checkout: str) -> ModuleType:
    """The main checkout's own ``iterm_api``, loaded from its file, so the
    attend script (``ATTEND_SCRIPT``) and the driver (the module's own file,
    run as ``--_driver``) both resolve under ``main_checkout``. The module
    this tool imported resolves both from the session's tree, which a
    removal has just deleted."""
    path = Path(main_checkout) / ".claude" / "tools" / "iterm_api.py"
    spec = importlib.util.spec_from_file_location("iterm_api_main_checkout", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def signal_tab(
    signal_parked: Callable[[], list[str]] | None = None,
    main_checkout: str | None = None,
) -> list[str]:
    """Mark the ending session's own tab green and move it first, so an
    end reads at a glance. Returns what could not be done, ``[]`` on full
    success, for the last step to record: no iTerm, the integration disabled,
    no caller tty or a refused call never blocks the end. Those expected
    failures come back from ``iterm_api`` as data; anything raised here is a
    bug, so it is named on stderr and returned as a miss — and the kill still
    follows.

    ``main_checkout``, passed after a removal, runs the signal from that
    checkout: its ``iterm_api`` (:func:`iterm_from`), with it as the working
    directory both subprocesses inherit, since this tool's own is gone."""
    try:
        if main_checkout is not None and signal_parked is None:
            os.chdir(main_checkout)
            signal_parked = iterm_from(main_checkout).signal_parked
        return list((signal_parked or iterm_api.signal_parked)() or [])
    except Exception as e:  # noqa: BLE001 — the kill that frees the slot must follow
        miss = f"tab signal failed: {type(e).__name__}: {e}"
        try:
            sys.stderr.write(miss + "\n")
        except BrokenPipeError:
            pass
        return [miss]


def _warn(text: str) -> int:
    """One stderr line, exit 1; a pipe the dead client took is no error."""
    try:
        sys.stderr.write(text + "\n")
    except BrokenPipeError:
        pass
    return 1


if __name__ == "__main__":
    sys.exit(main())
