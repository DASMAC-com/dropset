#!/usr/bin/env python3
"""The digest's role-and-model tables and the multi-day rollup.

Pure functions over the digests' JSON twins (``session_digest.to_twin``), so a
table reads what a digest stored, never a transcript. Two day tables (every
session by role and model; forced rebases by role and model) and a rollup over
the stored ``digest-*.json`` files: PRs by changed-lines band, and the
estimate against the actual lines by role, once per kind of task (Claude,
product), each against its own planned size. The tables print figures and
suggest nothing; the stored rollup (``rollup_record``) keeps the bands and the
estimate figures under stable keys for a later reader.

A **PR** is a task session that changed lines. A **forced rebase** is a moved
rebase after the session's first gate run, and a re-enqueue counts with it. A
row under :data:`MIN_PRS` PRs prints its count and "too few", no rates.
A session whose rebase count is unknown, and a task with no estimate, join no
rate; each table prints how many it left out. Stdlib only; tests live in
``tests/test_digest_tables.py``.
"""

from __future__ import annotations

import datetime
import json
import re
import statistics
from collections import defaultdict
from pathlib import Path

import session_metrics as sm

MIN_PRS = 5
DEFAULT_ROLLUP_DAYS = 14
# The planned PR size is one key per kind of task (`sm.target_key`); a digest
# stored before the split holds only the retired single key below.
TARGET_KEY = "breakdown.pr_target_lines"
KINDS = ("claude", "product")
KIND_LABELS = {"claude": "Claude tasks", "product": "product tasks"}
# (key, lower bound, label) in order; a band runs to the next one's bound.
BANDS = (
    ("under_150", 0, "under 150"),
    ("150_299", 150, "150-299"),
    ("300_799", 300, "300-799"),
    ("800_999", 800, "800-999"),
    ("1000_plus", 1000, "1,000+"),
)
MODEL_RE = re.compile(r"opus|sonnet|haiku|fable")
TOKEN_HEADS = ("Input", "Output", "Cache wr", "Cache rd")
TOKEN_KEYS = ("input", "output", "cache_creation", "cache_read")
TOO_FEW = "too few"


def model_name(model: str | None) -> str:
    found = MODEL_RE.search(model or "")
    return found.group(0) if found else (model or "unknown")


def role_label(session: dict) -> str:
    return sm.role_name(session.get("role"), session.get("kind")) or "no verb"


def group_key(session: dict) -> tuple[str, str]:
    return role_label(session), model_name(session.get("model"))


def is_pr(session: dict) -> bool:
    return session.get("role") == "task" and bool(session.get("changed_lines"))


def forced_episodes(session: dict) -> list[dict]:
    """The forced rebases and re-enqueues of a session record."""
    return [
        e
        for e in session.get("rebase_episodes") or []
        if e.get("kind") == "re-enqueue"
        or (
            e.get("kind") == "rebase" and e.get("moved") and e.get("phase") != "opening"
        )
    ]


def _cost(session: dict) -> float:
    value = session.get("cumulative_dollars")
    if value is None:
        value = session.get("window_dollars")
    return value or 0.0


def _tokens(sessions: list[dict]) -> list[int]:
    return [sum(s.get(k) or 0 for s in sessions) for k in TOKEN_KEYS]


def _num(value: float) -> str:
    return f"{value:,.0f}"


def _share(part: float, whole: float) -> str:
    return f"{part / whole * 100:.0f}%" if whole else "-"


def table(heads: list[str], rows: list[list[str]], lead: int) -> list[str]:
    """Aligned rows under a header: the first ``lead`` columns left, the rest
    right, two spaces between, two of indent."""
    cells = [heads, *rows]
    widths = [max(len(r[i]) for r in cells if i < len(r)) for i in range(len(heads))]

    def line(row: list[str]) -> str:
        parts = [
            c.ljust(widths[i]) if i < lead else c.rjust(widths[i])
            for i, c in enumerate(row)
        ]
        return ("  " + "  ".join(parts)).rstrip()

    return [line(r) for r in cells]


def _with_tokens(heads, rows, tokens, per):
    """Append the token columns when asked; ``per`` is one list per row."""
    if not tokens:
        return heads, rows
    return heads + list(TOKEN_HEADS), [
        r + ([_num(v) for v in p] or [""] * len(TOKEN_HEADS)) for r, p in zip(rows, per)
    ]


def _left_out(label: str, count: int, why: str) -> str | None:
    return f"  Left out of the rates: {count} {label} ({why})" if count else None


