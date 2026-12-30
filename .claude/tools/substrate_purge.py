#!/usr/bin/env python3
# cspell:word surrogateescape
"""The purge rules for the base checkout's ``.claude/session-substrate/``
stores that outlive their sessions — the decisions only, with no deletion.

``prune_conversations.py`` imports these and turns each decision into a
manifest record, so every store below is one more group in the same dry run
and goes only under the same ``--apply``. Each rule fails toward keeping: a
false keep costs a few bytes, a false delete can reopen a paused session on
the wrong substrate or tier, or orphan a cost row.

* **Launch markers** — ``<n>``, ``<n>.class``, ``<n>.tier``,
  ``<n>.task-tier``, ``<n>.ran-tier``, ``<n>.token``, ``<n>.claude``,
  ``<n>.estimate``, ``<n>.servers`` (the launcher in ``.claude/shell/init.zsh``), the number's
  MCP set file (``mcp/<n>.json``), and the legacy
  ``eng-<n>`` the launcher still reads when ``<n>`` is absent. All of a
  number's files go
  together, and only when the caller names the issue **resolved** (its status
  type completed or canceled, read from Linear by the caller; an unread status
  keeps it), no worktree of that number exists, and nothing of that number —
  its markers, or a transcript in its worktree's projects directory — was
  written within :data:`MARKER_QUIET_DAYS`. The quiet span covers the cost
  report: ``fleet_cost.py local`` reads ``<n>``, ``<n>.tier`` and
  ``<n>.token`` and ``<n>.claude`` for every transcript in its last
  ``LOCAL_DAYS`` complete local days, a window reaching back up to one day
  further than that from now. A
  base-checkout session (a chore) leaves no worktree transcript to read, and
  its markers record only its last launch, so the span adds an allowance for
  a session still running days after that launch.
* **A session's ``.load`` and ``.class``** (``sessions/<uuid>.load``,
  ``sessions/<uuid>.class``) — gone with the session's transcript, or, while
  that transcript is kept, once nothing of the session was written for
  :data:`SESSION_RECORD_DAYS`. Their readers look back far less: the digest
  reads a launch record only inside its one-day window, and the load probe
  counts a ``.class`` only for a live process. An unreadable age keeps them.
* **Daily counters** — ``schedule-cycle-<day>``, ``curate-cycle-<day>`` and
  any ``<word>-prelaunch-<day>``: deleted once the day in the name is more
  than :data:`COUNTER_AGE_DAYS` old. A name whose day does not parse stays.
* **Leftover kick-off files** (``<n>.kickoff.md``, normally consumed at
  launch) and **empty worktree directories** under ``.claude/worktrees/``:
  deleted once unwritten for :data:`STALE_DAYS`.
* **Append-only logs** — capped in place (:data:`LOG_CAPS`), each to a span
  longer than its longest reader's window. A row whose stamp does not parse
  stays.

Standard library only.
"""

from __future__ import annotations

import datetime
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

SECONDS_PER_DAY = 86_400

#: Relative to the base checkout; mirrors `_DROPSET_SUBSTRATE_DIR` in init.zsh.
SUBSTRATE_DIR = Path(".claude") / "session-substrate"
WORKTREES_DIR = Path(".claude") / "worktrees"

#: The suffixes a launch writes beside the bare ``<n>`` marker.
MARKER_SUFFIXES = (
    ".class",
    ".tier",
    ".task-tier",
    ".ran-tier",
    ".token",
    ".claude",
    ".estimate",
    ".servers",
)
_MARKER_RE = re.compile(
    r"(?:eng-(\d+)(?:\.servers)?"
    r"|(\d+)(\.class|\.tier|\.task-tier|\.ran-tier|\.token|\.claude|\.estimate"
    r"|\.servers)?)"
)
#: The launcher's per-launch MCP set files (`mcp_server_set.py write`): one
#: `<n>.json` per launch key, in this subdirectory, going with the number's
#: markers.
MCP_SET_DIR = "mcp"
_MCP_SET_RE = re.compile(r"(\d+)\.json")

#: `fleet_cost.LOCAL_DAYS` plus one (its seven complete local days start at a
#: midnight up to eight days back from now), plus :data:`SESSION_ALLOWANCE_DAYS`
#: for a session running that long past the launch its markers record.
SESSION_ALLOWANCE_DAYS = 6
MARKER_QUIET_DAYS = 7 + 1 + SESSION_ALLOWANCE_DAYS

