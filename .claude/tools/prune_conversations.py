#!/usr/bin/env python3
# cspell:word followlinks
"""Reclaim disk from Claude Code's local state — old session transcripts and
adjacent caches — under an age rule with open-PR protection.

This is the deterministic filesystem core of the ``purge-conversations`` skill.
The skill drives the GitHub PR lookups over the MCP and hands this tool the set
of worktree branches with an **open** PR (``--protected-branch``); the tool does
the rest: discover the dropset worktrees, classify every entry under the eight
roots below, print a grouped **dry-run manifest** (per-group + total MB), and —
only with ``--apply`` — hard-delete and report bytes freed.

Three roots, two mechanisms:

* **Slug-partitioned** — ``~/.claude/projects`` and
  ``~/Library/Caches/claude-cli-nodejs`` both name a subdirectory per working
  directory with the same ``slugify()`` scheme (every ``/`` and ``.`` → ``-``).
  A slug whose **worktree still exists** is kept unconditionally; a slug whose
  worktree is *gone* gets the age rule; a non-dropset slug is age-only.
* **Session-UUID** — ``~/.claude/file-history`` is one flat subdirectory per
  session UUID, mixing every repo. It is age-ruled by directory mtime, but no
  longer *only* that: the projects tree names each session as
  ``<slug>/<uuid>.jsonl``, so a session belonging to a slug we are keeping is
  kept here too. Both of a session's directories are protected together,
  because the loss below took both and half a fix is not one.

A fourth, smaller root is the base checkout's ``.claude/session-metrics``: the
daily session digests summarize transcripts, so each ``digest-*`` file ages
out on the same rule, deleted as a file rather than a directory.

A fifth is the base checkout's **session substrate records**
(``.claude/session-substrate/sessions/<uuid>``), which follow their
transcripts: deleted when this run deletes the transcript, kept while it is
kept, and age-ruled when it no longer exists anywhere — so the directory
cannot outlive the transcripts it describes.

A sixth is the base checkout's **session scratch** (``.claude/scratch/<session>/``,
which ``scratch_path.py dir`` hands a base-checkout session): each directory
goes once nothing under it was written for 7 days, on its own rule rather than
``--age-days``, the current session's always kept.

The seventh and eighth roots are the rest of the base checkout's **session
substrate** (``.claude/session-substrate/``) and its ``.claude/worktrees/``,
holding five more groups, decided by ``substrate_purge`` (its
docstring holds the rules): the per-issue **launch markers**, eligible only for
an issue the caller names in ``--resolved-issues`` (none named keeps them all),
the **daily counters**, leftover **kick-off files**, **empty worktree
directories**, and the **append-only logs**, whose old rows are trimmed in place
rather than the file deleted. A session's other ``sessions/`` files (its
``.load`` launch record and ``.class``) go with its transcript as the estimate
sidecar does, an orphan's age out with its record, and those of a session whose
transcript is kept form their own group, once nothing of the session or its
transcript was written for 14 days.

The **dropset set is derived forward** (``git worktree list`` → slug of each
real worktree path), never by string-matching slug prefixes — a prefix would
wrongly catch a sibling repo like ``dropset-beta`` whose slug starts with the
base repo's. The **current session is always kept** in every root (by session
id, and by the current working directory's slug).

**Why this tool refuses to run without a resolvable repo.** It used to treat a
missing ``--dropset-repo`` as "no worktrees exist", degrading to an age-only
sweep in which every live worktree's transcripts were classified — and reported
— as ``non-dropset``. On 2026-09-07 a ``housekeeping`` pass invoked it that way
and hard-deleted a live worktree session's transcript; the approval prompt read
``8.3 MB non-dropset transcripts``, so what was approved bore no resemblance to
what was lost. Three guards close that hole, and they are deliberately
belt-and-braces because the failure is unrecoverable:

1. the repo is **defaulted from this tool's own committed location** — never
   from the working directory, which would only move the hole — and the run
   **aborts** when it cannot be resolved, rather than proceeding with an
   empty set;
2. an existing worktree protects its slug **whatever the PR state** — an
   existing worktree means a session someone intends to resume;
3. the **prompt history** (``~/.claude/history.jsonl``) is cross-checked, so a
   slug with recent activity survives even a total failure of the PR lookup.

Every one of the three fails in the keep-more direction: the cost of a false
keep is disk, the cost of a false delete is a session that cannot be resumed.

Guard 2 protects the **main** worktree's slug as a whole; its one exception is
the per-session sweep inside that slug (``scan_base_transcripts``), which only
ever takes a session that is aged, digested and not live. A transcript, with
its sub-agent directory, file-history and substrate record, is purged when it
is at least ``BASE_TRANSCRIPT_AGE_DAYS`` (7) old by its last write, is not the
current session or one whose substrate record or sidecar was written inside
that window (a live session), **and the daily digest has read it** (written
before the latest digest window's close, read as ``startup.undigested`` reads
it). An unknown digest state keeps it. The digested condition also holds the
``completed`` and ``dropset-old`` slugs of other worktrees: no dropset
transcript is purged undigested (a foreign slug is never digested, so it keeps
its age rule).

Safety invariant: the tool only ever deletes a directory, or a digest or
substrate file, that resolves **under** one of the eight known roots,
never follows a symlink, refuses any entry that escapes its root, and never
touches the current session. The only other files it deletes are a session's
**sidecars** beside its substrate record (``.estimate``, ``.changed``,
``.load``, ``.class``), each going with its transcript or, for an orphan, with
its record (a kept session's ``.load`` and ``.class`` on the quiet span); and
the only files it rewrites are the append-only logs, trimmed in place. Dry-run
is the default; deletion requires ``--apply``. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import session_digest
import substrate_purge as sp

# Default age threshold (days). An entry whose directory mtime is older than
# this is eligible for the age rule; the skill can override with --age-days.
DEFAULT_AGE_DAYS = 2

SECONDS_PER_DAY = 86_400


class PruneError(Exception):
    """A user-facing failure: surfaced to stderr, exits non-zero."""


# --------------------------------------------------------------------------
# Roots and the shared slug scheme (ported from session_metrics.py so the two
# tools agree on where transcripts live and how a working dir maps to a slug).
# --------------------------------------------------------------------------


def claude_home() -> Path:
    """The Claude home directory: ``CLAUDE_CONFIG_DIR`` if set, else ``~/.claude``."""
    configured = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if configured:
        return Path(configured)
    home = os.environ.get("HOME")
    if not home:
        raise PruneError("neither CLAUDE_CONFIG_DIR nor HOME is set")
    return Path(home) / ".claude"


def slugify(path: Path) -> str:
    """Claude Code names each project's directory after the working directory,
    replacing every ``/`` and ``.`` with ``-`` — the same scheme the projects
    tree and the CLI cache both use."""
    return "".join("-" if c in "/." else c for c in str(path))


def projects_root() -> Path:
    return claude_home() / "projects"


def file_history_root() -> Path:
    return claude_home() / "file-history"


def substrate_sessions_root(base_repo: Path) -> Path:
    """``<base>/.claude/session-substrate/sessions`` — one file per session id,
    naming the substrate its launch ran on (written by `_dropset_session_mark` in
    ``.claude/shell/init.zsh``, read by ``session_metrics`` and
    ``fleet_cost``). A record describes a transcript, so it is purged with it."""
    return base_repo / ".claude" / "session-substrate" / "sessions"


def history_path() -> Path:
    """``~/.claude/history.jsonl`` — one JSON object per submitted prompt,
    carrying the ``project`` (working directory) and an epoch-**milliseconds**
    ``timestamp``. Read only to establish recent activity; never written."""
    return claude_home() / "history.jsonl"


def cli_cache_root() -> Path:
    """``~/Library/Caches/claude-cli-nodejs`` — the CLI cache, slug-partitioned
    exactly like the projects tree."""
    home = os.environ.get("HOME")
    if not home:
        raise PruneError("HOME is not set")
    return Path(home) / "Library" / "Caches" / "claude-cli-nodejs"


# --------------------------------------------------------------------------
# Pure helpers — worktree parsing, the age/PR decision, and the path guard.
# --------------------------------------------------------------------------


def parse_worktrees(porcelain: str) -> list[tuple[str, str | None]]:
    """Parse ``git worktree list --porcelain`` into ``(path, branch)`` pairs.
    ``branch`` is the short name (``refs/heads/eng-663`` → ``eng-663``) or
    ``None`` for a detached worktree."""
    out: list[tuple[str, str | None]] = []
    path: str | None = None
    branch: str | None = None
    for line in porcelain.splitlines():
        if line.startswith("worktree "):
            if path is not None:
                out.append((path, branch))
            path = line[len("worktree ") :].strip()
            branch = None
        elif line.startswith("branch "):
            ref = line[len("branch ") :].strip()
            branch = ref[len("refs/heads/") :] if ref.startswith("refs/heads/") else ref
    if path is not None:
        out.append((path, branch))
    return out


def dropset_slug_sets(
    worktrees: list[tuple[str, str | None]], protected_branches: set[str]
) -> tuple[set[str], set[str]]:
    """From parsed worktrees, return ``(live_slugs, protected_slugs)``: every
    **existing** worktree path's slug, and the subset whose branch has an open
    PR.

    Both sets are kept, and the distinction is now only about the *reason*
    reported — ``git worktree list`` enumerates worktrees that exist, so
    membership in the first set is itself proof that a checkout is on disk.

    **``protected`` is a subset of ``live`` by construction here** (equal when
    every branch has an open PR), since both are built from the same loop over
    the same worktree list. So with this
    caller the open-PR rule can never change a keep/delete outcome — it only
    supplies the more informative reason string. It is kept because it is the
    rule that would still hold if protected slugs ever came from a source other
    than the worktree list, and because "open PR" is what a human wants to read;
    not because it protects anything ``live`` does not already cover. A branch
    whose worktree has been pruned away contributes no entry to
    ``git worktree list``, so it cannot reach ``protected`` either — the
    ``run()`` warning about a ``--protected-branch`` matching no live worktree
    is the only trace such a branch leaves.
    """
    live: set[str] = set()
    protected: set[str] = set()
    for path, branch in worktrees:
        slug = slugify(Path(path))
        live.add(slug)
        if branch is not None and branch in protected_branches:
            protected.add(slug)
    return live, protected


def base_worktree(worktrees: list[tuple[str, str | None]]) -> Path:
    """The main worktree — ``git worktree list`` documents it as the first
    entry, ahead of every linked worktree. Preferred over "the one on ``main``"
    because a branch checkout is a convention while the ordering is a
    guarantee."""
    if not worktrees:
        raise PruneError("cannot identify the base repo from an empty worktree list")
    return Path(worktrees[0][0])


def former_worktree_prefix(base_repo: Path) -> str:
    """The slug prefix shared by every worktree under ``<base>/.claude/worktrees``
    — the directory ``claude --worktree`` creates them in.

    This is the one place a prefix comparison is legitimate, and it is safe for
    the reason the blanket ban exists: the ban protects against matching a
    *sibling repo* like ``dropset-beta`` off the base repo's own slug, and this
    prefix reaches a directory **inside** the base repo, which no sibling can
    share. It is used only to label and to name a tag, never to widen deletion:
    a former worktree created outside that directory simply falls through to the
    age-only ``non-dropset`` branch, exactly as it did before.
    """
    return slugify(base_repo / ".claude" / "worktrees") + "-"


def worktree_tag(slug: str, prefix: str | None) -> str | None:
    """The issue tag a worktree slug encodes (``…-worktrees-eng-1192`` →
    ``eng-1192``), or ``None`` when the slug is not a worktree of this repo.
    The manifest uses it so an approval reads as "delete the eng-1192 session"
    rather than as an opaque slug string."""
    if not prefix or not slug.startswith(prefix):
        return None
    return slug[len(prefix) :] or None


def read_active_slugs(cutoff_ts: float, path: Path | None = None) -> set[str]:
    """Slugs of every working directory named as the ``project`` of a prompt
    newer than ``cutoff_ts``, read from the prompt history.

    This is the guard that degrades safely. The open-PR protection is only as
    good as the GitHub lookup that feeds it, and the lookup is the part most
    likely to fail or to be handed an empty list — which is precisely the
    failure that deleted a live session. Recent prompts are local, need no
    network, and are direct evidence that a human was working somewhere.

    Best-effort by construction: a missing file, an unreadable one, or a
    malformed line yields fewer protected slugs rather than an error, because a
    guard that can abort the run would itself become a reason to skip it. It
    catches ``OSError`` on the read and ``ValueError`` per line, and skips any
    record whose shape is wrong.

    That is "best-effort", not "cannot raise" — a pathological file could still
    raise ``MemoryError`` on the read or ``RecursionError`` on deeply nested
    JSON, neither of which is caught. Both fail **safe**: this runs in ``run()``
    before any scanning, so an escape aborts the process with nothing deleted.
    Worth stating precisely rather than claiming an absolute the code does not
    deliver.
    """
    src = path if path is not None else history_path()
    slugs: set[str] = set()
    try:
        text = src.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return slugs
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        project = record.get("project")
        stamp = record.get("timestamp")
        if not isinstance(project, str) or not project:
            continue
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            continue
        if stamp / 1000.0 < cutoff_ts:  # history timestamps are milliseconds
            continue
        slugs.add(slugify(Path(project)))
    return slugs


@dataclass
class Decision:
    delete: bool
    category: str  # dropset-old | non-dropset | kept
    reason: str


def decide_slug(
    slug: str,
    mtime_ts: float,
    *,
    live_slugs: set[str],
    protected_slugs: set[str],
    current_slug: str | None,
    cutoff_ts: float,
    completed_slugs: set[str] | None = None,
    active_slugs: set[str] | None = None,
    former_prefix: str | None = None,
) -> Decision:
    """Decide a slug-partitioned entry (projects or CLI cache).

    Four keep-rules are tried in order, then the age rule:

    1. the **current session** — always kept;
    2. an **open PR** on the slug's branch;
    3. a **live worktree** — the checkout still exists on disk;
    4. **recent prompt activity** against that working directory.

    Only then does a slug reach the age rule, and only a slug the caller marked
    *completed* skips the grace period within it.

    **Rule 3 is the fix for a data-loss bug and it is unconditional on
    purpose.** It used to be the *weakest* rule rather than a keep-rule at all:
    a dropset slug was age-ruled, and protection came solely from the open-PR
    list. That made every protection contingent on a network lookup landing
    correctly, and when a caller omitted the repo argument the worktree set was
    empty, no slug was recognized, and live sessions were deleted under the
    ``non-dropset`` label. An existing worktree is *local, free and
    unambiguous* evidence that a session is meant to be resumable, so it now
    protects on its own — whatever the PR says, and whatever the age.

    **Rule 4 sits above the completion override deliberately.** Completion is
    the caller's set arithmetic; recent prompts are the operator's own behavior.
    When the two disagree, believing the human costs at most a couple of days of
    disk, while believing the arithmetic can cost a transcript — so the weaker
    evidence does not get to override the stronger one. It shares the age
    cutoff rather than inventing a second window, so "recently active" and
    "within the grace period" mean the same span.

    Rules 1–3 keep their previous relative order, and each is checked before
    ``completed`` for the same reason as before: a slug landing in both sets is
    kept, so a bug in the caller's set arithmetic costs disk rather than data.

    ``former_prefix`` only changes the *label*: past the keep-rules, a slug
    recognizable as a pruned-away worktree of this repo is reported as
    ``dropset-old`` instead of ``non-dropset``. Both are age-ruled identically.
    That distinction exists because the mislabelling is what made the loss
    approvable — "non-dropset transcripts" is exactly what a human waves
    through.
    """
    completed = completed_slugs or set()
    active = active_slugs or set()
    if current_slug is not None and slug == current_slug:
        return Decision(False, "kept", "current session")
    if slug in protected_slugs:
        return Decision(False, "kept", "open PR")
    if slug in live_slugs:
        return Decision(False, "kept", "live worktree")
    if slug in active:
        return Decision(False, "kept", "recent session activity")
    if slug in completed:
        return Decision(True, "completed", "worktree gone, PR merged or closed")
    if former_prefix and slug.startswith(former_prefix):
        if mtime_ts < cutoff_ts:
            return Decision(True, "dropset-old", "worktree gone, older than threshold")
        return Decision(False, "kept", "worktree gone, within age")
    if mtime_ts < cutoff_ts:
        return Decision(True, "non-dropset", "non-dropset, older than threshold")
    return Decision(False, "kept", "non-dropset, within age")


def decide_history(
    name: str,
    mtime_ts: float,
    *,
    current_uuid: str | None,
    cutoff_ts: float,
    protected_uuids: set[str] | None = None,
) -> Decision:
    """Decide a file-history session-UUID directory: age rule, with the current
    session and any **protected session** kept.

    ``file-history`` is one flat directory per session UUID with no repo in the
    name, which is why it was age-only — there was nothing to join on. There is
    now: the projects tree stores each session as ``<slug>/<uuid>.jsonl``, so
    the sessions belonging to a slug we decided to keep can be named exactly,
    and the prompt history supplies the rest.

    This matters because the 2026-09-07 loss took **both** of a session's
    directories. Protecting only the transcript would leave the same session
    half-destroyable by the same blunt rule, which is not a fix.
    """
    protected = protected_uuids or set()
    if current_uuid is not None and name == current_uuid:
        return Decision(False, "kept", "current session")
    if name in protected:
        return Decision(False, "kept", "session of a kept project")
    if mtime_ts < cutoff_ts:
        return Decision(True, "file-history", "older than threshold")
    return Decision(False, "kept", "within age")


def decide_marker(
    name: str,
    mtime_ts: float,
    *,
    current_uuid: str | None,
    cutoff_ts: float,
    purged_uuids: set[str],
    kept_uuids: set[str],
) -> Decision:
    """Decide one session substrate record.

    It follows its transcript: deleted when this run deletes the transcript,
    kept while the transcript is kept. One whose transcript is in **neither**
    set is an orphan — its transcript was purged before this rule existed, or
    has not been written yet (the launch writes the record first) — so it gets
    the age rule, which is what spares the second case.
    """
    if current_uuid is not None and name == current_uuid:
        return Decision(False, "kept", "current session")
    if name in kept_uuids:
        return Decision(False, "kept", "session of a kept project")
    if name in purged_uuids:
        return Decision(True, "substrate-marker", "transcript purged")
    if mtime_ts < cutoff_ts:
        return Decision(True, "substrate-marker", "no transcript, older than threshold")
    return Decision(False, "kept", "no transcript, within age")


def is_within(root: Path, candidate: Path) -> bool:
    """True only when ``candidate`` resolves to a path **under** ``root`` (both
    real-path-resolved) — the guard that keeps deletion inside a known root."""
    try:
        root_resolved = root.resolve()
        candidate_resolved = candidate.resolve()
    except OSError:
        return False
    return root_resolved in candidate_resolved.parents


def dir_size(path: Path) -> int:
    """Total bytes under ``path``, walking without following symlinks and
    skipping anything that errors (a vanished or unreadable file)."""
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
        for name in filenames:
            fp = Path(dirpath) / name
            try:
                if not fp.is_symlink():
                    total += fp.stat().st_size
            except OSError:
                continue
    return total


# --------------------------------------------------------------------------
# Scan — build the manifest of per-entry records for every root.
# --------------------------------------------------------------------------


@dataclass
class Record:
    path: Path
    category: str
    delete: bool
    reason: str
    size: int
    # The issue tag when the slug is a worktree of this repo, else None. Carried
    # so the manifest can name what it proposes to delete; defaulted so the
    # field is additive for every existing caller.
    tag: str | None = None


def _dir_contains_session(entry: Path, current_uuid: str | None) -> bool:
    """True when a projects slug dir holds the current session's transcript —
    an extra guard so the active session is never dropped even if its slug
    differs from the cwd."""
    if current_uuid is None:
        return False
    return (entry / f"{current_uuid}.jsonl").is_file()


def scan_slug_root(
    root: Path,
    *,
    live_slugs: set[str],
    protected_slugs: set[str],
    current_slug: str | None,
    current_uuid: str | None,
    cutoff_ts: float,
    guard_session_file: bool,
    completed_slugs: set[str] | None = None,
    active_slugs: set[str] | None = None,
    former_prefix: str | None = None,
) -> list[Record]:
    """Classify every immediate subdirectory of a slug-partitioned root."""
    records: list[Record] = []
    if not root.is_dir():
        return records
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.is_symlink():
            continue  # never follow a symlink out of the root
        tag = worktree_tag(entry.name, former_prefix)
        if guard_session_file and _dir_contains_session(entry, current_uuid):
            records.append(Record(entry, "kept", False, "current session", 0, tag))
            continue
        d = decide_slug(
            entry.name,
            entry.stat().st_mtime,
            live_slugs=live_slugs,
            protected_slugs=protected_slugs,
            current_slug=current_slug,
            cutoff_ts=cutoff_ts,
            completed_slugs=completed_slugs,
            active_slugs=active_slugs,
            former_prefix=former_prefix,
        )
        size = dir_size(entry) if d.delete else 0
        records.append(Record(entry, d.category, d.delete, d.reason, size, tag))
    return records


def session_uuids_in(slug_dir: Path) -> set[str]:
    """The session UUIDs a projects slug directory holds, read from its
    ``<uuid>.jsonl`` transcript filenames — the join that lets a ``file-history``
    directory be matched back to the project it belongs to."""
    uuids: set[str] = set()
    try:
        for entry in slug_dir.iterdir():
            if entry.is_file() and entry.suffix == ".jsonl":
                uuids.add(entry.stem)
    except OSError:
        return uuids
    return uuids


# The base checkout's own project directory is classified per session, not kept
# whole. A session's transcript there goes when ALL hold: it is at least this
# many days old by its last write, it is neither the current session nor one
# whose substrate record or sidecar was written inside the window (a reopen
# appends to it), and the daily digest has read it. An unknown digest state
# keeps it.
BASE_TRANSCRIPT_AGE_DAYS = 7

# Worktree-gone slugs holding dropset transcripts, which the same digested rule
# holds. A foreign slug is never digested, so it keeps its plain age rule.
DIGESTED_CATEGORIES = ("completed", "dropset-old")


def digest_close_ts(base: Path) -> float | None:
    """The latest digest window's close as a timestamp, or ``None`` when no
    digest has run or its history cannot be read. Read the way the worktree
    prune's ``startup.undigested`` reads it."""
    try:
        close = session_digest.last_close(base / session_digest.DIGEST_DIR)
    except (OSError, ValueError):
        return None
    return None if close is None else close.timestamp()