UNATTRIBUTED = "unattributed"
SUBSCRIPTION_SUBSTRATES = (
    sm.SUBSTRATE_SUBSCRIPTION,
    sm.SUBSTRATE_ANTHROPIC,
    sm.RETIRED_SEAT,
)
STAR_NOTE = f"* on the Anthropic subscription, priced {sm.NOT_BILLED}"


def _starred_key(session: dict) -> tuple[str, str]:
    """The role and model of a row that splits the subscription out: a model on
    the subscription carries ``*``, a session no verb launched is
    ``unattributed`` with no model."""
    star = "*" if session.get("substrate") in SUBSCRIPTION_SUBSTRATES else ""
    if session.get("role") is None:
        # No model to carry the mark, so the role does, in a row of its own.
        return UNATTRIBUTED + star, ""
    role, _ = group_key(session)
    model = model_name(session["model"]) if session.get("model") else ""
    return role, model + star


def _sorted_keys(groups) -> list[tuple[str, str]]:
    return sorted(groups, key=lambda k: (k[0].startswith(UNATTRIBUTED), k))


def _usd(dollars: float) -> str:
    return f"${dollars:,.2f}"


def _turns(members: list[dict]) -> str:
    """The turn count, or ``-`` when no session of the row recorded one (a
    digest from before the record), never a zero that reads as a count."""
    known = [s["turns"] for s in members if s.get("turns") is not None]
    return _num(sum(known)) if known else "-"


def _window_cost(members: list[dict]) -> float:
    return sum(s.get("window_dollars") or 0.0 for s in members)


def _by_session(sessions: list[dict]) -> list[dict]:
    """One record per session, the cost and turns summed over its days and,
    for a daily role that cycled, over its cycles: records sharing a ``run``
    (else a session id) are one session. A field the first record lacks is
    taken from a later one."""
    merged: dict = {}
    for s in sessions:
        key = s.get("run") or s.get("session_id") or id(s)
        if key not in merged:
            merged[key] = s
            continue
        first = merged[key]
        turns = [r["turns"] for r in (first, s) if r.get("turns") is not None]
        merged[key] = {
            **s,
            **{k: v for k, v in first.items() if v is not None},
            "window_dollars": _window_cost([first, s]),
            "turns": sum(turns) if turns else None,
        }
    return list(merged.values())


def sessions_with_week(
    date: str, sessions: list[dict], week: list[dict], week_label: str = "7 days"
) -> list[str]:
    """The Sessions table over a day and the seven days: the subscription's
    rows starred, a ``Total`` row, ``unattributed`` only when it holds a
    session, the footnote only when a starred row prints. ``week_label``
    heads the second period, so a caller with fewer digests says so."""
    sessions = _by_session(sessions)
    day = defaultdict(list)
    for s in sessions:
        day[_starred_key(s)].append(s)
    weekly = defaultdict(list)
    for s in _by_session(week):
        weekly[_starred_key(s)].append(s)
    rows = []
    for key in _sorted_keys({*day, *weekly}):
        d, w = day.get(key, []), weekly.get(key, [])
        cost = _window_cost(d)
        rows.append(
            [
                *key,
                str(len(d)) if d else "",
                _turns(d) if d else "",
                _usd(cost) if d else "",
                _usd(cost / len(d)) if d else "",
                str(len(w)) if w else "",
                _usd(_window_cost(w)) if w else "",
            ]
        )
    total_week = _by_session(week)
    rows.append(
        [
            "Total",
            "",
            str(len(sessions)),
            _turns(sessions),
            _usd(_window_cost(sessions)),
            "",
            str(len(total_week)),
            _usd(_window_cost(total_week)),
        ]
    )
    heads = ["Role", "Model", "Sessions", "Turns", "Cost", "Per session"]
    heads += ["Sessions", "Cost"]
    body = table(heads, rows, 2)
    first, last = body[0].find("Sessions"), body[0].rfind("Sessions")
    title = "Sessions".ljust(first) + date.ljust(last - first) + week_label
    starred = any(part.endswith("*") for k in {*day, *weekly} for part in k)
    return [title, *body, *([f"  {STAR_NOTE}"] if starred else [])]


SHARE_ROLES = ("task", "plan", "chore")


def _share_cells(members: list[dict]) -> list[str]:
    """``Sessions``, ``Claude``, ``Cost``, ``Claude`` of one row and period."""
    if not members:
        return ["", "", "", ""]
    claude = [s for s in members if s.get("kind") == "claude"]
    cost = _window_cost(members)
    return [
        str(len(members)),
        _share(len(claude), len(members)),
        _usd(cost),
        _share(_window_cost(claude), cost),
    ]


