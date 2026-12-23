#!/usr/bin/env python3
# cspell:word cands
"""The auditor's database levers: fixed rules over the daily readings.

``db_readings.py`` turns the node database's daily readings into figures;
this tool applies the rules of the telemetry design (the Design spec
section of the node-telemetry architect issue, sections 7.3, 7.4 and 9) and
prints the candidates ranked by expected improvement, ten at most, the rest
counted. It judges which are worth a task only as far as the rules go: the
auditor judges the printed candidates in its fold and files those worth it.

Each run judges the last ``WINDOW`` readings and keeps no local state. A
candidate is **reported always and fileable only** when it needs fixing or
its fix has an improvement that can be stated (``R7``): under
``FLOOR_SECONDS`` of database time a day *and* under ``FLOOR_USD`` a month
is reported, never filed. ``R6`` (a missing reading) is for the operator and
exempt. Only statements run by the roles in ``JUDGED_ROLES`` are judged.

The reading shapes this tool needs beyond ``db_readings``: the ``sizes``
reading's ``indexes`` list, each ``{name, table, bytes, scans}``, which the
telemetry job writes with no key flag. An index backing a key or a
uniqueness rule, which ``R4`` exempts, is therefore read from its name:
Postgres names a primary key ``<table>_pkey`` and an unnamed unique
constraint ``<table>_<columns>_key``. A named constraint or a standalone
unique index keeps its own name and is not recognized, so ``R4`` may
report one; the manifest tables that hold them fall under ``FLOOR_USD``,
and a bigger one would want the writer to flag it. A truthy ``backs_key`` (or ``unique`` /
``primary``) on a reading is honored too. The month's projection (``U11``)
is asked of the cost tool as ``db_cost.month_projection()`` ->
``{"projected": usd, "previous": usd}`` or ``None`` (no complete day yet, or
no cost figure); a cost tool that fails leaves the rule unmeasured, and says
so.

A candidate's fingerprint is ``node-db:<rule>-<8 hex of a hash of its
subject>``. ``--probe`` checks each fileable fingerprint against the board
through ``trim_levers.probe_many`` (the trim levers' probe, unchanged) and
prints one verdict: ``FILE``, ``OPEN`` (an open issue carries it),
``CANCELED`` (never again) or ``WAIT`` (Done less than ``DONE_WAIT_DAYS``
ago), at most ``MAX_FILED`` ``FILE`` a run. With ``--out-dir`` each ``FILE``
gets its issue body written there for ``linear_issue.py create``.

Usage:
    db_levers.py                         # ranked summary
    db_levers.py --all                   # every candidate
    db_levers.py --probe --out-dir DIR   # verdicts, bodies of what to file
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib
import sys
from pathlib import Path

import db_readings
import issue_title

WINDOW = 31
JUDGED_ROLES = ("node", "node_read")
MIN_CALLS = 100
SHOW = 10
MAX_FILED = 3
DONE_WAIT_DAYS = 14
FLOOR_SECONDS = 1.0
FLOOR_USD = 1.0
RETENTION_USD = 25.0
DOLLAR_RISE = 0.25
DOLLAR_RISE_MIN = 10.0
READER_SHARE = 0.25
RAW_READ_MS = 1000.0
TOP_N = 20
# Rule slug -> (title text, the Estimate a filed task carries in changed lines).
RULES = {
    "slower": ("A statement got slower", 60),
    "unused-index": ("An index nobody uses", 40),
    "growth": ("A table grows faster", 80),
    "missing": ("A reading is missing", 20),
    "dollars": ("The month's projected dollars rose", 80),
    "reader": ("A reader instance for the read role", 120),
    "retention": ("Finer retention for the exchange raw table", 100),
    "raw-index": ("A second index on the exchange raw table", 50),
}


def hash8(subject: str) -> str:
    return hashlib.sha256(subject.encode()).hexdigest()[:8]


def candidate(rule: str, subject: str, what: str, *, seconds=0.0, usd=0.0, **extra):
    """One candidate. ``subject`` is what its fingerprint hashes; ``what`` is
    the statement or object shown. ``seconds`` and ``usd`` are the expected
    improvement a day and a month."""
    operator = extra.pop("operator", False)
    fileable = operator or seconds >= FLOOR_SECONDS or usd >= FLOOR_USD
    return {
        "rule": rule,
        "fingerprint": f"node-db:{rule}-{hash8(subject)}",
        "what": what,
        "seconds": seconds,
        "usd": usd,
        "fileable": fileable,
        "operator": operator,
        "figures": extra.pop("figures", []),
        "note": extra.pop("note", ""),
    }


# --------------------------------------------------------------------------- #
# The daily statement figures
# --------------------------------------------------------------------------- #


def _date(day: str) -> datetime.date:
    return datetime.date.fromisoformat(day)


def daily(statements: list[dict], charge_for=db_readings.io_charge) -> list[tuple]:
    """``[(day, figures or None)]`` for each consecutive pair of readings. A
    gap in days or a counter reset has no figures for that day. The
    estimated dollars are added for the last seven days only."""
    out = []
    for prev, cur in zip(statements, statements[1:]):
        gap = (_date(cur["_day"]) - _date(prev["_day"])).days
        fig = db_readings.statement_figures(cur, prev) if gap == 1 else None
        out.append((cur["_day"], None if fig is None or fig["reset"] else fig))
    for day, fig in out[-db_readings.GROWTH_SPAN :]:
        if fig is not None:
            db_readings.add_dollars(fig, charge_for(day))
    return out


def by_statement(days: list[tuple]) -> dict:
    """``(fingerprint, role) -> {day: row}``."""
    out: dict = {}
    for day, fig in days:
        for row in (fig or {"rows": []})["rows"]:
            out.setdefault((row["fingerprint"], row["role"]), {})[day] = row
    return out


def _avg(row: dict) -> float:
    return row["total_ms"] / row["calls"] if row["calls"] else 0.0


def _row_figures(rows: dict, day_names: list[str]) -> list[str]:
    lines = []
    for day in day_names[-db_readings.GROWTH_SPAN :]:
        r = rows.get(day)
        if r is None:
            lines.append(f"{day}: no figure")
            continue
        usd = "n/a" if r.get("est_usd") is None else f"${r['est_usd']:.2f}"
        lines.append(
            f"{day}: {r['calls']} calls, avg {_avg(r):.1f} ms, "
            f"{r['total_ms'] / 1000:.1f} s, {usd}"
        )
    return lines


def _last_usd(row: dict) -> float:
    return row.get("est_usd") or 0.0


# --------------------------------------------------------------------------- #
# The rules
# --------------------------------------------------------------------------- #


def rule_slower(series: dict, names: list[str]) -> list[dict]:
    """R2."""
    out = []
    for (_fp, role), rows in series.items():
        if role not in JUDGED_ROLES:
            continue
        ok, base_avg = True, 0.0
        for back in (3, 2, 1):  # the latest last: its figures price the fix
            idx = len(names) - back
            row = rows.get(names[idx]) if idx >= 7 else None
            base = [rows.get(d) for d in names[idx - 7 : idx]] if row else []
            if (
                not row
                or row["calls"] < MIN_CALLS
                or len(base) != 7
                or not all(base)
                or not sum(b["calls"] for b in base)
            ):
                ok = False
                break
            base_avg = sum(b["total_ms"] for b in base) / sum(b["calls"] for b in base)
            if not base_avg or _avg(row) <= 2 * base_avg:
                ok = False
                break
        if not ok:
            continue
        last = rows[names[-1]]
        gain = max(0.0, _avg(last) - base_avg) * last["calls"] / 1000
        frac = 1 - base_avg / _avg(last)
        out.append(
            candidate(
                "slower",
                db_readings.fingerprint(last["text"])[:8],
                last["text"],
                seconds=gain,
                usd=_last_usd(last) * 30 * frac,
                figures=_row_figures(rows, names),
                note=f"role {role}; average over twice the seven days before, "
                "three readings running",
            )
        )
    return out


KEY_SUFFIXES = ("_pkey", "_key")


def backs_key(idx: dict) -> bool:
    """Whether an index backs a key or a uniqueness rule: a flag on the
    reading, else Postgres's own naming of the index a constraint creates."""
    flagged = any(idx.get(f) for f in ("backs_key", "unique", "primary", "is_unique"))
    return flagged or str(idx.get("name", "")).endswith(KEY_SUFFIXES)


