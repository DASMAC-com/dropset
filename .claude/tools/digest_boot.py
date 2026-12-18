#!/usr/bin/env python3
"""The digest's bootstrap and plan session tables over the rollup window.

Pure functions over the session records the digests' JSON twins store
(``session_digest.session_record``): the bootstrap by role and model, the
bootstrap's contents by role, and the plan sessions by model (stored under the
``architect`` key and role, which the open naming tasks rename). The tables
print figures and suggest nothing; :mod:`digest_questions` reads the same
figures. A session whose bootstrap never ended (all bootstrap, no edit, board
write or question) joins the bootstrap table's left-out note, and a plan
session with no spec-check output has no rounds and joins no rate. Stdlib
only; tests live in ``tests/test_digest_boot.py``.
"""

from __future__ import annotations

import datetime
import statistics
from collections import defaultdict

import boot_figures
import digest_tables as dt
import session_metrics as sm

KINDS = boot_figures.KINDS
KIND_HEADS = {
    "instructions": "Instructions",
    "skills": "Skills",
    "planning": "Planning",
    "issue": "Issue",
    "files": "Files",
    "other": "Other",
}


def newest(twins: list[dict]) -> list[dict]:
    """The newest record of every session across ``twins``, oldest first."""
    every = {}
    for twin in twins:
        for s in twin.get("sessions", []):
            every[s["session_id"]] = s
    return list(every.values())


def _mean(values: list[float]) -> float | None:
    return statistics.fmean(values) if values else None


def _k(tokens: float | None) -> str:
    return "-" if tokens is None else f"{tokens / 1000:,.0f}"


def _title(twins: list[dict], days: int) -> str:
    if not twins:
        return f"{days} days"
    span = (
        datetime.date.fromisoformat(twins[-1]["date"])
        - datetime.date.fromisoformat(twins[0]["date"])
    ).days + 1
    span = min(span, days)
    return f"{span} day" if span == 1 else f"{span} days"


def ended(s: dict) -> bool:
    boot = s.get("bootstrap")
    return bool(boot and boot.get("ended_by") and boot.get("turns"))


def bootstrap_rows(sessions: list[dict]) -> list[dict]:
    """One entry per (role, model): sessions, mean turns and cost, and the mean
    prefix after the bootstrap; ``left_out`` counts the all-bootstrap sessions."""
    groups = defaultdict(list)
    for s in sessions:
        if ended(s):
            groups[dt.group_key(s)].append(s["bootstrap"])
    rows = []
    for (role, model), boots in sorted(groups.items()):
        costs = [b["cost"] for b in boots if b.get("cost") is not None]
        prefixes = [b["prefix_after"] for b in boots if b.get("prefix_after")]
        rows.append(
            {
                "role": role,
                "model": model,
                "sessions": len(boots),
                "turns": _mean([b["turns"] for b in boots]),
                "cost": _mean(costs),
                "prefix_after": _mean(prefixes),
            }
        )
    return rows


def contents_rows(sessions: list[dict]) -> list[dict]:
    """One entry per role: the mean tokens by kind over its sessions."""
    groups = defaultdict(list)
    for s in sessions:
        if ended(s) and s.get("bootstrap_contents"):
            groups[dt.role_label(s)].append(s["bootstrap_contents"])
    return [
        {
            "role": role,
            "sessions": len(found),
            **{k: _mean([c.get(k) or 0 for c in found]) for k in KINDS},
        }
        for role, found in sorted(groups.items())
    ]


def later_reads(sessions: list[dict]) -> dict[str, float]:
    """The mean Planning reads after the bootstrap, by role."""
    groups = defaultdict(list)
    for s in sessions:
        if ended(s) and s.get("planning_reads_after") is not None:
            groups[dt.role_label(s)].append(s["planning_reads_after"])
    return {role: _mean(found) for role, found in groups.items()}


def architect_sessions(sessions: list[dict]) -> list[dict]:
    """The plan sessions that have rounds."""
    return [
        s
        for s in sessions
        if s.get("role") == "architect" and (s.get("architect") or {}).get("rounds")
    ]


def _cost_of(session: dict) -> float:
    return sum(r.get("cost") or 0.0 for r in session["architect"]["rounds"])


