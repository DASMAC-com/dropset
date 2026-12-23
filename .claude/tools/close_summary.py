#!/usr/bin/env python3
"""Print the close ask's summary: one fixed first line, then one bullet per subject.

The ``post-merge`` skill relays this output unchanged, so every session's close
reads the same. The first line names the issue, its PR, the day's merge count
and the issue's state; the bullets follow in a fixed order (checklist,
leftovers, notifications, tree, metrics), each kept when it has nothing to say.

The merge count is **never counted here**: it is the ``todays_merge_count``
the queue watch wrote into its ``wait-for-queue-<pr>.json`` verdict, read
through ``--verdict-file``. A missing file or a ``null`` count prints
"count unavailable". The same verdict's ``notifications.held`` supplies the
held threads. A ``--verdict-file`` or ``--leftovers-file`` that was given but
cannot be read prints ``unavailable`` on its bullet, never ``none``; only a
flag left out means there was nothing to read.

Three endings, set by ``--outcome``:

* ``merged`` (the default with ``--pr``): ``<issue> landed as PR #<n> (merge
  count <N>) and is <state>.``
* ``closed``: ``<issue>: PR #<n> was closed unmerged and is <state>.``
* ``none`` (the default without ``--pr``, and the only one allowed without):
  ``<issue>: no PR; is <state>.``

Neither ragged ending carries a merge count.

Usage::

    python3 .claude/tools/close_summary.py --issue ENG-123 --pr 456 \\
        --verdict-file <log-dir>/wait-for-queue-456.json \\
        --checklist "fully ticked" --leftovers-file <scratch>/leftovers.json \\
        --tree "clean and pushed" --metrics captured
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

OUTCOMES = ("merged", "closed", "none")
UNREADABLE = "unavailable (the file could not be read)"


def read_json(path: str | None) -> object | None:
    """The parsed JSON at ``path``; ``None`` when absent, unreadable or bad."""
    if not path:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def first_line(issue: str, pr: int | None, outcome: str, state: str, count) -> str:
    """The summary's fixed opening line for the ending."""
    if outcome == "closed":
        return f"{issue}: PR #{pr} was closed unmerged and is {state}."
    if outcome == "none":
        return f"{issue}: no PR; is {state}."
    said = f"merge count {count}" if count is not None else "merge count unavailable"
    return f"{issue} landed as PR #{pr} ({said}) and is {state}."


def leftovers_bullet(ledger: object, given: bool) -> str:
    """``none``, or the count with each item and where it went."""
    if not given:
        return "none"
    if not isinstance(ledger, list):
        return UNREADABLE
    if not ledger:
        return "none"
    went = []
    for entry in ledger:
        entry = entry if isinstance(entry, dict) else {}
        item = str(entry.get("item") or "?").strip()[:60]
        disposition = str(entry.get("disposition") or "?").strip()
        ref = str(entry.get("ref") or "").strip()
        went.append(f"{item} -> {disposition} {ref}".rstrip())
    return f"{len(ledger)}: " + "; ".join(went)


def notifications_bullet(verdict: object, given: bool) -> str:
    """``none held``, or each held thread's reason."""
    if not given:
        return "none held"
    if not isinstance(verdict, dict):
        return UNREADABLE
    notes = verdict.get("notifications")
    held = notes.get("held") if isinstance(notes, dict) else None
    held = [t for t in held if isinstance(t, dict)] if isinstance(held, list) else []
    if not held:
        return "none held"
    reasons = ", ".join(sorted({str(t.get("reason") or "?") for t in held}))
    return f"{len(held)} held for a reply ({reasons})"


def render(
    *,
    issue: str,
    pr: int | None,
    outcome: str,
    state: str,
    verdict: object,
    verdict_given: bool = False,
    ledger: object = None,
    ledger_given: bool = False,
    checklist: str,
    tree: str,
    metrics: str,
) -> str:
    """The whole summary: the fixed line, then the five bullets in order."""
    count = verdict.get("todays_merge_count") if isinstance(verdict, dict) else None
    notifications = notifications_bullet(verdict, verdict_given)
    if outcome == "closed" and not verdict_given:
        notifications = "not read (a closed PR has no queue verdict)"
    lines = [
        first_line(issue, pr, outcome, state, count),
        f"- Checklist: {checklist.strip() or 'none'}",
        f"- Leftovers: {leftovers_bullet(ledger, ledger_given)}",
        f"- Notifications: {notifications}",
        f"- Tree: {tree.strip() or 'none'}",
        f"- Metrics: {metrics.strip() or 'none'}",
    ]
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--issue", required=True, help="ENG-### of the session's issue")
    p.add_argument("--pr", type=int, help="the PR number; omit for a no-PR session")
    p.add_argument("--outcome", choices=OUTCOMES, help="default: merged, or none")
    p.add_argument("--state", required=True, help="the issue's state, as read")
    p.add_argument("--verdict-file", help="the queue watch's wait-for-queue-<pr>.json")
    p.add_argument("--leftovers-file", help="the leftovers ledger")
    p.add_argument("--checklist", required=True, help="the checklist's state")
    p.add_argument("--tree", required=True, help="git safety, in words")
    p.add_argument("--metrics", required=True, help="the metrics block's state")
    args = p.parse_args(argv)
    if args.outcome is None:
        args.outcome = "merged" if args.pr is not None else "none"
    if args.outcome == "none" and args.pr is not None:
        p.error("--outcome none takes no --pr")
    if args.outcome != "none" and args.pr is None:
        p.error(f"--outcome {args.outcome} needs --pr")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    print(
        render(
            issue=args.issue,
            pr=args.pr,
            outcome=args.outcome,
            state=args.state,
            verdict=read_json(args.verdict_file),
            verdict_given=bool(args.verdict_file),
            ledger=read_json(args.leftovers_file),
            ledger_given=bool(args.leftovers_file),
            checklist=args.checklist,
            tree=args.tree,
            metrics=args.metrics,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
