#!/usr/bin/env python3
"""The true-up record: one row per settled UTC day of metered against billed.

The daily startup pass already reconciles the metered Bedrock total with Cost
Explorer (``fleet_cost.py reconcile``) and holds each configured rate to the
bill (``fleet_cost.py rates``), but each result was one line in that day's
report. This module remembers them, so the digest header can say whether the
rates have kept matching the bill and the close block can say when a rate
last did.

The record is ``<base>/.claude/session-metrics/true-up.jsonl`` (git-ignored,
beside the daily digests), one JSON object per line:

``day``, ``metered``, ``billed``, ``drift``, ``flagged``
    The reconcile figures: metered dollars, the matched billed dollars, the
    drift after the classifier allowance, and whether it flagged.
``models``
    Per billed model id: ``verdict`` (:data:`REPRODUCED`, :data:`MISSED`,
    :data:`UNJUDGED` when an unrecognized usage type billed, or
    :data:`UNRATED` when the model has no configured rate) and ``rates``,
    the four per-million rates the bill implies.

A day already in the file is replaced, never duplicated (:func:`upsert`).
Only the startup pass writes, and only its own default settled day: an older
day meters low once its transcripts are purged, so a hand-picked one would
record a false drift.

Stdlib only, importing no other tool (``session_metrics`` reads it, and
``fleet_cost`` reads ``session_metrics``). Tests live in
``tests/test_true_up.py``.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

RECORD_PATH = Path(".claude") / "session-metrics" / "true-up.jsonl"
# The order a `DROPSET_MODEL_RATES` line gives its rates, and the tier keys
# `fleet_cost.derive_rates` reports them under.
TIERS = ("input", "output", "cache_read", "cache_write_1h")
REPRODUCED = "reproduced"
MISSED = "missed"
UNJUDGED = "unjudged"
UNRATED = "unrated"
# The settled days the digest's drift line spans.
WINDOW = 7
UNCHECKED = "unchecked"


def record_path(base: Path) -> Path:
    return base / RECORD_PATH


def verdict_of(check: dict) -> str:
    """One `fleet_cost.check_rates` result as a record verdict."""
    if check.get("priced") is None:
        return UNRATED
    matches = check.get("matches")
    if matches is None:
        return UNJUDGED
    return REPRODUCED if matches else MISSED


def build_row(day: str, reconcile: dict, rates_report: dict) -> dict:
    """The row for ``day`` from its reconcile figure and its ``rates --json``
    report. A service whose model id is unknown is left out."""
    models = {}
    for entry in (rates_report.get("services") or {}).values():
        model = entry.get("model")
        if not model:
            continue
        models[model] = {
            "verdict": verdict_of(entry.get("check") or {}),
            "rates": {t: (entry.get("rates") or {}).get(t) for t in TIERS},
        }
    return {
        "day": day,
        "metered": reconcile.get("metered"),
        "billed": reconcile.get("billed_matched"),
        "drift": reconcile.get("drift"),
        "flagged": bool(reconcile.get("flagged")),
        "models": models,
    }


def read(path: Path) -> list[dict] | None:
    """The record's rows oldest day first, or ``None`` when the file is
    absent or unreadable. A line that is not a row with an ISO ``day`` is
    skipped, so a damaged file never fails a close block or a digest."""
    try:
        text = path.read_text("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    rows = {}
    for line in text.splitlines():
        try:
            row = json.loads(line)
            day = datetime.date.fromisoformat(row["day"]).isoformat()
        except (ValueError, TypeError, KeyError):
            continue
        if day == row["day"] and isinstance(row.get("models", {}), dict):
            rows[day] = row
    return [rows[d] for d in sorted(rows)]


def upsert(path: Path, row: dict) -> None:
    """Write ``row``, replacing any row for its day; atomic, so a pass
    interrupted mid-write leaves the old record."""
    rows = {r["day"]: r for r in read(path) or []}
    rows[row["day"]] = row
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        "".join(json.dumps(rows[d], sort_keys=True) + "\n" for d in sorted(rows)),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _rate(value: float) -> str:
    # Rounded so float noise from cost over quantity does not print; a
    # per-million rate is quoted to at most a hundredth of a cent.
    return f"{round(value, 4):g}"


def paste_line(model: str, rates: dict) -> str | None:
    """The `DROPSET_MODEL_RATES` line the bill implies for ``model``, or
    ``None`` when a tier was not billed that day and so implies no rate."""
    values = [rates.get(t) for t in TIERS]
    if any(v is None for v in values):
        return None
    return " ".join([model, *(_rate(v) for v in values)])


def paste_lines(row: dict) -> list[str]:
    """For each model with no configured rate or one that missed: the line to
    paste, or why the day implies none."""
    out = []
    for model, entry in sorted((row.get("models") or {}).items()):
        if entry.get("verdict") not in (UNRATED, MISSED):
            continue
        why = "no configured rate" if entry["verdict"] == UNRATED else "rate missed"
        line = paste_line(model, entry.get("rates") or {})
        if line:
            out.append(f"{model} ({why}): paste `{line}`")
        else:
            missing = [t for t in TIERS if (entry.get("rates") or {}).get(t) is None]
            out.append(
                f"{model} ({why}): no line to paste, "
                f"{', '.join(missing)} not billed on {row['day']}"
            )
    return out


def standing(rows: list[dict] | None, model: str) -> str:
    """A configured model's standing in the record, judged on its newest
    reproduced-or-missed entry (an unjudged day after a miss hides nothing):
    ``missed on <day>`` when that entry missed, ``reproduced <day>`` when it
    reproduced, else ``billed on <day>, never reproduced``, else
    :data:`UNCHECKED`."""
    entries = [
        (r["day"], (r["models"][model] or {}).get("verdict"))
        for r in rows or []
        if isinstance((r.get("models") or {}).get(model), dict)
    ]
    if not entries:
        return UNCHECKED
    decisive = [(d, v) for d, v in entries if v in (REPRODUCED, MISSED)]
    if decisive:
        day, verdict = decisive[-1]
        return f"missed on {day}" if verdict == MISSED else f"reproduced {day}"
    return f"billed on {entries[-1][0]}, never reproduced"


def _pct(fraction: float | None) -> str:
    return "n/a" if fraction is None else f"{fraction * 100:+.1f}%"


def drift_summary(
    rows: list[dict] | None, through: str | None = None
) -> tuple[str, bool]:
    """The digest's drift line over the :data:`WINDOW` days ending at
    ``through`` (the latest settled day; the record's newest when ``None``),
    and whether it carries a flag: the range, any missing day named — so a
    record that stopped being written shows its gap — and a count when the
    flag has held on consecutive days."""
    if rows is None:
        return "drift over the last settled days: no record", False
    if not rows:
        return "drift over the last settled days: the record is empty", False
    end = datetime.date.fromisoformat(through or rows[-1]["day"])
    span = [(end - datetime.timedelta(days=n)).isoformat() for n in range(WINDOW)][::-1]
    by_day = {r["day"]: r for r in rows}
    held = [by_day[d] for d in span if d in by_day]
    drifts = [r["drift"] for r in held if isinstance(r.get("drift"), (int, float))]
    text = f"drift, {span[0][5:]} to {span[-1][5:]}: "
    if drifts:
        text += f"{_pct(min(drifts))} to {_pct(max(drifts))} over {len(drifts)} day(s)"
    else:
        text += "no drift figure"
    missing = [d[5:] for d in span if d not in by_day]
    if missing:
        text += f"; missing {', '.join(missing)}"
    streak = 0
    for day in reversed(span):
        if day in by_day and by_day[day].get("flagged"):
            streak += 1
        else:
            break
    if streak >= 2:
        text += f"; flagged {streak} consecutive days"
    return text, streak >= 2
