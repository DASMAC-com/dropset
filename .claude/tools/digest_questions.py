#!/usr/bin/env python3
# cspell:word sysconf
"""The digest's daily questions: each asks one standing cost question of the
stored digests and, when its answer differs from the knob's value in force,
turns it into a suggestion line. The digest writes nothing; the auditor shows
each suggestion as a tick.

A question is a function registered with :func:`question`, taking a
:class:`Context` and returning an :class:`Answer`, so another task adds one
without touching the printer. A question answers only from :data:`MIN_PRS`
PRs (a task session that changed lines); below that it prints its count and
"not enough data yet". Pure functions over the JSON twins
(``session_digest.to_twin``), stdlib only; tests live in
``tests/test_digest_questions.py``.

The thresholds are named constants, a taste call the digest's reader may
move: :data:`RATE_LIMIT` (forced rebases per PR against the quietest fleet
level), :data:`WAIT_SHARE`, :data:`LOCK_SHARE`, :data:`RUNNER_PER_SAVED` and
:data:`MIN_HOLDS`. Two questions may suggest different values for one knob
(the best size and the estimate drift both bear on the PR target); each prints
as its own tick and the operator picks. A question returns ``None`` (prints
nothing) when its knob is absent from the stored knobs, as in a twin written
before the key existed.
"""

from __future__ import annotations

import math
import os
import statistics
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
RATE_LIMIT = 1.5
#: Task-agent time waiting (checks, queue, lane lock) past this share of wall
#: time leaves room for one more agent.
WAIT_SHARE = 0.30
#: Lane-lock time past this share of task-agent wall time wants one more lane.
LOCK_SHARE = 0.05
#: Cancelled runner-minutes per minute saved, past which starting together loses.
RUNNER_PER_SAVED = 1.0
#: Launches held on load or memory before the limit is questioned.
MIN_HOLDS = 5
#: The gate-start load the load limit is raised to cover: this quantile.
LOAD_QUANTILE = 0.9
ROUND_TO = 50
TARGET_KEY = dt.TARGET_KEY
OPENING_KEY = "review.opening_rebase"
SLOTS_KEY = "gate.slots"
LANES_KEY = "cargo_pool.lanes"
START_KEY = "gate.start_together"
LOAD_KEY = "fleet.cpu_load_max"
RESERVE_KEY = "fleet.reserve_gb"
AGENTS_KEY = "fleet.n_agents.task"


@dataclass
class Context:
    """What a question reads: the newest record of every session over the
    rollup window, and the dev config values in force."""

    sessions: list[dict]
    knobs: dict
    #: The ``gate`` records over the gate block's window (``gate_tuning``).
    gates: list[dict] = field(default_factory=list)
    #: Each stored day's ``wait`` twin (launch holds, peak memory, lock causes).
    waits: list[dict] = field(default_factory=list)
    #: This machine's physical memory in GiB, ``None`` when unread.
    physical_gib: float | None = None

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
    #: Plain facts printed under the answer, never a suggestion.
    facts: list[str] = field(default_factory=list)

    @property
    def enough(self) -> bool:
        return self.figure is not None

    def lines(self) -> list[str]:
        head = f"- {self.text} (knob `{self.knob}`, {self.sample} {self.unit}): "
        facts = [f"  - {f}" for f in self.facts] if self.enough else []
        return [head + (self.figure or NOT_ENOUGH), *facts]

    def suggestion_line(self) -> str | None:
        s = self.suggestion
        if not s:
            return None
        line = (
            f"suggest {s['knob']}: {s['current']} -> {s['suggested']} "
            f"({s['figure']}; {s['sample']} {self.unit})"
        )
        return f"{line}. {self.caveat}" if self.caveat else line


QUESTIONS: list[Callable[[Context], Answer | None]] = []


def question(fn: Callable[[Context], Answer | None]):
    """Register a question function; the list's order is the print order. One
    that returns ``None`` prints nothing."""
    QUESTIONS.append(fn)
    return fn


def _silent(ctx: Context, key: str, nullable: bool = False) -> bool:
    """A question on ``key`` prints nothing when the stored knobs lack it (a
    twin from before the key) or, unless ``nullable``, hold no value (a
    manifest that does not know it)."""
    return key not in ctx.knobs or (not nullable and ctx.knobs[key] is None)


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