#: The pre-launch marker is matched by its suffix, so one written under an
#: earlier first word still ages out.
_COUNTER_RE = re.compile(r"(?:schedule-cycle|curate-cycle|[a-z]+-prelaunch)-(\d{8})")
COUNTER_AGE_DAYS = 14

#: The per-session sidecars this module decides, and their quiet span: many
#: times the longest reader's window (the digest's one day).
SESSION_RECORD_SUFFIXES = (".load", ".class")
SESSION_RECORD_DAYS = 14

KICKOFF_SUFFIX = ".kickoff.md"
_KICKOFF_RE = re.compile(r"\d+\.kickoff\.md")
STALE_DAYS = 7


@dataclass(frozen=True)
class LogCap:
    """One append-only log's cap: ``days`` keeps the rows stamped within that
    many days; ``rows`` keeps the newest that many rows."""

    path: Path  # relative to the base checkout
    days: int | None = None
    rows: int | None = None


#: The digest reads `fleet-load.log` and `ci-verdicts.jsonl` only since its
#: last window closed (normally a day), and a CI race verdict pairs with the
#: checks verdict on its tree within days; 30 days is many times either.
#: `true_up.standing` reads the true-up record's whole history for a model's
#: newest decisive day, so it keeps a year of day rows (one per settled day).
LOG_CAPS = (
    LogCap(SUBSTRATE_DIR / "fleet-load.log", days=30),
    LogCap(SUBSTRATE_DIR / "ci-verdicts.jsonl", days=30),
    LogCap(SUBSTRATE_DIR / "cycle-due-hook.log", days=30),
    LogCap(SUBSTRATE_DIR / "cause-times.jsonl", days=30),
    LogCap(Path(".claude") / "session-metrics" / "true-up.jsonl", rows=365),
)


def marker_number(name: str) -> int | None:
    """The issue number a launch-marker file name keys on, else ``None``."""
    m = _MARKER_RE.fullmatch(name)
    if not m:
        return None
    return int(m.group(1) or m.group(2))


def marker_groups(root: Path) -> dict[int, list[Path]]:
    """Every launch-marker file under ``root``, grouped by issue number. Only
    regular, non-symlink files count."""
    groups: dict[int, list[Path]] = {}
    if not root.is_dir() or root.is_symlink():
        return groups
    for entry in sorted(root.iterdir()):
        number = marker_number(entry.name)
        if number is None or entry.is_symlink() or not entry.is_file():
            continue
        groups.setdefault(number, []).append(entry)
    sets = root / MCP_SET_DIR
    if sets.is_dir() and not sets.is_symlink():
        for entry in sorted(sets.iterdir()):
            found = _MCP_SET_RE.fullmatch(entry.name)
            if found and not entry.is_symlink() and entry.is_file():
                groups.setdefault(int(found.group(1)), []).append(entry)
    return groups


def marker_numbers(base: Path) -> list[int]:
    """The issue numbers holding a launch marker, for the caller's status
    lookup."""
    return sorted(marker_groups(base / SUBSTRATE_DIR))


def worktree_number(name: str) -> int | None:
    """The issue number a worktree directory name carries (``2963`` or the
    pre-rename ``eng-2963``), else ``None``."""
    m = re.fullmatch(r"(?:eng-)?(\d+)", name)
    return int(m.group(1)) if m else None


def decide_launch_marker(
    number: int,
    newest_ts: float,
    *,
    resolved: set[int],
    live_numbers: set[int],
    quiet_cutoff: float,
) -> tuple[bool, str]:
    """``(delete, reason)`` for one issue number's launch markers."""
    if number in live_numbers:
        return False, "worktree still exists"
    if number not in resolved:
        return False, "issue open or status unread"
    if newest_ts >= quiet_cutoff:
        return False, f"a session within {MARKER_QUIET_DAYS} days"
    return True, f"issue resolved, {MARKER_QUIET_DAYS} quiet days"


def decide_session_record(newest_ts: float, *, quiet_cutoff: float) -> tuple[bool, str]:
    """``(delete, reason)`` for one kept-transcript session's ``.load`` and
    ``.class``, aged on ``newest_ts``, the newest write of the session's files
    and transcript. ``0`` (nothing readable) keeps."""
    if newest_ts <= 0:
        return False, "age unreadable"
    if newest_ts >= quiet_cutoff:
        return False, f"written within {SESSION_RECORD_DAYS} days"
    return True, f"session quiet {SESSION_RECORD_DAYS} days"


