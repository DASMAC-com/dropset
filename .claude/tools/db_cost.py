#!/usr/bin/env python3
"""What the node's database costs in dollars, for the auditor's start-up report.

One Cost Explorer request a run (``aws ce get-cost-and-usage``): daily, from
the first of the month before to today, cost and usage quantity, filtered to
the relational database service and grouped by usage type and by the
``project`` cost-allocation tag. Grouping on the tag, not filtering on it,
keeps it to one request and still tells whether the tag is active for
billing: when any row carries ``project=dropset-node`` the figures are those
rows alone, and when none does the output says the figure covers every
database in the account.

Usage types are summed into four lines (capacity, bytes stored, reads and
writes, backup); a type the tool does not know is printed under its own name.
Three figures print: the latest complete day, the month to date and the month
projected at the average of its complete days. A day Cost Explorer still
marks as estimated says so. With no rows it prints ``no database charges
yet`` and nothing else; with no login (or any failed read) it prints one line
and exits zero. It keeps no local file, so it adds no store to the stores
manifest, and it names no account: the AWS profile is the dev config's
optional ``aws.profile``.

``io_charge(day)`` is the importable figure the readings reader shares out
among statements: that day's reads-and-writes dollars as one number, or
``None`` when there is no figure for the day. It is the same sum as the
reads and writes line. It makes its own one-day request, so a start-up
report run that includes the readings reader makes one more.

``month_projection()`` is the importable pair the levers tool's dollar rule
reads: the projected month and the month before, or ``None`` when either is
missing or the days sit on two bases. It makes the same one request.

Usage:
    db_cost.py            # the short summary
    db_cost.py --series   # plus the per-usage-type daily series
"""

from __future__ import annotations

import argparse
import calendar
import datetime
import json
import re
import subprocess
import sys

import dev_config

SERVICE = "Amazon Relational Database Service"
TAG_KEY = "project"
TAG_VALUE = "dropset-node"
TAG_GROUP = f"{TAG_KEY}${TAG_VALUE}"
CAPACITY, STORED, IO, BACKUP = (
    "capacity",
    "bytes stored",
    "reads and writes",
    "backup",
)
LINES = (CAPACITY, STORED, IO, BACKUP)
# The first rule that matches decides, so reads and writes (which carry
# "Storage" in their name) come before bytes stored. The region prefix
# (``USE1-``) is stripped first.
CLASSES = (
    (IO, re.compile(r"IO(Usage|Requests)|StorageIO", re.I)),
    (BACKUP, re.compile(r"Backup", re.I)),
    (CAPACITY, re.compile(r"InstanceUsage|ServerlessV2Usage|ACU", re.I)),
    (STORED, re.compile(r"Storage", re.I)),
)
# The dollar finding (U11): the projected month is more than this share and
# more than this many dollars above the month before.
FINDING_RATIO = 0.25
FINDING_DOLLARS = 10.0
_REGION = re.compile(r"^[A-Z0-9]+-(?=\S)")


class ReadError(RuntimeError):
    """Nothing to read: no login or a failed call. Said in one line."""


def aws(args: list[str]) -> str:
    cmd = ["aws", *args]
    try:
        profile = str(dev_config.get("aws.profile") or "").strip()
    except dev_config.DevConfigError as exc:
        raise ReadError(f"no database cost: {exc}") from None
    if profile:
        cmd += ["--profile", profile]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadError(f"no database cost: aws unavailable ({exc})") from None
    if proc.returncode != 0:
        tail = proc.stderr.strip().splitlines()[-1:] or ["no stderr"]
        raise ReadError(f"no database cost: aws ce failed: {tail[0]}")
    return proc.stdout


def classify(usage_type: str) -> str:
    """The line a usage type sums into, or the type itself when unknown."""
    bare = _REGION.sub("", usage_type)
    for name, pattern in CLASSES:
        if pattern.search(bare):
            return name
    return usage_type