def rule_unused_index(sizes: list[dict]) -> list[dict]:
    """R4 (and H3: the task drops the index in a node migration)."""
    if len(sizes) < WINDOW:
        return []
    window = sizes[-WINDOW:]
    first = {i["name"]: i for i in window[0].get("indexes", [])}
    out = []
    for idx in window[-1].get("indexes", []):
        old = first.get(idx["name"])
        if backs_key(idx) or old is None or idx.get("scans", 0) != old.get("scans", -1):
            continue
        usd = (
            idx.get("bytes", 0) / db_readings.GIB * db_readings.AURORA_USD_PER_GB_MONTH
        )
        out.append(
            candidate(
                "unused-index",
                idx["name"],
                f"index {idx['name']} on {idx.get('table', '?')}",
                usd=usd,
                figures=[f"{idx.get('scans', 0)} uses across {WINDOW} readings"],
                note="no use across thirty readings; backs no key or uniqueness "
                "rule. The task drops it in a node migration and names the storage "
                "design item that made it",
            )
        )
    return out


def rule_growth(sizes: list[dict]) -> list[dict]:
    """R5."""
    n = len(sizes)
    if n < 2 * db_readings.GROWTH_SPAN + 3:
        return []
    tables = [db_readings.table_sizes(r) for r in sizes]
    span = db_readings.GROWTH_SPAN
    out = []
    for name in tables[-1]:

        def b(i):
            return tables[i].get(name, {"bytes": 0})["bytes"]

        ok = True
        for back in (3, 2, 1):  # the latest last: its figures price the fix
            i = n - back
            rate, prior = (
                (b(i) - b(i - span)) / span,
                (b(i - span) - b(i - 2 * span)) / span,
            )
            if prior <= 0 or rate <= 2 * prior:
                ok = False
                break
        if not ok:
            continue
        extra = (rate - prior) * 30 / db_readings.GIB
        out.append(
            candidate(
                "growth",
                name,
                f"table {name}",
                usd=extra * db_readings.AURORA_USD_PER_GB_MONTH,
                figures=[
                    f"{db_readings.human(rate)} a day against {db_readings.human(prior)} the week before"
                ],
                note="bytes grown a day over twice the week before, three readings running",
            )
        )
    return out