def newest_mtime(paths: list[Path]) -> float:
    """The newest ``lstat`` mtime among ``paths``; 0 when none can be read."""
    newest = 0.0
    for path in paths:
        try:
            newest = max(newest, os.lstat(path).st_mtime)
        except OSError:
            continue
    return newest


def counter_day(name: str) -> datetime.date | None:
    """The day a daily counter's name carries (``curate-cycle-20261211``), else
    ``None`` — a name that is not a counter, or whose day does not parse."""
    match = _COUNTER_RE.fullmatch(name)
    if match is None:
        return None
    try:
        return datetime.datetime.strptime(match[1], "%Y%m%d").date()
    except ValueError:
        return None


def counter_expired(name: str, now: float) -> bool | None:
    """True when a counter's day is more than :data:`COUNTER_AGE_DAYS` before
    today (local); False when within; ``None`` when not a parseable counter."""
    day = counter_day(name)
    if day is None:
        return None
    today = datetime.datetime.fromtimestamp(now).date()
    return (today - day).days > COUNTER_AGE_DAYS


def is_kickoff(name: str) -> bool:
    return _KICKOFF_RE.fullmatch(name) is not None


def is_empty_dir(path: Path) -> bool:
    try:
        return not any(path.iterdir())
    except OSError:
        return False


def row_stamp(line: str) -> str | None:
    """A log row's ISO stamp: a JSON row's ``at``, else its first token (the
    fleet log's leading ``2026-12-11T…Z``). ``None`` when neither reads as a
    date."""
    text = line.strip()
    stamp = None
    if text.startswith("{"):
        try:
            rec = json.loads(text)
        except ValueError:
            return None
        if isinstance(rec, dict):
            stamp = rec.get("at")
    elif text:
        stamp = text.split()[0]
    if not isinstance(stamp, str) or len(stamp) < 10:
        return None
    try:
        datetime.date.fromisoformat(stamp[:10])
    except ValueError:
        return None
    return stamp


def trim_lines(lines: list[str], cap: LogCap, now: float) -> list[str]:
    """The rows ``cap`` keeps, in order. An unstamped row is kept."""
    if cap.rows is not None:
        return lines[-cap.rows :] if len(lines) > cap.rows else list(lines)
    if cap.days is None:
        return list(lines)
    cutoff = datetime.datetime.fromtimestamp(
        now - cap.days * SECONDS_PER_DAY, tz=datetime.timezone.utc
    ).strftime("%Y-%m-%d")
    out = []
    for line in lines:
        stamp = row_stamp(line)
        if stamp is None or stamp[:10] >= cutoff:
            out.append(line)
    return out


@dataclass(frozen=True)
class TrimPlan:
    dropped: int
    freed: int  # bytes
    kept_text: str
    read_size: int


def plan_trim(path: Path, cap: LogCap, now: float) -> TrimPlan | None:
    """What capping ``path`` would drop; ``None`` when it drops nothing or the
    file is absent, a symlink, or unreadable."""
    if path.is_symlink() or not path.is_file():
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    text = raw.decode("utf-8", errors="surrogateescape")
    lines = text.splitlines(keepends=True)
    kept = trim_lines(lines, cap, now)
    if len(kept) == len(lines):
        return None
    kept_text = "".join(kept)
    freed = len(raw) - len(kept_text.encode("utf-8", errors="surrogateescape"))
    return TrimPlan(len(lines) - len(kept), freed, kept_text, len(raw))


def apply_trim(path: Path, cap: LogCap, now: float) -> int:
    """Cap ``path`` in place; returns bytes freed. Re-plans from the file as it
    is now, writes a sibling with the log's mode and renames it over the log —
    skipping (0) when the log grew in between; the next run trims it.

    The appenders take no lock, so this **narrows** the window rather than
    closing it: a row appended between the size check and the rename, or
    through a handle opened on the old file before it, is lost. One launch's
    sample or one CI verdict, on a race the daily apply rarely meets."""
    plan = plan_trim(path, cap, now)
    if plan is None:
        return 0
    tmp = path.with_name(f".{path.name}.trim")
    tmp.write_bytes(plan.kept_text.encode("utf-8", errors="surrogateescape"))
    try:
        st = path.stat()
        if st.st_size != plan.read_size:
            tmp.unlink()
            return 0
        os.chmod(tmp, st.st_mode & 0o7777)
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        return 0
    return plan.freed