def _rate(level: dict) -> float:
    return level["n"] / level["prs"]


def _calm_levels(ctx: Context) -> tuple[dict[int, dict], dict[int, dict]]:
    """``(usable, calm)``: the live levels with :data:`MIN_PRS` PRs, and those
    whose forced rebases per PR stay within :data:`RATE_LIMIT` times the
    quietest level's. Both are empty under two usable levels."""
    usable = {
        k: v for k, v in sorted(_forced_by_live(ctx).items()) if v["prs"] >= MIN_PRS
    }
    if len(usable) < 2:
        return {}, {}
    base = _rate(usable[min(usable)])
    calm = {k: v for k, v in usable.items() if _rate(v) <= RATE_LIMIT * max(base, 1.0)}
    return usable, calm


def _minutes(seconds: float) -> str:
    return f"{seconds / 60:.0f} min"


def _task_waits(ctx: Context) -> list[dict]:
    """The PRs' ``causes_s`` records that carry a wall time."""
    return [c for p in ctx.prs if (c := p.get("causes_s")) and c.get("wall_s")]


@question
def task_agents(ctx: Context) -> Answer | None:
    """The task-agent target: the share of task-agent time spent waiting on
    checks, the merge queue and a lane lock, against the forced rebases per PR
    at each count of sessions live. Many waiting and a calm top level suggest
    one more; a level past the quietest's rate suggests the calm level."""
    if _silent(ctx, AGENTS_KEY):
        return None
    causes = _task_waits(ctx)
    a = Answer(
        "task_agents",
        "Is the task-agent target right (time waiting on checks, the merge "
        "queue and a lane lock, and forced rebases per PR by sessions live)",
        AGENTS_KEY,
        len(causes),
    )
    if len(causes) < MIN_PRS:
        return a
    wall = sum(c["wall_s"] for c in causes)
    waiting = sum(
        c.get(k) or 0
        for c in causes
        for k in ("remote_checks", "merge_queue", "lane_lock")
    )
    share = waiting / wall
    queue = [c.get("merge_queue") or 0 for c in causes]
    a.facts = [
        f"merge queue: median {_minutes(statistics.median(queue))} per PR,"
        f" longest {_minutes(max(queue))}"
    ]
    levels = _forced_by_live(ctx)
    by_level = "; ".join(
        f"live {k}: {v['prs']} PRs, {_rate(v):.1f} forced per PR"
        for k, v in sorted(levels.items())
        if v["prs"] >= MIN_PRS
    )
    a.figure = f"waiting {share:.0%} of task-agent time" + (
        f"; {by_level}" if by_level else ""
    )
    current = _int(ctx.knobs.get(AGENTS_KEY))
    usable, calm = _calm_levels(ctx)
    if current is None or not calm:
        return a
    # Lower only on evidence: a hot level at or under the target, above the
    # calm ones. A target above every level seen is no evidence.
    if any(max(calm) < k <= current and k not in calm for k in usable):
        return _suggest(a, current, max(calm))
    hot_above = any(k > current and k not in calm for k in usable)
    if share >= WAIT_SHARE and max(calm) >= current - 1 and not hot_above:
        return _suggest(a, current, current + 1)
    return a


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


def _cycle_turns(ctx: Context, role: str, text: str) -> Answer | None:
    """The same point in turns, suggested against the role's turn key, which is
    unset until an operator ticks a first value."""
    key = dc.TURN_KEYS[role]
    if _silent(ctx, key, nullable=True):
        return None
    mine = dc.sessions_of(role, ctx.sessions)
    a = Answer(f"cycle_turns_{role}", text, key, len(mine), unit="sessions")
    if len(mine) < dc.MIN_SESSIONS:
        return a
    point = dc.figures(mine)["turn_point"]
    if point is None:
        return a
    a.figure = f"{point:,} turns"
    current = _int(ctx.knobs[key])
    return _suggest(a, "unset" if current is None else current, point)


@question
def scheduler_cycle_point(ctx: Context) -> Answer:
    return _cycle_point(ctx, "schedule", "Where the scheduler's cycle costs least")


