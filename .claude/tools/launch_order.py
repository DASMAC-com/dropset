"""The scheduler's launch order, read fresh off the Next view.

``board_batch.py launch`` calls this at every session close and every freed
slot. The scheduler launches from its output, never from a remembered list of
held rows: a closed blocker frees a row with no message, so only a fresh read
sees it. The module holds no state between calls.

The order: an operator-named row first, then the unblocked Urgent ``Claude:``
rows oldest first (``board_batch.dispatch_order``), then the rest by number. A
row that cannot launch is left out with a one-line reason: an ``[Operator]``
item, a parked row, a blocked row, or one whose session is already live
(passed in by number). A chore launches like any row.
"""

from __future__ import annotations

import issue_title

#: The default cap on rows printed; ``--all`` prints the whole order.
DEFAULT_LIMIT = 5


def _number(issue: dict) -> int:
    return int(issue.get("number") or 0)


def left_out_reason(issue: dict, live: set[int], blockers: list[str]) -> str | None:
    """Why ``issue`` cannot launch, or ``None`` when it can."""
    brackets = issue_title.parse(issue.get("title") or "").brackets
    if issue_title.OPERATOR_MARK in brackets:
        return "operator item, hand-executed"
    parked = (issue.get("projectMilestone") or {}).get("name")
    if parked:
        return f"parked ({parked})"
    if _number(issue) in live:
        return "session already live"
    if blockers:
        return f"blocked by {', '.join(blockers)}"
    return None


def plan(
    ordered: list[dict],
    blockers_of,
    *,
    live: set[int] = frozenset(),
    first: int | None = None,
) -> tuple[list[dict], list[tuple[dict, str]]]:
    """Split ``ordered`` (``dispatch_order``'s list) into ``(launch, left_out)``.

    ``first`` is an operator-named number: it leads when it can launch, and
    sits among the left-out rows with its reason when it cannot.
    """
    launch: list[dict] = []
    left_out: list[tuple[dict, str]] = []
    for issue in ordered:
        reason = left_out_reason(issue, set(live), blockers_of(issue))
        if reason:
            left_out.append((issue, reason))
        else:
            launch.append(issue)
    if first is not None:
        if not any(_number(i) == first for i in ordered):
            absent = {"number": first, "identifier": f"ENG-{first}"}
            left_out.append((absent, "named first, but not in the view"))
        launch.sort(key=lambda i: _number(i) != first)  # stable: the rest keep order
    return launch, left_out


def format_plan(
    launch: list[dict],
    left_out: list[tuple[dict, str]],
    *,
    limit: int | None = DEFAULT_LIMIT,
) -> list[str]:
    """``launch`` rows (at most ``limit``), a count line for the rest, then one
    ``left out`` line per excluded row."""
    shown = launch if limit is None else launch[:limit]
    lines = [f"{i.get('identifier', '?')} | {i.get('title', '')}" for i in shown]
    if len(shown) < len(launch):
        lines.append(f"+ {len(launch) - len(shown)} more (--all for the full order)")
    if not launch:
        lines.append("nothing to launch")
    lines.extend(
        f"left out: {i.get('identifier', '?')} - {reason}" for i, reason in left_out
    )
    return lines