def is_undigested(newest_ts: float, close_ts: float | None) -> bool:
    """A transcript written at or after the last digest close, or any
    transcript when the close is unknown: the digest has not read it."""
    return close_ts is None or newest_ts >= close_ts


def newest_by_session(entries: list[Path]) -> dict[str, float]:
    """Each session's newest ``sessions/`` file mtime, keyed by session id. A
    session's files age together on the newest of them."""
    newest: dict[str, float] = {}
    for entry in entries:
        stem = sidecar_stem(entry.name)
        if stem is not None:
            newest[stem] = max(newest.get(stem, 0.0), entry.stat().st_mtime)
    return newest


def kept_transcript_mtimes(records: list[Record]) -> dict[str, float]:
    """The newest write of each session transcript a kept slug holds, keyed by
    session id, so a running session ages on its transcript and not only its
    sidecars."""
    mtimes: dict[str, float] = {}
    for r in records:
        if r.delete:
            continue
        try:
            entries = list(r.path.iterdir())
        except OSError:
            continue
        for p in entries:
            if p.suffix != ".jsonl":
                continue
            try:
                mtimes[p.stem] = max(mtimes.get(p.stem, 0.0), p.stat().st_mtime)
            except OSError:
                continue  # unreadable: the session has no mtime, so it stays
    return mtimes


