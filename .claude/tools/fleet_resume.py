#!/usr/bin/env python3
"""Reload the whole in-flight fleet into iTerm2 — one resumed session per tab.

After a machine restart or an idle stretch, bringing the fleet back is manual:
open the Dropset project view in Linear, find every In Progress / In Review
issue, open a tab for each, and type the resume verb with its number.
Repetitive, error-prone, and dependent on a Linear round trip the operator has
to make by hand.

This does all of it. For each in-flight issue with no live session it opens a
tab, types ``issue <n>``, **presses Enter**, and applies the green attend
mark — so the loaded window is a to-attend list and every session is genuinely
resumed, not merely queued for a keystroke. Nothing is left for the operator to
type.

``issue <n>`` reopens a recorded session from its own substrate marker, so a
mixed fleet of Bedrock and Claude subscription sessions comes back on the right
provider and tier per session, and this tool needs no substrate or role
knowledge of its own.

**What counts as in-flight: state TYPE** ``started``, not the state *names*.
That covers **In Progress and In Review**, which is the set that means "a
session owns this" — and In Review is load-bearing since a merged PR whose
follow-up is outstanding stays there deliberately (see
``docs/conventions/linear-automation.md`` → "The Linear state tracks the
SESSION, not the PR"). Matching the type rather than the names means a workflow
rename cannot silently drop a session from the fleet. The failure direction is
safe either way: this only ever *opens* a tab, so an over-wide match costs a tab
and an under-wide one costs a resumed session.

**Skipping a live session** keys on the iTerm session's **name**, which carries
the tag because every ``issue`` launch passes ``-n <tag>``. That is not a
coincidence to rely on loosely — it is the same parity fix that made the
committed launcher match the operative one, so the two are coupled: if the
launch ever stops setting a display name, this stops recognizing live sessions and
starts double-resuming.

**Read-only by default.** A bare run prints the plan and touches nothing;
``--apply`` opens the tabs. The whole reload is **one** driver round trip rather
than one per tab, so it pays interpreter startup once and cannot interleave with
the tabs it is creating.

**The machine gate is the dispatcher's** (`session_dispatch.gate`), read once
over the resume list with each session's class read back from its launch
record, never re-inspected. Resume runs before any new dispatch, so in-flight
work takes the budget first; what the reading cannot admit is listed as held
with the number that refused it, and ``--over-budget`` (``fleet go
--over-budget``) admits it anyway, ``fleet.total`` excepted. A resumed
session spends one of that total like a new one, and a resumed building
session counts as a builder, since it builds again within minutes. The resume
list is in Linear priority order (none last), so where a cap binds the urgent
session resumes first; a resumed architect (its ``.tier`` reads ``advisor``)
meets the architects' cap, ``fleet.n_agents.plan``, a resumed task the tasks'
cap, ``fleet.n_agents.task``, and the rest are
listed as held. Both are read from the dev config at call time. Under
``--apply`` the reading runs under the dispatcher's machine-wide admission lock
and reserves what it admits, so a dispatch racing the resume cannot spend the
same free slots (see the dispatcher's "One admission at a time").

**No AppleScript.** iTerm is driven through its Python API, via the shared
``iterm_api`` module — the one owner of iTerm automation in this repo. This tool
and ``session_dispatch.py`` were the only two AppleScript callers, and
consolidating them there retired the language from the toolbox entirely rather
than leaving a second copy to drift.

Stdlib only. A Python skill-tool under ``.claude/tools/`` — deliberately **not**
a Cargo workspace member (see ``CLAUDE.md`` → "Skill tooling").
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import iterm_api
import linear_api
import secrets_handoff
import session_dispatch

ENDPOINT = linear_api.ENDPOINT

# The state type that means "a session owns this issue". Linear's set is
# triage / backlog / unstarted / started / completed / canceled.
IN_FLIGHT_TYPE = "started"

# The shell verb each tab is told to run. `issue <n>` with a launch recorded
# resolves the number to its worktree — the bare `<n>`, or a pre-rename `eng-` /
# `ceo-` / `exp-` one — continues that session there, and re-exports the
# substrate it launched on. One verb serves every session kind: an architect
# thread's `.tier` file reads `advisor`, which re-pins the advisor tier and
# reopens it by its computed id, so a pruned worktree still reaches it.
RESUME_VERB = "issue"

# The tag an iTerm session name IS: the bare number every issue-keyed session
# is named by now ("◐ 914"), or a pre-rename "eng-914" / "ceo-914" / "exp-914",
# after an optional status glyph. Matched against the WHOLE name, never searched
# for: a search reads the numbers in "Python 3.12" or "10:30" as live issues and
# silently skips resuming them. A day-keyed "schedule-13" does not match either.
_TAG_RE = re.compile(r"\A\W*(?:(?:eng|ceo|exp)-)?(\d+)\s*\Z", re.IGNORECASE | re.ASCII)

_IDENT_RE = re.compile(r"^ENG-(\d+)$", re.IGNORECASE)

_IN_FLIGHT_QUERY = """
query InFlight($filter: IssueFilter, $first: Int!, $after: String) {
  issues(filter: $filter, first: $first, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {
      identifier
      title
      priority
      state { name type }
    }
  }
}
"""


REPO_OWNER, REPO_NAME = "DASMAC-com", "dropset"

# The roll-call note on an In Review issue whose PR has merged: it is reopened
# like any other, and will ask for its state transition in its own tab.
MERGED_NOTE = "PR merged, tail outstanding"

# One branch's PRs, newest first. Aliased per tag so a whole fleet is one call.
_BRANCH_PRS_FIELD = (
    'b{tag}: pullRequests(headRefName: "eng-{tag}", first: 5, '
    "orderBy: {{field: CREATED_AT, direction: DESC}}) {{ nodes {{ number state "
    "isDraft mergeable mergeStateStatus mergeQueueEntry {{ state position }} "
    "reviewThreads(first: 100) {{ nodes {{ isResolved }} }} "
    "commits(last: 1) {{ nodes {{ commit {{ message "
    "statusCheckRollup {{ state }} }} }} }} "
    "}} }}"
)


class FleetResumeError(Exception):
    """A user-facing failure: surfaced to stderr, exits non-zero."""


def _gh(args: list[str]) -> tuple[int, str, str]:
    """``(rc, stdout, stderr)`` from one ``gh`` call; a timeout is an rc."""
    try:
        proc = subprocess.run(
            ["gh", *args], capture_output=True, text=True, timeout=60, check=False
        )
    except subprocess.TimeoutExpired:
        return 124, "", "gh timed out after 60s"
    except OSError as exc:
        return 127, "", str(exc)
    return proc.returncode, proc.stdout, proc.stderr


def branch_prs(tags: list[str], gh=None) -> dict[str, list[dict]]:
    """Each tag's ``eng-<tag>`` PRs, newest first, in ONE GraphQL call.

    Each node carries ``number``, ``state``, ``isDraft``, ``mergeable``,
    ``mergeStateStatus``, ``mergeQueueEntry``, its review threads'
    ``isResolved`` and its head commit's ``message`` and check-rollup ``state``
    (the wind-down's finish-on-green signal). A tag that is not a digit
    run is dropped, never interpolated. Raises :class:`FleetResumeError` on a
    failed or unreadable call; callers treat that as best-effort.
    """
    tags = [t for t in tags if t.isascii() and t.isdigit()]
    if not tags:
        return {}
    fields = " ".join(_BRANCH_PRS_FIELD.format(tag=t) for t in tags)
    query = (
        "query($owner: String!, $name: String!) { repository(owner: $owner, "
        f"name: $name) {{ {fields} }} }}"
    )
    rc, out, err = (gh or _gh)(
        [
            "api", "graphql", "-f", f"owner={REPO_OWNER}",
            "-f", f"name={REPO_NAME}", "-f", f"query={query}",
        ]
    )  # fmt: skip
    if rc != 0:
        line = (err.strip().splitlines() or ["no detail"])[0]
        raise FleetResumeError(f"could not read the fleet's PRs: {line}")
    try:
        repo = json.loads(out)["data"]["repository"]
        return {t: list((repo.get(f"b{t}") or {}).get("nodes") or []) for t in tags}
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
        raise FleetResumeError(f"unreadable PR read: {exc}") from exc


def merged_only(prs: list[dict]) -> bool:
    """Whether a branch's PRs show a merge and nothing still open."""
    states = {p.get("state") for p in prs}
    return "MERGED" in states and "OPEN" not in states


def annotate_merged(entries: list[dict], gh=None) -> str | None:
    """Mark each In Review entry whose PR has merged with ``MERGED_NOTE``.

    One PR read over the In Review entries only. Best-effort: a failed read
    leaves every entry unannotated and returns the reason, never raises —
    the resume itself does not depend on it.
    """
    review = [e for e in entries if e.get("state") == "In Review" and e.get("tag")]
    if not review:
        return None
    try:
        prs = branch_prs([e["tag"] for e in review], gh)
    except FleetResumeError as exc:
        return f"roll-call not annotated: {exc}"
    for entry in review:
        if merged_only(prs.get(entry["tag"], [])):
            entry["note"] = MERGED_NOTE
    return None


def _env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise FleetResumeError(
            f"{name} is unset — export it in your shell profile "
            f"(see docs/conventions/linear-automation.md)"
        )
    return value


def linear_project() -> str:
    """The Dropset project's id, from the dev config."""
    return linear_api.project_id(error=FleetResumeError)


def _post(api_key: str, query: str, variables: dict) -> dict:
    """POST a GraphQL operation and return its ``data``.

    Delegates to the shared transport rather than keeping a third HTTP idiom in
    this directory — which is also what gives this tool the redirect refusal (a
    followed 3xx would re-send the ``Authorization`` header to a new host).
    """
    return linear_api.post(
        api_key,
        query,
        variables,
        endpoint=ENDPOINT,
        error=FleetResumeError,
    )


def in_flight(api_key: str, project_id: str) -> list[dict]:
    """Every issue in the project whose state type is ``started``."""
    nodes: list[dict] = []
    after = None
    while True:
        data = _post(
            api_key,
            _IN_FLIGHT_QUERY,
            {
                "filter": {
                    "project": {"id": {"eq": project_id}},
                    "state": {"type": {"eq": IN_FLIGHT_TYPE}},
                },
                "first": 50,
                "after": after,
            },
        )
        page = data.get("issues") or {}
        nodes.extend(page.get("nodes") or [])
        info = page.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            return nodes
        after = info.get("endCursor")
        if not after:
            # Relay guarantees a non-null endCursor whenever hasNextPage is
            # true, so this is unreachable against a conforming server. It is
            # here because the failure mode if it ever happened is the one
            # thing this module has no other defense against: `after` resets to
            # None, the identical first-page query is re-issued, and the loop
            # never terminates. Every other malformed-response path raises.
            raise FleetResumeError(
                "Linear reported another page but returned no cursor — "
                "refusing to re-issue the same query indefinitely"
            )


def tag_of(identifier: str) -> str | None:
    """``ENG-889`` → ``889``, the argument ``issue`` takes.

    Returns ``None`` for anything that is not an ``ENG-###`` identifier, so a
    differently-shaped one is skipped rather than turned into a bad command.
    """
    match = _IDENT_RE.match(identifier.strip())
    return match.group(1) if match else None


def live_tags() -> set[str]:
    """The tags of sessions already open in iTerm, from the **session** names.

    (Session, not tab: the two are equivalent for the one-pane tabs these
    helpers create, but the distinction matters if a tab is ever split.)

    The name carries a status glyph — `"◐ 914"` — which the match skips. A
    session whose name is not a tag (a plain shell, a scheduler session, a title
    that merely contains a number) contributes nothing, and a padded `eng-0914`
    reads as `914`, the form `tag_of` produces.

    An iTerm that cannot be reached yields an EMPTY set rather than an error,
    and the direction of that failure is deliberate: an empty set means nothing
    looks live, so `--apply` would open a tab for every in-flight issue. That
    costs duplicate tabs, which is visible and cheap to close. The opposite
    default — treating unreachable as "everything is live" — would silently
    resume nothing at all and report a clean run, which is the failure nobody
    notices.
    """
    try:
        names = iterm_api.session_names()
    except iterm_api.ItermUnavailable as exc:
        print(f"fleet-resume: cannot read live sessions ({exc})", file=sys.stderr)
        return set()
    return {str(int(m.group(1))) for name in names if (m := _TAG_RE.match(str(name)))}


def resume_command(tag: str) -> str:
    """The exact line typed into a freshly opened tab.

    The tag is quoted rather than interpolated raw. It is a digit run today —
    `tag_of` matches `^ENG-(\\d+)$` and returns `group(1)` — but it ORIGINATES
    IN A LINEAR API RESPONSE, and the AppleScript quoter this replaced made
    exactly this point in its own docstring before being deleted with the rest
    of that path: "the input is constrained" is a property of today's caller,
    not of this function. The line is typed into a live interactive shell, so
    the property is worth keeping across the change of mechanism.
    """
    return f"{RESUME_VERB} {shlex.quote(tag)}"


def open_tabs(tags: list[str], state_dir: Path | None = None) -> list[tuple[str, str]]:
    """Open a tab per tag, type its resume verb, and pair each tag with its tty.

    The tty comes back so the caller can apply the attend mark to each new tab —
    a coprocess bound to a key can only reach its own session, so the mark has
    to be driven from here.

    Tags whose tty could not be read are OMITTED from the returned pairs rather
    than carried with a placeholder, which keeps the pair list meaning "these
    can be marked". The caller reconstructs the shortfall by difference against
    what it requested; see the `no_tty` handling in :func:`run`, which exists
    because an earlier version reported a clean summary over a total failure.

    The `/dev/` prefix check is carried over from the AppleScript parser this
    replaced. It is not redundant with the truthiness test: the value is handed
    straight to `mark_attention`, which shells out with it, so the shape check
    is the guard on that boundary. Dropping it in the migration would have
    widened what reaches a subprocess from "a device path" to "any non-empty
    string iTerm hands back".

    Each tab is handed the session secrets this process holds, through one
    pipe per tag made before the verbs are typed (`secrets_handoff`), so a
    resumed tab raises no 1Password prompt of its own. The hand-off's notes
    go to stderr and name tags and secrets, never a value.
    """
    handoff = secrets_handoff.Handoff(
        state_dir or session_dispatch.state_dir(), list(tags)
    )
    for line in handoff.open():
        print(f"fleet-resume: {line}", file=sys.stderr)
    try:
        ttys = iterm_api.open_tabs([resume_command(tag) for tag in tags])
    finally:
        # The usual bound even when the batch stopped part-way: a tab already
        # typed into may still read its pipe.
        for line in handoff.finish():
            print(f"fleet-resume: {line}", file=sys.stderr)
    return [
        (tag, tty)
        for tag, tty in zip(tags, ttys)
        if tty and str(tty).startswith("/dev/")
    ]


def mark_attention(tty: str) -> bool:
    """Apply the green attend mark to ``tty``; see `iterm_api.mark_attention`."""
    return iterm_api.mark_attention(tty)


def priority_rank(entry: dict) -> int:
    """Linear's priority as a sort key: 1 (urgent) to 4 (low), then 0 (none)
    or an unreadable one last."""
    priority = entry.get("priority")
    if isinstance(priority, bool) or not isinstance(priority, (int, float)):
        return 5
    return int(priority) if 1 <= priority <= 4 else 5


def plan(api_key: str, project_id: str) -> dict:
    """What a run would do, without doing any of it."""
    issues = in_flight(api_key, project_id)
    live = live_tags()
    resume, skipped, unrecognized = [], [], []
    for issue in issues:
        identifier = issue.get("identifier") or ""
        tag = tag_of(identifier)
        entry = {
            "identifier": identifier,
            "tag": tag,
            "title": issue.get("title"),
            "state": (issue.get("state") or {}).get("name"),
            "priority": issue.get("priority"),
        }
        if tag is None:
            unrecognized.append(entry)
        elif tag in live:
            skipped.append(entry)
        else:
            resume.append(entry)
    # The gate admits in order, so the resume list is in priority order:
    # where a cap binds (the total, the architects'), the urgent resume first.
    resume.sort(key=priority_rank)
    return {
        "in_flight": len(issues),
        "live_tags": sorted(live),
        "resume": resume,
        "skipped_already_live": skipped,
        "unrecognized_identifier": unrecognized,
    }


def admit(
    result: dict, directory: Path, over_budget: bool, reserve: bool = False
) -> list[str]:
    """Gate ``result["resume"]`` on the machine, moving what does not fit to
    ``result["held"]``. Returns the held and note lines to print.

    Under ``reserve`` (an applying run) the gate takes the dispatcher's
    machine-wide admission lock and records the resumes it admits in the
    reservation ledger, so a dispatch racing this resume cannot spend the
    same slots before these clients are live."""
    entries = result["resume"]
    slots = []
    for entry in entries:
        cls = session_dispatch.recorded_class(directory, entry["tag"])
        entry["class"] = cls
        # A resumed architect counts toward the architects' cap like a new one.
        # A resumed task counts toward the tasks' cap the same way.
        role = session_dispatch.recorded_role(directory, entry["tag"])
        architect = role == "architect"
        label = "(free)" if cls == session_dispatch.FREE else ""
        if architect:
            label = f"(architect, {cls})"
        slots.append(
            session_dispatch.Slot(
                resume_command(entry["tag"]),
                cls,
                label,
                issue=entry["tag"],
                architect=architect,
                role=role,
            )
        )
    gated = session_dispatch.gate(
        slots, directory, over_budget=over_budget, reserve=reserve
    )
    admitted = {id(slot) for slot in gated.admitted}
    why = {id(slot): reason for slot, reason in gated.held}
    result["resume"] = [e for e, s in zip(entries, slots) if id(s) in admitted]
    result["held"] = [
        {**e, "reason": why[id(s)]} for e, s in zip(entries, slots) if id(s) in why
    ]
    clients = [gated.clients] if gated.clients else []
    return gated.notes + session_dispatch.held_lines(gated) + clients


def summarize(result: dict) -> str:
    """One human line."""
    parts = [
        f"fleet-resume | {result['in_flight']} in flight",
        f"{len(result['resume'])} to resume",
        f"{len(result['skipped_already_live'])} already live",
    ]
    if result.get("held"):
        parts.append(f"{len(result['held'])} held by the machine gate")
    if result["unrecognized_identifier"]:
        parts.append(f"{len(result['unrecognized_identifier'])} unrecognized")
    if result.get("opened") is not None:
        parts.append(f"{result['opened']} opened")
        unmarked = result.get("unmarked") or []
        if unmarked:
            # NAME them, and count them correctly. This used to interpolate the
            # list itself into a slot reading "N could not be marked", so the
            # summary printed a raw Python list repr where a count belonged.
            parts.append(f"{len(unmarked)} could not be marked: {', '.join(unmarked)}")
        # The silent path, and the one that actually bit: tabs opened but no
        # tty came back, so nothing was marked and `unmarked` was empty too —
        # a clean-looking summary over a total mark failure. Report the
        # shortfall on its own, because an empty `unmarked` is otherwise
        # indistinguishable from complete success.
        missing = result.get("no_tty") or []
        if missing:
            # Phrased against what was REQUESTED, not asserted as "opened".
            # Absence from `pairs` covers two cases — a tab that opened but
            # whose tty did not parse, and a tab that never opened at all
            # (osascript aborted, or returned nothing) — and this line cannot
            # tell them apart. Claiming "opened" would also contradict the
            # "N opened" it sits beside, which counts only what parsed.
            # Omit the denominator when it is unknown rather than defaulting it
            # to the numerator — "N of N requested" would assert that EVERY
            # requested tab failed, which is the same species of unverified
            # claim this rewording removed from the previous version.
            requested = result.get("requested")
            scope = f" of {requested} requested" if requested else ""
            parts.append(
                f"{len(missing)}{scope} produced no tty, so "
                f"nothing was marked for: {', '.join(missing)}"
            )
    return " | ".join(parts)


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="fleet_resume.py",
        description=(
            "Open an iTerm tab per in-flight Linear issue and resume its "
            "session there. Read-only unless --apply is passed."
        ),
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="actually open the tabs (without this, prints the plan and exits)",
    )
    parser.add_argument(
        "--over-budget",
        action="store_true",
        help="resume past the machine checks (the total still binds)",
    )
    parser.add_argument("--state-dir", type=Path, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv[1:])

    api_key = _env("DROPSET_LINEAR_API_KEY")
    project_id = linear_project()

    result = plan(api_key, project_id)
    # Gated in the read-only plan too: the probe only reads, and the plan is
    # where the operator sees what `fleet go` would hold.
    gated = []
    if result["resume"]:
        directory = args.state_dir or session_dispatch.state_dir()
        gated = admit(result, directory, args.over_budget, reserve=args.apply)
    else:
        result["held"] = []
    # The roll-call: a merged In Review session is reopened like any other,
    # and says so, since it will ask for its state transition.
    unannotated = annotate_merged(result["resume"] + result["held"])
    if unannotated:
        gated.append(unannotated)
    gated += [
        f"{e['tag']}: {e['note']}"
        for e in result["resume"] + result["held"]
        if e.get("note")
    ]
    if args.apply and result["resume"]:
        tags = [entry["tag"] for entry in result["resume"]]
        try:
            pairs = open_tabs(tags, args.state_dir)
        except iterm_api.ItermUnavailable as exc:
            # Best effort is the bar, and the operator loses the convenience
            # rather than the information: name every verb that went UNTYPED so
            # the fleet can be brought back by hand.
            #
            # Only the tags NOT resumed, not every tag. This used to list the
            # whole batch, so a mid-batch driver failure told the operator to
            # re-resume sessions that were already open and running — a
            # double-resume of the first k issues, which is the expensive
            # direction: two agents on one branch.
            #
            # `unfinished()` owns the arithmetic rather than this caller deriving
            # it from `len(exc.ttys)`. The length alone answers the wrong
            # question: a tab the driver reached but could not type into also
            # needs re-running, and reading it as resumed meant that issue
            # silently never got an agent at all — quieter, and worse, than the
            # double-resume being fixed.
            pending = set(exc.unfinished(len(tags)))
            resumed = [tag for n, tag in enumerate(tags) if n not in pending]
            remaining = [tag for n, tag in enumerate(tags) if n in pending]
            lines = [str(exc)]
            if resumed:
                lines.append(
                    f"  {len(resumed)} session(s) were already resumed — do "
                    "NOT re-run these (they carry no attend mark, since marking "
                    "happens after the batch):"
                )
                lines += [f"    {resume_command(tag)}" for tag in resumed]
            if remaining:
                lines.append("  run these by hand:")
                lines += [f"    {resume_command(tag)}" for tag in remaining]
            raise FleetResumeError("\n".join(lines)) from exc
        unmarked = [tag for tag, tty in pairs if not mark_attention(tty)]
        result["opened"] = len(pairs)
        result["unmarked"] = unmarked
        # A tab whose tty never came back is unreachable for marking, and its
        # absence from `pairs` also kept it out of `unmarked` — so a total
        # tty-parse failure reported "0 opened" and no mark complaint at all,
        # over a window full of freshly opened tabs. Track the shortfall
        # explicitly against what was REQUESTED rather than inferring it from
        # what parsed.
        resolved = {tag for tag, _ in pairs}
        result["no_tty"] = [tag for tag in tags if tag not in resolved]
        result["requested"] = len(tags)
    elif args.apply:
        result["opened"] = 0
        result["unmarked"] = []
        result["no_tty"] = []
        result["requested"] = 0

    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    for line in gated:
        print(f"fleet-resume: {line}", file=sys.stderr)
    if not args.apply:
        print("(read-only: pass --apply to open the tabs)", file=sys.stderr)
    print(summarize(result), file=sys.stderr)
    return 0


def main() -> int:
    try:
        return run(sys.argv)
    except FleetResumeError as exc:
        print(f"fleet-resume: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
