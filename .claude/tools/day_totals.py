#!/usr/bin/env python3
"""Print the scheduler close-out's one-line day totals.

The last thing the `schedule` close-out says, after its closing message to the
curator, is today's progress as three counts taken since local midnight::

    Today's progress: 7 PRs merged (2 Claude), 2 specs drafted (1 Claude),
    3 chores completed (0 Claude).

Each count is followed by its share of ``Claude:`` work
(``issue_title.is_claude``).

* **PRs merged** — first-parent commits on ``origin/main`` (fetched first,
  best-effort) committed since midnight whose subject ends in a squash-merge
  ``(#N)`` suffix. The git log is the merge record; Linear makes no state
  transition on merge. The share reads the titles of the issues the
  subjects' ``type(ENG-###):`` scopes name, in one batched Linear read; a
  subject with no issue number counts as not Claude, as does a scoped issue
  the read does not return (named on stderr), and a failed read prints
  ``(Claude n/a)``, never a wrong number.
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

import issue_title
import linear_api

#: A squash-merge subject: the PR number GitHub appends.
_MERGE_SUFFIX = re.compile(r"\(#\d+\)\s*\Z")

#: A merge subject's ``type(ENG-###):`` scope, issue number captured.
_SCOPE = re.compile(r"\A\s*[a-z]+\(ENG-(\d+)\)!?:", re.IGNORECASE)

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


def merged_issues(log: str, start: datetime, end: datetime) -> list[int | None]:
    """One entry per merge subject in ``git log --format=%ct%x09%s`` output
    inside the window: the issue number its ``type(ENG-###):`` scope names,
    or ``None``. The epoch column is re-checked because ``--since`` alone
    leaves the window's upper bound open."""
    found: list[int | None] = []
    for line in log.splitlines():
        stamp, _, subject = line.partition("\t")
        if not stamp.strip().isdigit() or not _MERGE_SUFFIX.search(subject):
            continue
        when = datetime.fromtimestamp(int(stamp), tz=start.tzinfo)
        if start <= when < end:
            scope = _SCOPE.match(subject)
            found.append(int(scope.group(1)) if scope else None)
    return found


def count_merges(log: str, start: datetime, end: datetime) -> int:
    """Merge subjects inside the window (:func:`merged_issues`)."""
    return len(merged_issues(log, start, end))


def claude_merges(numbers: list[int | None], titles: dict[int, str]) -> int:
    """The merges whose issue's title is Claude work; a subject with no issue
    number, or an issue the read did not return, counts as not Claude."""
    return sum(
        1 for n in numbers if n is not None and issue_title.is_claude(titles.get(n))
    )


def fetch_titles(api_key: str, team_id: str, numbers: list[int]) -> dict[int, str]:
    """The titles of the team's issues ``numbers`` (``issue_title``'s read)."""
    return issue_title.fetch_titles(api_key, team_id, numbers, error=DayTotalsError)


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


def count_issues(
    issues: list[dict], start: datetime, end: datetime
) -> dict[str, tuple[int, int]]:
    """Per token verb, ``(all, claude)``: the issues with a history entry
    inside the window moving them into one of that verb's target states, and
    how many of them are Claude work."""
    counts = {verb: [0, 0] for verb in TARGETS}
    for issue in issues:
        title = issue.get("title") or ""
        match = _TOKEN.match(title)
        if match is None:
            continue
        verb = match.group(1).lower()
        for node in (issue.get("history") or {}).get("nodes") or []:
            when = parse_time((node or {}).get("createdAt"))
            state = ((node or {}).get("toState") or {}).get("name")
            if when is not None and start <= when < end and state in TARGETS[verb]:
                counts[verb][0] += 1
                counts[verb][1] += issue_title.is_claude(title)
                break
    return {verb: (total, claude) for verb, (total, claude) in counts.items()}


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


#: A count and its Claude share: ``None`` for a count not taken, a share of
#: ``None`` for one whose titles could not be read.
Count = tuple[int, int | None] | None


def render(merged: Count, specs: Count, chores: Count) -> str:
    """The one line, each count followed by its Claude share: a count not
    taken shown as ``?``, a share not taken as ``(Claude n/a)``."""

    def show(value: Count, noun: str, verb: str) -> str:
        if value is None:
            return f"? {noun}s {verb}"
        total, claude = value
        share = "Claude n/a" if claude is None else f"{claude} Claude"
        return f"{total} {noun}{'' if total == 1 else 's'} {verb} ({share})"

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


def _read_titles(numbers: list[int]) -> dict[int, str]:
    api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=DayTotalsError)
    team = linear_api.team_id(error=DayTotalsError)
    return fetch_titles(api_key, team, numbers)


def run(
    argv: list[str], *, log_reader=git_log, issue_reader=None, title_reader=None
) -> int:
    args = _parse_args(argv)
    start, end = day_window(args.date)
    unknown = False

    merged = None
    try:
        numbers = merged_issues(log_reader(start, fetch=not args.no_fetch), start, end)
        merged = (len(numbers), None)
        wanted = [n for n in numbers if n is not None]
        try:
            # No scoped merge: the share is 0, with no read to fail.
            titles = (title_reader or _read_titles)(wanted) if wanted else {}
            merged = (len(numbers), claude_merges(numbers, titles))
            unread = sorted({n for n in wanted if n not in titles})
            if unread:
                # A scope naming no readable issue (moved, deleted, mistyped)
                # counts as not Claude, as an unscoped subject does; said.
                print(
                    f"day-totals: {len(unread)} scoped merge issue(s) not read, "
                    f"counted as not Claude: {', '.join(map(str, unread))}",
                    file=sys.stderr,
                )
        except DayTotalsError as exc:
            # The share is unknown, never a wrong number; the count stands.
            print(
                f"day-totals: merged PRs' Claude share unknown — {exc}", file=sys.stderr
            )
    except DayTotalsError as exc:
        print(f"day-totals: PRs merged unknown — {exc}", file=sys.stderr)
        unknown = True

    specs = None
    chores = None
    try:
        if issue_reader is None:
            api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=DayTotalsError)
            project_id = linear_api.project_id(error=DayTotalsError)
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