def hold_undigested(records: list[Record], close_ts: float | None) -> None:
    """Keep every deletable dropset slug holding a transcript the digest has
    not read, in place. A slug dir with no transcript has nothing to read."""
    for r in records:
        if not r.delete or r.category not in DIGESTED_CATEGORIES:
            continue
        try:
            mtimes = [
                p.stat().st_mtime for p in r.path.iterdir() if p.suffix == ".jsonl"
            ]
        except OSError:
            mtimes = [float("inf")]  # unreadable: fail closed
        if mtimes and is_undigested(max(mtimes), close_ts):
            r.category, r.delete, r.size = "kept", False, 0
            r.reason = "not yet digested"


def scan_base_transcripts(
    slug_dir: Path,
    *,
    sessions: Path,
    current_uuid: str | None,
    now: float,
    close_ts: float | None,
) -> list[Record]:
    """Classify each session of the base checkout's project directory: its
    ``<uuid>.jsonl`` (``base-transcript``) and its sub-agent directory beside
    it (``base-transcript-dir``). A kept session is one record carrying the
    reason. Every doubt keeps: an unreadable entry, an unknown digest."""
    records: list[Record] = []
    if not slug_dir.is_dir() or slug_dir.is_symlink():
        return records
    cutoff = now - BASE_TRANSCRIPT_AGE_DAYS * SECONDS_PER_DAY
    try:
        entries = sorted(slug_dir.iterdir())
        record_files = (
            [e for e in sessions.iterdir() if e.is_file() and not e.is_symlink()]
            if sessions.is_dir()
            else []
        )
        record_newest = newest_by_session(record_files)
    except OSError:
        return [Record(slug_dir, "kept", False, "base project unreadable", 0)]
    for entry in entries:
        if entry.suffix != ".jsonl" or not entry.is_file() or entry.is_symlink():
            continue
        uuid = entry.stem
        try:
            mtime = entry.stat().st_mtime
            size = entry.stat().st_size
        except OSError:
            records.append(
                Record(entry, "kept", False, "base transcript unreadable", 0)
            )
            continue
        why = None
        if current_uuid is not None and uuid == current_uuid:
            why = "current session"
        elif mtime >= cutoff:
            why = f"base transcript within {BASE_TRANSCRIPT_AGE_DAYS} days"
        elif record_newest.get(uuid, 0.0) >= cutoff:
            why = "base session record written within the window (live)"
        elif is_undigested(mtime, close_ts):
            why = "not yet digested"
        if why:
            records.append(Record(entry, "kept", False, why, 0))
            continue
        records.append(Record(entry, "base-transcript", True, "digested, aged", size))
        sub = slug_dir / uuid
        if sub.is_dir() and not sub.is_symlink():
            records.append(
                Record(
                    sub,
                    "base-transcript-dir",
                    True,
                    "with its transcript",
                    dir_size(sub),
                )
            )
    return records


