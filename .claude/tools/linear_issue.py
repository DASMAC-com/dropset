#!/usr/bin/env python3
"""Zero-echo Linear issue BODY operations: read, append, tick, file, search.

**Why this exists.** The Linear MCP echoes the *entire stored issue body* on
every write — including a write that sends no body at all. The cost is fixed
per call, ``patch`` does not shrink it, and it scales with the body as stored,
so it compounds on an issue that accumulates. Measured across sessions that
were each fully compliant with the per-call conventions:

===========  =====================  =====================================
session      writes                 approx cost
===========  =====================  =====================================
a684162a     7 ``save_issue``       20.5k — top sink; ~3.6k each
17a8f772     6 ``save_issue``       6.7k — five of the eight largest
90b46d55     6 ``save_issue``       19.7k — five of the six largest
9e685c03     6 appends, one issue   echoes growing to 6.2k, 6.9k, 7.7k
===========  =====================  =====================================

Every one of those sessions followed the rules: bodies fetched once, ticks
folded into one call, ``patch`` used for partial edits. The cost is structural,
so it wants a tool rather than more discipline.

**The mechanism**, and the carve-out ``trim_levers.py`` already holds and
``docs/conventions/linear-patch.md`` already licenses: do the
read-modify-write *inside this process*, so the stored body is fetched, grown
and sent back without ever reaching a transcript. An ``append`` enlarges the
body, so through the MCP each append echoes everything the previous ones added
— the cost is quadratic in the number of appends, not linear. Batching is not
always available, because appends are often genuinely separated in time.

**Scope boundary — this tool does BODIES.** Non-body field writes, the
workflow state included, belong to ``board_batch.py``, which already resolves
a state name to its UUID and validates the team prefix::

    board_batch.py state --id ENG-123 --state "In Review"

Splitting on that line is deliberate: a second implementation of the state
resolution would be a place for the two to disagree. The one exception is
``tick``, whose state move must ride the **same** write as its ticks — a tick
that landed without its state move, or the reverse, is the half-applied save
the MCP's atomic ``patch`` existed to prevent — and which resolves the name
with the ``create`` path's resolver, not a third one.

Subcommands::

    linear_issue.py read   --out body.md ENG-123   # linear_patch.py's reader
    linear_issue.py comments --out comments.md ENG-123   # count + size only
    linear_issue.py comments --out c.md --grep 'scope' ENG-123   # + matches
    linear_issue.py comments --out c.md --headings ENG-123   # + heading map
    linear_issue.py comments --out c.md --since-file s.txt ENG-123  # new only
    linear_issue.py state  ENG-123 ENG-124   # state, type, milestone; no body
    linear_issue.py append --id ENG-123 --file notes.md
    linear_issue.py spec   --id ENG-123 --file spec.md   # one section, replaced
    linear_issue.py tick   --id ENG-123 --box "Part 1 text" --box "Part 2 text"
    linear_issue.py tick   --id ENG-123 --box-file boxes.txt   # one per line
    linear_issue.py find   --query "reference price" --limit 5
    linear_issue.py find   --query "first title" --query "second title"
    linear_issue.py find   --queries-file titles.txt   # one per line
    linear_issue.py create --title "…" --body-file body.md \
        --state Backlog --milestone "Session pending"
    linear_issue.py create --title "…" --body-file body.md \
        --verb chore --substrate anthropic     # → "[Chore/Anthropic] …"
    linear_issue.py create --title "…" --body-file body.md \
        --state Backlog --milestone "Session pending" --parent ENG-123
    linear_issue.py create --body-dir bodies/ --parent ENG-123 \
        --state Backlog --milestone "Session pending"   # one issue per *.md

A ``--body-dir`` file opens with a header block, ended by a blank line::

    title: Claude: Give the tool a read
    priority: Medium

    **Lever**: …

``priority`` (header or ``--priority``) is Linear's 0-4 or its name —
``none``, ``urgent``, ``high``, ``medium``, ``low``, any case.
``--claude-urgent`` files a title carrying the ``Claude:`` mark at Urgent
when no priority is stated for it: Claude work merges ahead of other work. A
stated priority, header or flag, still wins. The ``ratify-staged`` filing
step passes it.

``create`` is the filer for the **bulk** callers, whose bodies are long by
design because the fold convention asks for a part and a fingerprint per
finding — which is exactly where the echo is worst. One audit session's nine
``save_issue`` calls cost ≈22.8k and supplied six of its eight largest single
results; a scheduler session absorbing follow-ups made 27 for ≈30.1k. State,
milestone and priority are parameters so one filer serves an advisor session
(Backlog + ``Session pending``), a planning follow-up (Backlog + a priority),
and anything else that files in bulk.

``read`` follows its size line with the issue's spec tree, titles only: a
``parent <id> <title>`` line and a ``child <id> <title>`` line each, or one
``tree: no parent, no children``, so a session finds its parent and siblings
without a title search.

The rest print ONE line of accounting on success; ``find`` prints its rows —
grouped under a ``## <query> — N match(es)`` heading per query when it is given
more than one, so a filer's whole title-dedup sweep is one call rather than one
round per candidate.
``--dry-run`` reports what would happen and writes nothing.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import textwrap

import estimate_field
import grows_field
import issue_title
import linear_api
import linear_patch

#: Cap on a ``find`` page. A title-only projection is cheap in a way the MCP's
#: full issue objects never are, but a cap still beats an unbounded scan.
MAX_FIND = 100

#: The verb half of a ``[<Verb>/<Substrate>]`` title token, lowercased input to
#: canonical spelling. ``Operator`` is the one verb with no substrate half.
TOKEN_VERBS = {
    "task": "Task",
    "chore": "Chore",
    "architect": "Architect",
    "operator": "Operator",
}
TOKEN_SUBSTRATES = {"bedrock": "Bedrock", "anthropic": "Anthropic"}


class LinearIssueError(Exception):
    """A failure worth one clean stderr line, never a traceback."""


def parse_priority(raw: str) -> int:
    """A ``priority`` given as Linear's 0-4 or a name (``Medium``), as 0-4.

    The scale and its names are `board_batch.normalize_priority`'s, so the
    filer and the batch writer accept the same words. The import is local
    because `board_batch` imports this module.
    """
    import board_batch

    value: int | str = raw.strip()
    if value.isascii() and value.isdecimal():
        value = int(value)
    try:
        return board_batch.normalize_priority(value)
    except board_batch.BoardBatchError as err:
        raise LinearIssueError(str(err)) from None


def _priority_arg(raw: str) -> int:
    """`parse_priority` as an argparse ``type``, so a bad word is a usage error."""
    try:
        return parse_priority(raw)
    except LinearIssueError as err:
        raise argparse.ArgumentTypeError(str(err)) from None


#: The token a filing carries when the caller names neither half. Written out,
#: never elided: the ``issue`` verb reads its role and substrate from every
#: title and refuses one with no token.
DEFAULT_TOKEN = "[Task/Bedrock]"


def title_token(verb: str | None, substrate: str | None) -> str:
    """The ``[<Verb>/<Substrate>]`` token a title leads with.

    A token is always **whole**: a half-token would silently change meaning
    the day a verb's default substrate flips, so one of the pair without the
    other is refused. Naming neither writes `DEFAULT_TOKEN`, the same token
    ``--verb task --substrate bedrock`` writes. ``[Operator]`` marks work with
    no agent, so it takes no substrate.
    """
    if verb is None and substrate is None:
        return DEFAULT_TOKEN
    canon_verb = TOKEN_VERBS.get((verb or "").strip().lower())
    if verb is not None and canon_verb is None:
        raise LinearIssueError(
            f"unknown --verb {verb!r} — have: {', '.join(TOKEN_VERBS.values())}"
        )
    canon_sub = TOKEN_SUBSTRATES.get((substrate or "").strip().lower())
    if substrate is not None and canon_sub is None:
        raise LinearIssueError(
            f"unknown --substrate {substrate!r} — have: "
            f"{', '.join(TOKEN_SUBSTRATES.values())}"
        )
    if canon_verb == "Operator":
        if canon_sub is not None:
            raise LinearIssueError(
                "--verb operator takes no --substrate: [Operator] has no agent"
            )
        return "[Operator]"
    if canon_verb is None or canon_sub is None:
        raise LinearIssueError(
            "--verb and --substrate go together: a token is always whole"
        )
    return f"[{canon_verb}/{canon_sub}]"


#: The priority ``--claude-urgent`` gives a ``Claude:`` title with none
#: stated: Linear's 1, Urgent.
CLAUDE_PRIORITY = 1


def leads_with_token(title: str) -> bool:
    """Does ``title`` open with a whole issue token, or a no-agent mark
    (``[Operator]``, ``[Discussion]``) the filer keeps verbatim?"""
    match = re.match(r"\s*\[([A-Za-z]+)(?:/([A-Za-z]+))?\]", title)
    if match is None:
        return False
    verb, half = match.group(1).lower(), (match.group(2) or "").lower()
    if verb in ("operator", "discussion"):
        return not half
    return verb in TOKEN_VERBS and half in TOKEN_SUBSTRATES


def _post(api_key: str, query: str, variables: dict) -> dict:
    return linear_api.post(api_key, query, variables, error=LinearIssueError)


_BODY_QUERY = """
query IssueBody($id: String!) {
  issue(id: $id) { id identifier url description state { type } }
}
"""

_BODY_MUTATION = """
mutation SetBody($id: String!, $description: String!) {
  issueUpdate(id: $id, input: { description: $description }) {
    success
    issue { identifier url }
  }
}
"""

_FIND_QUERY = """
query FindIssues($filter: IssueFilter, $first: Int!) {
  issues(filter: $filter, first: $first) {
    nodes { identifier title }
  }
}
"""


def fetch_issue_body(api_key: str, identifier: str) -> dict:
    """The stored body, fetched into this process and never printed.

    ``issue(id:)`` accepts the human ``ENG-###`` identifier as well as the
    UUID, which is what lets a session pass the tag it already knows instead of
    resolving one first.
    """
    data = _post(api_key, _BODY_QUERY, {"id": identifier})
    issue = data.get("issue") or {}
    if not issue.get("id"):
        raise LinearIssueError(f"no issue {identifier}")
    return issue


def append_body(api_key: str, identifier: str, text: str, *, dry_run: bool) -> str:
    """Append to an issue body without the stored body reaching a transcript."""
    addition = text.strip("\n")
    if not addition.strip():
        raise LinearIssueError("refusing to append empty text")
    check_grows(addition)
    check_estimate(addition)

    if dry_run:
        return f"WOULD APPEND to {identifier} | {len(addition)} char(s)"

    issue = fetch_issue_body(api_key, identifier)
    stored = issue.get("description") or ""
    # One blank line between the stored body and the addition, never two, and
    # none at all when the issue was filed without a body.
    body = f"{stored.rstrip()}\n\n{addition}\n" if stored.strip() else f"{addition}\n"

    data = _post(api_key, _BODY_MUTATION, {"id": issue["id"], "description": body})
    result = data.get("issueUpdate") or {}
    if not result.get("success"):
        raise LinearIssueError(f"the body write for {identifier} reported failure")
    return (
        f"APPENDED to {issue['identifier']} | {len(addition)} char(s) | "
        f"body now {len(body)} char(s)"
    )


#: The architect's one durable spec copy is the body section between these two
#: lines. Measured: architects appended each whole draft to the body and then
#: posted the agreed spec as a comment, leaving two or three stale copies
#: (one body grew to 74k), every one paid again on each later read or echo.
SPEC_HEADING = "# Design spec"
SPEC_END = "End of design spec."


def _is_fence(line: str) -> bool:
    return line.lstrip().startswith(("```", "~~~"))


def _fence_count(text: str) -> int:
    return sum(1 for ln in text.splitlines() if _is_fence(ln))


def replace_spec_section(stored: str, spec: str) -> tuple[str, str]:
    """``stored`` with its one spec section replaced by ``spec``, or appended.

    Returns the new body and ``"REPLACED"`` or ``"APPENDED"``. Refuses rather
    than guesses: a second spec heading, a heading with no end line after it,
    or spec text carrying either marker line.
    """
    text = spec.strip("\n")
    if not text.strip():
        raise LinearIssueError("refusing to write an empty spec")
    if any(ln.rstrip() in (SPEC_HEADING, SPEC_END) for ln in text.splitlines()):
        raise LinearIssueError(
            f"the spec file carries a '{SPEC_HEADING}' or '{SPEC_END}' line; "
            "the tool writes both — remove them"
        )
    section = f"{SPEC_HEADING}\n\n{text}\n\n{SPEC_END}"
    lines = stored.splitlines()
    # A marker quoted inside a fenced code block is an example, never the
    # section: only lines outside every fence are candidates.
    # An unbalanced fence would hide a real marker (and so append a second
    # copy, or lose the end line), so either side unbalanced is refused.
    if _fence_count(text) % 2:
        raise LinearIssueError("the spec file has an unclosed code fence")
    live, fenced = [], False
    for ln in lines:
        if _is_fence(ln):
            fenced = not fenced
        live.append(not fenced)
    if fenced:
        raise LinearIssueError(
            "the stored body has an unclosed code fence; close it by hand first"
        )
    heads = [i for i, ln in enumerate(lines) if live[i] and ln.rstrip() == SPEC_HEADING]
    if len(heads) > 1:
        raise LinearIssueError(
            f"the body has {len(heads)} '{SPEC_HEADING}' headings; fold them "
            "into one by hand first"
        )
    if not heads:
        body = f"{stored.rstrip()}\n\n{section}\n" if stored.strip() else section + "\n"
        return body, "APPENDED"
    start = heads[0]
    end = next(
        (
            i
            for i in range(start + 1, len(lines))
            if live[i] and lines[i].rstrip() == SPEC_END
        ),
        None,
    )
    if end is None:
        raise LinearIssueError(
            f"the body's '{SPEC_HEADING}' has no '{SPEC_END}' line after it"
        )
    body = "\n".join(lines[:start] + section.splitlines() + lines[end + 1 :])
    return body.rstrip("\n") + "\n", "REPLACED"


def write_spec(api_key: str, identifier: str, spec: str, *, dry_run: bool) -> str:
    """Replace (or first write) the issue's spec section, zero echo.

    A closed design's spec is never rewritten: its children append findings
    after the section, and a rewrite is a new design. The refusal holds under
    a dry run too, and has no override.
    """
    issue = fetch_issue_body(api_key, identifier)
    state = (issue.get("state") or {}).get("type")
    if state in TERMINAL_STATE_TYPES:
        raise LinearIssueError(
            f"{issue['identifier']} is {state}: a closed design's spec is not "
            "rewritten — append findings after it (linear_issue.py append), "
            "or file a new design to rewrite it"
        )
    stored = issue.get("description") or ""
    body, action = replace_spec_section(stored, spec)
    if dry_run:
        return (
            f"WOULD SPEC {action} in {issue['identifier']} | "
            f"body {len(stored)} -> {len(body)} char(s)"
        )
    data = _post(api_key, _BODY_MUTATION, {"id": issue["id"], "description": body})
    if not (data.get("issueUpdate") or {}).get("success"):
        raise LinearIssueError(f"the body write for {identifier} reported failure")
    return (
        f"SPEC {action} in {issue['identifier']} | "
        f"body {len(stored)} -> {len(body)} char(s)"
    )


_TICK_QUERY = """
query TickIssue($id: String!) {
  issue(id: $id) {
    id identifier description
    state { name type }
    team { states { nodes { id name } } }
  }
}
"""

_TICK_MUTATION = """
mutation Tick($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) { success }
}
"""


class _WriteFailed(LinearIssueError):
    """The tick's write failed — the one failure a re-fetch can cure."""