def rule_missing(sizes: list[dict], statements: list[dict], today) -> list[dict]:
    """R6: for the operator, since a deploy is the usual cause."""
    out = []
    for kind, readings in (("statements", statements), ("sizes", sizes)):
        late = (today - _date(readings[-1]["_day"])).days
        if late >= 2:
            out.append(
                candidate(
                    "missing",
                    kind,
                    f"the {kind} reading",
                    operator=True,
                    figures=[f"latest object {readings[-1]['_day']}, {late} days ago"],
                    note="no object for two days; the usual cause is a deploy",
                )
            )
    return out


def rule_dollars(projection) -> list[dict]:
    """U11. ``projection`` is ``{"projected", "previous"}`` or ``None``."""
    if not projection:
        return []
    now, before = projection["projected"], projection["previous"]
    rise = now - before
    if rise > DOLLAR_RISE_MIN and (before <= 0 or rise / before > DOLLAR_RISE):
        return [
            candidate(
                "dollars",
                "month",
                "the database's projected month",
                usd=rise,
                figures=[
                    f"projected ${now:.2f} against ${before:.2f} the month before"
                ],
                note="more than 25% and ten dollars above the month before",
            )
        ]
    return []


def rule_reader(days: list[tuple]) -> list[dict]:
    """H1: node_read takes over a quarter of node's database time, seven
    readings running."""
    recent = days[-db_readings.GROWTH_SPAN :]
    if len(recent) < db_readings.GROWTH_SPAN or any(f is None for _, f in recent):
        return []
    lines, last_read = [], 0.0
    for day, fig in recent:
        t = {"node": 0.0, "node_read": 0.0}
        usd = 0.0
        for r in fig["rows"]:
            if r["role"] in t:
                t[r["role"]] += r["total_ms"]
                usd += r["est_usd"] or 0.0 if r["role"] == "node_read" else 0.0
        if not t["node"] or t["node_read"] <= READER_SHARE * t["node"]:
            return []
        lines.append(
            f"{day}: node_read {t['node_read'] / 1000:.1f} s, node {t['node'] / 1000:.1f} s"
        )
        last_read, last_usd = t["node_read"], usd
    return [
        candidate(
            "reader",
            "node_read",
            "the node_read role's statements",
            seconds=last_read / 1000,
            usd=last_usd * 30,
            figures=lines,
            note="over a quarter of node's database time, seven readings running. "
            "The task proposes an Aurora reader instance with these figures",
        )
    ]


