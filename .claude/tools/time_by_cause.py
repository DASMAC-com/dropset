#!/usr/bin/env python3
"""Where a task agent's time went, and whether it is drifting.

The day report's two blocks, both read from stored records:

- **Time by cause** (:func:`table_lines`): per kind (product or Claude) and
  launch tier, each task session's wall time split into local checks, the
  tools' tests, remote checks, the merge queue, the lane lock, rebasing and
  the rest, in minutes with a share column. A session whose digest predates
  the ``causes_s`` field is left out and counted.
- **Trend lines** (:func:`trend_lines`): the last :data:`WINDOW_DAYS` days
  against the :data:`WINDOW_DAYS` before, a median per run for the remote
  run, the local gate, the tools' tests and the merge queue wait. A line
  prints only when the median moved by :data:`MIN_MOVE_MIN` minutes and by
  :data:`MIN_MOVE_SHARE`, and neither side has fewer than :data:`MIN_RUNS`.

The tools' tests' wall time is recorded per run by ``gate_slots.py run
--label tools-tests`` (:func:`record`) into :data:`LOG` in the machine state
directory. The digest prints the ranked table and, behind its
``--cause-series`` flag, each session's series; this module's own CLI
summarizes the recorded tools' tests runs, one row per run behind
``--series``. Standard library only; tests in
``tests/test_time_by_cause.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import machine_load

LOG = "cause-times.jsonl"
TOOLS_TESTS = "tools-tests"
WINDOW_DAYS = 7
MIN_RUNS = 5
MIN_MOVE_MIN = 1.0
MIN_MOVE_SHARE = 0.1
SESSION_ENV = "CLAUDE_SESSION_ID"

#: The table's rows in print order: key in a session's ``causes_s``, label.
CAUSES = (
    ("local_checks", "local checks"),
    ("tools_tests", "tools' tests"),
    ("remote_checks", "remote checks"),
    ("merge_queue", "merge queue"),
    ("lane_lock", "lane lock"),
    ("rebasing", "rebasing"),
    ("rest", "the rest"),
)


def record(
    label: str,
    wall_s: float,
    status: int,
    state_dir: Path | None = None,
    now: datetime | None = None,
    nested: bool = False,
) -> None:
    """Append one timed run; a failed write is reported, never raised.
    ``nested`` marks a run inside another slot holder (the merge gate's own
    stage), whose time is already inside the verify race's."""
    at = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%S")
    rec = {
        "at": at,
        "label": label,
        "wall_s": round(wall_s, 1),
        "exit": status,
        "nested": nested,
        "session": os.environ.get(SESSION_ENV, ""),
    }
    path = LOG
    try:
        path = (state_dir or machine_load.default_state_dir()) / LOG
        machine_load.append_record(path, json.dumps(rec, sort_keys=True))
    except OSError as exc:
        # A record never changes a verdict: report the failed write only.
        print(f"time-by-cause: could not append to {path}: {exc}", file=sys.stderr)


def read(path: Path, label: str | None = None) -> list[dict]:
    """The log's records, optionally one label's; a bad line is skipped."""
    out: list[dict] = []
    try:
        text = path.read_text("utf-8")
    except OSError:
        return out
    for raw in text.splitlines():
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if isinstance(rec, dict) and (label is None or rec.get("label") == label):
            out.append(rec)
    return out


def tests_by_session(
    records: list[dict], since: str, until: str
) -> dict[str, tuple[float, float]]:
    """Each session's tools' tests wall seconds in ``[since, until)`` as
    ``(all runs, the runs nested in the merge gate)``."""
    out: dict[str, tuple[float, float]] = {}
    for rec in records:
        at, sid = str(rec.get("at", ""))[:19], rec.get("session")
        if rec.get("label") == TOOLS_TESTS and sid and since <= at < until:
            wall = float(rec.get("wall_s") or 0)
            total, nested = out.get(sid, (0.0, 0.0))
            out[sid] = (total + wall, nested + (wall if rec.get("nested") else 0.0))
    return out


def session_causes(
    wall_s: int | None,
    wait: list[dict],
    episodes: list[dict],
    tests: tuple[float, float] = (0.0, 0.0),
) -> dict | None:
    """A session's ``causes_s`` record: seconds per :data:`CAUSES` key, or
    ``None`` when it has no wall time. ``wait`` is the ledger's
    ``to_dict`` lines, ``episodes`` the rebase episodes, ``tests`` the
    session's ``(all, gate-nested)`` tools' tests seconds; the verify race
    is the local checks, net of the tests nested inside it only (a bare run
    was never in the race)."""
    if wall_s is None:
        return None
    tests_s, nested_s = tests
    by = {w.get("dimension"): float(w.get("seconds") or 0) for w in wait}
    rebasing = sum(float(e.get("seconds") or 0) for e in episodes)
    out = {
        "local_checks": max(0.0, by.get("verify-race", 0.0) - nested_s),
        "tools_tests": tests_s,
        "remote_checks": by.get("ci-checks", 0.0),
        "merge_queue": by.get("ci-queue", 0.0),
        "lane_lock": by.get("lock", 0.0),
        "rebasing": rebasing,
    }
    out["rest"] = max(0.0, wall_s - sum(out.values()))
    return {"wall_s": wall_s, **{k: round(v) for k, v in out.items()}}