def architect_rows(sessions: list[dict]) -> dict:
    """The plan session table by model and the rates over all of them.

    Questions and ticks are what each round asked of the operator (the open
    items and unticked boxes standing at its fold), so a session's figure is
    their sum over its rounds, not a standing count; the cost per tick divides
    by the same sum. The spec lines are the last fold's.
    """
    found = architect_sessions(sessions)
    groups = defaultdict(list)
    for s in found:
        groups[dt.model_name(s.get("model"))].append(s)
    rows = []
    for model, members in sorted(groups.items()):
        rounds = [s["architect"]["rounds"] for s in members]
        rows.append(
            {
                "model": model,
                "sessions": len(members),
                "rounds": _mean([len(r) for r in rounds]),
                "questions": _mean([sum(x["questions"] for x in r) for r in rounds]),
                "ticks": _mean([sum(x["ticks"] for x in r) for r in rounds]),
                "lines": _mean([r[-1]["lines"] for r in rounds]),
                "tasks": _mean([s["architect"]["tasks"] for s in members]),
                "turns": _mean([sum(x["turns"] for x in r) for r in rounds]),
                "cost": _mean([_cost_of(s) for s in members]),
            }
        )
    rounds = sum(len(s["architect"]["rounds"]) for s in found)
    ticks = sum(x["ticks"] for s in found for x in s["architect"]["rounds"])
    tasks = sum(s["architect"]["tasks"] for s in found)
    cost = sum(_cost_of(s) for s in found)
    return {
        "rows": rows,
        "sessions": len(found),
        "without": sum(1 for s in sessions if s.get("role") == "architect")
        - len(found),
        "per_round": cost / rounds if rounds else None,
        "per_tick": cost / ticks if ticks else None,
        "per_task": cost / tasks if tasks else None,
    }


def lines(twins: list[dict], days: int = dt.DEFAULT_ROLLUP_DAYS) -> list[str]:
    """The three printed tables over the stored digests, oldest first."""
    sessions = newest(twins)
    title = _title(twins, days)
    out = [f"Bootstrap, {title}"]
    rows = [
        [
            r["role"],
            r["model"],
            str(r["sessions"]),
            f"{r['turns']:,.0f}",
            "-" if r["cost"] is None else sm.money(r["cost"]),
            _k(r["prefix_after"]) + "K" if r["prefix_after"] else "-",
        ]
        for r in bootstrap_rows(sessions)
    ]
    heads = ["Role", "Model", "Sessions", "Turns", "Cost", "Prefix after"]
    out += dt.table(heads, rows, 2) if rows else ["  No session ended a bootstrap."]
    never = sum(1 for s in sessions if (s.get("bootstrap") or {}).get("all"))
    note = dt._left_out("session(s)", never, "the bootstrap never ended")
    out += [note] if note else []
    out += ["", f"Bootstrap contents, {title} (thousands of tokens)"]
    rows = [[r["role"]] + [_k(r[k]) for k in KINDS] for r in contents_rows(sessions)]
    heads = ["Role"] + [KIND_HEADS[k] for k in KINDS]
    out += dt.table(heads, rows, 1) if rows else ["  No session recorded contents."]
    arch = architect_rows(sessions)
    out += ["", f"Plan sessions, {title}, {arch['sessions']} sessions"]
    rows = [
        [
            r["model"],
            f"{r['rounds']:.1f}",
            f"{r['questions']:.1f}",
            f"{r['ticks']:,.0f}",
            f"{r['lines']:,.0f}",
            f"{r['tasks']:.1f}",
            f"{r['turns']:,.0f}",
            sm.money(r["cost"]),
        ]
        for r in arch["rows"]
    ]
    heads = ["Model", "Rounds", "Questions (sum)", "Ticks (sum)", "Spec lines"]
    heads += ["Tasks"]
    out += dt.table(heads + ["Turns", "Cost"], rows, 1) if rows else ["  None."]
    note = dt._left_out("session(s)", arch["without"], "no spec check, no rounds")
    out += [note] if note else []
    for label, key in (
        ("Cost per round", "per_round"),
        ("Cost per tick", "per_tick"),
        ("Cost per task", "per_task"),
    ):
        if arch[key] is not None:
            out += [f"  {label}     {sm.money(arch[key])}"]
    return out


def record(twins: list[dict]) -> dict:
    """The tables' figures under stable keys, for the twin's rollup."""
    sessions = newest(twins)
    return {
        "bootstrap": bootstrap_rows(sessions),
        "contents": contents_rows(sessions),
        "later_reads": later_reads(sessions),
        "architect": architect_rows(sessions),
    }