def claude_share(
    date: str, sessions: list[dict], week: list[dict], week_label: str = "7 days"
) -> list[str]:
    """The Claude share table under the Sessions table: for the roles that
    have an issue (task, plan, chore), the sessions and the cost of a day
    and of the seven days, each beside the share that was Claude work (a
    recorded ``claude`` kind). A session with no recorded kind counts as not
    Claude work, and a note says how many a period holds. ``[]`` when neither
    period holds such a session."""
    day = [s for s in sessions if s.get("role") in SHARE_ROLES]
    weekly = [s for s in _by_session(week) if s.get("role") in SHARE_ROLES]
    if not day and not weekly:
        return []
    rows = []
    for role in (*SHARE_ROLES, "All roles"):
        keep = SHARE_ROLES if role == "All roles" else (role,)
        rows.append(
            [
                role,
                *_share_cells([s for s in day if s["role"] in keep]),
                *_share_cells([s for s in weekly if s["role"] in keep]),
            ]
        )
    heads = ["Role", *["Sessions", "Claude", "Cost", "Claude"] * 2]
    body = table(heads, rows, 1)
    first, last = body[0].find("Sessions"), body[0].rfind("Sessions")
    title = "Claude share".ljust(first) + date.ljust(last - first) + week_label
    out = [title, *body]
    unrecorded = [sum(1 for s in group if not s.get("kind")) for group in (day, weekly)]
    if any(unrecorded):
        out.append(
            f"  Not recorded, counted as not Claude: {unrecorded[0]} in {date},"
            f" {unrecorded[1]} in {week_label}"
        )
    return out


def day_lines(
    date: str,
    sessions: list[dict],
    tokens: bool = False,
    week: list[dict] | None = None,
    week_label: str = "7 days",
) -> list[str]:
    """The two day tables over a digest's session records; with ``week`` the
    Sessions table is the start-up block's, over a day and the seven days."""
    if week is not None:
        return sessions_with_week(date, sessions, week, week_label)
    groups = defaultdict(list)
    for s in sessions:
        groups[group_key(s)].append(s)
    rows, per = [], []
    for (role, model), members in sorted(groups.items()):
        cost = sum(s.get("window_dollars") or 0.0 for s in members)
        rows.append(
            [
                role,
                model,
                str(len(members)),
                _num(sum(s.get("turns") or 0 for s in members)),
                sm.money(cost),
                sm.money(cost / len(members)),
            ]
        )
        per.append(_tokens(members))
    heads, rows = _with_tokens(
        ["Role", "Model", "Sessions", "Turns", "Cost", "Per session"], rows, tokens, per
    )
    out = [f"Sessions, {date}", *table(heads, rows, 2), ""]

    builds = defaultdict(list)
    unknown = 0
    for s in sessions:
        if not is_pr(s):
            continue
        if s.get("rebases") is None:
            unknown += 1
        else:
            builds[group_key(s)].append(s)
    rows, per = [], []
    for (role, model), members in sorted(builds.items()):
        forced = [e for s in members for e in forced_episodes(s)]
        if len(members) < MIN_PRS:
            rows.append([role, model, str(len(members)), TOO_FEW])
            per.append([])
            continue
        turns = sum(e.get("turns") or 0 for e in forced)
        cost = sum(e.get("cost") or 0.0 for e in forced)
        count = len(forced)
        rows.append(
            [
                role,
                model,
                str(len(members)),
                str(count),
                f"{turns / count:.1f}" if count else "-",
                sm.money(cost / count) if count else "-",
                _share(cost, sum(_cost(s) for s in members)),
            ]
        )
        per.append(_tokens(members))
    heads = ["Role", "Model", "PRs", "Forced", "Turns each", "Cost each", "Share"]
    heads, rows = _with_tokens(heads, rows, tokens, per)
    out += [f"Forced rebases, {date}", *table(heads, rows, 2)]
    note = _left_out("task session(s)", unknown, "rebase count unknown")
    return out + ([note] if note else [])


# --------------------------------------------------------------------------- #
# The rollup over the stored digests.
# --------------------------------------------------------------------------- #


def _usable(twin: dict) -> bool:
    """A digest from after the role-and-model record holds sessions with a
    turn count; an older one has none and the rollup skips it."""
    return any("turns" in s for s in twin.get("sessions", []))


def has_episodes(twin: dict) -> bool:
    return any(s.get("rebase_episodes") for s in twin.get("sessions", []))