def _is_task(session: dict) -> bool:
    return session.get("role") == "task"


def _group(session: dict) -> tuple[str, str]:
    return str(session.get("kind") or "unknown"), str(session.get("tier") or "no tier")


def _min(seconds: float) -> str:
    return f"{seconds / 60:.0f}"


def table_lines(sessions: list[dict], series: bool = False) -> list[str]:
    """The time-by-cause table over a day's twin sessions."""
    tasks = [s for s in sessions if _is_task(s)]
    have = [s for s in tasks if isinstance(s.get("causes_s"), dict)]
    out = ["**Task-agent time by cause** (minutes, share of wall time):", ""]
    if not have:
        return out + [f"  none recorded ({len(tasks)} task session(s) left out)", ""]
    groups: dict[tuple[str, str], list[dict]] = {}
    for s in have:
        groups.setdefault(_group(s), []).append(s)
    for (kind, tier), members in sorted(groups.items()):
        wall = sum(m["causes_s"].get("wall_s") or 0 for m in members)
        out.append(f"- {kind} · {tier}: {len(members)} session(s), {_min(wall)} min")
        ranked = sorted(
            (
                (label, sum(m["causes_s"].get(key) or 0 for m in members))
                for key, label in CAUSES
            ),
            key=lambda kv: -kv[1],
        )
        for label, secs in ranked:
            share = f"{secs / wall * 100:.0f}%" if wall else "-"
            out.append(f"    {label:<14}{_min(secs):>6}{share:>6}")
        if series:
            for m in members:
                c = m["causes_s"]
                out.append(
                    f"    · {m.get('issue') or m.get('session_id', '?')}: "
                    + ", ".join(f"{k} {_min(c.get(k) or 0)}" for k, _ in CAUSES)
                )
    left = len(tasks) - len(have)
    if left:
        out.append(f"- {left} task session(s) left out: digest has no cause record")
    return out + [""]


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def trend_line(
    name: str, recent: list[float], before: list[float], unit: float = 60.0
) -> str | None:
    """``remote CI: up 7 min per run against last week`` or ``None`` when a
    side has under :data:`MIN_RUNS` runs or the median moved too little.
    Values are seconds; ``unit`` converts to minutes."""
    if len(recent) < MIN_RUNS or len(before) < MIN_RUNS:
        return None
    new, old = statistics.median(recent) / unit, statistics.median(before) / unit
    move = new - old
    if abs(move) < MIN_MOVE_MIN or abs(move) < MIN_MOVE_SHARE * old:
        return None
    word = "up" if move > 0 else "down"
    return f"{name}: {word} {abs(move):.0f} min per run against last week"


def _split(
    items: list[tuple[str, float]], now: datetime
) -> tuple[list[float], list[float]]:
    """Seconds by stamp into the last window and the one before it."""
    cut = (now - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    start = (now - timedelta(days=2 * WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    recent = [v for at, v in items if at >= cut]
    before = [v for at, v in items if start <= at < cut]
    return recent, before


def trend_lines(
    now: datetime,
    gates: list[dict],
    tests: list[dict],
    twins: list[dict],
) -> list[str]:
    """The trend lines under the table, each only when it moved enough."""

    def gate_s(key: str) -> list[tuple[str, float]]:
        return [
            (str(g.get("at", "")), float(g[key]))
            for g in gates
            if isinstance(g.get(key), (int, float))
        ]

    entries = [e for t in twins for e in (t.get("ci") or {}).get("entries") or []]

    def entry_s(key: str) -> list[tuple[str, float]]:
        return [
            (str(e.get("started", ""))[:19], float(e[key]) * 60)
            for e in entries
            if isinstance(e.get(key), (int, float))
        ]

    runs = [
        (str(r.get("at", "")), float(r["wall_s"]))
        for r in tests
        if r.get("label") == TOOLS_TESTS and isinstance(r.get("wall_s"), (int, float))
    ]
    series = (
        ("remote CI", gate_s("remote_s") or entry_s("wall_min")),
        ("local gate", gate_s("local_s")),
        ("tools' tests", runs),
        ("merge queue wait", entry_s("queue_wait_min")),
    )
    out = []
    for name, items in series:
        recent, before = _split(items, now)
        line = trend_line(name, recent, before)
        if line:
            out.append(f"- {line}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state-dir", type=Path, default=None)
    parser.add_argument("--series", action="store_true", help="per-run rows")
    opts = parser.parse_args(argv)
    path = (opts.state_dir or machine_load.default_state_dir()) / LOG
    runs = read(path, TOOLS_TESTS)
    walls = [float(r.get("wall_s") or 0) for r in runs]
    print(
        f"tools' tests: {len(runs)} run(s), median "
        f"{_min(statistics.median(walls)) if walls else '-'} min"
    )
    if opts.series:
        for r in runs:
            print(f"  {r.get('at')} {r.get('wall_s')}s exit={r.get('exit')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