#: Where the launcher's exit epilogue writes each session's estimate sidecar,
#: relative to the base checkout — `_dropset_exit_estimate` in `.claude/shell/init.zsh`.
ESTIMATE_DIR = Path(".claude") / "session-substrate" / "sessions"
ESTIMATE_SUFFIX = ".estimate"
#: Every per-session sidecar in that directory: the estimate, the changed
#: lines `session_metrics.py` records while the worktree stands, the launch
#: record `_dropset_load_record` appends (`.load`) and the session's class record.
SIDECAR_SUFFIXES = (ESTIMATE_SUFFIX, ".changed", ".load", ".class")


def estimate_sidecars(base: Path, records: list[Record]) -> dict[Path, list[Path]]:
    """The sidecars (every ``SIDECAR_SUFFIXES`` file) of every session whose
    projects directory is being deleted, keyed by that directory, so a sidecar
    is pruned only with its transcript. Read before the directories go, by the
    same join ``file-history`` uses."""
    root = base / ESTIMATE_DIR
    found: dict[Path, list[Path]] = {}
    for record in records:
        if not record.delete:
            continue
        uuids = (
            {record.path.stem}
            if record.category == "base-transcript"
            else session_uuids_in(record.path)
        )
        paths = [
            path
            for uuid in sorted(uuids)
            for suffix in SIDECAR_SUFFIXES
            if (path := root / f"{uuid}{suffix}").is_file() and not path.is_symlink()
        ]
        if paths:
            found[record.path] = paths
    return found


def scan_history_root(
    root: Path,
    *,
    current_uuid: str | None,
    cutoff_ts: float,
    protected_uuids: set[str] | None = None,
) -> list[Record]:
    """Classify every session-UUID directory under ``file-history``."""
    records: list[Record] = []
    if not root.is_dir():
        return records
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.is_symlink():
            continue
        d = decide_history(
            entry.name,
            entry.stat().st_mtime,
            current_uuid=current_uuid,
            cutoff_ts=cutoff_ts,
            protected_uuids=protected_uuids,
        )
        size = dir_size(entry) if d.delete else 0
        records.append(Record(entry, d.category, d.delete, d.reason, size))
    return records


# The session digests `session_metrics.py digest` writes under the base
# checkout. They summarize transcripts, so they age out with them; the
# `history.jsonl` the digest medians read matches neither pattern and stays.
DIGEST_SUBDIR = Path(".claude") / "session-metrics"
DIGEST_PATTERNS = ("digest-*.md", "digest-*.json")


def scan_digest_dir(directory: Path, cutoff_ts: float) -> list[Record]:
    """Classify each digest file on the transcripts' age rule."""
    records: list[Record] = []
    if not directory.is_dir() or directory.is_symlink():
        return records
    for pattern in DIGEST_PATTERNS:
        for entry in sorted(directory.glob(pattern)):
            if not entry.is_file() or entry.is_symlink():
                continue
            stat = entry.stat()
            if stat.st_mtime < cutoff_ts:
                records.append(
                    Record(entry, "digests", True, "older than threshold", stat.st_size)
                )
            else:
                records.append(Record(entry, "kept", False, "within age", 0))
    return records


# Each base-checkout session's scratch directory (`scratch_path.py dir`),
# `.claude/scratch/<session>/`. A worktree's scratch goes with its worktree,
# so only the base checkout's is swept, on its own age rule.
SCRATCH_SUBDIR = Path(".claude") / "scratch"
SCRATCH_AGE_DAYS = 7


def last_write(path: Path) -> float:
    """The newest mtime of ``path``, every directory and every file under it:
    a directory's own mtime moves on a create or delete inside it, a file's on
    a rewrite in place, so between them every write counts."""
    newest = path.stat().st_mtime
    for dirpath, _dirs, files in os.walk(path):
        try:
            newest = max(newest, os.lstat(dirpath).st_mtime)
        except OSError:
            pass
        for name in files:
            try:
                newest = max(newest, os.lstat(os.path.join(dirpath, name)).st_mtime)
            except OSError:
                continue
    return newest


def scan_scratch_root(
    root: Path, *, current_uuid: str | None, cutoff_ts: float
) -> list[Record]:
    """Classify each base-checkout session scratch directory: deleted once
    nothing under it was written since ``cutoff_ts``, the current session's
    always kept. Loose files at the root are no session's and stay."""
    records: list[Record] = []
    if not root.is_dir() or root.is_symlink():
        return records
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.is_symlink():
            continue
        if current_uuid and entry.name == current_uuid:
            records.append(Record(entry, "kept", False, "current session", 0))
        elif last_write(entry) < cutoff_ts:
            records.append(
                Record(entry, "scratch", True, "no write in 7 days", dir_size(entry))
            )
        else:
            records.append(Record(entry, "kept", False, "within age", 0))
    return records