def current_role_words(sessions: list[dict]) -> None:
    """Rewrite, in place, a stored session record from before the `architect` role
    was renamed to `plan`. REMOVE-ALIAS(ENG-2989)"""
    for session in sessions:
        if session.get("role") == "architect":
            session["role"] = "plan"
        if session.get("verb") == "architect":
            session["verb"] = "plan"
        if "architect" in session:
            session["plan"] = session.pop("architect")


def read_digests(directory: Path, date: str, days: int) -> list[dict]:
    """The usable stored digests dated within ``days`` days up to, not
    including, ``date``, oldest first, from the first one that holds episodes."""
    last = datetime.date.fromisoformat(date)
    first = last - datetime.timedelta(days=days - 1)
    found = []
    for path in sorted(directory.glob("digest-*.json")):
        try:
            day = datetime.date.fromisoformat(path.stem.removeprefix("digest-"))
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        # The day itself is the caller's, from memory: a rerun's file is stale.
        if not (first <= day < last and isinstance(raw, dict)):
            continue
        sessions = raw.get("sessions")
        if not isinstance(sessions, list) or not all(
            isinstance(s, dict) and s.get("session_id") for s in sessions
        ):
            continue
        raw.setdefault("date", day.isoformat())
        current_role_words(sessions)
        if _usable(raw):
            found.append(raw)
    while found and not has_episodes(found[0]):
        found.pop(0)
    return found


def _band(lines: int) -> tuple[str, int, str]:
    return [b for b in BANDS if lines >= b[1]][-1]


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _target(twins: list[dict], default: int, kind: str) -> int:
    """The newest stored value of the kind's key; a digest stored before the
    split holds only the retired single key, read as both kinds' value."""
    for twin in reversed(twins):
        knobs = twin.get("knobs") or {}
        for key in (sm.target_key(kind), TARGET_KEY):
            try:
                return int(knobs[key])
            except (KeyError, TypeError, ValueError):
                continue
    return default


def _bands(prs: list[dict]) -> list[dict]:
    bands = []
    for key, low, label in BANDS:
        members = [p for p in prs if _band(p["changed_lines"])[0] == key]
        entry = {"key": key, "label": label, "prs": len(members), "too_few": True}
        if members:
            # Per PR and always stored; only the printed rates wait for 5 PRs.
            entry |= {
                "turns": sum(p.get("turns") or 0 for p in members) / len(members),
                "cost": sum(_cost(p) for p in members) / len(members),
                "tokens": [v / len(members) for v in _tokens(members)],
            }
        if len(members) >= MIN_PRS:
            known = [p for p in members if p.get("rebases") is not None]
            forced = [forced_episodes(p) for p in known]
            cost = sum(_cost(p) for p in members)
            entry |= {
                "too_few": False,
                "per_line": cost / sum(p["changed_lines"] for p in members),
                "rebases": (
                    sum(p["rebases"] for p in known) / len(known) if known else None
                ),
                "forced": sum(map(len, forced)) / len(known) if known else None,
                "forced_share": (
                    sum(e.get("cost") or 0.0 for f in forced for e in f)
                    / sum(_cost(p) for p in known)
                    if known and sum(_cost(p) for p in known)
                    else None
                ),
            }
        bands.append(entry)
    return bands


def _kind_record(prs: list[dict], target: int) -> dict:
    """One kind's figures: its ``bands`` and ``estimate`` against its own
    ``target``, with the PRs it left out of each rate."""
    roles = []
    estimated = [p for p in prs if p.get("estimate_lines")]
    for role in sorted({role_label(p) for p in estimated}):
        members = [p for p in estimated if role_label(p) == role]
        entry = {"role": role, "prs": len(members), "too_few": len(members) < MIN_PRS}
        if not entry["too_few"]:
            est = _median([p["estimate_lines"] for p in members])
            act = _median([p["changed_lines"] for p in members])
            entry |= {"estimated": est, "actual": act, "drift": act / est - 1}
        roles.append(entry)
    return {
        "prs": len(prs),
        "target": target,
        "bands": _bands(prs),
        "estimate": {
            "roles": roles,
            "over_target_planned_under": sum(
                1
                for p in estimated
                if p["estimate_lines"] < target < p["changed_lines"]
            ),
        },
        "left_out": {
            "rebases_unknown": sum(1 for p in prs if p.get("rebases") is None),
            "no_estimate": len(prs) - len(estimated),
        },
    }


