#!/usr/bin/env python3
"""The fleet wind-down's listing and roll-call — behind the ``fleet down`` verb.

When the operator says the fleet is closing out, the scheduler (or the
operator) runs this. It lists every in-flight issue (state type ``started``,
the set ``fleet_resume`` reopens tomorrow), splits it with **no time
argument** — **finish** when the issue is In Review (terminal: only waits and
asks remain, its stage ``on checks``, ``queued`` or ``merged``),
**finish-on-green** when it is In Progress with a PR whose head is the trigger
commit and that only waits on its checks (:func:`waits_only_on_checks`, draft
or not), **pause** for
everything else, chores included — except a chore whose issue body ends in the
terminal brief, listed ``awaiting Done`` with no message: it waits only on the
operator's answer in its own tab. Prints the three message texts the
scheduler sends, one ``SendMessage`` per live session.

A finish or finish-on-green row whose issue has a PR is marked **TERMINAL**:
it carries its merge and its own close alone, so the scheduler's roll-call
counts only the rows not marked (``docs/conventions/fleet-winddown.md`` → "The
terminal session").

Each row carries whether the session's **tab is open** (its iTerm session name
is the tag, as ``fleet_resume.live_tags`` reads it) and, from one GraphQL call
over every branch, its open PR's ``mergeable``, ``mergeStateStatus`` and merge
queue entry, so a re-run after the messages shows which open finisher is already
**doomed** — its path to merge is no longer linear, so the message's rule
stands it down at once. An open tab is not proof of a live client: a parked
tab stays open, green and first, until the operator closes it, and nothing
here can tell whether its client has exited. The park signal is each session's
stand-down message, which the scheduler counts; the listing is re-run when one
arrives, and nothing polls.

The rule and the stand-down act live in ``docs/conventions/fleet-winddown.md``,
whose stand-down section each recipient reads itself: the message texts below
are one line each, the verdict plus that pointer (finish-on-green's also names
its wait bound and both outcomes), so no skill needs prose for them.

Usage:

    python3 .claude/tools/fleet_winddown.py           # ranked summary
    python3 .claude/tools/fleet_winddown.py --json    # every row, as JSON

Read-only: it opens, closes and messages nothing. Stdlib only; a Python
skill-tool under ``.claude/tools/`` — deliberately **not** a Cargo workspace
member (see ``CLAUDE.md`` → "Skill tooling").
"""

from __future__ import annotations

import argparse
import json
import re
import sys

import fleet_resume

FINISH, FINISH_ON_GREEN, PAUSE = "finish", "finish-on-green", "pause"
VERDICTS = (FINISH, FINISH_ON_GREEN, PAUSE)
# A chore whose issue ends in the terminal brief waits only on the operator's
# Done answer: listed, never messaged, counted as accounted for.
AWAITING = "awaiting Done"
LISTED = VERDICTS + (AWAITING,)
TERMINAL_BRIEF = "Only the Done question is left"
CHORE_TITLE_RE = re.compile(r"^\s*\[Chore/", re.IGNORECASE)

# The finish-on-green signal, In Progress only. `mergeable` must read exactly
# MERGEABLE: UNKNOWN (GitHub still computing) pauses, as on the night of the
# ruling. A merge state outside this set wants work first: DIRTY or BEHIND a
# rebase, UNSTABLE a red check. DRAFT is admitted: a draft is the hold before
# the local green, not a wait for work (`isDraft` is never read to classify).
GREEN_MERGE_STATES = {"BLOCKED", "CLEAN", "DRAFT", "HAS_HOOKS"}
# The commit-message trailer that keeps a push from starting remote CI.
SKIP_TRAILER_RE = re.compile(r"^skip-checks:\s*true\s*$", re.IGNORECASE | re.MULTILINE)
# The head commit's check rollup: PENDING is checks running, SUCCESS is green
# and only the enqueue left. EXPECTED is left out: a head pushed with the skip
# trailer can read it with nothing running, and nothing would ever turn green.
GREEN_CHECK_STATES = {"PENDING", "SUCCESS"}
# How long a finish-on-green session waits for its checks before it parks, so
# a hung check cannot hold the wind-down open (`wait_for_checks.py --timeout`).
CHECKS_WAIT_SECONDS = 1800