def sidecar_stem(name: str) -> str | None:
    """The session id a ``sessions/`` file belongs to: a bare record's own
    name, a known sidecar's stem; ``None`` for any other dotted name, which
    stays."""
    if "." not in name:
        return name
    for suffix in SIDECAR_SUFFIXES:
        stem = name[: -len(suffix)]
        if name.endswith(suffix) and stem and "." not in stem:
            return stem
    return None


def transcripts_newest(projects: Path, base: Path, number: int) -> float:
    """The newest transcript mtime in the projects directory of issue
    ``number``'s worktree, under its current or pre-rename name; 0 for none."""
    paths: list[Path] = []
    for name in (str(number), f"eng-{number}"):
        slug_dir = projects / slugify(base / sp.WORKTREES_DIR / name)
        try:
            paths += [p for p in slug_dir.iterdir() if p.suffix == ".jsonl"]
        except OSError:
            continue
    return sp.newest_mtime(paths)


def scan_substrate_stores(
    base: Path,
    *,
    projects: Path,
    resolved: set[int],
    live_paths: set[str],
    now: float,
) -> list[Record]:
    """Classify the substrate stores that outlive their sessions — launch
    markers, daily counters, kick-off files, empty worktree directories and the
    append-only logs' rows. The rules are ``substrate_purge``'s; see there."""
    records: list[Record] = []
    root = base / sp.SUBSTRATE_DIR
    worktrees = base / sp.WORKTREES_DIR
    live_numbers = {
        n
        for p in live_paths
        if Path(p).parent == worktrees
        and (n := sp.worktree_number(Path(p).name)) is not None
    }
    quiet_cutoff = now - sp.MARKER_QUIET_DAYS * SECONDS_PER_DAY
    for number, files in sp.marker_groups(root).items():
        newest = max(sp.newest_mtime(files), transcripts_newest(projects, base, number))
        delete, reason = sp.decide_launch_marker(
            number,
            newest,
            resolved=resolved,
            live_numbers=live_numbers,
            quiet_cutoff=quiet_cutoff,
        )
        for path in files:
            size = path.stat().st_size if delete else 0
            records.append(
                Record(path, "launch-marker", delete, reason, size, str(number))
            )
    stale_cutoff = now - sp.STALE_DAYS * SECONDS_PER_DAY
    if root.is_dir() and not root.is_symlink():
        for entry in sorted(root.iterdir()):
            if entry.is_symlink() or not entry.is_file():
                continue
            expired = sp.counter_expired(entry.name, now)
            if expired is not None:
                category, rule = "daily-counter", f"{sp.COUNTER_AGE_DAYS} days"
            elif sp.is_kickoff(entry.name):
                expired = entry.stat().st_mtime < stale_cutoff
                category, rule = "kickoff", f"{sp.STALE_DAYS} days"
            else:
                continue
            if expired:
                size = entry.stat().st_size
                records.append(
                    Record(entry, category, True, f"older than {rule}", size)
                )
            else:
                records.append(Record(entry, "kept", False, f"within {rule}", 0))
    if worktrees.is_dir() and not worktrees.is_symlink():
        for entry in sorted(worktrees.iterdir()):
            if entry.is_symlink() or not entry.is_dir() or str(entry) in live_paths:
                continue
            if not sp.is_empty_dir(entry):
                continue
            if entry.stat().st_mtime < stale_cutoff:
                records.append(
                    Record(
                        entry, "empty-worktree", True, f"empty, {sp.STALE_DAYS} days", 0
                    )
                )
            else:
                records.append(
                    Record(
                        entry, "kept", False, f"empty, within {sp.STALE_DAYS} days", 0
                    )
                )
    for cap in sp.LOG_CAPS:
        path = base / cap.path
        plan = sp.plan_trim(path, cap, now)
        if plan is not None:
            tag = f"{path.name}: {plan.dropped} row(s)"
            records.append(
                Record(path, "log-rows", True, "past its cap", plan.freed, tag)
            )
    return records


def scan_marker_root(
    root: Path,
    *,
    current_uuid: str | None,
    cutoff_ts: float,
    purged: dict[str, Record],
    kept_uuids: set[str],
    now: float | None = None,
    transcript_mtimes: dict[str, float] | None = None,
) -> list[Record]:
    """Classify every session substrate record. ``purged`` maps each session
    id whose transcript this run deletes to that transcript's slug record, so
    the manifest names a record beside the transcript it goes with — by the
    slug's tag, or its directory name when it has none. With ``now`` given, a
    kept session's ``.load`` and ``.class`` also go once the session and its
    transcript (``transcript_mtimes``) were quiet for
    ``sp.SESSION_RECORD_DAYS``."""
    records: list[Record] = []
    if not root.is_dir():
        return records
    entries = [e for e in sorted(root.iterdir()) if e.is_file() and not e.is_symlink()]
    # A session's files age together on the newest of them: a resumed
    # session's `.load` is appended at every reopen, after its record.
    newest = newest_by_session(entries)
    for entry in entries:
        stem = sidecar_stem(entry.name)
        if stem is None:
            continue
        if stem != entry.name:
            # A sidecar of a session whose transcript this run deletes goes
            # with it through `estimate_sidecars`; one of a kept session
            # stays. Only an orphan's is decided here, on the record's rule.
            if stem in purged or stem == current_uuid:
                continue
            if stem in kept_uuids:
                # Its transcript stays, so only the quiet-span rule reaches
                # the `.load` and `.class`; every other sidecar stays.
                if now is None or not entry.name.endswith(sp.SESSION_RECORD_SUFFIXES):
                    continue
                # No readable transcript mtime: the age is unresolved, so keep.
                transcript_ts = (transcript_mtimes or {}).get(stem)
                if transcript_ts is None:
                    continue
                delete, reason = sp.decide_session_record(
                    max(newest[stem], transcript_ts),
                    quiet_cutoff=now - sp.SESSION_RECORD_DAYS * SECONDS_PER_DAY,
                )
                if delete:
                    records.append(
                        Record(
                            entry,
                            "session-record",
                            True,
                            reason,
                            entry.stat().st_size,
                        )
                    )
                continue
            if newest[stem] < cutoff_ts:
                size = entry.stat().st_size
                records.append(
                    Record(
                        entry,
                        "substrate-marker",
                        True,
                        "no transcript, older than threshold",
                        size,
                    )
                )
            continue
        d = decide_marker(
            entry.name,
            newest[stem],
            current_uuid=current_uuid,
            cutoff_ts=cutoff_ts,
            purged_uuids=set(purged),
            kept_uuids=kept_uuids,
        )
        tag = None
        if d.delete and entry.name in purged:
            owner = purged[entry.name]
            tag = owner.tag or owner.path.name
        size = entry.stat().st_size if d.delete else 0
        records.append(Record(entry, d.category, d.delete, d.reason, size, tag))
    return records


# --------------------------------------------------------------------------
# Report + apply
# --------------------------------------------------------------------------

CATEGORY_LABELS = {
    "completed": "finished work (worktree gone, PR merged or closed)",
    "dropset-old": "dropset transcripts (worktree gone, aged)",
    "non-dropset": "non-dropset transcripts",
    "file-history": "file-history (session UUID dirs)",
    "cli-cache": "CLI cache (aged)",
    "base-transcript": "base checkout transcripts (7 days old, digested)",
    "base-transcript-dir": "base checkout sub-agent dirs (with their transcript)",
    "digests": "session digests (aged)",
    "substrate-marker": "session substrate records (with their transcripts)",
    "session-record": "session .load and .class files "
    f"(session quiet {sp.SESSION_RECORD_DAYS} days)",
    "scratch": "base-checkout session scratch (no write in 7 days)",
    "launch-marker": "launch markers (issue resolved, "
    f"{sp.MARKER_QUIET_DAYS} quiet days)",
    "daily-counter": f"daily counters (older than {sp.COUNTER_AGE_DAYS} days)",
    "kickoff": f"leftover kick-off files (older than {sp.STALE_DAYS} days)",
    "empty-worktree": f"empty worktree directories (older than {sp.STALE_DAYS} days)",
    "log-rows": "append-only log rows past their cap (trimmed in place)",
}