#: State types a tick never moves the issue out of, and whose spec section
#: ``write_spec`` never rewrites.
TERMINAL_STATE_TYPES = frozenset({"completed", "canceled"})

_BOX = re.compile(r"^(\s*[-*] \[)([ xX])(\] )(.*)$")
# Linear stores a typed `ENG-###` as a link to the issue; a box is matched on
# its text with that markup folded back to the bare tag, so a tag-bearing box
# needs no special path.
# A `--box` text pasted with its own checkbox marker, in any form.
_BOX_PREFIX = re.compile(r"^\s*[-*] \[[ xX]\] ")
_MENTION_LINK = re.compile(r"\[([A-Z]+-\d+)\]\([^)]*\)")
_MENTION_URL = re.compile(r"https://linear\.app/[^/\s]+/issue/([A-Z]+-\d+)[^\s)]*")
# Code-span and emphasis markers, folded out of both sides so a box that opens
# with a backtick matches a text typed without one (a quoted backtick trips the
# compound-shell guard). An underscore counts only at a word edge, so
# `snake_case` keeps its own.
_MARKUP = re.compile(r"[`*]|(?<!\w)_+|_+(?!\w)")


def _normalize(text: str) -> str:
    text = _MENTION_LINK.sub(r"\1", text)
    text = _MENTION_URL.sub(r"\1", text)
    text = _MARKUP.sub("", text)
    return " ".join(text.split())


