#!/usr/bin/env python3
"""The digest's gate tuning block: what the merge gates did, and the knobs.

``session_digest.py`` calls :func:`block` with every record of
``ci_verdicts.py``'s log; the analyst prints the block whole each development session.
It reads the ``gate`` records ``ci_runs.py gate`` appends and the ``race``
records ``verify_head.py`` appends, over the trailing :data:`WINDOW_DAYS`,
and prints a list, one fact a line, no line over :data:`WIDTH` columns:

- the gates, their orders and how many fell back, and their median wall time;
- each knob's value in force, read from the runtime config as the gate does;
- the start flag's two facts, no suggestion: the minutes it saved (for each
  green gate that started together, whichever side finished first, which is
  what local first would have added) and the runner-minutes spent on runs a
  local red cancelled;
- the threshold's table, one row per queued count read below the threshold
  (gates that started together) and one row for the fallback gates: the
  gates and their median runner wait;
- the threshold's two rules, each needing :data:`MIN_GATES` gates behind it
  (:func:`lower_rule`, :func:`raise_rule`), as a suggestion line naming the
  variable, the value in force, the value suggested and the rows it rests
  on, or a line saying why there is none;
- the count of cold remote runs and the flake count (:func:`flake_count`).

Nothing here writes the shell profile, and nothing tunes itself. Standard
library only; tests in ``tests/test_gate_tuning.py``.
"""

from __future__ import annotations

import statistics
import textwrap
from datetime import datetime, timedelta
from typing import Mapping

import ci_verdicts

WINDOW_DAYS = 7
#: A rule needs this many gates behind it.
MIN_GATES = 5
#: A queued count whose gates waited this long for a runner is too many.
SLOW_WAIT_S = 60
WIDTH = 80

START_ENV = "DROPSET_GATE_START_TOGETHER"
QUEUED_ENV = "DROPSET_GATE_MAX_QUEUED_REMOTE_RUNS"
START_DEFAULT, QUEUED_DEFAULT = "1", "12"


def in_force(env: Mapping[str, str]) -> tuple[str | None, int | None]:
    """The start flag and the threshold as the gate reads them; a value
    the gate would refuse is ``None``."""
    flag = env.get(START_ENV, START_DEFAULT).strip()
    raw = env.get(QUEUED_ENV, QUEUED_DEFAULT).strip()
    return (flag if flag in ("0", "1") else None), (
        int(raw) if raw.isdecimal() else None
    )