def window(today: datetime.date) -> tuple[datetime.date, datetime.date]:
    """The first of the month before, to tomorrow (the end is exclusive, so
    today is in)."""
    first = today.replace(day=1)
    return (first - datetime.timedelta(days=1)).replace(
        day=1
    ), today + datetime.timedelta(days=1)


def fetch(start: datetime.date, end: datetime.date, run=aws) -> dict:
    """The one request, parsed: ``{"days": {date: {"estimated", "types"}},
    "covers_all": bool}``. ``types`` maps a usage type to ``[cost, quantity]``."""
    flt = {"Dimensions": {"Key": "SERVICE", "Values": [SERVICE]}}
    out = run(
        [
            "ce",
            "get-cost-and-usage",
            "--time-period",
            f"Start={start.isoformat()},End={end.isoformat()}",
            "--granularity",
            "DAILY",
            "--metrics",
            "UnblendedCost",
            "UsageQuantity",
            "--group-by",
            "Type=DIMENSION,Key=USAGE_TYPE",
            f"Type=TAG,Key={TAG_KEY}",
            "--filter",
            json.dumps(flt),
            "--output",
            "json",
        ]
    )
    try:
        reply = json.loads(out)
        if reply.get("NextPageToken"):
            raise ReadError(
                "no database cost: the reply is paged, figures would be partial"
            )
        return parse(reply)
    except ReadError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ReadError(f"no database cost: unexpected response ({exc})") from None


def parse(reply: dict) -> dict:
    periods = reply["ResultsByTime"]
    days: dict[str, dict] = {}
    tagged_days = untagged_days = 0
    for p in periods:
        # Decided per day: a tag activated mid-window is not backfilled, so
        # the earlier days keep every row rather than dropping to nothing.
        tagged = any(
            len(g["Keys"]) > 1 and g["Keys"][1] == TAG_GROUP
            for g in p.get("Groups", [])
        )
        types: dict[str, list[float]] = {}
        for g in p.get("Groups", []):
            if tagged and (len(g["Keys"]) < 2 or g["Keys"][1] != TAG_GROUP):
                continue
            slot = types.setdefault(g["Keys"][0], [0.0, 0.0])
            slot[0] += float(g["Metrics"]["UnblendedCost"]["Amount"])
            slot[1] += float(g["Metrics"]["UsageQuantity"]["Amount"])
        if types:
            tagged_days += tagged
            untagged_days += not tagged
            days[p["TimePeriod"]["Start"]] = {
                "estimated": bool(p.get("Estimated")),
                "types": types,
            }
    return {
        "days": days,
        "covers_all": untagged_days > 0,
        # Days on two bases make a month-on-month comparison meaningless.
        "mixed": tagged_days > 0 and untagged_days > 0,
    }


def lines_of(day: dict) -> dict[str, float]:
    """One day's cost summed into the four lines, an unknown type under its
    own name."""
    out: dict[str, float] = {}
    for usage_type, (cost, _qty) in day["types"].items():
        key = classify(usage_type)
        out[key] = out.get(key, 0.0) + cost
    return out


def total(day: dict) -> float:
    return sum(cost for cost, _ in day["types"].values())


def io_charge(day: str, run=aws) -> float | None:
    """The day's reads-and-writes dollars as one number, or ``None`` when
    there is no figure for the day (no login, no row, no such line)."""
    try:
        date = datetime.date.fromisoformat(day)
        data = fetch(date, date + datetime.timedelta(days=1), run)
    except (ReadError, ValueError):
        return None
    one = data["days"].get(day)
    if one is None:
        return None
    return lines_of(one).get(IO)


def month_projection(today=None, run=aws) -> dict | None:
    """The month's projected dollars beside the month before's, for the levers
    tool's U11: ``{"projected": usd, "previous": usd}``, or ``None`` when
    there is nothing sound to compare (no figure, no complete day, no month
    before, or days on two bases, as ``finding`` also declines)."""
    today = today or datetime.date.today()
    try:
        data = fetch(*window(today), run)
    except ReadError:
        return None
    f = figures(data, today)
    if data.get("mixed") or f["projected"] is None or not f["before"]:
        return None
    return {"projected": f["projected"], "previous": f["before"]}


