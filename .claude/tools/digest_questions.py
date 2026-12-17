#!/usr/bin/env python3
"""The digest's daily questions: each asks one standing cost question of the
stored digests and, when its answer differs from the knob's value in force,
turns it into a suggestion line. The digest writes nothing; the analyst shows
each suggestion as a tick.

A question is a function registered with :func:`question`, taking a
:class:`Context` and returning an :class:`Answer`, so another task adds one
without touching the printer. A question answers only from :data:`MIN_PRS`
PRs (a task session that changed lines); below that it prints its count and
"not enough data yet". Pure functions over the JSON twins
(``session_digest.to_twin``), stdlib only; tests live in
``tests/test_digest_questions.py``.

The thresholds are named constants, a taste call the digest's reader may
move: :data:`SHARE_LIMIT` (forced-rebase cost as a share of PR cost) and
:data:`RATE_LIMIT` (forced rebases per PR against the quietest fleet level).
Two questions may suggest different values for one knob (the best size and the
estimate drift both bear on the PR target, the two fleet questions on the fleet
size); each prints as its own tick and the operator picks.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Callable

import digest_cycling as dc
import digest_tables as dt
import session_metrics as sm

MIN_PRS = dt.MIN_PRS
NOT_ENOUGH = "not enough data yet"
SHARE_LIMIT = 0.10
RATE_LIMIT = 1.5
ROUND_TO = 50
TARGET_KEY = dt.TARGET_KEY
TOTAL_KEY = "fleet.total"
OPENING_KEY = "review.opening_rebase"


@dataclass
class Context:
    """What a question reads: the newest record of every session over the
    rollup window, and the dev config values in force."""

    sessions: list[dict]
    knobs: dict

    @property
    def prs(self) -> list[dict]:
        return [s for s in self.sessions if dt.is_pr(s)]


@dataclass
class Answer:
    """One question's result. ``suggestion`` is ``None`` unless the answer
    differs from the value in force."""

    key: str
    text: str
    knob: str
    sample: int
    figure: str | None = None
    suggestion: dict | None = None
    unit: str = "PRs"

    @property
    def enough(self) -> bool:
        return self.figure is not None

    def lines(self) -> list[str]:
        head = f"- {self.text} (knob `{self.knob}`, {self.sample} {self.unit}): "
        return [head + (self.figure or NOT_ENOUGH)]

    def suggestion_line(self) -> str | None:
        s = self.suggestion
        if not s:
            return None
        return (
            f"suggest {s['knob']}: {s['current']} -> {s['suggested']} "
            f"({s['figure']}; {s['sample']} {self.unit})"
        )


QUESTIONS: list[Callable[[Context], Answer]] = []


def question(fn: Callable[[Context], Answer]) -> Callable[[Context], Answer]:
    """Register a question function; the list's order is the print order."""
    QUESTIONS.append(fn)
    return fn


def _suggest(a: Answer, current, suggested) -> Answer:
    if suggested is not None and str(suggested) != str(current):
        a.suggestion = {
            "knob": a.knob,
            "current": current,
            "suggested": suggested,
            "figure": a.figure,
            "sample": a.sample,
        }
    return a


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _band_top(index: int) -> int | None:
    """The band's last line count; ``None`` for the open-ended last band."""
    return dt.BANDS[index + 1][1] - 1 if index + 1 < len(dt.BANDS) else None


def _kind_prs(ctx: Context, kind: str) -> list[dict]:
    return [p for p in ctx.prs if p.get("kind") == kind]


def _kind_target(ctx: Context, kind: str) -> int | None:
    """The kind's planned size in force; a digest stored before the split holds
    only the retired single key, read as both kinds' value."""
    key = sm.target_key(kind)
    value = _int(ctx.knobs.get(key))
    return value if value is not None else _int(ctx.knobs.get(TARGET_KEY))


def best_pr_size(ctx: Context, kind: str) -> Answer:
    prs = _kind_prs(ctx, kind)
    a = Answer(
        f"best_pr_size_{kind}",
        f"Best planned PR size for {dt.KIND_LABELS[kind]} "
        "(lowest cost per changed line)",
        sm.target_key(kind),
        len(prs),
    )
    best = None
    for i, (key, low, label) in enumerate(dt.BANDS):
        members = [p for p in prs if dt._band(p["changed_lines"])[0] == key]
        if len(members) < MIN_PRS:
            continue
        per_line = sum(map(dt._cost, members)) / sum(
            p["changed_lines"] for p in members
        )
        if best is None or per_line < best[0]:
            best = (per_line, i, label, len(members))
    if best is None:
        return a
    per_line, i, label, n = best
    a.figure = f"{label} lines, ${per_line:.3f} per line over {n} PRs"
    current = _kind_target(ctx, kind)
    if current is None:
        return a
    low, top = dt.BANDS[i][1], _band_top(i)
    inside = current >= low and (top is None or current <= top)
    # Below an open-ended band the suggestion is its floor.
    return _suggest(a, current, current if inside else (low if top is None else top))


