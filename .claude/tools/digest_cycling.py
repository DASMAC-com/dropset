#!/usr/bin/env python3
"""The digest's cycling table: where a daily session's cost per turn is lowest.

A daily role's context only grows and every turn replays it; a cycle starts a
fresh session that pays its bootstrap once. Cycling early pays the bootstrap
often, cycling late pays the replay long. Pure functions over the session
records the digest stores (``session_digest.session_record``): the per-turn
rows of the two cycling roles (``turn_rows``), their ``bootstrap`` and their
``snoozes``, so the table reads what a digest stored, never a transcript.

The lowest-cost cycle point prices tokens only and assumes steady growth. With
``B`` the median bootstrap cost, ``P`` the median prefix after it, ``g`` the
median prefix growth per turn and ``r`` the cost of one prefix token for one
turn (all rows' dollars over their summed prefixes), a session cycled at
prefix ``X`` runs ``(X - P) / g`` turns and costs ``B + r * n * (P + X) / 2``,
so its cost per turn, ``B * g / (X - P) + r * (P + X) / 2``, is lowest at
``X = P + sqrt(2 * B * g / r)``. The point is a suggestion: the daily
questions (:mod:`digest_questions`) register it, and nothing applies it.
Fewer than :data:`MIN_SESSIONS` sessions print the count and "not enough data
yet". Stdlib only; tests live in ``tests/test_digest_cycling.py``.
"""

from __future__ import annotations

import math
import statistics

# The record's role for each cycling verb, and the key holding its cycle point.
KEYS = {
    "schedule": "cycle.scheduler_prefix_tokens",
    "curate": "cycle.curator_prefix_tokens",
}
ROLES = tuple(KEYS)
MIN_SESSIONS = 5
NOT_ENOUGH = "not enough data yet"
ROUND_TO = 1000
# (lower bound in tokens, label); a band runs to the next one's bound.
BANDS = (
    (0, "under 100K"),
    (100_000, "100-149K"),
    (150_000, "150-199K"),
    (200_000, "200-249K"),
    (250_000, "250K+"),
)


def sessions_of(role: str, sessions: list[dict]) -> list[dict]:
    """The records of ``role`` holding a turn record."""
    return [s for s in sessions if s.get("role") == role and s.get("turn_rows")]


def _rows(sessions: list[dict]) -> list[dict]:
    """Every priced turn row; an unpriced turn joins no figure."""
    return [
        r for s in sessions for r in s["turn_rows"] if isinstance(r.get("cost"), float)
    ]


def _band(prefix: int) -> int:
    return max(i for i, (low, _) in enumerate(BANDS) if prefix >= low)


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _after_bootstrap(s: dict) -> list[dict]:
    boot = s.get("bootstrap")
    if not boot or boot.get("all") or boot.get("ended_by") is None:
        return []
    # The bootstrap's billable rows; ``turns`` also counts a zero-usage turn
    # that has no row, so it is the fallback for a record from before ``rows``.
    skip = boot.get("rows")
    return s["turn_rows"][(boot.get("turns") or 0) if skip is None else skip :]


def figures(sessions: list[dict]) -> dict:
    """The medians and the point over one role's session records, ``None`` where
    a figure has no data."""
    boots = [
        s["bootstrap"]
        for s in sessions
        if _after_bootstrap(s) and isinstance(s["bootstrap"].get("cost"), float)
    ]
    cost = _median([b["cost"] for b in boots])
    after = _median([b["prefix_after"] for b in boots if b.get("prefix_after")])
    growth = _median(
        [
            (rows[-1]["prefix"] - rows[0]["prefix"]) / (len(rows) - 1)
            for rows in map(_after_bootstrap, sessions)
            if len(rows) > 1
        ]
    )
    rows = _rows(sessions)
    prefixes = sum(r["prefix"] for r in rows)
    rate = sum(r["cost"] for r in rows) / prefixes if prefixes else None
    point = None
    if cost and after and growth and growth > 0 and rate:
        raw = after + math.sqrt(2 * cost * growth / rate)
        point = int(round(raw / ROUND_TO)) * ROUND_TO
    return {
        "bootstrap_cost": cost,
        "prefix_after": after,
        "growth": growth,
        "asks_no": sum(s.get("snoozes") or 0 for s in sessions),
        "point": point,
    }


def bands(sessions: list[dict]) -> list[dict]:
    """Turns, cost per turn and share of cost for each prefix band."""
    rows = _rows(sessions)
    total = sum(r["cost"] for r in rows)
    out = []
    for i, (_, label) in enumerate(BANDS):
        members = [r for r in rows if _band(r["prefix"]) == i]
        spent = sum(r["cost"] for r in members)
        out.append(
            {
                "label": label,
                "turns": len(members),
                "per_turn": spent / len(members) if members else None,
                "share": spent / total if total else None,
            }
        )
    return out


def record(role: str, sessions: list[dict]) -> dict:
    """The stored shape, keyed stably, for one role."""
    mine = sessions_of(role, sessions)
    enough = len(mine) >= MIN_SESSIONS
    return {
        "role": role,
        "key": KEYS[role],
        "sessions": len(mine),
        **(figures(mine) if enough else {}),
        "bands": bands(mine) if enough else [],
    }


def _k(tokens: float | None) -> str:
    return "-" if tokens is None else f"{tokens / 1000:,.1f}K".replace(".0K", "K")


def lines(role: str, sessions: list[dict], days: int, current) -> list[str]:
    """One role's cycling table, ending in the lowest-cost point beside the
    value in force (``current``, the knob's value or ``None``)."""
    rec = record(role, sessions)
    head = f"Cycling, {role}, {days} days, {rec['sessions']} sessions"
    if rec["sessions"] < MIN_SESSIONS:
        return [head, f"  {NOT_ENOUGH}"]
    rows = [
        [
            b["label"],
            f"{b['turns']:,}",
            "-" if b["per_turn"] is None else f"${b['per_turn']:.2f}",
            "-" if b["share"] is None else f"{b['share'] * 100:.0f}%",
        ]
        for b in rec["bands"]
    ]
    labels = ["Prefix", "Turns", "Cost per turn", "Share of cost"]
    widths = [max(len(r[i]) for r in [labels, *rows]) for i in range(4)]
    out = [head]
    for r in [labels, *rows]:
        cells = [
            r[0].ljust(widths[0]),
            *(c.rjust(widths[i + 1]) for i, c in enumerate(r[1:])),
        ]
        out.append("  " + "  ".join(cells))
    cost = rec["bootstrap_cost"]
    facts = [
        ("Bootstrap cost", "-" if cost is None else f"${cost:.2f}"),
        ("Prefix after bootstrap", f"{_k(rec['prefix_after'])} tokens"),
        ("Growth per turn", f"{_k(rec['growth'])} tokens"),
        ("Asks answered no", str(rec["asks_no"])),
        ("Lowest-cost cycle point", f"{_k(rec['point'])} tokens"),
        (
            "Current value",
            "unset" if current is None else f"{_k(float(current))} tokens",
        ),
    ]
    width = max(len(name) for name, _ in facts)
    return [*out, "", *(f"  {name.ljust(width)}  {value}" for name, value in facts)]