def tick_boxes(body: str, boxes: list[str]) -> tuple[str, int, int]:
    """Tick each named checklist box in ``body``.

    Returns ``(new body, ticked, already ticked)``. Matching is per line on the
    box's text, mention, code-span and emphasis markup folded and whitespace
    collapsed — an exact match first, else a prefix, else a substring. A text
    names as many boxes as it is passed times, and
    must match exactly that many: more matches is ambiguous, fewer is a box
    that is not there, and two texts may not claim one box. A prefix counts
    ticked boxes too, so ``Part 1`` never lands on ``Part 12`` because the
    ``Part 1`` box was already ticked. Every box is resolved before any is
    ticked, so a refusal leaves the body untouched.
    """
    lines = body.split("\n")
    parsed = [(i, _BOX.match(line)) for i, line in enumerate(lines)]
    found = [(i, m) for i, m in parsed if m]

    wanted: dict[str, int] = {}
    for box in boxes:
        key = _normalize(_BOX_PREFIX.sub("", box))
        if not key:
            raise LinearIssueError("refusing to tick a blank box text")
        wanted[key] = wanted.get(key, 0) + 1

    to_tick: list[int] = []
    claimed: dict[int, str] = {}
    already = 0
    for key, count in wanted.items():
        hits = [(i, m) for i, m in found if _normalize(m.group(4)) == key]
        if not hits:
            hits = [(i, m) for i, m in found if _normalize(m.group(4)).startswith(key)]
        if not hits:
            hits = [(i, m) for i, m in found if key in _normalize(m.group(4))]
        if not hits:
            raise LinearIssueError(f"no checklist box reads {key!r}")
        if len(hits) != count:
            raise LinearIssueError(
                f"{len(hits)} box(es) read {key!r} but it was named {count} "
                "time(s) — name it once per box, or quote more of it"
            )
        for i, _ in hits:
            if i in claimed:
                raise LinearIssueError(
                    f"{key!r} and {claimed[i]!r} both name one box — quote more of it"
                )
            claimed[i] = key
        open_hits = [i for i, m in hits if m.group(2) == " "]
        already += len(hits) - len(open_hits)
        to_tick.extend(open_hits)

    for i in to_tick:
        m = _BOX.match(lines[i])
        lines[i] = f"{m.group(1)}x{m.group(3)}{m.group(4)}"
    return "\n".join(lines), len(to_tick), already


def _tick_once(
    api_key: str,
    identifier: str,
    boxes: list[str],
    state: str | None,
    dry_run: bool,
    reclaim: bool = False,
) -> str:
    data = _post(api_key, _TICK_QUERY, {"id": identifier})
    issue = data.get("issue") or {}
    if not issue.get("id"):
        raise LinearIssueError(f"no issue {identifier}")
    stored = issue.get("description") or ""
    body, ticked, already = tick_boxes(stored, boxes) if boxes else (stored, 0, 0)

    current = issue.get("state") or {}
    plan = [f"{ticked} box(es) ticked", f"{already} already ticked"]
    update: dict = {}
    if ticked:
        update["description"] = body
    if state and current.get("name", "").lower() != state.lower():
        if current.get("type") in TERMINAL_STATE_TYPES:
            plan.append(f"state left at {current.get('name')} (terminal)")
        elif (
            not reclaim
            and current.get("name", "").lower() == "in review"
            and state.lower() == "in progress"
        ):
            # A tick after the enqueue (deferred boxes) must not walk the issue
            # back; the same guard the terminal states get, said in the line.
            plan.append("state write skipped: left at In Review (not moved back)")
        else:
            nodes = (((issue.get("team") or {}).get("states")) or {}).get("nodes") or []
            update["stateId"] = _resolve_named(nodes, state, "workflow state")
            plan.append(f"state {current.get('name')} → {state}")
    elif state:
        plan.append(f"state already {current.get('name')}")

    verb = "WOULD TICK" if dry_run else "TICKED"
    if not update:
        return f"NOTHING TO WRITE for {issue['identifier']} | {', '.join(plan)}"
    if dry_run:
        return f"{verb} {issue['identifier']} | {', '.join(plan)}"
    try:
        result = _post(api_key, _TICK_MUTATION, {"id": issue["id"], "input": update})
    except LinearIssueError as exc:
        raise _WriteFailed(str(exc)) from exc
    if not (result.get("issueUpdate") or {}).get("success"):
        raise _WriteFailed(f"the tick write for {identifier} reported failure")
    return f"{verb} {issue['identifier']} | {', '.join(plan)}"


def tick(
    api_key: str,
    identifier: str,
    boxes: list[str],
    *,
    state: str | None = "In Progress",
    dry_run: bool = False,
    reclaim: bool = False,
) -> str:
    """Tick checklist boxes and move the state, in one zero-echo write.

    The default In Progress write never moves an issue back from In Review (a
    tick after the enqueue must not); ``reclaim`` — an explicit ``--state`` on
    the CLI — lifts that guard, as ``review-pr`` step 1's re-entry needs.

    The body and the state change ride one ``issueUpdate``, so a tick never
    lands without its state move or the reverse. A box that cannot be resolved
    is refused before anything is written. A failed **write** (a transport
    error or ``success: false``) re-fetches once, rebuilds from the fresh body
    and retries once, then stops and leaves the issue alone; a write that
    landed but whose answer was lost re-reads as ``NOTHING TO WRITE``. A
    resolution refusal is not retried: re-reading the body it was just read
    from cannot change it.

    **Concurrency is ``append``'s, not compare-and-swap.** The body is read and
    written back in one call, milliseconds apart, and Linear's API has no
    conditional write — so an edit landing inside that window is overwritten,
    as with ``append``. That window replaces a worse one: the MCP ``patch``
    flow built its ops from a body held since session start. A write that
    moves only the state never sends ``description`` at all.
    """
    try:
        return _tick_once(api_key, identifier, boxes, state, dry_run, reclaim)
    except _WriteFailed:
        pass
    try:
        return (
            _tick_once(api_key, identifier, boxes, state, dry_run, reclaim)
            + " | retried once"
        )
    except _WriteFailed as second:
        raise LinearIssueError(
            f"{second} — failed twice; leaving {identifier} alone"
        ) from second


def find(
    api_key: str,
    *,
    query: str,
    project_id: str | None,
    state: str | None,
    limit: int,
) -> list[str]:
    """``identifier + title`` lines, for a dedup probe.

    The MCP has no title-only projection, so a *compliant* dedup probe — a
    distinctive phrase, a project and state filter, ``limit: 5`` — still cost
    ~1.9k: five complete issue objects, each carrying a truncated description
    plus the full scalar set, to answer a question the five titles answered on
    their own. ``limit`` bounds the row count and nothing bounds the row width,
    so ~1.9k was the floor for a careful call rather than the price of a
    careless one.
    """
    issue_filter: dict = {"title": {"containsIgnoreCase": query}}
    if project_id:
        issue_filter["project"] = {"id": {"eq": project_id}}
    if state:
        issue_filter["state"] = {"name": {"eq": state}}

    # Floored as well as capped. `--limit 0` sent `first: 0` and a negative sent
    # a negative, both of which come back as a raw GraphQL error rather than the
    # single clean stderr line this module promises.
    data = _post(
        api_key,
        _FIND_QUERY,
        {"filter": issue_filter, "first": max(1, min(limit, MAX_FIND))},
    )
    nodes = ((data.get("issues") or {}).get("nodes")) or []
    return [f"{n.get('identifier')}  {n.get('title')}" for n in nodes]


def find_lines(results: list[tuple[str, list[str]]]) -> list[str]:
    """The stdout lines for a ``find`` over one or more queries.

    One query prints its bare rows, the shape callers already parse. Several
    print a ``## <query> — N match(es)`` heading before each group, the count
    included so an empty group reads as a miss rather than a dropped payload.
    """
    if len(results) == 1:
        return list(results[0][1])
    lines: list[str] = []
    for query, rows in results:
        lines.append(f"## {query} — {len(rows)} match(es)")
        lines.extend(rows)
    return lines


#: Cap on a ``comments`` page. Past it the spill says it was truncated rather
#: than reading as complete.
MAX_COMMENTS = 250

_COMMENTS_QUERY = """
query IssueComments($id: String!, $first: Int!) {
  issue(id: $id) {
    identifier
    comments(first: $first) {
      nodes { body createdAt quotedText resolvedAt parent { id } user { name } }
      pageInfo { hasNextPage }
    }
  }
}
"""


