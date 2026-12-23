#!/usr/bin/env python3
"""File dependency bump tasks from the startup pass's advisory list — the
auditor's development-session step. It files tasks; it bumps nothing.

Usage (from the base repo):

    python3 .claude/tools/deps_bumps.py [--advisories PATH] [--dry-run]
                                        [--max-age-hours N]

**Input.** The advisory list ``deps_audit.py --advisories-out`` writes, which
the startup pass keeps at ``.claude/.deps-advisories.json`` beside its stamp.
One older than ``--max-age-hours`` (24) is refused, filing nothing: a stale
list would re-file what a bump already fixed.

**The rules** (``docs/conventions/linear-filing.md`` → "Dependency bump
tasks"):

- **What files.** A live (unignored, or ignore past its expiry) advisory at
  ``high`` or ``critical`` with a patched release. One with no fix is never
  filed — the report lists it as awaiting a fix.
- **Batching.** One task per ecosystem (``rust``, ``javascript``,
  ``actions``, ``python``), never across them. The title is fixed per
  ecosystem, so the next development session finds it.
- **Dedup.** Each advisory is one part carrying
  ``**Fingerprint**: deps-<ecosystem>:<advisory id>``. An advisory already
  fingerprinted in any open bump task files nothing. A new one is appended to
  the ecosystem's **Backlog** task as a new part; with no Backlog task (none
  open, or the open one already Todo or later, whose body is frozen) a fresh
  task is filed.
- **State and priority.** Backlog, no milestone; High, or Urgent when it
  holds a critical advisory. A ``[Task/Bedrock]`` title, no ``Claude:``. A
  critical appended to a task below Urgent prints a ``CURATOR`` line: the
  priority of an issue already on the board is the curator's write.

Every write is zero-echo (``linear_issue.py``'s create and append). Stdout is
one line per ecosystem with a fileable advisory — filed, appended or ``HELD``
(all already in an open task) — each printed as its write lands, plus any
``beside`` (a fresh task next to one past Backlog) or ``CURATOR`` follow-on
line; the count goes to stderr. ``--dry-run`` reads the board and writes
nothing.

Stdlib only; a skill-tool under ``.claude/tools/``, deliberately **not** a Cargo
workspace member. Tests live in ``tests/test_deps_bumps.py``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

import estimate_field
import linear_api
import linear_issue
from deps_audit import FILED_SEVERITIES

# A pin or lockfile bump's expected size, per advisory, for the filed body's
# `**Estimate**:` line.
LINES_PER_BUMP = 10

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ADVISORIES = REPO_ROOT / ".claude" / ".deps-advisories.json"
MAX_AGE_HOURS = 24

# Every ecosystem a bump task may batch; `deps_audit.ECOSYSTEMS` maps the
# scanners onto these keys (`python` has no scanner yet).
ECOSYSTEM_NAMES = {
    "rust": "Rust",
    "javascript": "JavaScript",
    "actions": "GitHub Actions",
    "python": "Python",
}
# Linear's priority scale.
URGENT, HIGH = 1, 2
APPEND_TARGET_STATE = "backlog"
# The title every bump task shares, its ecosystem named before it.
TITLE_TAIL = "dependencies past their security advisories"
_FINGERPRINT = re.compile(r"\*\*Fingerprint\*\*:\s*deps-([a-z]+):(\S+)", re.IGNORECASE)


class DepsBumpsError(Exception):
    """A failure worth one clean stderr line, never a traceback."""


def title_for(ecosystem: str) -> str:
    return f"Bump the {ECOSYSTEM_NAMES[ecosystem]} {TITLE_TAIL}"


def ecosystem_of(title: str) -> str | None:
    lowered = title.lower()
    for eco, name in ECOSYSTEM_NAMES.items():
        if f"bump the {name.lower()} {TITLE_TAIL}" in lowered:
            return eco
    return None


def fingerprint(a: dict) -> str:
    return f"deps-{a['ecosystem']}:{a['id'].lower()}"


def fingerprints_in(body: str) -> set[str]:
    return {f"deps-{e.lower()}:{i.lower()}" for e, i in _FINGERPRINT.findall(body)}


def fileable(advisories: list[dict]) -> list[dict]:
    return [
        a
        for a in advisories
        if not a.get("ignored")
        and a.get("severity") in FILED_SEVERITIES
        and a.get("fixed")
        and a.get("ecosystem") in ECOSYSTEM_NAMES
    ]


def part(a: dict) -> str:
    """One advisory's part. The fingerprint sits on its own line, and no
    emphasis span wraps a newline (the Linear write-mangle rules)."""
    title = (a.get("title") or "").strip() or "no title"
    return (
        f"- [ ] **{a['id']}** ({a['severity']}): {a['package']}"
        f" {a.get('version') or '?'}, fixed in {a['fixed']} — {title}\n\n"
        f"  **Fingerprint**: {fingerprint(a)}"
    )


def body_for(ecosystem: str, parts: list[dict]) -> str:
    name = ECOSYSTEM_NAMES[ecosystem]
    how = (
        " Raise each pin to the fixed release's full commit, its version in the"
        ' comment (`docs/ci/node-and-releases.md` → "Action pins").'
        if ecosystem == "actions"
        else ""
    )
    return "\n\n".join(
        [
            f"Filed by the auditor from the startup pass's dependency advisories"
            f" (`deps_bumps.py`). Bump each {name} package below to its fixed"
            f" version, then confirm `make deps-audit` no longer lists it.{how}"
            " A later development session appends a new advisory in this"
            " ecosystem as a new part.",
            "## Parts",
            *[part(a) for a in parts],
            estimate_field.render(LINES_PER_BUMP * len(parts)),
        ]
    )


def plan(advisories: list[dict], tasks: list[dict]) -> list[dict]:
    """The actions, one per ecosystem with a new advisory: ``file`` or
    ``append``, each with its ``parts``; ``held`` names an ecosystem whose
    advisories are all already in an open task. Pure: no I/O."""
    by_eco: dict[str, list[dict]] = {}
    for a in fileable(advisories):
        by_eco.setdefault(a["ecosystem"], []).append(a)
    actions: list[dict] = []
    for eco in sorted(by_eco):
        mine = [t for t in tasks if ecosystem_of(t["title"]) == eco]
        known: set[str] = set()
        for t in mine:
            known |= fingerprints_in(t.get("description") or "")
        # A repeated id in one list is one part.
        fresh = list(
            {
                fingerprint(a): a for a in by_eco[eco] if fingerprint(a) not in known
            }.values()
        )
        if not fresh:
            actions.append(
                {
                    "action": "held",
                    "ecosystem": eco,
                    "tasks": [t["identifier"] for t in mine],
                }
            )
            continue
        critical = any(a["severity"] == "critical" for a in fresh)
        target = next(
            (t for t in mine if t.get("state_type") == APPEND_TARGET_STATE), None
        )
        if target is None:
            actions.append(
                {
                    "action": "file",
                    "ecosystem": eco,
                    "parts": fresh,
                    "priority": URGENT if critical else HIGH,
                    "in_flight": [t["identifier"] for t in mine],
                }
            )
            continue
        raise_to_urgent = critical and target.get("priority") != URGENT
        actions.append(
            {
                "action": "append",
                "ecosystem": eco,
                "parts": fresh,
                "task": target["identifier"],
                "raise_to_urgent": raise_to_urgent,
            }
        )
    return actions


# --- the board ---------------------------------------------------------------

_OPEN_TASKS_QUERY = """
query OpenBumpTasks($filter: IssueFilter, $first: Int!) {
  issues(filter: $filter, first: $first) {
    nodes { identifier title priority description state { type } }
  }
}
"""


class LinearBoard:
    """The real board, through the zero-echo writers. No body is printed."""

    def __init__(
        self, api_key: str, team_id: str, project_id: str, assignee_id: str | None
    ):
        self.api_key = api_key
        self.team_id = team_id
        self.project_id = project_id
        self.assignee_id = assignee_id

    def open_tasks(self) -> list[dict]:
        data = linear_api.post(
            self.api_key,
            _OPEN_TASKS_QUERY,
            {
                "filter": {
                    "project": {"id": {"eq": self.project_id}},
                    "title": {"containsIgnoreCase": TITLE_TAIL},
                    "state": {"type": {"nin": ["completed", "canceled"]}},
                },
                "first": 50,
            },
            error=DepsBumpsError,
        )
        nodes = ((data.get("issues") or {}).get("nodes")) or []
        return [
            {
                "identifier": n.get("identifier"),
                "title": n.get("title") or "",
                "priority": n.get("priority"),
                "description": n.get("description") or "",
                "state_type": (n.get("state") or {}).get("type"),
            }
            for n in nodes
        ]

    def file(self, title: str, body: str, priority: int, dry_run: bool) -> str:
        return linear_issue.create_issue(
            self.api_key,
            team_id=self.team_id,
            project_id=self.project_id,
            title=title,
            body=body,
            state="Backlog",
            priority=priority,
            assignee_id=self.assignee_id,
            verb="task",
            substrate="bedrock",
            dry_run=dry_run,
        )

    def append(self, identifier: str, text: str, dry_run: bool) -> str:
        return linear_issue.append_body(self.api_key, identifier, text, dry_run=dry_run)


def apply(actions: list[dict], board, dry_run: bool) -> Iterator[str]:
    """Each action's lines, yielded as its write lands: a later write that
    raises must not swallow the lines of the ones already made, which the
    auditor's hand-off reports."""
    for act in actions:
        eco = act["ecosystem"]
        if act["action"] == "held":
            where = ", ".join(act["tasks"])
            yield f"HELD {eco}: every advisory already in {where}"
            continue
        ids = ", ".join(a["id"] for a in act["parts"])
        if act["action"] == "file":
            out = board.file(
                title_for(eco), body_for(eco, act["parts"]), act["priority"], dry_run
            )
            yield f"{eco}: {ids} | {out}"
            if act["in_flight"]:
                yield (
                    f"  beside {', '.join(act['in_flight'])}, past Backlog"
                    " (its body is frozen)"
                )
            continue
        yield f"{eco}: {ids} | {board.append(act['task'], text_for(act), dry_run)}"
        if act["raise_to_urgent"]:
            yield (
                f"CURATOR {act['task']} now holds a critical advisory: propose"
                " Urgent (the curator writes it)"
            )