def _per_kind(fn: Callable[[Context, str], Answer]) -> None:
    """Register ``fn`` once per kind of task, in :data:`dt.KINDS` order."""
    for kind in dt.KINDS:
        question(lambda ctx, kind=kind: fn(ctx, kind))


_per_kind(best_pr_size)


def _forced_by_live(ctx: Context) -> dict[int, dict]:
    """Per fleet level: the PRs that met it and their forced rebases. A PR
    belongs to the level live at its first episode of any kind, so a PR with
    no forced rebase still counts in the level's denominator (the earliest by
    ``at``); a PR with no stamped episode joins no level, as the twin holds no
    other exposure record, so with the opening rebase off the per-PR figures
    run high. ``cost`` and ``n`` sum the PR's forced
    episodes, ``pr_cost`` its own cost, ``roles`` the cost per forced rebase
    by role and model."""
    levels: dict[int, dict] = defaultdict(
        lambda: {"n": 0, "cost": 0.0, "pr_cost": 0.0, "prs": 0, "roles": {}}
    )
    for p in ctx.prs:
        stamped = sorted(
            (e for e in p.get("rebase_episodes") or [] if e.get("live") is not None),
            key=lambda e: e.get("at") or "",
        )
        if not stamped:
            continue
        level = levels[stamped[0]["live"]]
        level["prs"] += 1
        level["pr_cost"] += dt._cost(p)
        for e in dt.forced_episodes(p):
            level["n"] += 1
            level["cost"] += e.get("cost") or 0.0
            n, cost = level["roles"].get(dt.group_key(p), (0, 0.0))
            level["roles"][dt.group_key(p)] = (n + 1, cost + (e.get("cost") or 0.0))
    return levels


def _fleet_answer(
    ctx: Context, key: str, text: str, limit_of, cap_at_current: bool = False
) -> Answer:
    """``live N`` is the build sessions live at an episode, the unit
    ``fleet.total`` is compared in. ``cap_at_current`` never suggests raising."""
    a = Answer(key, text, TOTAL_KEY, len(ctx.prs))
    levels = _forced_by_live(ctx)
    usable = {k: v for k, v in sorted(levels.items()) if v["prs"] >= MIN_PRS}
    # A suggestion needs two levels to compare, and a value in force to move.
    if len(ctx.prs) < MIN_PRS or len(usable) < 2:
        return a
    fine = [k for k, v in usable.items() if limit_of(v, usable)]
    parts = []
    for k, v in usable.items():
        by = ", ".join(
            f"{role}/{model} ${c / n:.2f}"
            for (role, model), (n, c) in sorted(v["roles"].items())
        )
        parts.append(
            f"live {k}: {v['prs']} PRs, {v['n']} forced, "
            f"${v['cost'] / v['prs']:.2f} per PR" + (f" ({by} each)" if by else "")
        )
    a.figure = "; ".join(parts)
    current = _int(ctx.knobs.get(TOTAL_KEY))
    if current is None or not fine:
        return a
    best = max(fine)
    return _suggest(a, current, min(best, current) if cap_at_current else best)


@question
def batch_rebase_pays(ctx: Context) -> Answer:
    """Forced-rebase cost per PR against the PRs' own cost, by level."""
    return _fleet_answer(
        ctx,
        "batch_rebase_pays",
        "Does starting a batch together and rebasing pay (forced-rebase cost "
        f"under {SHARE_LIMIT:.0%} of a PR's own, by role and model)",
        lambda v, _all: v["pr_cost"] > 0 and v["cost"] <= SHARE_LIMIT * v["pr_cost"],
    )


def _rate(level: dict) -> float:
    return level["n"] / level["prs"]


@question
def fewer_executors(ctx: Context) -> Answer:
    """Forced rebases per PR against the quietest level's."""

    def calm(v, usable):
        base = usable[min(usable)]
        return _rate(v) <= RATE_LIMIT * max(_rate(base), 1.0)

    return _fleet_answer(
        ctx,
        "fewer_executors",
        f"Would fewer executors cut rebases (forced rebases per PR within "
        f"{RATE_LIMIT}x the quietest level's)",
        calm,
        cap_at_current=True,
    )