def read_seen(path: str) -> str:
    """The newest comment timestamp a ``--since-file`` recorded, else ``""``."""
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except (OSError, UnicodeDecodeError):
        return ""


def write_seen(path: str, stamp: str) -> None:
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(stamp + "\n")
    except OSError as exc:
        raise LinearIssueError(f"cannot write {path}: {exc}") from exc


def render_comments(nodes: list) -> str:
    """The spill file's markdown: one ``## Comment N`` heading per comment.

    Oldest first, so a thread reads in order. An inline (anchored) comment
    carries its quoted description text as a blockquote, since that anchor is
    usually what makes it an acceptance criterion.
    """
    blocks = comment_blocks(nodes)
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def comment_blocks(nodes: list) -> list[str]:
    """One rendered block per comment, oldest first; `render_comments` joins."""
    ordered = sorted(nodes, key=lambda n: str(n.get("createdAt") or ""))
    blocks: list[str] = []
    for index, node in enumerate(ordered, start=1):
        author = ((node.get("user") or {}).get("name")) or "(unknown)"
        tags = [str(node.get("createdAt") or "(undated)")]
        if node.get("parent"):
            tags.append("reply")
        if node.get("resolvedAt"):
            tags.append("resolved")
        lines = [f"## Comment {index} — {author}, {', '.join(tags)}", ""]
        quoted = (node.get("quotedText") or "").strip()
        if quoted:
            lines += [f"> {q}" for q in quoted.splitlines()] + [""]
        lines.append(str(node.get("body") or "").rstrip("\n"))
        blocks.append("\n".join(lines))
    return blocks


def spill_comments(
    api_key: str,
    identifier: str,
    out: str,
    grep: str | None = None,
    headings: bool = False,
    since_file: str | None = None,
) -> str:
    """Write an issue's comments to ``out``; return a count-and-size line.

    With ``since_file``, only comments newer than the timestamp that file
    holds are spilled (all of them when it is absent), and the file then
    advances to the newest comment seen: a round's read-back of an unchanged
    thread prints ``no new comments`` and leaves ``out`` alone. An
    architect spec loop keeps it beside the spec's round counter
    (``<scratch>/<spec>.seen``).

    With ``grep``, the line is followed by the paragraphs matching it (see
    `grep_paragraphs`), so a session after one scope line of a long thread
    reads that line and never the file. With ``headings``, it is followed by
    the file's heading map instead (`comment_outline`), the start for a
    large spill whose sections a broad ``--grep`` would flood.

    The MCP ``list_comments`` returns every comment object whole, and it lands
    early in a session (at ``init-pr``), so it is replayed on every later turn
    — measured at about 7.6k over two calls in each of three task sessions,
    whose issues mostly carried no comment at all. The count is the answer
    most of the time: at ``0`` nothing need be read. The file is written even
    then, so a later skill (``review-pr``) reuses the spill instead of asking
    again.
    """
    if grep is not None:
        grep_paragraphs([], grep)  # a bad pattern refuses before the fetch
        if since_file is not None:
            raise LinearIssueError(
                "--since-file and --grep do not combine: the stamp would "
                "consume comments the grep never showed"
            )
    data = _post(api_key, _COMMENTS_QUERY, {"id": identifier, "first": MAX_COMMENTS})
    issue = data.get("issue") or {}
    if not issue.get("identifier"):
        raise LinearIssueError(f"no issue {identifier}")
    page = issue.get("comments") or {}
    nodes = page.get("nodes") or []
    if since_file is not None:
        seen = read_seen(since_file)
        newest = max((str(n.get("createdAt") or "") for n in nodes), default="")
        nodes = [n for n in nodes if str(n.get("createdAt") or "") > seen]
        if not nodes:
            return f"COMMENTS {issue['identifier']}: no new comments"
    text = render_comments(nodes)
    try:
        os.makedirs(os.path.dirname(out) or ".", mode=0o700, exist_ok=True)
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as exc:
        raise LinearIssueError(f"cannot write {out}: {exc}") from exc
    if since_file is not None and newest > seen:
        # Only after the spill landed, so a failed write loses nothing.
        write_seen(since_file, newest)
    more = (
        f" (TRUNCATED at {MAX_COMMENTS}; more exist)"
        if (page.get("pageInfo") or {}).get("hasNextPage")
        else ""
    )
    size = len(text.encode("utf-8"))
    line = (
        f"COMMENTS {issue['identifier']} -> {out}: "
        f"{len(nodes)} comment(s), {size} bytes{more}"
    )
    if headings:
        return "\n".join([line, *comment_outline(comment_blocks(nodes))])
    if grep is None:
        return line
    hits = grep_paragraphs(comment_blocks(nodes), grep)
    shown = hits[:MAX_GREP_PARAGRAPHS]
    tail = (
        [f"... {len(hits) - len(shown)} more matching paragraph(s) in {out}"]
        if len(hits) > len(shown)
        else []
    )
    head = f"{line}; {len(hits)} paragraph(s) match {grep!r}"
    return "\n\n".join([head, *shown, *tail])


def comment_outline(blocks: list[str]) -> list[str]:
    """The spill file's heading map: ``<line>:<indent><heading> | <size> B``.

    ``blocks`` is `comment_blocks`' output, and the line numbers are the
    spill file's, so a reader slices it with ``Read`` offset/limit from here
    rather than hand-grepping a 60 KB thread for its sections. Each
    ``Comment N`` line is placed from the block's position, never re-parsed,
    and a heading inside a body is bounded by its own comment: a body's
    ``# Spec`` never swallows the comments after it. Sizes follow
    ``planning_doc.py --headings`` (UTF-8 bytes, newlines counted, a parent
    holding its subsections).
    """
    import read_result

    out: list[str] = []
    start = 0
    for block in blocks:
        lines = block.split("\n")
        out.append(f"{start + 1}:{lines[0].lstrip('#').strip()} | {_size(lines)} B")
        body = lines[1:]
        heads = list(read_result.iter_headings(body))
        top = min((d for _, d, _ in heads), default=1)
        for n, (i, depth, text) in enumerate(heads):
            end = next((j for j, d, _ in heads[n + 1 :] if d <= depth), len(body))
            indent = "  " * (depth - top + 1)
            out.append(f"{start + i + 2}:{indent}{text} | {_size(body[i:end])} B")
        start += len(lines) + 1  # the blank line `render_comments` joins with
    return out


def _size(lines: list[str]) -> int:
    return sum(len(line.encode("utf-8")) + 1 for line in lines)


#: Cap on the paragraphs ``comments --grep`` prints. A pattern loose enough to
#: pass it wants narrowing, not a transcript-sized echo; the rest stay in the
#: spill file.
MAX_GREP_PARAGRAPHS = 12


def grep_paragraphs(blocks: list[str], pattern: str) -> list[str]:
    """The blank-line-separated paragraphs of ``blocks`` matching ``pattern``.

    ``blocks`` is `comment_blocks`' output. Case-insensitive. Each hit is
    prefixed with its ``Comment N``, so one line of a long thread is readable
    without the file. The label comes from the block's position, never from
    re-parsing headings: a body that quotes a spill (``## Comment 9 …``)
    would otherwise relabel every paragraph after it. A block's own first
    line, its heading, is never returned.
    """
    try:
        regex = re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise LinearIssueError(f"bad --grep pattern {pattern!r}: {exc}") from exc
    hits: list[str] = []
    for index, block in enumerate(blocks, start=1):
        body = block.split("\n", 1)[1] if "\n" in block else ""
        for para in re.split(r"\n\s*\n", body):
            para = para.strip("\n")
            if para.strip() and regex.search(para):
                hits.append(f"[Comment {index}] {para}")
    return hits


_RELATIONS_QUERY = """
query IssueRelations($id: String!) {
  issue(id: $id) {
    identifier
    relations(first: 100) { nodes { type relatedIssue { identifier } } }
    inverseRelations(first: 100) { nodes { type issue { identifier } } }
  }
}
"""

# Linear stores a relation once, on its source; the line is phrased from the
# asked issue's side whichever end it sits on.
_RELATION_FORWARD = {
    "blocks": "blocks",
    "related": "related",
    "duplicate": "duplicates",
}
_RELATION_INVERSE = {
    "blocks": "blocked-by",
    "related": "related",
    "duplicate": "duplicated-by",
}