@question
def scheduler_cycle_turns(ctx: Context) -> Answer | None:
    return _cycle_turns(ctx, "schedule", "The scheduler's lowest-cost turn limit")


@question
def curator_cycle_point(ctx: Context) -> Answer:
    return _cycle_point(ctx, "curate", "Where the curator's cycle costs least")


@question
def curator_cycle_turns(ctx: Context) -> Answer | None:
    return _cycle_turns(ctx, "curate", "The curator's lowest-cost turn limit")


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


def _values(records: list[dict], key: str) -> list[float]:
    return [v for r in records if (v := gt._num(r.get(key))) is not None]


@question
def gate_slots(ctx: Context) -> Answer | None:
    """Seconds the gates waited for a slot against the cores a local run used
    and the machine has; one more slot when the waits are slow and the
    median run's peak cores times the new count fit the machine."""
    if _silent(ctx, SLOTS_KEY):
        return None
    waits = _values(ctx.gates, "slot_wait_s")
    a = Answer(
        "gate_slots",
        "Whether the gate's slots are set right",
        SLOTS_KEY,
        len(waits),
        unit="gates",
    )
    current = _int(ctx.knobs[SLOTS_KEY])
    if current is None or len(waits) < gt.MIN_GATES:
        return a
    wait = statistics.median(waits)
    mean, peak = _values(ctx.gates, "mean_cores"), _values(ctx.gates, "peak_cores")
    cores = _values(ctx.gates, "cores")
    figure = f"gates waited a median {wait:.0f}s for a slot"
    if mean and peak and cores:
        figure += (
            f"; a local run used {statistics.median(mean):.1f} cores (peak"
            f" {statistics.median(peak):.1f}) of the machine's {max(cores):.0f}"
        )
    a.figure = figure
    if wait >= gt.SLOW_WAIT_S and peak and cores:
        if statistics.median(peak) * (current + 1) <= max(cores):
            return _suggest(a, current, current + 1)
    return a


@question
def cargo_pool_lanes(ctx: Context) -> Answer | None:
    """The time task agents waited on a lane lock, as a share of their wall
    time; one more lane when it passes :data:`LOCK_SHARE`."""
    if _silent(ctx, LANES_KEY):
        return None
    causes = _task_waits(ctx)
    a = Answer(
        "cargo_pool_lanes",
        "Are there enough build lanes (time waiting on a lane lock)",
        LANES_KEY,
        len(causes),
    )
    if len(causes) < MIN_PRS:
        return a
    lock = [c.get("lane_lock") or 0 for c in causes]
    share = sum(lock) / sum(c["wall_s"] for c in causes)
    a.figure = (
        f"{_minutes(statistics.median(lock))} per PR waiting on a lane lock"
        f" ({share:.0%} of task-agent time)"
    )
    by_command: dict[str, float] = defaultdict(float)
    for w in ctx.waits:
        for c in w.get("causes") or []:
            if c.get("dimension") == "lock" and c.get("cause"):
                by_command[c["cause"]] += c.get("seconds") or 0
    if by_command:
        a.facts.append(
            "lock wait by build command: "
            + ", ".join(
                f"{k} {_minutes(v)}"
                for k, v in sorted(by_command.items(), key=lambda kv: -kv[1])
            )
        )
    current = _int(ctx.knobs[LANES_KEY])
    if current is not None and share >= LOCK_SHARE:
        return _suggest(a, current, current + 1)
    return a


@question
def gate_start_together(ctx: Context) -> Answer | None:
    """The minutes saved by starting local and remote together against the
    runner minutes a local red cancelled; off when the cancelled runner
    minutes pass :data:`RUNNER_PER_SAVED` times the minutes saved."""
    if _silent(ctx, START_KEY):
        return None
    together = [g for g in ctx.gates if g.get("order") == "together"]
    a = Answer(
        "gate_start_together",
        "Does starting local and remote together pay",
        START_KEY,
        len(together),
        unit="gates",
    )
    if len(together) < gt.MIN_GATES:
        return a
    saved = sum(
        s / 60
        for g in together
        if g.get("outcome") == "green" and (s := gt.first_finish_s(g)) is not None
    )
    cancelled = _values(together, "cancelled_runner_min")
    spent = sum(cancelled)
    a.figure = (
        f"{saved:.0f} min saved on green gates, {spent:.1f} runner-min spent on"
        f" {len(cancelled)} run(s) a local red cancelled"
    )
    if ctx.knobs[START_KEY] and spent > RUNNER_PER_SAVED * saved:
        return _suggest(a, "on", "off")
    return a