# What makes a finisher's path non-linear before anything else happens: a
# rebase is owed. CI red and a dequeue are the session's own to see.
DOOMED_MERGEABLE = {"CONFLICTING"}
DOOMED_MERGE_STATE = {"DIRTY"}

# The canonical stand-down every recipient reads itself: `SendMessage` has no
# broadcast, so a text carrying the rule was paid once per recipient.
WINDDOWN_DOC = "docs/conventions/fleet-winddown.md"
STAND_DOWN_SECTION = "The stand-down (read this when messaged)"


def _message(verdict: str) -> str:
    return (
        f"Fleet wind-down, verdict {verdict}: read {WINDDOWN_DOC}, section "
        f'"{STAND_DOWN_SECTION}", and follow its {verdict} steps.'
    )


FINISH_MESSAGE = _message(FINISH)
PAUSE_MESSAGE = _message(PAUSE)
LOCAL_CHECK_NOTE = (
    "Local check running; enqueuing on its green, standing down on a red."
)
FINISH_ON_GREEN_MESSAGE = (
    f"Fleet wind-down, verdict {FINISH_ON_GREEN}: send the scheduler "
    f'"{LOCAL_CHECK_NOTE}" and do exactly that, waiting {CHECKS_WAIT_SECONDS}s '
    f"at most (--timeout {CHECKS_WAIT_SECONDS}). Steps: {WINDDOWN_DOC}, section "
    f'"{STAND_DOWN_SECTION}".'
)
MESSAGES = {
    FINISH: FINISH_MESSAGE,
    FINISH_ON_GREEN: FINISH_ON_GREEN_MESSAGE,
    PAUSE: PAUSE_MESSAGE,
}


def checks_state(pr: dict) -> str | None:
    """The head commit's check-rollup state, or None when no check reported."""
    nodes = (pr.get("commits") or {}).get("nodes") or []
    commit = ((nodes[-1] if nodes else None) or {}).get("commit") or {}
    return (commit.get("statusCheckRollup") or {}).get("state")


def open_threads(pr: dict) -> int:
    """How many of the PR's review threads are unresolved."""
    nodes = (pr.get("reviewThreads") or {}).get("nodes") or []
    return sum(1 for t in nodes if not t.get("isResolved"))


def head_message(pr: dict) -> str:
    """The head commit's message, or ``""`` when unread."""
    nodes = (pr.get("commits") or {}).get("nodes") or []
    commit = ((nodes[-1] if nodes else None) or {}).get("commit") or {}
    return commit.get("message") or ""


def head_is_trigger(pr: dict) -> bool:
    """Whether the head is the trigger commit: the one commit without the
    ``skip-checks: true`` trailer, so remote CI ran on it. An unread message
    is no trigger."""
    message = head_message(pr)
    return bool(message) and not SKIP_TRAILER_RE.search(message)


def waits_only_on_checks(pr: dict) -> bool:
    """Whether an open PR's one remaining wait is its checks (or none left).

    The head is the trigger commit, ``MERGEABLE`` (never UNKNOWN), no rebase
    or red check owed, its checks running or green, and no review thread
    open. The draft flag is never read: a draft is the hold before the local
    green, which a session in the race window still waits on.
    """
    return (
        head_is_trigger(pr)
        and pr.get("mergeable") == "MERGEABLE"
        and pr.get("mergeStateStatus") in GREEN_MERGE_STATES
        and checks_state(pr) in GREEN_CHECK_STATES
        and open_threads(pr) == 0
    )


def split(state: str | None, pr: dict | None = None) -> str:
    """``finish`` for In Review; ``finish-on-green`` for In Progress with an
    open trigger-head PR that only waits on its checks; ``pause`` for
    everything else,
    an unread PR (``pr`` None) included."""
    if state == "In Review":
        return FINISH
    if state == "In Progress" and pr is not None and waits_only_on_checks(pr):
        return FINISH_ON_GREEN
    return PAUSE