def rule_retention(sizes: list[dict]) -> list[dict]:
    """H2: the raw week costs over $25 a month by the storage projection."""
    latest = db_readings.table_sizes(sizes[-1]).get(db_readings.RAW_TABLE)
    if not latest:
        return []
    rate = (
        (db_readings.growth(sizes) or {})
        .get(db_readings.RAW_TABLE, {})
        .get("bytes_a_day", 0.0)
    )
    cost = db_readings.projected_month_cost(latest["bytes"], rate)
    if cost <= RETENTION_USD:
        return []
    return [
        candidate(
            "retention",
            db_readings.RAW_TABLE,
            f"table {db_readings.RAW_TABLE}",
            usd=cost,
            figures=[
                f"{db_readings.human(latest['bytes'])}, projected ${cost:.2f} a month"
            ],
            note="the figure is the whole table's cost, the ceiling of the saving. "
            "The task measures each venue's share once and proposes windows",
        )
    ]


def rule_raw_index(series: dict, names: list[str]) -> list[dict]:
    """H4: the read of the raw table averages over a second, three readings
    running."""
    out = []
    for (_fp, role), rows in series.items():
        if role not in JUDGED_ROLES:
            continue
        last = rows.get(names[-1])
        text = (last or {}).get("text", "")
        if db_readings.RAW_TABLE not in text or not text.lstrip().lower().startswith(
            "select"
        ):
            continue
        recent = [rows.get(d) for d in names[-3:]]
        if len(recent) < 3 or not all(r and r["calls"] for r in recent):
            continue
        if not all(_avg(r) > RAW_READ_MS for r in recent):
            continue
        out.append(
            candidate(
                "raw-index",
                db_readings.fingerprint(text)[:8],
                text,
                seconds=last["total_ms"] / 1000,
                usd=_last_usd(last) * 30,
                figures=_row_figures(rows, names),
                note="the read averages over one second, three readings running. "
                "The task proposes the (venue, received) index the storage design held",
            )
        )
    return out


def new_statements(series: dict, names: list[str]) -> list[str]:
    """R8: statements entering the twenty costliest by time for the first
    time, named in the report. Never a candidate."""
    if len(names) < 2:
        return []

    def top(day):
        ranked = sorted(
            (
                (rows[day]["total_ms"], key)
                for key, rows in series.items()
                if day in rows
            ),
            reverse=True,
        )
        return {key for _, key in ranked[:TOP_N]}

    before = set().union(*(top(d) for d in names[:-1]))
    return [
        f"new in the top {TOP_N}: [{key[1]}] {series[key][names[-1]]['text']}"
        for key in sorted(top(names[-1]) - before)
    ]


# --------------------------------------------------------------------------- #
# Ranking, the probe and the bodies
# --------------------------------------------------------------------------- #


def rank(cands: list[dict]) -> list[dict]:
    """Operator candidates first, then the fileable, each by improvement.
    One text run by two roles shares a fingerprint: the better one stays."""
    ordered = sorted(
        cands,
        key=lambda c: (c["operator"], c["fileable"], c["usd"], c["seconds"]),
        reverse=True,
    )
    seen: set[str] = set()
    out = []
    for c in ordered:
        if c["fingerprint"] not in seen:
            seen.add(c["fingerprint"])
            out.append(c)
    return out


def verdict(matches: list[dict], now: datetime.datetime) -> str:
    """G4: the probe's issues for one fingerprint -> ``FILE``, ``OPEN``,
    ``CANCELED`` or ``WAIT``. A Done issue lets the candidate be filed
    again only when it still stands ``DONE_WAIT_DAYS`` after Done."""
    types = [(m.get("state") or {}).get("type") for m in matches]
    if "canceled" in types:
        return "CANCELED"
    if any(t not in ("completed", "canceled") for t in types):
        return "OPEN"
    done = [m.get("completedAt") for m in matches if m.get("completedAt")]
    if matches and not done:
        return "WAIT"
    if done:
        latest = max(
            datetime.datetime.fromisoformat(d.replace("Z", "+00:00")) for d in done
        )
        if now - latest < datetime.timedelta(days=DONE_WAIT_DAYS):
            return "WAIT"
    return "FILE"