@question
def fleet_cpu_load_max(ctx: Context) -> Answer | None:
    """Launches held on load against the load at the starts of green gates;
    the limit moves up to that load's :data:`LOAD_QUANTILE` (never past the
    machine's cores) when launches were held below it."""
    if _silent(ctx, LOAD_KEY):
        return None
    holds = sum(w.get("load_holds") or 0 for w in ctx.waits)
    green = [g for g in ctx.gates if g.get("outcome") == "green"]
    loads = sorted(_values(green, "load1"))
    a = Answer(
        "fleet_cpu_load_max",
        "Is the load limit too low (launches held on load, load at gate starts)",
        LOAD_KEY,
        holds,
        unit="launches held",
    )
    current = gt._num(ctx.knobs[LOAD_KEY])
    if holds < MIN_HOLDS or len(loads) < gt.MIN_GATES:
        return a
    top = loads[min(len(loads) - 1, int(LOAD_QUANTILE * len(loads)))]
    a.figure = (
        f"{holds} launches held on load; {len(loads)} green gates started at a"
        f" median load {statistics.median(loads):.1f}, {LOAD_QUANTILE:.0%} at or"
        f" under {top:.1f}"
    )
    cores = _values(ctx.gates, "cores")
    target = math.ceil(min(top, max(cores)) if cores else top)
    if current is not None and target > current:
        return _suggest(a, f"{current:g}", target)
    return a


@question
def fleet_reserve_gb(ctx: Context) -> Answer | None:
    """Launches held on memory against the peak memory in use; the reserve
    drops to what leaves that peak admitted (swap is not read)."""
    if _silent(ctx, RESERVE_KEY, nullable=True):
        return None
    holds = sum(w.get("memory_refusals") or 0 for w in ctx.waits)
    peaks = _values(ctx.waits, "peak_in_use_gib")
    a = Answer(
        "fleet_reserve_gb",
        "Is the memory reserve too high (launches held on memory, peak in use)",
        RESERVE_KEY,
        holds,
        unit="launches held",
    )
    if holds < MIN_HOLDS or not peaks:
        return a
    peak, physical = max(peaks), ctx.physical_gib
    a.figure = f"{holds} launches held on memory; peak {peak:.1f} GiB in use" + (
        f" of {physical:.0f}" if physical else ""
    )
    configured = gt._num(ctx.knobs[RESERVE_KEY])
    if configured is None and physical:
        configured = physical / 8
    if physical and configured is not None:
        needed = max(1, math.ceil(physical - peak))
        if needed < configured:
            unset = gt._num(ctx.knobs[RESERVE_KEY]) is None
            return _suggest(a, "unset" if unset else f"{configured:g}", needed)
    return a


def physical_gib() -> float | None:
    """This machine's physical memory in GiB; ``None`` where it is unread."""
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1024**3
    except (ValueError, OSError, AttributeError):
        return None


def context_of(
    twins: list[dict],
    knobs: dict | None = None,
    gates: list[dict] | None = None,
    physical: float | None = None,
) -> Context:
    """The newest record of every session across ``twins`` (oldest first), the
    knobs of the newest twin unless given, the window's ``gates`` and each
    stored day's ``wait`` twin."""
    every = {}
    for t in twins:
        for s in t.get("sessions", []):
            every[s["session_id"]] = {**s, "date": s.get("date") or t.get("date")}
    if knobs is None:
        knobs = (twins[-1].get("knobs") if twins else None) or {}
    waits = [w for t in twins if isinstance(w := t.get("wait"), dict)]
    return Context(list(every.values()), knobs, gates or [], waits, physical)


def answers(ctx: Context) -> list[Answer]:
    return [a for q in QUESTIONS if (a := q(ctx)) is not None]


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
            "facts": a.facts,
        }
        for a in found
    ]
