#!/usr/bin/env python3
"""Print the scheduler close-out's one-line day totals.

The last thing the `schedule` close-out says, after its closing message to the
curator, is today's progress as three counts taken since local midnight::

    Today's progress: 7 PRs merged, 2 specs drafted, 3 chores completed.

* **PRs merged** — first-parent commits on ``origin/main`` (fetched first,
  best-effort) committed since midnight whose subject ends in a squash-merge
  ``(#N)`` suffix. The git log is the merge record; Linear makes no state
  transition on merge.
* **Specs drafted** — ``[Architect…]``-token issues with a history entry
  today moving them into In Review or Done; an issue counts once, however
  many such moves it made.
* **Chores completed** — ``[Chore…]``-token issues with a history entry today
  moving them into Done.

The Linear read is one paged query over the project's issues updated since
midnight whose title leads with either token. A count that cannot be taken
prints as ``?`` with its one-line reason on stderr, and the line still
prints: the totals never block the close-out.

Usage::

    python3 .claude/tools/day_totals.py [--date YYYY-MM-DD] [--no-fetch]

``--date`` takes the counts for another local day (its midnight to the next).
Its Linear counts read each issue's newest 50 history entries, so a past day
can count low when an issue moved more than that many times since.
Exit status: 0 all three counted, 1 a count is unknown, 2 usage.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import date, datetime, time, timedelta, tzinfo

import linear_api

#: A squash-merge subject: the PR number GitHub appends.
_MERGE_SUFFIX = re.compile(r"\(#\d+\)\s*\Z")

#: A title's leading launch token, verb captured, substrate optional.
_TOKEN = re.compile(r"\A\s*\[(architect|chore)(?:/[A-Za-z]+)?\]", re.IGNORECASE)

#: The states each token's issue must move into today to count.
TARGETS = {"architect": {"In Review", "Done"}, "chore": {"Done"}}

#: History is read newest-first, so today's entries come first; an issue moved
#: more than this many times today is not a case this needs to cover.
HISTORY_FIRST = 50

PAGE_SIZE = 50
MAX_PAGES = 20

_QUERY = """
query($filter: IssueFilter, $first: Int!, $after: String, $historyFirst: Int!) {
  issues(filter: $filter, first: $first, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {
      title
      history(first: $historyFirst) {
        nodes { createdAt toState { name } }
      }
    }
  }
}
"""


class DayTotalsError(Exception):
    """A count that could not be taken; its message is the one-line reason."""


def day_window(
    day: date | None, now: datetime | None = None, tz: tzinfo | None = None
) -> tuple[datetime, datetime]:
    """Local midnight of ``day`` (today when ``None``) and the next midnight,
    both timezone-aware.

    Each midnight takes the offset in force at that instant, never the
    offset of ``now``: on a daylight-saving change day the window is 23 or
    25 hours, and a past ``--date`` across a change is not an hour off.
    ``tz`` is a zone (``None`` is the system's local zone)."""
    now = now or (datetime.now(tz) if tz is not None else datetime.now().astimezone())
    today = day or now.date()

    def midnight(when: date) -> datetime:
        naive = datetime.combine(when, time(0))
        return naive.replace(tzinfo=tz) if tz is not None else naive.astimezone()

    return midnight(today), midnight(today + timedelta(days=1))


def count_merges(log: str, start: datetime, end: datetime) -> int:
    """Merge subjects in ``git log --format=%ct%x09%s`` output inside the
    window. The epoch column is re-checked because ``--since`` alone leaves
    the window's upper bound open."""
    count = 0
    for line in log.splitlines():
        stamp, _, subject = line.partition("\t")
        if not stamp.strip().isdigit() or not _MERGE_SUFFIX.search(subject):
            continue
        when = datetime.fromtimestamp(int(stamp), tz=start.tzinfo)
        if start <= when < end:
            count += 1
    return count


def git_log(start: datetime, *, fetch: bool) -> str:
    """The first-parent log of ``origin/main`` since ``start``."""
    if fetch:
        # Best-effort: an offline close-out still counts the last-fetched main.
        subprocess.run(
            ["git", "fetch", "--quiet", "origin", "main"],
            capture_output=True,
            check=False,
        )
    done = subprocess.run(
        [
            "git",
            "log",
            "--first-parent",
            f"--since={start.isoformat()}",
            "--format=%ct%x09%s",
            "origin/main",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        detail = (done.stderr.strip().splitlines() or ["git log failed"])[0]
        raise DayTotalsError(detail)
    return done.stdout


def parse_time(raw: object) -> datetime | None:
    """A Linear ``DateTime`` as an aware datetime, or ``None``."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def count_issues(issues: list[dict], start: datetime, end: datetime) -> dict[str, int]:
    """Per token verb, the issues with a history entry inside the window
    moving them into one of that verb's target states."""
    counts = {verb: 0 for verb in TARGETS}
    for issue in issues:
        match = _TOKEN.match(issue.get("title") or "")
        if match is None:
            continue
        verb = match.group(1).lower()
        for node in (issue.get("history") or {}).get("nodes") or []:
            when = parse_time((node or {}).get("createdAt"))
            state = ((node or {}).get("toState") or {}).get("name")
            if when is not None and start <= when < end and state in TARGETS[verb]:
                counts[verb] += 1
                break
    return counts


def fetch_issues(api_key: str, project_id: str, start: datetime) -> list[dict]:
    """Every project issue updated since ``start`` whose title leads with an
    architect or chore token, each with its newest history entries."""
    variables = {
        "filter": {
            "project": {"id": {"eq": project_id}},
            "updatedAt": {"gte": start.isoformat()},
            "or": [
                {"title": {"startsWithIgnoreCase": "[Architect"}},
                {"title": {"startsWithIgnoreCase": "[Chore"}},
            ],
        },
        "historyFirst": HISTORY_FIRST,
    }
    nodes: list[dict] = []
    after: str | None = None
    for _ in range(MAX_PAGES):
        data = linear_api.post(
            api_key,
            _QUERY,
            {**variables, "first": PAGE_SIZE, "after": after},
            error=DayTotalsError,
        )
        conn = data.get("issues") or {}
        nodes.extend(conn.get("nodes") or [])
        info = conn.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            return nodes
        after = info.get("endCursor")
        if not after:
            raise DayTotalsError("Linear reported another page but no cursor")
    raise DayTotalsError(f"more than {MAX_PAGES} pages of issues updated today")


def render(merged: int | None, specs: int | None, chores: int | None) -> str:
    """The one line, a count not taken shown as ``?``."""

    def show(value: int | None, noun: str, verb: str) -> str:
        if value is None:
            return f"? {noun}s {verb}"
        return f"{value} {noun}{'' if value == 1 else 's'} {verb}"

    return (
        f"Today's progress: {show(merged, 'PR', 'merged')}, "
        f"{show(specs, 'spec', 'drafted')}, {show(chores, 'chore', 'completed')}."
    )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--date",
        type=date.fromisoformat,
        help="the local day to count (YYYY-MM-DD); default today",
    )
    parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="count the last-fetched origin/main without fetching",
    )
    return parser.parse_args(argv)


def run(argv: list[str], *, log_reader=git_log, issue_reader=None) -> int:
    args = _parse_args(argv)
    start, end = day_window(args.date)
    unknown = False

    merged: int | None = None
    try:
        merged = count_merges(log_reader(start, fetch=not args.no_fetch), start, end)
    except DayTotalsError as exc:
        print(f"day-totals: PRs merged unknown — {exc}", file=sys.stderr)
        unknown = True

    specs: int | None = None
    chores: int | None = None
    try:
        if issue_reader is None:
            api_key = linear_api.env_var("LINEAR_API_KEY", error=DayTotalsError)
            project_id = linear_api.env_var("LINEAR_PROJECT_ID", error=DayTotalsError)
            issues = fetch_issues(api_key, project_id, start)
        else:
            issues = issue_reader(start)
        counts = count_issues(issues, start, end)
        specs, chores = counts["architect"], counts["chore"]
    except DayTotalsError as exc:
        print(f"day-totals: specs and chores unknown — {exc}", file=sys.stderr)
        unknown = True

    print(render(merged, specs, chores))
    return 1 if unknown else 0


def main() -> int:
    return run(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