def on_terminal_brief(body: str | None) -> bool:
    """Whether the body's last paragraph ends in the terminal brief: its last
    line is exactly the phrase. A mid-sentence mention is no brief."""
    paragraphs = re.split(r"\n\s*\n", (body or "").strip())
    lines = paragraphs[-1].strip().splitlines() if paragraphs else []
    return bool(lines) and lines[-1].strip() == TERMINAL_BRIEF


def open_pr(prs: list[dict]) -> dict | None:
    """The newest open PR on the branch, or None."""
    return next((p for p in prs if p.get("state") == "OPEN"), None)


def doomed(row: dict) -> bool:
    """Whether a live finisher's path to merge is already non-linear."""
    if row["group"] != FINISH or not row["live"]:
        return False
    if row["pr"] is None:
        # Merged (its tail is all that is left) or PR-less by design (an
        # architect handed off at In Review): nothing to doom.
        return False
    return (
        row["mergeable"] in DOOMED_MERGEABLE or row["merge_state"] in DOOMED_MERGE_STATE
    )


def stage(row: dict) -> str | None:
    """Where a finisher's PR is: ``merged``, ``queued`` or ``on checks``;
    ``None`` with no open PR to place (PR-less by design, or unread)."""
    if row["merged"]:
        return "merged"
    if row["pr"] is None:
        return None
    return "queued" if row["queue"] else "on checks"


def terminal(row: dict) -> bool:
    """Whether the session carries its merge and its own close alone: a finish
    or finish-on-green verdict whose issue has a PR (open or merged). A finish
    row with no PR (an architect parent at its filing ask) waits on the
    operator, so it is not terminal. The scheduler's roll-call counts only the
    rows that are not. With the PR columns unread no row is terminal: the
    listing claims nothing it did not read, and the scheduler waits."""
    return row["group"] in (FINISH, FINISH_ON_GREEN) and (
        row["pr"] is not None or bool(row["merged"])
    )


def rows(
    issues: list[dict],
    live: set[str],
    prs: dict[str, list[dict]] | None,
    briefs: set[str] | None = None,
):
    """One row per recognized in-flight issue; ``prs`` None means unread.
    ``briefs`` holds the tags of chores already found on the terminal brief."""
    out = []
    for issue in issues:
        tag = fleet_resume.tag_of(issue.get("identifier") or "")
        if tag is None:
            continue
        state = (issue.get("state") or {}).get("name")
        branch = (prs or {}).get(tag, [])
        pr = open_pr(branch)
        queue = (pr or {}).get("mergeQueueEntry") or {}
        read = prs is not None
        row = {
            "tag": tag,
            "title": issue.get("title"),
            "state": state,
            "group": split(state, pr),
            "live": tag in live,
            "pr": (pr or {}).get("number"),
            "merged": fleet_resume.merged_only(branch),
            "draft": bool((pr or {}).get("isDraft")) if read else "?",
            "mergeable": (pr or {}).get("mergeable") if read else "?",
            "merge_state": (pr or {}).get("mergeStateStatus") if read else "?",
            "checks": checks_state(pr) if pr else None,
            "threads": open_threads(pr) if pr else 0,
            "queue": queue.get("state"),
        }
        if state == "In Progress" and tag in (briefs or set()):
            row["group"] = AWAITING
        row["stage"] = stage(row) if row["group"] == FINISH else None
        row["doomed"] = read and doomed(row)
        row["terminal"] = terminal(row)
        out.append(row)
    # Live first, then by verdict (finish, finish-on-green, pause), then number.
    out.sort(key=lambda r: (not r["live"], LISTED.index(r["group"]), int(r["tag"])))
    return out