def relation_lines(api_key: str, identifiers: list[str]) -> list[str]:
    """``ENG-### <blocks|blocked-by|related|…> ENG-###`` per relation.

    Replaces the MCP ``get_issue`` with ``includeRelations``, which echoed each
    whole body to read a few edges: a merge's union needs only these lines.
    """
    wanted = list(dict.fromkeys(i.strip() for i in identifiers if i.strip()))
    if not wanted:
        raise LinearIssueError("relations needs at least one identifier")
    lines: list[str] = []
    for ident in wanted:
        issue = (_post(api_key, _RELATIONS_QUERY, {"id": ident})).get("issue") or {}
        if not issue.get("identifier"):
            raise LinearIssueError(f"{ident} did not resolve")
        name = issue["identifier"]
        for node in (issue.get("relations") or {}).get("nodes") or []:
            kind = _RELATION_FORWARD.get(node.get("type"), str(node.get("type")))
            other = (node.get("relatedIssue") or {}).get("identifier")
            lines.append(f"{name} {kind} {other}")
        for node in (issue.get("inverseRelations") or {}).get("nodes") or []:
            kind = _RELATION_INVERSE.get(node.get("type"), str(node.get("type")))
            other = (node.get("issue") or {}).get("identifier")
            lines.append(f"{name} {kind} {other}")
        for page in ("relations", "inverseRelations"):
            if len((issue.get(page) or {}).get("nodes") or []) >= 100:
                lines.append(f"{name} (truncated: {page} hit the 100 cap)")
        if not any(line.startswith(f"{name} ") for line in lines):
            lines.append(f"{name} (no relations)")
    return lines


def issue_state(api_key: str, identifier: str) -> str | None:
    """One issue's workflow state NAME (``In Review``), or ``None`` when the
    issue is not found. A read for a tool's own branch, never a body."""
    line = state_lines(api_key, [identifier])[0]
    parts = line.split(" | ")
    if len(parts) < 2 or parts[1].startswith("(not found"):
        return None
    return parts[1].rsplit(" (", 1)[0]


def _state_query(count: int) -> str:
    """One aliased ``issue(id:)`` lookup per identifier, in one round trip."""
    params = ", ".join(f"$i{n}: String!" for n in range(count))
    fields = "identifier title state { name type } projectMilestone { name }"
    body = "\n".join(f"  i{n}: issue(id: $i{n}) {{ {fields} }}" for n in range(count))
    return f"query IssueStates({params}) {{\n{body}\n}}"


def state_lines(api_key: str, identifiers: list[str]) -> list[str]:
    """``ENG-### | <state> (<type>) | <milestone or —> | <title>`` per issue.

    The question "is this sibling Done?" is answered by a state, never a
    body, yet the only reads to hand (``get_issue``, ``read``) carry the body
    — one session read three full bodies (about 8.1k) to confirm three
    states. The type (``completed`` / ``canceled`` / …) rides along because it,
    not the name, is what pruning and resume key on.
    """
    wanted = list(dict.fromkeys(i.strip() for i in identifiers if i.strip()))
    if not wanted:
        raise LinearIssueError("state needs at least one identifier")
    variables = {f"i{n}": ident for n, ident in enumerate(wanted)}
    try:
        data = _post(api_key, _state_query(len(wanted)), variables)
    except LinearIssueError as exc:
        # One unresolved identifier fails the whole aliased query ("Entity not
        # found"), which would hide the states that did resolve. Fall back to
        # one lookup each so the miss is named and the rest still print.
        # Linear's own wording, matched exactly: a bare "not found" would also
        # catch a transport 404 and print every issue as missing, exit 0.
        if "entity not found" not in str(exc).lower():
            raise
        if len(wanted) == 1:
            return [f"{wanted[0]} | (not found)"]
        return [line for ident in wanted for line in state_lines(api_key, [ident])]
    lines: list[str] = []
    for n, ident in enumerate(wanted):
        issue = data.get(f"i{n}") or {}
        if not issue.get("identifier"):
            lines.append(f"{ident} | (not found)")
            continue
        state = issue.get("state") or {}
        milestone = (issue.get("projectMilestone") or {}).get("name") or "—"
        lines.append(
            f"{issue['identifier']} | {state.get('name')} ({state.get('type')}) | "
            f"{milestone} | {issue.get('title')}"
        )
    return lines


_CREATE_MUTATION = """
mutation Create($input: IssueCreateInput!) {
  issueCreate(input: $input) {
    success
    issue { identifier url }
  }
}
"""

_STATES_QUERY = """
query States($teamId: String!) {
  team(id: $teamId) { states { nodes { id name } } }
}
"""

_MILESTONES_QUERY = """
query Milestones($projectId: String!) {
  project(id: $projectId) { projectMilestones { nodes { id name } } }
}
"""

_PARENT_QUERY = """
query Parent($id: String!) {
  issue(id: $id) { id identifier }
}
"""


def resolve_parent(api_key: str, identifier: str) -> str:
    """The UUID of the governing issue ``identifier``, or a refusal.

    Resolved **before** anything is written, dry runs included, so a
    ``ratify-staged`` filing whose parent does not resolve refuses at its
    first ``create`` with nothing filed: a half-parented set is worse than
    none, since the children of the parent are how a resumed session finds
    the set.
    """
    wanted = identifier.strip().upper()
    if not re.fullmatch(r"[A-Z]+-\d+", wanted):
        raise LinearIssueError(
            f"--parent wants an ENG-### identifier, got {identifier!r}"
        )
    try:
        data = _post(api_key, _PARENT_QUERY, {"id": wanted})
    except LinearIssueError as exc:
        raise LinearIssueError(f"parent {wanted} did not resolve: {exc}") from exc
    issue = data.get("issue") or {}
    if not issue.get("id") or str(issue.get("identifier", "")).upper() != wanted:
        raise LinearIssueError(f"parent {wanted} did not resolve — nothing filed")
    return str(issue["id"])


def _resolve_named(nodes: list, wanted: str, kind: str) -> str:
    """An id for ``wanted``, matched case-insensitively by name.

    An **ambiguous** name is refused rather than silently resolved to the first
    hit. Linear does not enforce unique state or milestone names, and the
    filing skills address both by name — so two milestones called
    `Session pending` (a stale one and a live one, say) would have filed every
    parked finding into whichever the API happened to return first, with no
    signal at all. Refusing costs one clear error; guessing costs a milestone's
    worth of misfiled work that only surfaces when a sweep comes up short.
    """
    lowered = wanted.strip().lower()
    matches = [
        node for node in nodes if str(node.get("name", "")).strip().lower() == lowered
    ]
    if len(matches) > 1:
        ids = ", ".join(sorted(str(node.get("id")) for node in matches))
        raise LinearIssueError(
            f"{len(matches)} {kind}s are named {wanted!r} ({ids}) — resolve the "
            "duplicate in Linear, or pass an id, rather than letting this pick one"
        )
    if matches:
        return str(matches[0]["id"])
    names = ", ".join(sorted(str(n.get("name")) for n in nodes)) or "(none)"
    raise LinearIssueError(f"no {kind} named {wanted!r} — have: {names}")


# A filing naming state Backlog and no milestone enters the curator's review
# pool, and the curator learns of it by message, never by polling the board.
# Every filing skill passes --state, so an omitted one is not guessed at. The
# tool only reminds; messaging is the filing session's act.
CURATOR_REMINDER = (
    "REMINDER: message the curator (curate-<day>, via ListAgents) this "
    "filing; with none live, message the scheduler (schedule-<day>)"
)


#: The parking milestone only a plan session's ratify review may file under
#: (``linear-backlog.md`` → "Which milestones park").
PARKING_MILESTONE = "Session pending"

#: The role a plan session's launch records (`session_dispatch.recorded_role`).
PLAN_ROLE = "architect"


def filing_role(cwd: str | None = None) -> str | None:
    """The role this session's launch recorded, or ``None`` when it has none.

    Read from the substrate marker beside the base checkout, keyed by the
    worktree tag; a base-repo session (every daily verb) has no tag and so no
    role. ``session_dispatch`` is imported here because it imports this
    module.
    """
    import session_dispatch
    import session_metrics

    here = cwd if cwd is not None else os.getcwd()
    tag = session_metrics.tag_from_cwd(here)
    base = session_metrics.base_repo_from_cwd(here)
    if not tag or base is None:
        return None
    try:
        number = session_dispatch.issue_number(tag)
    except ValueError:
        return None
    return session_dispatch.recorded_role(base / session_metrics.SUBSTRATE_DIR, number)