def text_for(act: dict) -> str:
    return "\n\n".join(part(a) for a in act["parts"])


# --- CLI ---------------------------------------------------------------------


def load_advisories(path: Path, now: datetime, max_age: float) -> list[dict]:
    try:
        data = json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        raise DepsBumpsError(f"no advisory list at {path}; the startup pass writes it")
    except ValueError as e:
        raise DepsBumpsError(f"{path} is not JSON: {e}")
    try:
        ran_at = datetime.fromisoformat(data["ran_at"])
    except (KeyError, TypeError, ValueError):
        raise DepsBumpsError(f"{path} carries no ran_at stamp")
    if ran_at.tzinfo is None:
        raise DepsBumpsError(f"{path}'s ran_at carries no UTC offset")
    if now - ran_at > timedelta(hours=max_age):
        raise DepsBumpsError(
            f"{path} is from {ran_at.isoformat()}, older than {max_age:g}h;"
            " filing nothing (rerun the startup pass)"
        )
    if data.get("store_absent"):
        # Without the ignore store every known-unfixable advisory reads live.
        raise DepsBumpsError(
            f"{path} was written with no ignore store; filing nothing"
            " (restore it with deps_audit.py import)"
        )
    if any(str(e).startswith("ignores:") for e in data.get("errors") or []):
        # A malformed entry hides nothing it should: its advisory reads live.
        raise DepsBumpsError(
            f"{path} was written with a malformed ignore entry; filing nothing"
            " (fix the store, then rerun the audit)"
        )
    advisories = data.get("advisories")
    if not isinstance(advisories, list):
        raise DepsBumpsError(f"{path} carries no advisories list")
    for row in advisories:
        if not isinstance(row, dict) or not all(
            isinstance(row.get(k), str) for k in ("id", "ecosystem", "package")
        ):
            raise DepsBumpsError(f"{path} holds a malformed advisory row: {row!r:.80}")
    return advisories


def run(argv: list[str], board=None, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--advisories", type=Path, default=DEFAULT_ADVISORIES)
    parser.add_argument("--max-age-hours", type=float, default=MAX_AGE_HOURS)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    advisories = load_advisories(
        args.advisories, now or datetime.now(timezone.utc), args.max_age_hours
    )
    if board is None:
        api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=DepsBumpsError)
        team = linear_api.team_id(error=DepsBumpsError)
        project = linear_api.project_id(error=DepsBumpsError)
        assignee = linear_api.assignee_id(error=DepsBumpsError)
        board = LinearBoard(api_key, team, project, assignee)
    actions = plan(advisories, board.open_tasks())
    for line in apply(actions, board, args.dry_run):
        print(line, flush=True)
    acted = [a for a in actions if a["action"] != "held"]
    verb = "would act" if args.dry_run else "acted"
    print(
        f"deps-bumps | {len(fileable(advisories))} fileable advisory(ies);"
        f" {verb} on {len(acted)} ecosystem(s)",
        file=sys.stderr,
    )
    return 0


def main() -> int:
    try:
        return run(sys.argv[1:])
    except (DepsBumpsError, linear_issue.LinearIssueError) as exc:
        print(f"deps-bumps: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