# The categories whose entries are files, not directories.
FILE_CATEGORIES = (
    "base-transcript",
    "digests",
    "substrate-marker",
    "session-record",
    "launch-marker",
    "daily-counter",
    "kickoff",
)
# The categories whose records group one line per tag, with the noun counted.
GROUPED_NOUNS = {"substrate-marker": "record(s)", "launch-marker": "file(s)"}


# How many UNTAGGED entries a manifest group names individually before
# summarizing the rest. Bounds an approval prompt on a machine with many stale
# foreign slugs.
#
# The cap deliberately does **not** apply to tagged entries. Sorting tagged
# first is not enough on its own: a repo accumulates per-issue worktrees, so a
# group can hold more than this many *tagged* entries, and truncating those
# would drop real session names — in lexical tag order, which is arbitrary —
# from a hard-delete approval prompt. That is the precise hole naming entries
# was added to close, so every tagged entry is always named.
MANIFEST_NAME_CAP = 20


def _mb(n: int) -> str:
    return f"{n / 1_000_000:.1f} MB"


def kept_by_reason(groups: dict[str, list[Record]]) -> dict[str, int]:
    """How many records were kept, per reason.

    One collapsed figure was actively misleading: a dry run reporting "41
    protected" read as open-PR protection, when only four records were actually
    open-PR-protected and the rest were the blunt age rule across three roots.
    Those are different facts — one is work in flight, the other is a grace
    period — and only the first is a reason not to reclaim the space.
    """
    counts: dict[str, int] = {}
    for records in groups.values():
        for record in records:
            if not record.delete:
                counts[record.reason] = counts.get(record.reason, 0) + 1
    return dict(sorted(counts.items()))


def render_manifest(
    groups: dict[str, list[Record]], protected: int, sidecars: int = 0
) -> str:
    """The grouped dry-run manifest: per-group count + MB, a total, and the
    kept count broken out by the reason each record was kept for.

    **Every** directory proposed for deletion is named on its own line — by its
    issue tag when it has one, otherwise by its directory name. The counts alone
    were what made a real loss approvable: a group line reading "non-dropset
    transcripts: 6 dir(s), 8.3 MB" is indistinguishable from junk, and the one
    entry that mattered was a live session's transcript. A human can veto
    "eng-1192"; nobody can veto a megabyte count.

    **Naming only the tagged entries would leave that hole open**, which is why
    this names all of them: a tag exists only for a slug matching the worktree
    prefix, so precisely the entries a wrongly resolved repo strands in
    ``non-dropset`` — the shape of the original loss — would print as an
    anonymous bulk line again.

    **Every tagged entry is named, with no cap**; only the untagged remainder
    is truncated. See ``MANIFEST_NAME_CAP`` for why sorting tagged first is not
    a sufficient substitute.
    """
    lines = ["purge-conversations — dry run (nothing deleted)\n"]
    total = 0
    for category, label in CATEGORY_LABELS.items():
        recs = [r for r in groups.get(category, []) if r.delete]
        if not recs:
            continue
        size = sum(r.size for r in recs)
        total += size
        if category == "log-rows":
            noun = "log(s)"
        elif category in FILE_CATEGORIES:
            noun = "file(s)"
        else:
            noun = "dir(s)"
        lines.append(f"  {label}: {len(recs)} {noun}, {_mb(size)}")
        tagged = sorted((r for r in recs if r.tag), key=lambda rec: rec.tag)
        untagged = sorted((r for r in recs if not r.tag), key=lambda r: r.path.name)
        if category in GROUPED_NOUNS:
            # Session records: one line per transcript they follow, since a
            # purged slug can hold many sessions. Launch markers: one line per
            # issue number, which holds up to six files.
            per_tag: dict[str, int] = {}
            for r in tagged:
                per_tag[r.tag] = per_tag.get(r.tag, 0) + 1
            for tag, count in per_tag.items():
                lines.append(f"    - {tag}: {count} {GROUPED_NOUNS[category]}")
            tagged = []
        for r in tagged:
            lines.append(f"    - {r.tag} ({_mb(r.size)})")
        for r in untagged[:MANIFEST_NAME_CAP]:
            lines.append(f"    - {r.path.name} ({_mb(r.size)})")
        if len(untagged) > MANIFEST_NAME_CAP:
            lines.append(f"    … and {len(untagged) - MANIFEST_NAME_CAP} more")
    if sidecars:
        lines.append(
            f"  sidecars of those sessions (estimate, changed, load, class): {sidecars} file(s)"
        )
    lines.append(f"  TOTAL to free: {_mb(total)}")
    # Header and breakout from ONE source. `protected` arrives as a
    # caller-computed scalar, and a header that can disagree with the lines
    # under it is the same confusion the per-reason breakout was added to
    # remove — so the total is summed from the breakout rather than taken on
    # trust. The parameter is kept for callers, and asserted against.
    by_reason = kept_by_reason(groups)
    lines.append(f"  kept: {sum(by_reason.values())}")
    for reason, count in by_reason.items():
        lines.append(f"    {reason}: {count}")
    lines.append("\nRe-run with --apply to hard-delete the above.")
    return "\n".join(lines)


def render_summary(groups: dict[str, list[Record]], sidecars: int = 0) -> str:
    """``--summary``: per-bucket totals, the kept breakout by reason and the
    named ``eng-####`` tags, plus the names of untagged entries (capped) — the
    dry run a daily re-dry reads in one screen. The default manifest stays the
    full one."""
    lines = ["purge-conversations — dry run summary (nothing deleted)"]
    total, tags = 0, set()
    for category, label in CATEGORY_LABELS.items():
        recs = [r for r in groups.get(category, []) if r.delete]
        if not recs:
            continue
        size = sum(r.size for r in recs)
        total += size
        tags.update(r.tag for r in recs if r.tag)
        lines.append(f"  {label}: {len(recs)}, {_mb(size)}")
        # An untagged entry is anonymous by tag, so it keeps its directory
        # name here: the veto safeguard `render_manifest` documents.
        untagged = sorted(r.path.name for r in recs if not r.tag)
        lines.extend(f"    - {name}" for name in untagged[:MANIFEST_NAME_CAP])
        if len(untagged) > MANIFEST_NAME_CAP:
            lines.append(f"    … and {len(untagged) - MANIFEST_NAME_CAP} more")
    if sidecars:
        lines.append(f"  sidecars: {sidecars} file(s)")
    lines.append(f"  TOTAL to free: {_mb(total)}")
    by_reason = kept_by_reason(groups)
    lines.append(f"  kept: {sum(by_reason.values())}")
    lines.extend(f"    {reason}: {count}" for reason, count in by_reason.items())
    lines.append(f"  tags: {', '.join(sorted(tags)) or 'none'}")
    return "\n".join(lines)


def safe_delete(record: Record, roots: list[Path]) -> int:
    """Hard-delete one record's directory — or a digest's or substrate
    record's file — after re-checking the safety invariant: it must be a real
    (non-symlink) entry under a known root. Returns bytes freed (0 on
    refusal)."""
    path = record.path
    is_file = record.category in FILE_CATEGORIES
    if path.is_symlink() or not (path.is_file() if is_file else path.is_dir()):
        return 0
    if not any(is_within(root, path) for root in roots):
        print(f"refusing to delete outside a known root: {path}", file=sys.stderr)
        return 0
    freed = record.size
    if is_file:
        path.unlink()
    elif record.category == "empty-worktree":
        # Never a tree delete: a directory something wrote into since the
        # dry run is no longer empty, and `rmdir` refuses it.
        try:
            path.rmdir()
        except OSError:
            return 0
    else:
        shutil.rmtree(path)
    return freed