def _num(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def first_finish_s(gate: dict) -> float | None:
    """The side that finished first: what the other order adds."""
    local, remote = _num(gate.get("local_s")), _num(gate.get("remote_s"))
    return None if local is None or remote is None else min(local, remote)


def flake_count(races: list[dict]) -> int:
    """Same-tree local red then local green: the tree is the content, so
    the second race ran with no change. Each red is counted once."""
    red: set[str] = set()
    count = 0
    for race in races:
        tree, state = race.get("tree"), race.get("local")
        if not isinstance(tree, str):
            continue
        if state == "red":
            red.add(tree)
        elif state == "green" and tree in red:
            red.discard(tree)
            count += 1
    return count


def rows(gates: list[dict], threshold: int) -> list[tuple[str, int, int, float]]:
    """``(label, queued, gates, median runner wait s)``: one row per queued
    count read below ``threshold`` by a gate that started together, then
    one for the fallback gates, bucketed by each record's own flag (the
    threshold may have changed during the week). A together gate at or
    above today's threshold, or one with no queued count or runner wait,
    is in no row."""
    exact: dict[int, list[float]] = {}
    over: list[float] = []
    for gate in gates:
        queued, wait = gate.get("queued"), _num(gate.get("runner_wait_s"))
        if not isinstance(queued, int) or wait is None:
            continue
        if gate.get("fallback"):
            over.append(wait)
        elif queued < threshold:
            exact.setdefault(queued, []).append(wait)
    out = [
        (f"{q} queued", q, len(w), statistics.median(w))
        for q, w in sorted(exact.items())
    ]
    if over:
        out.append(("fallback", threshold, len(over), statistics.median(over)))
    return out


def lower_rule(
    table: list[tuple[str, int, int, float]], threshold: int
) -> tuple | None:
    """The smallest count below the threshold, never 0 (which turns the
    fallback off), whose :data:`MIN_GATES` or more gates waited a median of
    :data:`SLOW_WAIT_S` or more: ``(suggested, row)``."""
    for row in table:
        _, queued, n, wait = row
        if 0 < queued < threshold and n >= MIN_GATES and wait >= SLOW_WAIT_S:
            return queued, row
    return None


def raise_rule(gates: list[dict]) -> tuple[float, float, int, int] | None:
    """The fallback cost more than it spared: ``(cost min, spared min,
    fallback gates, red locally)`` when it did, else ``None``. Cost is the
    shorter side of each green fallback gate; spared, the fallback gates a
    local red ended times the median runner-minutes of a cancelled run.
    Silent under :data:`MIN_GATES` fallback gates, or with no cancelled run
    to price a spared one by."""
    fallback = [g for g in gates if g.get("fallback")]
    cancelled = [
        c for g in gates if (c := _num(g.get("cancelled_runner_min"))) is not None
    ]
    if len(fallback) < MIN_GATES or not cancelled:
        return None
    cost = sum(
        (first_finish_s(g) or 0.0) / 60 for g in fallback if g.get("outcome") == "green"
    )
    red = sum(1 for g in fallback if g.get("outcome") == "red-local")
    spared = red * statistics.median(cancelled)
    return (cost, spared, len(fallback), red) if cost > spared else None


def _minutes(seconds: float) -> str:
    return f"{seconds / 60:.0f} min" if seconds >= 60 else f"{seconds:.0f}s"


def block(records: list[dict], now: datetime, env: Mapping[str, str]) -> list[str]:
    """The block's lines over the :data:`WINDOW_DAYS` before ``now``."""
    since = (now - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    recent = [r for r in records if str(r.get("at", "")) >= since]
    gates = [r for r in recent if r.get("tool") == ci_verdicts.GATE]
    races = [r for r in recent if r.get("tool") == ci_verdicts.RACE]
    flag, threshold = in_force(env)
    together = sum(1 for g in gates if g.get("order") == "together")
    fallback = sum(1 for g in gates if g.get("fallback"))
    walls = [w for g in gates if (w := _num(g.get("wall_s"))) is not None]
    wall = _minutes(statistics.median(walls)) if walls else "n/a"
    out = [
        f"Gates over {WINDOW_DAYS} days: {len(gates)} ({together} together,"
        f" {len(gates) - together} local first, {fallback} by fallback)",
        f"Median gate wall time, the gate's call to its verdict: {wall}",
        f"In force: {START_ENV}=" + (flag or "refused by the gate"),
        f"In force: {QUEUED_ENV}="
        + (str(threshold) if threshold is not None else "refused by the gate"),
    ]
    # Only a gate that started together saved anything: on a local-first
    # one, the shorter side is time the order added.
    green = [
        g for g in gates if g.get("outcome") == "green" and g.get("order") == "together"
    ]
    saved = [s for g in green if (s := first_finish_s(g)) is not None]
    cancelled = [
        c for g in gates if (c := _num(g.get("cancelled_runner_min"))) is not None
    ]
    out += [
        f"Start flag: {sum(saved) / 60:.0f} min saved over {len(saved)} green"
        " together gate(s), the side that finished first",
        f"Start flag: {sum(cancelled):.1f} runner-min on {len(cancelled)} run(s)"
        " a local red cancelled",
        "Slot waits the remote settled first: "
        f"{sum(1 for g in gates if g.get('slot_abandoned'))}",
    ]
    if not threshold:
        out.append(f"Threshold: {QUEUED_ENV} is 0 or refused, no queue read")
    else:
        table = rows(gates, threshold)
        out.append("Queued as the gate started: gates, median runner wait")
        out += [f"  - {label}: {n} gate(s), {wait:.0f}s" for label, _, n, wait in table]
        out += _suggestions(table, threshold, gates)
    out += [
        "Cold remote runs: "
        f"{sum(1 for g in gates if g.get('cold'))} of"
        f" {sum(1 for g in gates if 'cold' in g)} read",
        f"Flakes (same tree, local red then local green): {flake_count(races)}",
    ]
    return _fit(out)


def _suggestions(table: list, threshold: int, gates: list[dict]) -> list[str]:
    lower = lower_rule(table, threshold)
    if lower:
        value, (label, _, n, wait) = lower
        return [
            f"Suggest {QUEUED_ENV} {threshold} -> {value}, row {label}"
            f" ({n} gates): gates that saw {value} queued then waited"
            f" {wait:.0f} seconds for a runner"
        ]
    raised = raise_rule(gates)
    if raised:
        cost, spared, n, red = raised
        return [
            f"Suggest {QUEUED_ENV} {threshold} -> {threshold + 1}, row"
            f" fallback ({n} gates): the fallback added"
            f" {cost:.0f} min to green gates and spared {spared:.0f}"
            f" runner-min on {red} local red(s)"
        ]
    return [
        f"Threshold: no suggestion (neither rule held with {MIN_GATES} or more"
        " gates behind it)"
    ]


def _fit(lines: list[str]) -> list[str]:
    """Each fact a list item, wrapped to :data:`WIDTH` with a hanging
    indent; a table row is already an item."""
    out: list[str] = []
    for line in lines:
        item = line if line.startswith("  - ") else f"- {line}"
        indent = "    " if line.startswith("  - ") else "  "
        out += textwrap.wrap(item, WIDTH, subsequent_indent=indent) or [item]
    return out
