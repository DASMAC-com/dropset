#!/usr/bin/env python3
"""The auditor's reader for the node database's daily readings.

A job inside the database writes one JSON reading a day for each of two
kinds, ``statements`` and ``sizes``, to a bucket as
``<kind>/<YYYY-MM-DD>.json`` (UTC day). Every counter in them is a running
total. This tool turns the totals into a day's figures and prints a few
lines for the start-up report. It judges nothing and files nothing, and it
keeps no local file (so it adds no store to the stores manifest).

The bucket is found by the database stack's export name
(``BUCKET_EXPORT_SUFFIX``) and read through the AWS CLI under the dev
config's optional ``aws.profile``; no account or bucket is named. With no
login, no bucket or no object the tool prints one line and exits zero.

Later tasks import it: ``statement_figures``, ``table_sizes``, ``growth``,
``report`` and the readers are the surface; importing it has no side
effects. The statements' estimated dollars share out one reads-and-writes
charge a day (Aurora bills them as one), which this tool asks of the cost
tool as ``db_cost.io_charge(day)``: one dollar number, or ``None``. With no
such tool or no figure, no dollar figure prints.

Usage:
    db_readings.py            # the short summary
    db_readings.py --full     # the full tables
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib
import json
import re
import subprocess
import sys
from pathlib import Path

import dev_config

KINDS = ("statements", "sizes")
KNOWN_VERSIONS = (1,)
# The database stack's export that holds the readings bucket's name. The
# environment prefix varies, so the export is matched by this suffix.
BUCKET_EXPORT_SUFFIX = "-prod-database-readings-bucket"
# How many readings growth needs: the latest and the one seven before it.
GROWTH_SPAN = 7
# Aurora PostgreSQL standard storage (the cluster's `aurora` storage type),
# dollars per GB-month in us-east-1, read from the AWS price list (the price
# list's own unit is GB-month; the tool applies it per GiB).
AURORA_USD_PER_GB_MONTH = 0.10
AURORA_PRICE_READ_ON = "2026-12-21"
GIB = 1024**3
RAW_TABLE = "record_raw_exchange"
COUNTERS = (
    "calls",
    "total_ms",
    "rows",
    "blocks_read",
    "blocks_hit",
    "io_read_ms",
    "io_write_ms",
    "blocks_dirtied",
    "wal_bytes",
)
REPO_ROOT = Path(__file__).resolve().parents[2]
RENDER_SCRIPT = Path("infra/aws/sql/render.py")
_PARTITION = re.compile(rf"^({RAW_TABLE})_\d{{8}}$")


class ReadError(RuntimeError):
    """Nothing to read: no login, no bucket or no object. Said in one line."""


# --------------------------------------------------------------------------- #
# The bucket, through the AWS CLI.
# --------------------------------------------------------------------------- #


def aws(args: list[str]) -> str:
    cmd = ["aws", *args]
    try:
        profile = str(dev_config.get("aws.profile") or "").strip()
    except dev_config.DevConfigError as exc:
        raise ReadError(f"no readings: {exc}") from None
    if profile:
        cmd += ["--profile", profile]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadError(f"no readings: aws unavailable ({exc})") from None
    if proc.returncode != 0:
        tail = proc.stderr.strip().splitlines()[-1:] or ["no stderr"]
        raise ReadError(f"no readings: aws {args[0]} {args[1]} failed: {tail[0]}")
    return proc.stdout


def find_bucket(run=aws) -> str:
    out = run(["cloudformation", "list-exports", "--output", "json"])
    try:
        exports = json.loads(out or "{}").get("Exports", [])
    except ValueError:
        raise ReadError("no readings: list-exports output is not JSON") from None
    for export in exports:
        if str(export.get("Name", "")).endswith(BUCKET_EXPORT_SUFFIX):
            if export.get("Value"):
                return export["Value"]
    raise ReadError("no readings: the database stack exports no readings bucket")


def list_keys(bucket: str, kind: str, run=aws) -> list[str]:
    out = run(
        [
            "s3api",
            "list-objects-v2",
            "--bucket",
            bucket,
            "--prefix",
            f"{kind}/",
            "--query",
            "Contents[].Key",
            "--output",
            "json",
        ]
    )
    try:
        keys = json.loads(out or "null") or []
    except ValueError:
        raise ReadError("no readings: list-objects output is not JSON") from None
    return sorted(
        k for k in keys if re.fullmatch(rf"{kind}/\d{{4}}-\d{{2}}-\d{{2}}\.json", k)
    )


def read_key(bucket: str, key: str, run=aws) -> dict:
    out = run(["s3", "cp", f"s3://{bucket}/{key}", "-"])
    try:
        body = json.loads(out)
    except ValueError:
        raise ReadError(f"no readings: {key} is not JSON") from None
    if not isinstance(body, dict):
        raise ReadError(f"no readings: {key} is not a reading")
    return body


def load_readings(
    kind: str, count: int, run=aws, bucket: str | None = None
) -> tuple[list[dict], list[str]]:
    """The newest ``count`` readings of a kind, oldest first, and the notes
    (an unknown ``version`` is skipped with one line)."""
    bucket = bucket or find_bucket(run)
    keys = list_keys(bucket, kind, run)[-count:]
    if not keys:
        raise ReadError(f"no readings: no {kind} object in the bucket")
    readings, notes = [], []
    for key in keys:
        reading = read_key(bucket, key, run)
        if reading.get("version") not in KNOWN_VERSIONS:
            notes.append(f"skipped {key}: unknown version {reading.get('version')!r}")
            continue
        reading["_day"] = key.rsplit("/", 1)[1].removesuffix(".json")
        readings.append(reading)
    return readings, notes


# --------------------------------------------------------------------------- #
# Statements: W4, W5, W6.
# --------------------------------------------------------------------------- #


def fingerprint(text: str) -> str:
    """W4: a hash of the text, whitespace runs collapsed, ends trimmed."""
    norm = re.sub(r"\s+", " ", text).strip()
    return hashlib.sha256(norm.encode()).hexdigest()[:16]


def _by_key(reading: dict) -> dict[tuple[str, str], dict]:
    out: dict[tuple[str, str], dict] = {}
    for s in reading["statements"]:
        key = (fingerprint(s["text"]), s.get("role", ""))
        if key in out:  # one text from several Postgres ids: sum them
            for c in COUNTERS:
                out[key][c] = out[key].get(c, 0) + s.get(c, 0)
        else:
            out[key] = dict(s)
    return out


def statement_figures(today: dict, before: dict) -> dict:
    """W5: today's totals less the reading before, matched by fingerprint
    and role. Returns ``{"reset": bool, "rows": [...], "rest": {...}}``.
    Any matched statement's total that fell means the counters were reset:
    no figures at all. ``rest`` is not a reset test: a statement promoted
    into the top 200 leaves it, so its totals can fall with no reset (its
    delta is clamped at zero). A statement present in only one reading has
    no figure (new today: its totals are the day's only if it was absent
    before, which a reset or an eviction from the top 200 also looks like,
    so it is not guessed)."""
    now, prev = _by_key(today), _by_key(before)
    rows = []
    for key, cur in now.items():
        old = prev.get(key)
        if old is None:
            continue
        delta = {c: cur.get(c, 0) - old.get(c, 0) for c in COUNTERS}
        if any(v < 0 for v in delta.values()):
            return {"reset": True, "rows": [], "rest": {}}
        delta.update(text=cur["text"], role=key[1], fingerprint=key[0])
        rows.append(delta)
    rest = {
        c: max(0, today["rest"].get(c, 0) - before["rest"].get(c, 0)) for c in COUNTERS
    }
    return {"reset": False, "rows": rows, "rest": rest}


def io_charge(day: str) -> float | None:
    """The day's one reads-and-writes charge in dollars, from
    ``db_cost.io_charge(day)`` (one number, or ``None``), or ``None`` when
    that tool is absent, broken or has no figure."""
    try:
        db_cost = importlib.import_module("db_cost")
    except Exception:  # absent, or broken: either way no figure
        return None
    fn = getattr(db_cost, "io_charge", None)
    try:
        value = fn(day) if fn else None
    except Exception:  # a missing figure is not this tool's failure
        return None
    return float(value) if isinstance(value, (int, float)) else None


def add_dollars(figures: dict, charge: float | None) -> None:
    """W6: share the day's one charge out by each statement's part of all
    ``blocks_read`` and of all ``wal_bytes``, ``rest`` included, half by each
    (all by the one that has a total). An estimate."""
    for row in figures["rows"]:
        row["est_usd"] = None
    if figures["reset"] or charge is None:
        return
    blocks = (
        sum(r["blocks_read"] for r in figures["rows"]) + figures["rest"]["blocks_read"]
    )
    wal = sum(r["wal_bytes"] for r in figures["rows"]) + figures["rest"]["wal_bytes"]
    weight = (0.5 if blocks else 0.0, 0.5 if wal else 0.0)
    total = sum(weight)
    if not total:
        return
    for row in figures["rows"]:
        share = (
            (weight[0] * row["blocks_read"] / blocks if blocks else 0.0)
            + (weight[1] * row["wal_bytes"] / wal if wal else 0.0)
        ) / total
        row["est_usd"] = charge * share


# --------------------------------------------------------------------------- #
# Sizes: Z4, Z5, Z6.
# --------------------------------------------------------------------------- #


def table_sizes(reading: dict) -> dict[str, dict]:
    """Z4: ``name -> {rows, bytes}``, the raw table's day partitions summed
    under ``record_raw_exchange``."""
    out: dict[str, dict] = {}
    for t in reading["tables"]:
        m = _PARTITION.match(t["name"])
        name = m.group(1) if m else t["name"]
        slot = out.setdefault(name, {"rows": 0, "bytes": 0})
        slot["rows"] += max(0, t.get("rows_estimate", 0))  # -1: never analyzed
        slot["bytes"] += t.get("table_bytes", 0) + t.get("index_bytes", 0)
    return out


def growth(readings: list[dict]) -> dict[str, dict] | None:
    """Z5: per table, the latest bytes less the bytes seven readings before,
    over the days the two readings span (seven when contiguous). ``None``
    with fewer than eight readings."""
    if len(readings) < GROWTH_SPAN + 1:
        return None
    older = readings[-GROWTH_SPAN - 1]
    last, first = table_sizes(readings[-1]), table_sizes(older)
    span = (
        datetime.date.fromisoformat(readings[-1]["_day"])
        - datetime.date.fromisoformat(older["_day"])
    ).days
    span = span if span > 0 else GROWTH_SPAN
    return {
        name: {
            "bytes_a_day": (cur["bytes"] - first.get(name, {"bytes": 0})["bytes"])
            / span,
            "rows_a_day": (cur["rows"] - first.get(name, {"rows": 0})["rows"]) / span,
        }
        for name, cur in last.items()
    }


def projected_month_cost(total_bytes: int, bytes_a_day: float) -> float:
    """Z6: the bytes expected thirty days on, at the per-GiB-month price."""
    return (total_bytes + 30 * bytes_a_day) / GIB * AURORA_USD_PER_GB_MONTH


# --------------------------------------------------------------------------- #
# The deployed SQL: T12.
# --------------------------------------------------------------------------- #


def sql_behind(reading: dict, root: Path = REPO_ROOT) -> str | None:
    script = root / RENDER_SCRIPT
    if not script.is_file():
        return None
    try:
        proc = subprocess.run(
            [sys.executable, str(script), "hash"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    repo = proc.stdout.strip()
    if proc.returncode != 0 or not repo or repo == reading.get("sql_hash"):
        return None
    return (
        f"deployed SQL is behind main (reading {reading.get('sql_hash')}, repo {repo})"
    )


# --------------------------------------------------------------------------- #
# The report: Z7, W7, Z8.
# --------------------------------------------------------------------------- #


def human(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n:.0f} B"
        n /= 1024
    return f"{n:.1f} TiB"


def report(
    statements: list[dict], sizes: list[dict], notes=(), full=False, charge=None
):
    lines = list(notes)
    if sizes:
        latest = sizes[-1]
        tables = table_sizes(latest)
        grown = growth(sizes)
        lines.append(f"database {human(latest['database_bytes'])} ({latest['_day']})")
        top = sorted(tables.items(), key=lambda kv: -kv[1]["bytes"])
        shown = top if full else top[:3]
        lines.append(
            "largest tables: " + ", ".join(f"{n} {human(v['bytes'])}" for n, v in shown)
        )
        if grown is None:
            lines.append("growth a day: not enough readings")
        else:
            total = sum(g["bytes_a_day"] for g in grown.values())
            lines.append(f"growth a day: {human(total)}")
            if full:
                for n, g in sorted(grown.items(), key=lambda kv: -kv[1]["bytes_a_day"]):
                    lines.append(f"  {n}: {human(g['bytes_a_day'])} a day")
            cost = projected_month_cost(latest["database_bytes"], total)
            lines.append(
                f"storage in 30 days: ~${cost:.2f} a month "
                f"(${AURORA_USD_PER_GB_MONTH}/GiB, price {AURORA_PRICE_READ_ON})"
            )
        behind = sql_behind(latest)
        if behind:
            lines.append(behind)
    if len(statements) >= 2:
        figures = statement_figures(statements[-1], statements[-2])
        add_dollars(figures, charge)
        day = statements[-1]["_day"]
        gap = (
            datetime.date.fromisoformat(day)
            - datetime.date.fromisoformat(statements[-2]["_day"])
        ).days
        if gap != 1:
            lines.append(
                f"statements {day}: the reading before is {gap} days back, "
                "no figure for one day"
            )
        elif figures["reset"]:
            lines.append(
                f"statements {day}: counters were reset, no figure for the day"
            )
        elif not figures["rows"]:
            lines.append(f"statements {day}: no statement in both readings")
        else:
            rows = figures["rows"]
            n = len(rows) if full else 5
            by_time = sorted(rows, key=lambda r: -r["total_ms"])[:n]
            lines.append(f"costliest statements {day}, by time:")
            lines += [
                f"  {r['total_ms']:.0f} ms  {r['calls']} calls  {_clip(r['text'])}"
                for r in by_time
            ]
            if any(r["est_usd"] is not None for r in rows):
                by_usd = sorted(rows, key=lambda r: -(r["est_usd"] or 0))[:n]
                lines.append(
                    f"costliest statements {day}, by estimated dollars (an estimate):"
                )
                lines += [f"  ~${r['est_usd']:.4f}  {_clip(r['text'])}" for r in by_usd]
            else:
                lines.append("no dollar figure for statements (no db_cost figure)")
    elif statements:
        lines.append("statements: one reading, no day's figures yet")
    lines += measured_block(sizes)
    return lines


def _clip(text: str, width: int = 90) -> str:
    one = re.sub(r"\s+", " ", text).strip()
    return one if len(one) <= width else one[: width - 1] + "…"


def measured_block(sizes: list[dict]) -> list[str]:
    """Z8: once eight readings exist, the figures that replace the estimate
    in the storage design. Printed for the auditor to send the curator; the
    tool writes on no issue."""
    grown = growth(sizes) if sizes else None
    if grown is None:
        return []
    tables = table_sizes(sizes[-1])
    raw = grown.get(RAW_TABLE, {"rows_a_day": 0, "bytes_a_day": 0})
    lines = [
        "measured figures for the storage design",
        f"  {RAW_TABLE}: {raw['rows_a_day']:.0f} messages a day, {human(raw['bytes_a_day'])} a day",
        "  kept tables: "
        + ", ".join(
            f"{n} {human(v['bytes'])}"
            for n, v in sorted(tables.items())
            if n != RAW_TABLE
        ),
    ]
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--full", action="store_true", help="full tables, not the short summary"
    )
    args = parser.parse_args(argv)
    try:
        bucket = find_bucket()
    except ReadError as exc:
        print(exc)
        return 0
    notes: list[str] = []
    loaded: dict[str, list[dict]] = {}
    for kind, count in (("statements", 2), ("sizes", GROWTH_SPAN + 1)):
        try:
            loaded[kind], more = load_readings(kind, count, bucket=bucket)
            notes += more
        except ReadError as exc:  # one kind missing keeps the other's lines
            loaded[kind] = []
            notes.append(str(exc))
    statements, sizes = loaded["statements"], loaded["sizes"]
    if not statements and not sizes:
        print(notes[0] if notes else "no readings")
        return 0
    day = (statements or sizes)[-1]["_day"]  # the dollars are the statements'
    try:
        lines = report(statements, sizes, notes, args.full, io_charge(day))
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        print(f"no readings: a reading is malformed ({type(exc).__name__}: {exc})")
        return 0
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