def names_parking(milestones) -> bool:
    """Does any milestone in ``milestones`` name the parking milestone? The
    caller reads the role only then, so a filing with none never touches it."""
    return any(m and m.strip().lower() == PARKING_MILESTONE.lower() for m in milestones)


def check_parking_role(milestones, role: str | None) -> None:
    """Refuse ``Session pending`` from any session that is not a plan session.

    A task or chore session holds no ratify review, and nobody promotes a
    parked row it files, so the row is orphaned; its follow-up goes to Backlog
    with no milestone and a message to the curator. An unset role (a daily verb,
    a launch before markers) is refused too. ``milestones`` is every milestone a
    call would file under, checked before the first write.
    """
    if not names_parking(milestones) or role == PLAN_ROLE:
        return
    who = f"a {role} session" if role else "a session with no recorded role"
    raise LinearIssueError(
        f"{PARKING_MILESTONE!r} is a plan session's alone, and this is {who}: "
        "file with no milestone (--state Backlog) and message the curator"
    )


def check_grows(body: str) -> None:
    """Refuse a malformed ``**Grows**:`` line before anything is filed.

    The shape is `grows_field`'s; checking it here (``create`` and ``append``)
    binds every filer on this path, the scheduler's live-day filing and the
    fold analyst's near-match fold included. Only the shape is checked:
    the size judgment is the curator's review, never a filing refusal.
    """
    try:
        grows_field.check(body)
    except grows_field.GrowsError as err:
        raise LinearIssueError(str(err)) from None


#: A well-formed ``**Estimate**:`` line (``linear-filing.md`` → "The Estimate
#: field"); the tilde may arrive backslash-escaped, as Linear stores it.
ESTIMATE_LINE = re.compile(r"^\*\*Estimate\*\*: \\?~[\d,]+ changed lines\s*$")


def check_estimate(body: str) -> None:
    """Refuse a malformed ``**Estimate**:`` line before anything is filed.

    Only the shape is checked, and a body with no such line passes: whether a
    task carries one, and whether it passes the target, is the filer's and
    the curator's judgment, never a filing refusal.
    """
    for line in body.splitlines():
        if line.startswith("**Estimate**") and not ESTIMATE_LINE.match(line):
            raise LinearIssueError(
                f"malformed Estimate line {line!r}: write "
                "`**Estimate**: ~<n> changed lines`"
            )


def check_part_estimates(body: str) -> None:
    """Refuse a multi-part body filed by hand without one size per part.

    Only the ``create`` command runs it, on a ``--body-file`` and on each
    ``--body-dir`` file (the ratify-staged filing step's forms); ``create_issue``
    and ``append`` do not, so the bump and trim writers size their own parts
    (``estimate_field.check_parts`` holds the rule).
    """
    problem = estimate_field.check_parts(body)
    if problem:
        raise LinearIssueError(problem)


def create_issue(
    api_key: str,
    *,
    team_id: str,
    project_id: str,
    title: str,
    body: str,
    state: str | None = None,
    milestone: str | None = None,
    priority: int | None = None,
    assignee_id: str | None = None,
    verb: str | None = None,
    substrate: str | None = None,
    parent: str | None = None,
    claude_urgent: bool = False,
    dry_run: bool = False,
) -> str:
    """File one issue in a single zero-echo call, and return one line.

    **Why a filer belongs here.** The MCP `save_issue` echoes the whole stored
    body back on a *create* too, which makes it worst for the bulk filers — the
    ones whose bodies are long by design because the fold convention asks for a
    part and a fingerprint per finding. Measured: an audit session's 9
    `save_issue` calls cost ≈22.8k and supplied six of its eight largest single
    results, roughly half of all main-loop result cost; a scheduler session
    absorbing PR follow-ups made 27 calls for ≈30.1k, its top sink, against ≈7k
    for all 26 planning-document writes combined. In every case the echoed
    bytes were content the session had **just authored**, so nothing
    decision-relevant is lost by suppressing them.

    State, milestone and priority are **parameters** rather than constants
    precisely so one filer serves every bulk caller: an advisor session files
    Backlog + `Session pending`, a planning follow-up files Backlog + a
    priority, and `trim_levers.py` keeps its own lever-specific writer for its
    fingerprint lifecycle. All of them go in the **creating** call — filing and
    then amending costs a second full echo and buys nothing.

    Names, not ids, for state and milestone: both are resolved here, which is
    the one thing `board_batch.py fields` deliberately refuses to do for
    `milestone`. That refusal is right for a *field write* (a name reaching
    Linear dies as an unnamed validation error), and a filer that cannot name
    its own milestone would just push the lookup back into the transcript.

    ``verb`` / ``substrate`` prefix the title with its issue token
    (`title_token`; `DEFAULT_TOKEN` when both are omitted), built here so the
    token and the filing stay consistent by construction, as the ``Claude:``
    prefix does.

    ``parent`` files the issue as a sub-issue of its governing issue, the
    ``parentId`` riding the one ``issueCreate`` so an advisor session's filing
    costs no second write. It is resolved even on a dry run (`resolve_parent`).

    ``claude_urgent`` gives a title carrying the ``Claude:`` mark
    `CLAUDE_PRIORITY` (Urgent) when ``priority`` is ``None``; a stated
    priority is kept. The plan line names the default when it applies.
    """
    if not title.strip():
        raise LinearIssueError("--title must not be blank")
    if not body.strip():
        raise LinearIssueError("--body-file must not be empty")
    check_grows(body)
    check_estimate(body)
    # A title that already leads with a well-formed token and names neither
    # flag keeps its own, rather than gaining the default ahead of it; any
    # other leading bracket (`[WIP]`, a half-token) gets the default.
    if verb is None and substrate is None and leads_with_token(title):
        title = title.strip()
    else:
        title = f"{title_token(verb, substrate)} {title.strip()}"

    plan = [f"{len(body)} char(s)"]
    parent_id = resolve_parent(api_key, parent) if parent else None
    if parent:
        plan.append(f"parent {parent.strip().upper()} (parentId {parent_id})")
    if state:
        plan.append(f"state {state}")
    if milestone:
        plan.append(f"milestone {milestone}")
    if priority is None and claude_urgent and issue_title.is_claude(title):
        priority = CLAUDE_PRIORITY
        plan.append(f"priority {priority} (Claude: default)")
    elif priority is not None:
        plan.append(f"priority {priority}")
    if dry_run:
        return f"WOULD FILE {title} | {', '.join(plan)}"

    payload: dict = {
        "teamId": team_id,
        "projectId": project_id,
        "title": title,
        "description": body,
    }
    if state:
        data = _post(api_key, _STATES_QUERY, {"teamId": team_id})
        nodes = (((data.get("team") or {}).get("states")) or {}).get("nodes") or []
        payload["stateId"] = _resolve_named(nodes, state, "workflow state")
    if milestone:
        data = _post(api_key, _MILESTONES_QUERY, {"projectId": project_id})
        nodes = (((data.get("project") or {}).get("projectMilestones")) or {}).get(
            "nodes"
        ) or []
        payload["projectMilestoneId"] = _resolve_named(nodes, milestone, "milestone")
    if priority is not None:
        payload["priority"] = priority
    if assignee_id:
        payload["assigneeId"] = assignee_id
    if parent_id:
        payload["parentId"] = parent_id

    data = _post(api_key, _CREATE_MUTATION, {"input": payload})
    result = data.get("issueCreate") or {}
    if not result.get("success"):
        raise LinearIssueError(f"issueCreate failed for {title!r}")
    issue = result.get("issue") or {}
    line = f"FILED {issue.get('identifier')} {issue.get('url')} | {', '.join(plan)}"
    if (state or "").strip().lower() == "backlog" and not milestone:
        line += "\n" + CURATOR_REMINDER
    return line


#: The keys a ``--body-dir`` file's header block may set. ``title`` is required;
#: the rest override the command line's flag of the same name for that file —
#: ``parent`` included, though an advisor session's set shares one ``--parent``.
HEADER_KEYS = (
    "title",
    "state",
    "milestone",
    "priority",
    "verb",
    "substrate",
    "parent",
)

#: Worked examples of the input shapes, printed in the subcommand's ``--help``
#: and in the refusal a malformed input earns: board sessions were learning
#: them from errors, one round trip per flag. The body-file example is stored
#: flush left, as a file must start, so the refusal prints a copyable shape;
#: only the help indents it.
BODY_FILE_EXAMPLE = """\
title: Claude: Give the tool a read
priority: high
parent: ENG-120

# Part 1 — ...
**Fingerprint**: claude-tools:give-tool-read"""

