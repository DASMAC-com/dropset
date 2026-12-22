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
from dataclasses import dataclass, field
from typing import Callable

import digest_boot as db
import digest_cycling as dc
import digest_tables as dt
import gate_tuning as gt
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
    #: The ``gate`` records over the gate block's window (``gate_tuning``).
    gates: list[dict] = field(default_factory=list)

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
    caveat: str | None = None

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
        line = (
            f"suggest {s['knob']}: {s['current']} -> {s['suggested']} "
            f"({s['figure']}; {s['sample']} {self.unit})"
        )
        return f"{line}. {self.caveat}" if self.caveat else line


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
    # A backgrounded opening rebase has no outcome or cost on record, so its PR
    # is left out entirely (its dequeues too) rather than diluting the opening
    # figure with a zero.
    known = [p for p in ctx.prs if not p.get("opening_rebase_unknown")]
    left_out = len(ctx.prs) - len(known)
    a = Answer(
        "opening_rebase_pays",
        "Does the opening rebase pay (its cost against the dequeues)",
        OPENING_KEY,
        len(known),
    )
    opening = [
        e.get("cost") or 0.0
        for p in known
        for e in p.get("rebase_episodes") or []
        if e.get("phase") == "opening" and e.get("moved")
    ]
    if len(known) < MIN_PRS or not opening:
        return a
    dequeues = [
        e.get("cost") or 0.0
        for p in known
        for e in p.get("rebase_episodes") or []
        if e.get("kind") == "re-enqueue"
    ]
    n = len(known)
    open_pp, deq_pp = sum(opening) / n, sum(dequeues) / n
    a.figure = (
        f"opening ${open_pp:.2f} per PR over {len(opening)} rebases, "
        f"{len(dequeues)} dequeues cost ${deq_pp:.2f} per PR"
        + (f" ({left_out} PRs left out, opening rebase unseen)" if left_out else "")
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


PLANNING_KEY = "planning.total_max_bytes"
PLANNING_CAVEAT = (
    "The saving is measured; what a shorter document costs in later research "
    "is not, and the later-reads count is the only sign of it."
)
PLANNING_ROUND = 1000


def _later_reads(sessions: list[dict]) -> float | None:
    found = [
        s["planning_reads_after"]
        for s in sessions
        if s.get("planning_reads_after") is not None
    ]
    return sum(found) / len(found) if found else None


@question
def bootstrap_load(ctx: Context) -> Answer:
    """What each role's bootstrap loads most. No single knob moves it, so the
    answer names the largest kind and the auditor files a task."""
    rows = db.contents_rows(ctx.sessions)
    a = Answer(
        "bootstrap_load",
        "What each role's bootstrap loads most",
        "none",
        sum(r["sessions"] for r in rows),
        unit="sessions",
    )
    if a.sample < MIN_PRS:
        return a
    parts = []
    for r in rows:
        total = sum(r[k] for k in db.KINDS)
        top = max(db.KINDS, key=lambda k: r[k])
        parts.append(f"{r['role']} {top} {r[top] / 1000:,.0f}K of {total / 1000:,.0f}K")
    a.figure = "; ".join(parts)
    return a


@question
def planning_read_size(ctx: Context) -> Answer:
    """How large the Planning read is per role, beside the later-reads count.
    Suggests the window's largest single read, rounded up, as the total cap while
    that is under the cap in force and the later reads have not risen (the
    newer half of the window's sessions against the older half)."""
    rows = [r for r in db.contents_rows(ctx.sessions) if r["planning"]]
    a = Answer(
        "planning_read_size",
        "How large the Planning read is",
        PLANNING_KEY,
        sum(r["sessions"] for r in rows),
        unit="sessions",
    )
    if a.sample < MIN_PRS:
        return a
    later = db.later_reads(ctx.sessions)
    parts = [
        f"{r['role']} {r['planning'] / 1000:,.0f}K tokens, "
        f"{later.get(r['role'], 0):.1f} later reads"
        for r in rows
    ]
    a.figure = "; ".join(parts)
    current = _int(ctx.knobs.get(PLANNING_KEY))
    if current is None:
        return a
    # The largest single read, so the cap truncates none of the window's reads,
    # from the raw byte counts (no tokens-to-bytes ratio is assumed). A record
    # from before they were kept has none, and its read could be the largest, so
    # one such record in the window means no suggestion until it ages out.
    ended = [s for s in ctx.sessions if db.ended(s) and s.get("bootstrap_contents")]
    if any(not s.get("bootstrap_bytes") for s in ended):
        return a
    reads = [s["bootstrap_bytes"].get("planning") or 0 for s in ended]
    if not reads or not max(reads):
        return a
    suggested = -(-max(reads) // PLANNING_ROUND) * PLANNING_ROUND
    dated = sorted(
        (
            s
            for s in ctx.sessions
            if s.get("date") and s.get("planning_reads_after") is not None
        ),
        key=lambda s: s["date"],
    )
    half = len(dated) // 2
    # Per role, so a change in which roles ran never fakes or hides a rise;
    # with no role seen in both halves there is no evidence, so no suggestion.
    compared, risen = 0, False
    for role in {db.dt.role_label(s) for s in dated}:
        old = _later_reads([s for s in dated[:half] if db.dt.role_label(s) == role])
        new = _later_reads([s for s in dated[half:] if db.dt.role_label(s) == role])
        if old is not None and new is not None:
            compared += 1
            risen = risen or new > old
    if suggested >= current or risen or not compared:
        return a
    return _suggest_with(a, current, suggested, PLANNING_CAVEAT)


def _suggest_with(a: Answer, current, suggested, caveat: str) -> Answer:
    a.caveat = caveat
    return _suggest(a, current, suggested)


@question
def architect_rounds(ctx: Context) -> Answer:
    """Whether plan session rounds are sized well, from the cost per round and
    per tick. Four knobs bound a round and none is singled out, so it only
    reports. The key and function keep the ``architect`` name, which the stored
    twins carry."""
    arch = db.architect_rows(ctx.sessions)
    a = Answer(
        "architect_rounds",
        "Whether plan session rounds are sized well",
        "spec.max_lines, spec.max_open_items, spec.max_rounds, spec.max_ticks",
        arch["sessions"],
        unit="sessions",
    )
    if a.sample < MIN_PRS or arch["per_round"] is None:
        return a
    figure = f"{sm.money(arch['per_round'])} per round"
    if arch["per_tick"] is not None:
        figure += f", {sm.money(arch['per_tick'])} per tick"
    a.figure = figure
    return a


@question
def gate_queued_threshold(ctx: Context) -> Answer:
    """Whether the queued-runs limit is set right, by the gate rules
    (``gate_tuning``: runner wait by queue depth, on
    :data:`gate_tuning.MIN_GATES` or more gates). The gate block keeps the
    facts; the suggestion is this question's alone."""
    a = Answer(
        "gate_queued_threshold",
        "Whether the queued-runs limit is set right",
        gt.QUEUED_KEY,
        len(ctx.gates),
        unit="gates",
    )
    current = _int(ctx.knobs.get(gt.QUEUED_KEY))
    if not current or len(ctx.gates) < gt.MIN_GATES:
        return a
    table = gt.rows(ctx.gates, current)
    lower = gt.lower_rule(table, current)
    if lower:
        value, (label, _, n, wait) = lower
        a.sample = n
        a.figure = f"gates that saw {value} queued waited {wait:.0f}s for a runner"
        return _suggest(a, current, value)
    raised = gt.raise_rule(ctx.gates)
    if raised:
        cost, spared, n, red = raised
        a.sample = n
        a.figure = (
            f"the fallback added {cost:.0f} min to green gates and spared"
            f" {spared:.0f} runner-min on {red} local red(s)"
        )
        return _suggest(a, current, current + 1)
    a.figure = "neither rule held"
    return a


def context_of(
    twins: list[dict], knobs: dict | None = None, gates: list[dict] | None = None
) -> Context:
    """The newest record of every session across ``twins`` (oldest first), the
    knobs of the newest twin unless given, and the window's ``gates``."""
    every = {}
    for t in twins:
        for s in t.get("sessions", []):
            every[s["session_id"]] = {**s, "date": s.get("date") or t.get("date")}
    if knobs is None:
        knobs = (twins[-1].get("knobs") if twins else None) or {}
    return Context(list(every.values()), knobs, gates or [])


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
            "caveat": a.caveat if a.suggestion else None,
        }
        for a in found
    ]