@question
def opening_rebase_pays(ctx: Context) -> Answer:
    """With the knob off there are no opening rebases to price, so it prints
    "not enough data yet" and never suggests turning it back on: re-enabling is
    the operator's call."""
    a = Answer(
        "opening_rebase_pays",
        "Does the opening rebase pay (its cost against the dequeues)",
        OPENING_KEY,
        len(ctx.prs),
    )
    opening = [
        e.get("cost") or 0.0
        for p in ctx.prs
        for e in p.get("rebase_episodes") or []
        if e.get("phase") == "opening" and e.get("moved")
    ]
    if len(ctx.prs) < MIN_PRS or not opening:
        return a
    dequeues = [
        e.get("cost") or 0.0
        for p in ctx.prs
        for e in p.get("rebase_episodes") or []
        if e.get("kind") == "re-enqueue"
    ]
    n = len(ctx.prs)
    open_pp, deq_pp = sum(opening) / n, sum(dequeues) / n
    a.figure = (
        f"opening ${open_pp:.2f} per PR over {len(opening)} rebases, "
        f"{len(dequeues)} dequeues cost ${deq_pp:.2f} per PR"
    )
    current = ctx.knobs.get(OPENING_KEY)
    if current is None or current is False or str(current).lower() in ("off", "false"):
        return a
    return _suggest(a, "on", "on" if deq_pp >= open_pp else "off")


def estimate_drift(ctx: Context, kind: str) -> Answer:
    est = [p for p in _kind_prs(ctx, kind) if p.get("estimate_lines")]
    a = Answer(
        f"estimate_drift_{kind}",
        f"How far estimates drift for {dt.KIND_LABELS[kind]} "
        "(estimate against actual, as a margin)",
        sm.target_key(kind),
        len(est),
    )
    if len(est) < MIN_PRS:
        return a
    estimated = dt._median([p["estimate_lines"] for p in est])
    actual = dt._median([p["changed_lines"] for p in est])
    a.figure = f"median estimated {estimated:,.0f}, actual {actual:,.0f} lines"
    current = _kind_target(ctx, kind)
    if current is None or not actual:
        return a
    margin = max(round(current * estimated / actual / ROUND_TO), 1) * ROUND_TO
    # Within one rounding step is no drift worth a tick.
    return _suggest(a, current, current if abs(margin - current) < ROUND_TO else margin)


_per_kind(estimate_drift)


def _cycle_point(ctx: Context, role: str, text: str) -> Answer:
    """The lowest-cost cycle point of a daily role (:mod:`digest_cycling`),
    suggested against the role's key; sessions are the sample."""
    key = dc.KEYS[role]
    mine = dc.sessions_of(role, ctx.sessions)
    a = Answer(f"cycle_point_{role}", text, key, len(mine), unit="sessions")
    if len(mine) < dc.MIN_SESSIONS:
        return a
    point = dc.figures(mine)["point"]
    if point is None:
        return a
    a.figure = f"{point:,} tokens"
    current = _int(ctx.knobs.get(key))
    return a if current is None else _suggest(a, current, point)


@question
def scheduler_cycle_point(ctx: Context) -> Answer:
    return _cycle_point(ctx, "schedule", "Where the scheduler's cycle costs least")


@question
def curator_cycle_point(ctx: Context) -> Answer:
    return _cycle_point(ctx, "curate", "Where the curator's cycle costs least")


def context_of(twins: list[dict], knobs: dict | None = None) -> Context:
    """The newest record of every session across ``twins`` (oldest first), the
    knobs of the newest twin unless given."""
    every = {}
    for t in twins:
        for s in t.get("sessions", []):
            every[s["session_id"]] = s
    if knobs is None:
        knobs = (twins[-1].get("knobs") if twins else None) or {}
    return Context(list(every.values()), knobs)


def answers(ctx: Context) -> list[Answer]:
    return [q(ctx) for q in QUESTIONS]


def lines(found: list[Answer]) -> list[str]:
    """The printed block: every question, then each suggestion line."""
    out = [ln for a in found for ln in a.lines()]
    tips = [a.suggestion_line() for a in found if a.suggestion]
    return out + ["", *([f"- {t}" for t in tips] or ["No suggestions today."])]


def record(found: list[Answer]) -> list[dict]:
    """The twin's ``questions`` key: figures and suggestions under stable keys."""
    return [
        {
            "key": a.key,
            "knob": a.knob,
            "sample": a.sample,
            "unit": a.unit,
            "figure": a.figure,
            "suggestion": a.suggestion,
        }
        for a in found
    ]