CREATE_EPILOG = f"""\
a --body-dir file: a header of 'key: value' lines ({", ".join(HEADER_KEYS)};
title first, required), one blank line, then the body:
{textwrap.indent(BODY_FILE_EXAMPLE, "  ")}
one issue: linear_issue.py create --title 'Claude: ...' --body-file body.md \\
  --verb task --substrate bedrock --state Backlog --milestone 'Session pending'"""

FIND_EXAMPLE = (
    "linear_issue.py find --query 'board tool help' --query 'call shapes' "
    "--state Backlog --limit 5"
)
FIND_EPILOG = f"""\
every query is a --query flag (no positional), one result group each:
  {FIND_EXAMPLE}
many candidates: --queries-file FILE, one query per line."""


def parse_body_file(text: str, path: str) -> tuple[dict, str]:
    """Split one ``--body-dir`` file into its header fields and its body.

    The header is the leading run of ``key: value`` lines up to the first blank
    line, and must open with ``title:``. A front line rather than a JSON
    manifest because the filer writes the body file anyway: one Write per issue
    carries its own title, and no second file can drift out of step with it.
    The bodies themselves open with markdown headings, so a ``#`` line is never
    read as a title.
    """
    lines = text.splitlines()
    if not lines or not lines[0].lower().startswith("title:"):
        raise LinearIssueError(
            f"{path}: the first line must be 'title: <title>', e.g.\n"
            f"{BODY_FILE_EXAMPLE}"
        )
    fields: dict = {}
    end = 0
    for end, line in enumerate(lines):
        if not line.strip():
            break
        key, sep, value = line.partition(":")
        key = key.strip().lower()
        if not sep or key not in HEADER_KEYS:
            raise LinearIssueError(
                f"{path}: header line {line!r} is not one of "
                f"{', '.join(HEADER_KEYS)} — end the header with a blank line"
            )
        if key in fields:
            raise LinearIssueError(f"{path}: header key {key!r} is repeated")
        # An empty value would reach `create_issue` as "" and read as unset,
        # silently dropping the flag it was meant to override — so refuse it.
        if not value.strip():
            raise LinearIssueError(f"{path}: header key {key!r} has no value")
        fields[key] = value.strip()
    else:
        end = len(lines)
    if "priority" in fields:
        try:
            fields["priority"] = parse_priority(fields["priority"])
        except LinearIssueError as err:
            raise LinearIssueError(f"{path}: {err}") from None
    body = "\n".join(lines[end + 1 :]).strip("\n")
    if not body.strip():
        raise LinearIssueError(f"{path}: the body after the header is empty")
    try:
        check_grows(body)
        check_estimate(body)
        check_part_estimates(body)
    except LinearIssueError as err:
        raise LinearIssueError(f"{path}: {err}") from None
    return fields, body


def load_body_dir(directory: str) -> list[tuple[str, dict, str]]:
    """Every ``*.md`` file in ``directory``, sorted by name, parsed and checked.

    All of them are parsed **before** anything is filed, so a malformed file
    refuses the whole run rather than landing the issues sorted ahead of it.
    """
    try:
        names = sorted(n for n in os.listdir(directory) if n.endswith(".md"))
    except OSError as exc:
        raise LinearIssueError(f"could not list {directory}: {exc}") from exc
    if not names:
        raise LinearIssueError(f"{directory} holds no *.md body files")
    loaded = []
    for name in names:
        path = os.path.join(directory, name)
        fields, body = parse_body_file(_read_file(path), path)
        loaded.append((name, fields, body))
    return loaded


def create_many(
    api_key: str,
    entries: list[tuple[str, dict, str]],
    *,
    defaults: dict,
    emit=print,
) -> int:
    """File each loaded entry in order, emitting one line per issue.

    A header field wins over its ``defaults`` (the command-line flags). A
    failure part-way stops the run and names what already landed, since a
    filing cannot be rolled back and a re-run would file those twice. The
    curator reminder, when any filing earns it, is emitted once at the end.

    Every distinct parent — the ``--parent`` default and any ``parent:``
    override — is resolved **before** the first write, so a bad one in the
    last file refuses the run with nothing filed, as single-file
    ``create --parent`` does.
    """
    for parent in dict.fromkeys(
        p
        for p in ({**defaults, **fields}.get("parent") for _, fields, _ in entries)
        if p
    ):
        resolve_parent(api_key, parent)
    filed = 0
    remind = False
    for name, fields, body in entries:
        merged = {**defaults, **fields}
        try:
            line = create_issue(api_key, body=body, **merged)
        except LinearIssueError as exc:
            if merged.get("dry_run") or not filed:
                raise LinearIssueError(f"{name}: {exc} — nothing filed") from exc
            raise LinearIssueError(
                f"{name}: {exc} — {filed} of {len(entries)} filed before it; "
                "remove those files before re-running"
            ) from exc
        line, _, reminder = line.partition("\n")
        remind = remind or reminder == CURATOR_REMINDER
        emit(f"{name}: {line}")
        filed += 1
    if remind:
        emit(CURATOR_REMINDER)
    return filed


def read_body(api_key: str, identifier: str, out: str) -> str:
    """Write an issue's body to ``out`` and return one size-only line.

    Delegates to ``linear_patch.py read`` so there is one reader: this is the
    tool a session reaches for first, and before it had a ``read`` the
    discovery cost several turns of help screens.
    """
    try:
        return linear_patch.cmd_read(api_key, identifier, out)
    except linear_patch.LinearPatchError as exc:
        raise LinearIssueError(str(exc)) from exc