def money(x: float) -> str:
    return f"${x:,.2f}"


def figures(data: dict, today: datetime.date) -> dict:
    """The three figures, the month before's total and the dollar finding."""
    month = today.strftime("%Y-%m")
    before = (today.replace(day=1) - datetime.timedelta(days=1)).strftime("%Y-%m")
    days = data["days"]
    complete = sorted(d for d in days if d < today.isoformat())
    in_month = [d for d in days if d.startswith(month)]
    done_in_month = [d for d in complete if d.startswith(month)]
    out: dict = {
        "latest": complete[-1] if complete else None,
        "latest_cost": total(days[complete[-1]]) if complete else None,
        "latest_estimated": bool(complete and days[complete[-1]]["estimated"]),
        "mtd": sum(total(days[d]) for d in in_month),
        "mtd_estimated": sum(1 for d in in_month if days[d]["estimated"]),
        "complete_days": len(done_in_month),
        "projected": None,
        "before": sum(total(days[d]) for d in days if d.startswith(before)),
        "mtd_lines": {},
    }
    for d in in_month:
        for key, cost in lines_of(days[d]).items():
            out["mtd_lines"][key] = out["mtd_lines"].get(key, 0.0) + cost
    if done_in_month:
        avg = sum(total(days[d]) for d in done_in_month) / len(done_in_month)
        out["projected"] = avg * calendar.monthrange(today.year, today.month)[1]
    return out


def finding(f: dict) -> str | None:
    """U11: a candidate line, never filed here."""
    proj, before = f["projected"], f["before"]
    if proj is None or not before:  # no month before: no baseline to rise from
        return None
    if proj - before > FINDING_DOLLARS and proj > before * (1 + FINDING_RATIO):
        rise = f"{(proj / before - 1):.0%}" if before else "all"
        return (
            f"candidate: database projected {money(proj)} for the month, "
            f"{rise} and {money(proj - before)} above last month's {money(before)}"
        )
    return None


def report(data: dict, today: datetime.date, series: bool = False) -> list[str]:
    if not data["days"]:
        return ["no database charges yet"]
    f = figures(data, today)
    lines = []
    if data["covers_all"]:
        lines.append(
            f"the figures cover every database in the account "
            f"(the {TAG_KEY} tag is not active for billing)"
        )
    if f["latest"]:
        mark = " (estimated)" if f["latest_estimated"] else ""
        lines.append(f"database {f['latest']}: {money(f['latest_cost'])}{mark}")
    else:
        lines.append("database: no complete day yet")
    mtd = f"month to date: {money(f['mtd'])}"
    if f["mtd_estimated"]:
        mtd += f" ({f['mtd_estimated']} estimated day(s))"
    lines.append(mtd)
    if f["projected"] is None:
        lines.append("month projected: no complete day yet")
    else:
        lines.append(
            f"month projected: {money(f['projected'])} "
            f"(average of {f['complete_days']} complete day(s))"
        )
    known = [k for k in LINES if k in f["mtd_lines"]]
    unknown = sorted(k for k in f["mtd_lines"] if k not in LINES)
    for key in (*known, *unknown):
        lines.append(f"  {key}: {money(f['mtd_lines'][key])}")
    note = None if data.get("mixed") else finding(f)
    if note:
        lines.append(note)
    if series:
        lines.append("daily series by usage type (cost, quantity):")
        for d in sorted(data["days"]):
            day = data["days"][d]
            lines.append(f"  {d}{' (estimated)' if day['estimated'] else ''}")
            for usage_type, (cost, qty) in sorted(day["types"].items()):
                lines.append(f"    {usage_type}: {money(cost)}, {qty:g}")
    return lines


def main(argv: list[str] | None = None, run=aws, today=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--series", action="store_true", help="the per-usage-type daily series too"
    )
    args = parser.parse_args(argv)
    today = today or datetime.date.today()
    start, end = window(today)
    try:
        data = fetch(start, end, run)
    except ReadError as exc:
        print(exc)
        return 0
    print("\n".join(report(data, today, args.series)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