def rollup_record(
    twins: list[dict],
    days: int = DEFAULT_ROLLUP_DAYS,
    target: int = sm.DEFAULT_PR_TARGET,
) -> dict:
    """The rollup's figures under stable keys: ``kinds``, one record per
    :data:`KINDS` entry (its ``bands``, each ``too_few`` with no rates under
    :data:`MIN_PRS` PRs, its ``estimate`` and its own ``target``). A PR whose
    session record has no kind belongs to neither and is counted in
    ``left_out.kind_unknown``."""
    every = {}  # a session spanning days keeps its newest record
    for twin in twins:
        for s in twin.get("sessions", []):
            every[s["session_id"]] = s
    prs = [s for s in every.values() if is_pr(s)]
    return {
        "days": days,
        "from": twins[0]["date"] if twins else None,
        "to": twins[-1]["date"] if twins else None,
        "digests": len(twins),
        "prs": len(prs),
        "kinds": {
            kind: _kind_record(
                [p for p in prs if p.get("kind") == kind],
                _target(twins, target, kind),
            )
            for kind in KINDS
        },
        "left_out": {"kind_unknown": sum(1 for p in prs if p.get("kind") not in KINDS)},
        "rebases_unknown_count": sum(
            s.get("rebases_unknown_count") or 0 for s in every.values()
        ),
        "enqueues_unread": sum(s.get("enqueues_unread") or 0 for s in every.values()),
    }


def _f(value: float | None, fmt: str) -> str:
    return "-" if value is None else format(value, fmt)


def _kind_lines(
    label: str, title: str, window: str, k: dict, tokens: bool
) -> list[str]:
    """One kind's two tables: PRs by changed lines, then estimate against
    actual, each with the kind's own count and "too few" rule."""
    out = [f"PRs by changed lines, {label}, {title} ({window}), {k['prs']} PRs"]
    rows, per = [], []
    for b in k["bands"]:
        if b["too_few"]:
            rows.append([b["label"], str(b["prs"]), TOO_FEW])
            per.append([])
            continue
        rows.append(
            [
                b["label"],
                str(b["prs"]),
                _num(b["turns"]),
                sm.money(b["cost"]),
                sm.money(b["per_line"]),
                _f(b["rebases"], ".1f"),
                _f(b["forced"], ".1f"),
                "-" if b["forced_share"] is None else f"{b['forced_share'] * 100:.0f}%",
            ]
        )
        per.append(b["tokens"])
    heads = [
        "Lines",
        "PRs",
        "Turns",
        "Cost",
        "Per line",
        "Rebases",
        "Forced",
        "Forced share",
    ]
    heads, rows = _with_tokens(heads, rows, tokens, per)
    out += table(heads, rows, 1)
    note = _left_out("PR(s)", k["left_out"]["rebases_unknown"], "rebase count unknown")
    out += [note] if note else []
    out += ["", f"Estimate against actual, {label}, {title}, {k['prs']} PRs"]
    rows = []
    for r in k["estimate"]["roles"]:
        if r["too_few"]:
            rows.append([r["role"], str(r["prs"]), TOO_FEW])
        else:
            rows.append(
                [
                    r["role"],
                    str(r["prs"]),
                    _num(r["estimated"]),
                    _num(r["actual"]),
                    f"{r['drift'] * 100:+.0f}%",
                ]
            )
    out += table(["Role", "PRs", "Estimated", "Actual", "Drift"], rows, 1)
    note = _left_out("PR(s)", k["left_out"]["no_estimate"], "no estimate")
    out += [note] if note else []
    out += [
        "",
        f"  Over target though planned under {k['target']:,}"
        f"   {k['estimate']['over_target_planned_under']}",
    ]
    return out


def rollup_lines(rec: dict, tokens: bool = False) -> list[str]:
    """The rollup's printed tables over :func:`rollup_record`, once per kind."""
    if not rec["digests"]:
        return ["No stored digest holds rebase episodes yet."]
    span = (
        datetime.date.fromisoformat(rec["to"])
        - datetime.date.fromisoformat(rec["from"])
    ).days + 1
    span = min(span, rec["days"])
    title = f"{span} day" if span == 1 else f"{span} days"
    window = f"{rec['from']} to {rec['to']}"
    out: list[str] = []
    for kind in KINDS:
        out += _kind_lines(
            KIND_LABELS[kind], title, window, rec["kinds"][kind], tokens
        ) + [""]
    note = _left_out("PR(s)", rec["left_out"]["kind_unknown"], "kind unknown")
    out += [note, ""] if note else []
    out += [
        f"  Rebase runs in the background, outcome unseen   {rec['rebases_unknown_count']}",
        f"  Enqueues read from the command alone, at most   {rec['enqueues_unread']}",
    ]
    return out