def _read_file(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError as exc:
        raise LinearIssueError(f"could not read {path}: {exc}") from exc


def _add_dry_run(parser: argparse.ArgumentParser, *, top_level: bool) -> None:
    """``--dry-run``, registered on the top level *and* on the write subcommand
    so it is accepted in either position.

    Registered only on the top-level parser, ``append --id X --text y
    --dry-run`` — the form this module's own Usage block teaches — exits 2 with
    "unrecognized arguments". For the one flag whose entire job is to rehearse a
    write safely, failing on the natural spelling is the wrong default.

    The subcommand copies default to ``SUPPRESS`` rather than ``False``: a
    subparser writes its defaults into the SAME namespace after the top-level
    parse, so a plain ``False`` there would silently overwrite
    ``--dry-run append …`` back into a live write — turning the rehearsal flag
    into a no-op exactly when it was passed correctly.

    This mirrors ``board_batch.py`` deliberately. The two tools disagreeing on
    where a flag of the same name and meaning may sit is its own defect.
    """
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False if top_level else argparse.SUPPRESS,
        help="report what would happen and write nothing",
    )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="linear_issue.py",
        description="Zero-echo Linear issue body read, comment spill, state "
        "lookup, append, checklist tick, filing and title-only search.",
    )
    _add_dry_run(parser, top_level=True)
    subs = parser.add_subparsers(dest="command", required=True)

    append = subs.add_parser("append", help="append to an issue body")
    _add_dry_run(append, top_level=False)
    append.add_argument("--id", required=True, help="ENG-### identifier")
    source = append.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", help="read the addition from this file")
    source.add_argument("--text", help="the addition, inline")

    spec_cmd = subs.add_parser(
        "spec", help="replace the body's one design-spec section, zero echo"
    )
    _add_dry_run(spec_cmd, top_level=False)
    spec_cmd.add_argument("--id", required=True, help="ENG-### identifier")
    spec_cmd.add_argument("--file", required=True, help="the whole current spec")

    tick_cmd = subs.add_parser(
        "tick", help="tick checklist boxes and move the state, zero echo"
    )
    _add_dry_run(tick_cmd, top_level=False)
    tick_cmd.add_argument("--id", required=True, help="ENG-### identifier")
    tick_cmd.add_argument(
        "--box",
        action="append",
        default=[],
        help="a box's text (repeatable; name a duplicate box once per tick)",
    )
    tick_cmd.add_argument(
        "--box-file",
        default=None,
        help="read box texts from this file, one per line (blank lines skipped) "
        "— for text the shell guard refuses inline (a backtick needs no file: "
        "the match ignores code-span and emphasis markers)",
    )
    tick_cmd.add_argument(
        "--state",
        default=None,
        help="target state NAME; an explicit one reclaims In Review (default "
        "In Progress, which never leaves Done/Canceled nor In Review)",
    )
    tick_cmd.add_argument(
        "--keep-state", action="store_true", help="tick only; write no state"
    )

    read_cmd = subs.add_parser(
        "read", help="fetch the body to a file; print its size only"
    )
    read_cmd.add_argument("identifier", nargs="?", help="ENG-### identifier")
    read_cmd.add_argument("--id", default=None, help="ENG-### (or positional)")
    read_cmd.add_argument("--out", required=True, help="file to write the body into")

    comments_cmd = subs.add_parser(
        "comments",
        help="spill the comments to a file; print count and size "
        "(plus matching paragraphs under --grep)",
    )
    comments_cmd.add_argument("identifier", help="ENG-### identifier")
    comments_cmd.add_argument(
        "--out", required=True, help="file to write the comments into"
    )
    comments_cmd.add_argument(
        "--since-file",
        default=None,
        metavar="PATH",
        help="spill only comments newer than the timestamp in PATH (all when "
        "absent), then advance it; prints `no new comments` when none",
    )
    comments_mode = comments_cmd.add_mutually_exclusive_group()
    comments_mode.add_argument(
        "--grep",
        default=None,
        metavar="PATTERN",
        help="also print the paragraphs matching PATTERN (a regex, any case)",
    )
    comments_mode.add_argument(
        "--headings",
        action="store_true",
        help="also print the spill file's heading map, line and size per "
        "heading, to slice from",
    )

    state_cmd = subs.add_parser(
        "state", help="one line of state and milestone per issue, no body"
    )
    state_cmd.add_argument("identifiers", nargs="+", help="ENG-### identifiers")

    relations_cmd = subs.add_parser(
        "relations", help="one line per relation of each issue, no body"
    )
    relations_cmd.add_argument("identifiers", nargs="+", help="ENG-### identifiers")

    create = subs.add_parser(
        "create",
        help="file issues, zero echo",
        epilog=CREATE_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_dry_run(create, top_level=False)
    create.add_argument("--title", default=None, help="required with --body-file")
    body_source = create.add_mutually_exclusive_group(required=True)
    body_source.add_argument("--body-file", help="the issue description")
    body_source.add_argument(
        "--body-dir",
        help="file one issue per *.md file here, in name order; each opens with "
        "a 'title: …' header (optionally state/milestone/priority/verb/"
        "substrate/parent lines overriding the flags), a blank line, then "
        "the body",
    )
    create.add_argument(
        "--team", default=None, help="team id (default: dev config linear.team_id)"
    )
    create.add_argument(
        "--project",
        default=None,
        help="project id (default: dev config linear.project_id)",
    )
    create.add_argument("--state", default=None, help="workflow state NAME")
    create.add_argument("--milestone", default=None, help="project milestone NAME")
    create.add_argument(
        "--priority",
        type=_priority_arg,
        default=None,
        help="0-4 or a name: none, urgent, high, medium, low",
    )
    create.add_argument(
        "--assignee",
        default=None,
        help="assignee id (default: dev config linear.assignee_id)",
    )
    create.add_argument(
        "--verb",
        default=None,
        help="title-token verb: task, chore, architect, operator",
    )
    create.add_argument(
        "--substrate",
        default=None,
        help="title-token substrate: bedrock, anthropic (omit with operator)",
    )
    create.add_argument(
        "--parent",
        default=None,
        help="governing issue ENG-###: file as its sub-issue (refuses if unresolved)",
    )
    create.add_argument(
        "--claude-urgent",
        action="store_true",
        help="file a 'Claude:' title with no stated priority at Urgent",
    )

    find_cmd = subs.add_parser(
        "find",
        help="title-only search",
        epilog=FIND_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    find_cmd.add_argument(
        "--query",
        action="append",
        default=[],
        help="text to match in titles (repeatable; one group per query)",
    )
    find_cmd.add_argument(
        "--queries-file", help="more queries, one per line (blank lines skipped)"
    )
    find_cmd.add_argument("--project", help="restrict to this project id")
    find_cmd.add_argument("--state", help="restrict to this workflow state name")
    find_cmd.add_argument(
        "--limit", type=int, default=10, help=f"max rows (cap {MAX_FIND})"
    )

    return parser.parse_args(argv[1:])


def run(argv: list[str]) -> int:
    args = _parse_args(argv)
    api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=LinearIssueError)

    if args.command == "append":
        text = args.text if args.text is not None else _read_file(args.file)
        print(append_body(api_key, args.id, text, dry_run=args.dry_run))
        return 0

    if args.command == "spec":
        spec = _read_file(args.file)
        print(write_spec(api_key, args.id, spec, dry_run=args.dry_run))
        return 0

    if args.command == "tick":
        state = None if args.keep_state else (args.state or "In Progress")
        boxes = list(args.box)
        if args.box_file is not None:
            boxes += [ln for ln in _read_file(args.box_file).splitlines() if ln.strip()]
        print(
            tick(
                api_key,
                args.id,
                boxes,
                state=state,
                dry_run=args.dry_run,
                reclaim=args.state is not None,
            )
        )
        return 0

    if args.command == "read":
        if (args.identifier is None) == (args.id is None):
            raise LinearIssueError("read takes the identifier once: positional or --id")
        print(read_body(api_key, args.identifier or args.id, args.out))
        return 0

    if args.command == "comments":
        print(
            spill_comments(
                api_key,
                args.identifier,
                args.out,
                args.grep,
                args.headings,
                args.since_file,
            )
        )
        return 0

    if args.command == "state":
        for line in state_lines(api_key, args.identifiers):
            print(line)
        return 0

    if args.command == "relations":
        for line in relation_lines(api_key, args.identifiers):
            print(line)
        return 0

    if args.command == "create":
        if args.body_file is not None and args.title is None:
            raise LinearIssueError("--title is required with --body-file")
        if args.body_dir is not None and args.title is not None:
            raise LinearIssueError(
                "--body-dir takes each title from its file's header, not --title"
            )
        # Parsed before the first write, so a malformed file files nothing.
        entries = load_body_dir(args.body_dir) if args.body_dir else None
        milestones = [args.milestone] + [
            f.get("milestone") for _, f, _ in entries or []
        ]
        if names_parking(milestones):
            check_parking_role(milestones, filing_role())
        # Resolved from the dev config by default, per the standing rule that
        # team / project / assignee are never hard-coded.
        team = args.team or linear_api.team_id(error=LinearIssueError)
        project = args.project or linear_api.project_id(error=LinearIssueError)
        assignee = args.assignee or linear_api.assignee_id(error=LinearIssueError)
        if entries is not None:
            defaults = {
                "team_id": team,
                "project_id": project,
                "state": args.state,
                "milestone": args.milestone,
                "priority": args.priority,
                "assignee_id": assignee,
                "verb": args.verb,
                "substrate": args.substrate,
                "parent": args.parent,
                "claude_urgent": args.claude_urgent,
                "dry_run": args.dry_run,
            }
            filed = create_many(api_key, entries, defaults=defaults)
            verb = "would file" if args.dry_run else "filed"
            print(f"linear-issue | {verb} {filed} issue(s)", file=sys.stderr)
            return 0
        body = _read_file(args.body_file)
        check_part_estimates(body)
        print(
            create_issue(
                api_key,
                team_id=team,
                project_id=project,
                title=args.title,
                body=body,
                state=args.state,
                milestone=args.milestone,
                priority=args.priority,
                assignee_id=assignee,
                verb=args.verb,
                substrate=args.substrate,
                parent=args.parent,
                claude_urgent=args.claude_urgent,
                dry_run=args.dry_run,
            )
        )
        return 0

    queries = [q.strip() for q in args.query if q.strip()]
    if args.queries_file is not None:
        queries += [
            ln.strip()
            for ln in _read_file(args.queries_file).splitlines()
            if ln.strip()
        ]
    # A repeated candidate would buy the same request twice and print the same
    # group twice, so the first occurrence wins and the order is kept.
    queries = list(dict.fromkeys(queries))
    if not queries:
        raise LinearIssueError(
            f"find needs at least one --query or --queries-file, e.g. {FIND_EXAMPLE}"
        )
    results = [
        (
            query,
            find(
                api_key,
                query=query,
                project_id=args.project,
                state=args.state,
                limit=args.limit,
            ),
        )
        for query in queries
    ]
    for line in find_lines(results):
        print(line)
    # The count goes to stderr so a caller can consume the rows alone, and an
    # empty result says so rather than looking like a dropped payload.
    total = sum(len(rows) for _, rows in results)
    across = f" across {len(queries)} queries" if len(queries) > 1 else ""
    print(f"linear-issue | {total} match(es){across}", file=sys.stderr)
    return 0


def main() -> int:
    try:
        return run(sys.argv)
    except LinearIssueError as exc:
        print(f"linear-issue: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