def repo_root_from_tool() -> Path:
    """This tool's own repository root, from its committed location
    (``<repo>/.claude/tools/prune_conversations.py`` → ``<repo>``).

    **The default is derived from the tool, not from the working directory,
    and that distinction is a safety property rather than a convenience.**
    Defaulting from the cwd looks equivalent and is not: run from inside *any
    other* git checkout, ``git rev-parse --show-toplevel`` succeeds, the
    worktree listing succeeds, and every protection is then computed for the
    wrong repo — so every dropset slug misses the live-worktree rule and lands
    in ``non-dropset, older than threshold``. That is precisely the
    classification, and precisely the manifest label, that made the 2026-09-07
    loss approvable. A refusal that fires only outside *any* repo does not
    cover it.

    The tool is committed inside the repo it protects, so its own path answers
    the question unambiguously and cannot be wrong about which repo is meant. A
    linked worktree's copy resolves to that worktree, which is equally correct:
    ``git worktree list`` from a linked worktree enumerates the whole set, the
    main worktree included.
    """
    return Path(__file__).resolve().parents[2]


def git_common_dir(repo: str) -> str | None:
    """A repo's shared git directory, resolved absolute — the identity every
    worktree of one repository shares and no two repositories do. ``None`` when
    it cannot be read, so callers can skip a comparison rather than guess."""
    try:
        proc = subprocess.run(
            ["git", "-C", repo, "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    out = proc.stdout.strip()
    if not out:
        return None
    path = Path(out)
    # git may answer relative to the repo it was asked about.
    if not path.is_absolute():
        path = Path(repo) / path
    try:
        return str(path.resolve())
    except OSError:
        return None


def resolve_dropset_repo(explicit: str | None) -> str:
    """The repo whose worktrees are protected: ``--dropset-repo`` when given,
    otherwise this tool's own repo (see :func:`repo_root_from_tool`).

    Defaulting is the point. The flag was optional and omitting it silently
    disabled **all** worktree protection, which is not a state any invocation
    ever wants — so the tool derives what it needs and **refuses** when it
    cannot, rather than treating "I don't know the worktrees" as "there are
    none".

    Both paths are then sanity-checked for a ``.claude`` directory, and an
    **explicit** path must additionally name *this* repository — compared by
    ``--git-common-dir``, which every worktree of a repo shares and no other
    repo does.

    That second gate exists because the explicit path is the **mandated** one:
    the skill tells operators to always pass ``--dropset-repo``, so it is the
    path most likely to carry a typo, and a ``.claude`` check alone accepts any
    other Claude-using checkout — after which every protection is computed for
    the wrong repo and every dropset slug lands in ``non-dropset``. That is the
    original failure exactly, reached through the flag meant to prevent it.

    A second clone of this repo is refused too, and the remedy is in the error:
    run *that* checkout's own copy of the tool, whose default resolves it
    correctly. If either side's common dir cannot be read the comparison is
    skipped rather than guessed — the ``.claude`` gate still applies, and the
    defaulted path does not depend on it.
    """
    candidate = explicit if explicit else str(repo_root_from_tool())
    try:
        proc = subprocess.run(
            ["git", "-C", candidate, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=True,
        )
        root = proc.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        root = ""
    if not root:
        # Name the right remedy for the path actually taken: telling a caller
        # who passed --dropset-repo to pass --dropset-repo reads as a bug in
        # the tool.
        remedy = (
            "Check the path you passed."
            if explicit
            else "Pass --dropset-repo <path> explicitly."
        )
        raise PruneError(
            f"cannot resolve the dropset repo: {candidate!r} is not inside a "
            f"git worktree. {remedy} Refusing rather than running with an "
            "empty worktree set, which would age-delete live sessions' "
            "transcripts as 'non-dropset'."
        )
    # Cheapest and most specific first: a repo with no `.claude` at all cannot
    # be this one, and saying so beats the subprocess comparison below telling
    # the caller it is "a different repository" — true but less useful, and it
    # buys two `git rev-parse` calls to reach a worse message.
    if not (Path(root) / ".claude").is_dir():
        raise PruneError(
            f"resolved repo {root!r} has no .claude directory, so it cannot be "
            "the repo this tool protects. Refusing rather than computing "
            "worktree protections for the wrong repo — every slug would then "
            "age-delete as 'non-dropset'."
        )
    if explicit:
        mine = git_common_dir(str(repo_root_from_tool()))
        theirs = git_common_dir(root)
        if mine and theirs and mine != theirs:
            raise PruneError(
                f"--dropset-repo {explicit!r} resolves to a different "
                f"repository than this tool belongs to ({root!r} vs "
                f"{str(repo_root_from_tool())!r}). Refusing: every protection "
                "would be computed for the wrong repo and every slug of the "
                "intended one would age-delete as 'non-dropset'. To prune for "
                "that checkout, run its own copy of this tool — the default "
                "resolves it correctly."
            )
    return root


def read_worktrees(dropset_repo: str) -> list[tuple[str, str | None]]:
    """Run ``git worktree list --porcelain`` for the dropset repo.

    Raises on an empty result. A valid repo always reports at least its main
    worktree, so "no worktrees" means the lookup did not do what the caller
    thinks it did — and continuing from there is precisely the state that
    deleted a live session, since every protection is computed from this list.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", dropset_repo, "worktree", "list", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as e:
        raise PruneError(f"git worktree list failed for {dropset_repo}: {e}") from e
    worktrees = parse_worktrees(proc.stdout)
    if not worktrees:
        raise PruneError(
            f"git worktree list reported no worktrees for {dropset_repo}; "
            "refusing to run, because every protection is derived from that "
            "list and an empty one protects nothing."
        )
    return worktrees


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Prune old Claude Code transcripts and caches (dry-run by "
        "default; --apply to delete).",
    )
    p.add_argument(
        "--dropset-repo",
        help="path to a dropset checkout (any worktree will do); every existing "
        "worktree's slug is kept. Defaults to THIS TOOL'S OWN repo, not the "
        "working directory — so the cwd never affects what is protected. A "
        "path naming a different repository is refused, as is one that does "
        "not resolve; the run ABORTS rather than protecting nothing.",
    )
    p.add_argument(
        "--protected-branch",
        action="append",
        default=[],
        metavar="BRANCH",
        help="a worktree branch with an OPEN PR (drafts included) — its slug is "
        "kept regardless of age (repeatable; the skill supplies these from the "
        "GitHub MCP). Belt-and-braces: an existing worktree is already kept.",
    )
    p.add_argument(
        "--completed-slug",
        action="append",
        default=[],
        metavar="SLUG",
        help="a slug whose worktree is gone and whose PR is merged or closed — "
        "finished work, deleted without the age grace period (repeatable; the "
        "skill already computes this set one step earlier).",
    )
    p.add_argument(
        "--resolved-issues",
        action="append",
        default=[],
        metavar="N[,N...]",
        help="issue numbers whose Linear status type is completed or canceled "
        "(comma-separated, repeatable; the startup pass supplies them). Only "
        "these issues' launch markers are eligible: with none passed, every "
        "launch marker is kept.",
    )
    p.add_argument(
        "--current-session",
        help="the current session UUID — always kept in every root.",
    )
    p.add_argument(
        "--age-days",
        type=float,
        default=DEFAULT_AGE_DAYS,
        help=f"age threshold in days (default {DEFAULT_AGE_DAYS}).",
    )
    p.add_argument(
        "--apply",
        action="store_true",
        help="hard-delete the manifest (default: dry-run only).",
    )
    p.add_argument(
        "--summary",
        action="store_true",
        help="dry run only: per-bucket totals, the kept breakout by reason and "
        "the named eng tags, without the per-entry manifest.",
    )
    p.add_argument(
        "--now",
        type=float,
        default=None,
        help="override the current epoch time (testing only).",
    )
    return p


def run(argv: list[str]) -> int:
    args = build_parser().parse_args(argv[1:])

    now = args.now if args.now is not None else _now()
    cutoff_ts = now - args.age_days * SECONDS_PER_DAY

    repo = resolve_dropset_repo(args.dropset_repo)
    worktrees = read_worktrees(repo)
    live_slugs, protected_slugs = dropset_slug_sets(
        worktrees, set(args.protected_branch)
    )
    former_prefix = former_worktree_prefix(base_worktree(worktrees))
    current_slug = slugify(Path.cwd())
    current_uuid = args.current_session
    completed_slugs = set(args.completed_slug)
    active_slugs = read_active_slugs(cutoff_ts)

    # A protected branch naming no live worktree is legitimate (its worktree
    # may already have been pruned while the PR stayed open), so this warns
    # rather than aborts. It is still worth saying out loud: the same shape is
    # what a broken lookup produces, and the old failure was silent.
    live_branches = {branch for _path, branch in worktrees if branch}
    unmatched = sorted(set(args.protected_branch) - live_branches)
    if unmatched:
        print(
            "warning: --protected-branch matched no live worktree: "
            + ", ".join(unmatched),
            file=sys.stderr,
        )

    proj = projects_root()
    cli = cli_cache_root()
    hist = file_history_root()
    digests = base_worktree(worktrees) / DIGEST_SUBDIR
    base = base_worktree(worktrees)
    markers = substrate_sessions_root(base)
    scratch = base / SCRATCH_SUBDIR
    substrate = base / sp.SUBSTRATE_DIR
    worktree_dirs = base / sp.WORKTREES_DIR
    roots = [proj, cli, hist, digests, markers, scratch, substrate, worktree_dirs]
    resolved = resolved_numbers(args.resolved_issues)

    records: list[Record] = []
    project_records = scan_slug_root(
        proj,
        live_slugs=live_slugs,
        protected_slugs=protected_slugs,
        current_slug=current_slug,
        current_uuid=current_uuid,
        cutoff_ts=cutoff_ts,
        guard_session_file=True,
        completed_slugs=completed_slugs,
        active_slugs=active_slugs,
        former_prefix=former_prefix,
    )
    close_ts = digest_close_ts(base)
    hold_undigested(project_records, close_ts)
    # The base checkout's own slug stays kept above, as a whole; inside it each
    # session is classified on its own rule.
    base_records = scan_base_transcripts(
        proj / slugify(base),
        sessions=markers,
        current_uuid=current_uuid,
        now=now,
        close_ts=close_ts,
    )
    project_records += base_records
    records += project_records
    # Sessions belonging to a project directory we are keeping, so file-history
    # is protected on the same footing as the transcript it belongs to. Derived
    # from the decisions just made rather than re-computed, so the two roots
    # cannot disagree about which sessions matter.
    protected_uuids: set[str] = set()
    purged: dict[str, Record] = {}
    for r in project_records:
        if not r.delete:
            protected_uuids |= session_uuids_in(r.path)
        else:
            purged.update(dict.fromkeys(session_uuids_in(r.path), r))
    # A purged base session leaves the kept set its slug put it in, so its
    # file-history and substrate record go with it — unless a kept transcript
    # of another slug holds the same session id.
    base_slug_dir = proj / slugify(base)
    elsewhere: set[str] = set()
    for r in project_records:
        if not r.delete and r.path != base_slug_dir:
            elsewhere |= session_uuids_in(r.path)
    for r in base_records:
        if r.delete and r.category == "base-transcript":
            if r.path.stem not in elsewhere:
                protected_uuids.discard(r.path.stem)
                purged[r.path.stem] = r
    # The CLI cache uses the same slug scheme; re-tag a deletable slug entry as
    # the cli-cache group so the manifest separates it from transcripts.
    for r in scan_slug_root(
        cli,
        live_slugs=live_slugs,
        protected_slugs=protected_slugs,
        current_slug=current_slug,
        current_uuid=current_uuid,
        cutoff_ts=cutoff_ts,
        guard_session_file=False,
        completed_slugs=completed_slugs,
        active_slugs=active_slugs,
        former_prefix=former_prefix,
    ):
        if r.delete:
            r.category = "cli-cache"
        records.append(r)
    records += scan_history_root(
        hist,
        current_uuid=current_uuid,
        cutoff_ts=cutoff_ts,
        protected_uuids=protected_uuids,
    )
    records += scan_digest_dir(digests, cutoff_ts)
    records += scan_marker_root(
        markers,
        current_uuid=current_uuid,
        cutoff_ts=cutoff_ts,
        purged=purged,
        kept_uuids=protected_uuids,
        now=now,
        transcript_mtimes=kept_transcript_mtimes(project_records),
    )
    records += scan_scratch_root(
        scratch,
        current_uuid=current_uuid,
        cutoff_ts=now - SCRATCH_AGE_DAYS * SECONDS_PER_DAY,
    )
    records += scan_substrate_stores(
        base,
        projects=proj,
        resolved=resolved,
        live_paths={path for path, _branch in worktrees},
        now=now,
    )

    groups: dict[str, list[Record]] = {}
    for r in records:
        groups.setdefault(r.category, []).append(r)
    protected = sum(1 for r in records if not r.delete)
    sidecars = estimate_sidecars(base, project_records)

    if not args.apply and args.summary:
        print(render_summary(groups, sum(map(len, sidecars.values()))))
        return 0
    if not args.apply:
        print(render_manifest(groups, protected, sum(map(len, sidecars.values()))))
        return 0

    freed = 0
    deleted = 0
    pruned = 0
    trimmed = 0
    caps = {base / cap.path: cap for cap in sp.LOG_CAPS}
    for r in records:
        if r.delete and r.category == "log-rows":
            # Re-planned from the file as it is now, never the dry run's text.
            got = sp.apply_trim(r.path, caps[r.path], now)
            freed += got
            trimmed += bool(got)
            continue
        if r.delete:
            # A record that follows its transcript stays when the transcript's
            # slug directory was refused. Project records come first in
            # `records`, so that outcome is already on disk here.
            owner = purged.get(r.path.name)
            if r.category == "substrate-marker" and owner and owner.path.exists():
                continue
            # A sub-agent directory goes only once its transcript is gone.
            if (
                r.category == "base-transcript-dir"
                and r.path.with_name(f"{r.path.name}.jsonl").exists()
            ):
                continue
            # Only an empty-directory record may resolve under the worktrees
            # root: no tree delete is ever contained by it.
            allowed = (
                roots
                if r.category == "empty-worktree"
                else [x for x in roots if x != worktree_dirs]
            )
            got = safe_delete(r, allowed)
            freed += got
            # An empty directory frees no bytes, so count what is gone.
            if got or (r.category == "empty-worktree" and not r.path.exists()):
                deleted += 1
            # Only once its transcript is really gone; a refused or failed
            # delete keeps the sidecar that priced it.
            if got or not r.path.exists():
                for path in sidecars.get(r.path, []):
                    try:
                        path.unlink(missing_ok=True)
                        pruned += 1
                    except OSError as e:
                        print(f"could not remove {path}: {e}", file=sys.stderr)
    print(
        f"purge-conversations | deleted {deleted} dir(s) and {pruned} "
        f"session sidecar(s) | trimmed {trimmed} log(s) | freed {_mb(freed)}"
    )
    return 0


def resolved_numbers(values: list[str]) -> set[int]:
    """The ``--resolved-issues`` numbers. A token that is not a number is
    dropped, which keeps that issue's markers."""
    out: set[int] = set()
    for value in values:
        for token in value.split(","):
            token = token.strip()
            if token.isdecimal():
                out.add(int(token))
    return out


def _now() -> float:
    """Wall-clock epoch seconds, isolated so tests can avoid it (they pass
    ``--now``)."""
    import time

    return time.time()


def main() -> int:
    try:
        return run(sys.argv)
    except PruneError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