def line(row: dict) -> str:
    """One row as a terse line."""
    if row["pr"] is not None:
        pr = f"PR #{row['pr']} {row['mergeable']}/{row['merge_state']}"
        pr += f" checks {row['checks'] or 'none'}"
        if row["draft"] is True:
            pr += " draft"
        if row["threads"]:
            pr += f" {row['threads']} open thread(s)"
        if row["queue"]:
            pr += f" queue {row['queue']}"
    elif row["mergeable"] == "?":
        pr = "PR ?"  # the read failed: claim nothing about the branch
    else:
        pr = "PR merged" if row["merged"] else "no PR"
    flag = " DOOMED: stands down at once" if row["doomed"] else ""
    where = "tab open" if row["live"] else "no tab"
    stage_ = f" {row['stage']}" if row.get("stage") else ""
    mark = " TERMINAL" if row["terminal"] else ""
    return f"  {row['tag']} [{row['state']}{stage_}] {where} | {pr}{flag}{mark}"


def summary(listed: list[dict], note: str | None) -> list[str]:
    """The ranked roll-call, then the message texts."""
    live = [r for r in listed if r["live"]]
    head = (
        f"fleet-down | {len(listed)} in flight | {len(live)} tab(s) open | "
        f"{len(listed) - len(live)} no tab | "
        f"{sum(r['doomed'] for r in listed)} doomed | "
        f"{sum(r['terminal'] for r in listed)} terminal"
    )
    out = [head]
    if note:
        out.append(f"  note: {note}")
    for group in LISTED:
        members = [r for r in listed if r["group"] == group]
        out.append(f"{group} ({len(members)}):")
        out += [line(r) for r in members] or ["  (none)"]
    for group in VERDICTS:
        out += ["", f"{group} message:", MESSAGES[group]]
    return out


_BODY_FIELD = 'c{n}: issue(id: "ENG-{n}") {{ description }}'


def terminal_chores(api_key: str, issues: list[dict]) -> set[str]:
    """The tags of In Progress chores whose body ends in the terminal brief.
    One call over the chore-titled issues; only the verdict is kept, never
    a body."""
    tags = [
        t
        for i in issues
        if CHORE_TITLE_RE.match(i.get("title") or "")
        and (i.get("state") or {}).get("name") == "In Progress"
        and (t := fleet_resume.tag_of(i.get("identifier") or ""))
    ]
    if not tags:
        return set()
    query = "query {" + " ".join(_BODY_FIELD.format(n=t) for t in tags) + "}"
    data = fleet_resume._post(api_key, query, {})
    return {
        t
        for t in tags
        if on_terminal_brief((data.get(f"c{t}") or {}).get("description"))
    }


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="fleet_winddown.py",
        description=(
            "List the fleet for a wind-down: finish In Review, finish-on-green "
            "an In Progress PR waiting only on checks, list a chore on its "
            "terminal brief as awaiting Done, pause the rest."
        ),
    )
    parser.add_argument("--json", action="store_true", help="every row, as JSON")
    args = parser.parse_args(argv[1:])

    api_key = fleet_resume._env("DROPSET_LINEAR_API_KEY")
    project_id = fleet_resume.linear_project()
    issues = fleet_resume.in_flight(api_key, project_id)
    live = fleet_resume.live_tags()
    tags = [t for i in issues if (t := fleet_resume.tag_of(i.get("identifier") or ""))]
    note = None
    try:
        prs = fleet_resume.branch_prs(tags)
    except fleet_resume.FleetResumeError as exc:
        prs, note = None, f"PR columns unread ({exc})"
    try:
        briefs = terminal_chores(api_key, issues)
    except fleet_resume.FleetResumeError as exc:
        unread = f"chore bodies unread ({exc})"
        briefs, note = set(), f"{note}; {unread}" if note else unread
    listed = rows(issues, live, prs, briefs)
    if args.json:
        payload = {
            "rows": listed,
            "note": note,
            "finish_message": FINISH_MESSAGE,
            "finish_on_green_message": FINISH_ON_GREEN_MESSAGE,
            "pause_message": PAUSE_MESSAGE,
        }
        json.dump(payload, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print("\n".join(summary(listed, note)))
    return 0


def main() -> int:
    try:
        return run(sys.argv)
    except fleet_resume.FleetResumeError as exc:
        print(f"fleet-down: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