def probe_verdicts(cands: list[dict], now=None) -> dict[str, str]:
    """Fingerprint -> verdict for each fileable candidate, in rank order;
    at most ``MAX_FILED`` are ``FILE``, the rest ``LATER``."""
    import linear_api
    import trim_levers

    now = now or datetime.datetime.now(datetime.timezone.utc)
    # An operator candidate (R6) goes to the curator, never to a filing slot.
    keys = [c["fingerprint"] for c in cands if c["fileable"] and not c["operator"]]
    if not keys:
        return {}
    found = trim_levers.probe_many(
        trim_levers.env_var("DROPSET_LINEAR_API_KEY"),
        linear_api.project_id(error=trim_levers.TrimLeversError),
        keys,
    )
    out, filed = {}, 0
    for key in keys:
        v = verdict(found[key], now)
        if v == "FILE":
            filed += 1
            if filed > MAX_FILED:
                v = "LATER"
        out[key] = v
    return out


def body(c: dict) -> str:
    title, estimate = RULES[c["rule"]]
    figures = "\n".join(f"- {line}" for line in c["figures"]) or "- none"
    return (
        f"**Fingerprint**: {c['fingerprint']}\n\n"
        f"**Estimate**: ~{estimate} changed lines\n\n"
        f"## Why\n\n{title}: rule `{c['rule']}` of the database telemetry design. "
        f"{c['note']}.\n\n"
        f"Expected improvement: {c['seconds']:.1f} s of database time a day and "
        f"about ${c['usd']:.2f} a month.\n\n"
        f"## What was read\n\n```\n{c['what']}\n```\n\n"
        f"The figures read:\n\n{figures}\n"
    )


def title(c: dict) -> str:
    what = " ".join(c["what"].split())[:60]
    token = issue_title.build_token("task", "bedrock")
    return f"{token} {RULES[c['rule']][0]}: {what}"


# --------------------------------------------------------------------------- #
# The run
# --------------------------------------------------------------------------- #


def find_candidates(statements, sizes, today, projection=None, charge_for=None):
    days = daily(statements, charge_for or db_readings.io_charge)
    # Day names run across gaps; a gap breaks a run by its missing figure.
    names = [d for d, _ in days]
    series = by_statement(days)
    cands = (
        rule_slower(series, names)
        + rule_unused_index(sizes)
        + rule_growth(sizes)
        + rule_missing(sizes, statements, today)
        + rule_dollars(projection)
        + rule_reader(days)
        + rule_retention(sizes)
        + rule_raw_index(series, names)
    )
    return rank(cands), new_statements(series, names), series


def month_projection():
    try:
        mod = importlib.import_module("db_cost")
        return getattr(mod, "month_projection")()
    except Exception:  # absent or broken: U11 is not measured
        return None


def render(cands, new, shown, verdicts, projection) -> list[str]:
    lines = []
    for c in cands[:shown]:
        tag = (
            "operator"
            if c["operator"]
            else (
                verdicts.get(c["fingerprint"])
                or ("fileable" if c["fileable"] else "report only")
            )
        )
        lines.append(
            f"[{tag}] {c['fingerprint']} {c['seconds']:.1f} s/day ${c['usd']:.2f}/mo "
            f"| {' '.join(c['what'].split())[:80]}"
        )
    if len(cands) > shown:
        lines.append(f"... and {len(cands) - shown} more (--all)")
    lines += new
    if projection is None:
        lines.append("U11 not measured: no month projection from the cost tool")
    return lines or ["no candidates"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--all", action="store_true", help="every candidate")
    ap.add_argument("--probe", action="store_true", help="probe the board")
    ap.add_argument("--out-dir", help="write the bodies of the FILE candidates here")
    args = ap.parse_args(argv)
    try:
        statements, _ = db_readings.load_readings("statements", WINDOW)
        sizes, _ = db_readings.load_readings("sizes", WINDOW)
    except db_readings.ReadError as exc:
        print(exc)
        return 0
    today = datetime.datetime.now(datetime.timezone.utc).date()
    projection = month_projection()
    cands, new, _ = find_candidates(statements, sizes, today, projection)
    verdicts = {}
    if args.probe:
        try:
            verdicts = probe_verdicts(cands)
        except Exception as exc:  # Linear unreachable: report, file nothing
            print(f"probe failed, nothing to file: {exc}")
    for line in render(
        cands, new, len(cands) if args.all else SHOW, verdicts, projection
    ):
        print(line)
    if args.out_dir:
        out = Path(args.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        for c in cands:
            if verdicts.get(c["fingerprint"]) == "FILE":
                path = out / f"{c['fingerprint'].replace(':', '-')}.md"
                path.write_text(body(c))
                print(f"FILE {c['fingerprint']} {path} | {title(c)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
