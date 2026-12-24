#!/usr/bin/env python3
"""board_batch.py — batched Linear board writes and a compact board read.

The board sessions' hands (the scheduler's and the curator's). Every
subcommand here exists because the equivalent MCP call echoes an issue's
**entire stored body** back for each write, which dominates a scheduler session's token profile: one measured
session made 21 writes of which **17 touched no body at all** — a priority
change, some parent/state moves, eleven milestone stamps and a relation
removal — and paid roughly 40k echoing bodies to confirm changes that fit on
17 lines. Linear's ``issueUpdate`` returns whatever the caller selects, so
requesting ``success`` alone makes the echo vanish.

Nine subcommands, all reading their config from the environment (no hard-coded
ids, never a committed token):

* ``list`` — compact open-Backlog listing: ``number | priority | title``, one
  line each. Roughly 600 tokens where the MCP equivalent measured ~11k.
  ``--updated-since WHEN`` narrows it to issues changed since an ISO timestamp
  or duration, so a review-inbox poll is one call. ``--compact`` drops each
  row's ``[blocked by …]`` list, for a reader that needs only ids and titles
  (an edge file built from 103 Todo rows was mostly repeated blocker lists).
* ``view [--name NAME]`` — the same compact listing of the operator's named
  custom view (default ``Next``), resolved by name and filtered by Linear, so
  the scheduler sees the same issue set the operator sees: the unblocked
  Urgent ``Claude:`` rows first, oldest first (the scheduler's dispatch
  order), then the rest by number, like ``list``.
* ``read ENG-### [ENG-### ...]`` — one ``ENG-### | state | milestone |
  priority | title`` line per named issue (plus ``[blocked by ENG-###]`` when
  a blocker is live), so verifying one write costs one line, not a whole
  listing. The marker on these three reads (and ``aged``'s blocked skip) is
  read from every edge: an issue whose edges overflow the listing's nested
  page has the rest read before it is judged, never listed as unblocked.
* ``fields --updates FILE`` — every non-body **issue field**: priority, state,
  parent, milestone, labels, assignee. Takes an explicit map of issue number
  to field values and prints one line per issue. A ``title`` write keeps the
  leading ``[Verb/Substrate]`` / ``[Operator]`` / ``Claude:`` token run;
  changing it needs ``--retoken``. A ``reason`` beside ``state`` is appended
  to the body (zero echo, through ``linear_issue.py``'s append path) once the
  state write lands, so N cancels with their reasons are one call, not 2N.
* ``priorities --updates FILE`` — a thin alias of ``fields`` for the
  priority-only case, kept because a priority sweep is the common shape.
* ``state --id ENG-### --state NAME`` — a thin alias of ``fields`` for the
  single-issue lifecycle transition, so ``init-pr``'s move to In Progress and
  ``review-pr``'s to In Review are one command rather than a JSON file
  composed to carry one enum. Through the MCP those cost ~3.6k each.
* ``edges --pairs FILE [--remove]`` — add or remove **operator-directed**
  blocking edges, one line per pair: an existing edge is skipped (``PRESENT``)
  and a removal deletes every copy Linear holds. The **set form** — ``--blocker`` and ``--blocked`` each
  repeatable or comma-listed, more than one pair in all — places every
  blocker x blocked edge in chunks (or removes it with ``--remove``), skipping
  edges already in the wanted state, and prints one summary line: one blocker
  over many blocked, or a set times a set, without a pair file.
* ``inherit --from ENG-### [--parent-children]`` — an advisor filing's two
  ratified edge rules: the governing issue blocks each child, and each child
  blocks every open issue the governing issue blocks. Bare, it prints the
  filing ask's one preview line; with ``--parent-children`` it places what the
  operator did not strike in chunks, skipping existing edges, and prints one
  summary line.
* ``aged [--write]`` — the curator's Todo age bump: reads un-parked Todo with
  each issue's history in one query, prints the bump set one ``BUMP`` line per
  issue (age, current and proposed level) and one ``UNKNOWN`` line per issue
  whose age could not be read, and with ``--write`` applies the bumps in one
  batch through the ``fields`` path. The rule is :mod:`todo_age`'s.

Each of ``fields``, ``priorities`` and ``edges`` also takes **one** write as
flags in place of its file (``--id`` with ``--set`` / ``--priority``;
``--blocker`` with ``--blocked``), mutually exclusive with the file form and
widened into the same payload, so both pass the same validation. A single
write was otherwise a Write turn to compose a one-entry JSON file.

**Relations are not issue fields, and ``fields`` does not take them.** They
are a separate mutation pair (``issueRelationCreate`` /
``issueRelationDelete``), so they live in ``edges`` — which is also where the
human-curated policy below belongs. Passing a relation key to ``fields``
raises ``unknown field(s)``, deliberately.

Configuration:

* ``DROPSET_LINEAR_API_KEY`` — a personal API key (the interactive claude.ai Linear MCP
  rides OAuth and won't authenticate from a script), sent verbatim as the
  ``Authorization`` header.
* ``linear.project_id`` in the dev config (``dev_config.py``) — the Dropset
  project. Issue numbers are resolved
  against this project alone; there is no team-key setting, because a
  reference that carries a team prefix is validated against the resolved
  issue's own ``identifier`` instead (see :func:`resolve_issue`).

Two constraints that are **policy, not implementation detail**:

**``edges`` executes a human's decision; it never derives one.** Blocking
edges are human-curated end to end (``CLAUDE.md`` → "Blocking relations"), and
this subcommand exists only because there is no MCP path for relations at all.
So it takes an **explicit pair list** (or two explicit sets whose product
the operator named), has **no discovery mode**, and **refuses an empty
list**. It is never called by automation, and since the
automated file-collision machinery retired this tool is the only relation
writer left in the repo at all. The no-automated-blocking-edges rule is
unchanged — this tool is how a human's decision gets *executed*.

**``inherit`` computes pairs, but only from rules the operator ratifies.** It
runs once per filing, in ``ratify-staged`` step 2, after the operator's yes to a filing
ask that named the inherited set and the parent-blocks-children default, each
open to a strike; the strike flags carry what that answer struck. It only
creates edges, so the governing issue's own edges are never removed or
rewritten.

**Body edits stay on the MCP ``patch`` path, deliberately.** Linear's API has
no patch primitive: ``description`` is a whole string, so a Python body-writer
would have to fetch, apply locally, and write back wholesale — which costs the
read anyway and reintroduces the round-trip corruption hazard that the ``schedule``
skill's close-out step documents (code spans coming back mangled). The MCP
``patch`` does anchor matching with atomic abort on ambiguity, and that safety
is load-bearing: it has correctly refused writes whose anchor matched twice
rather than guessing. Do not "finish the job" by adding a body writer here.

The one exception is an **append**, and the distinction is anchoring: an
append has no anchor, so nothing can match ambiguously and the atomic abort
protects nothing. It therefore leaves the MCP — but it lives in
``linear_issue.py``, not here, because this tool is the non-body writer and
mixing the two would blur exactly the boundary the paragraph above draws.

Usage:
    python3 .claude/tools/board_batch.py list
    python3 .claude/tools/board_batch.py list --state Todo
    python3 .claude/tools/board_batch.py list --updated-since P1D
    python3 .claude/tools/board_batch.py view
    python3 .claude/tools/board_batch.py read ENG-123 ENG-124
    python3 .claude/tools/board_batch.py fields --updates updates.json
    python3 .claude/tools/board_batch.py fields --id ENG-123 --set milestone=null
    python3 .claude/tools/board_batch.py priorities --updates priorities.json
    python3 .claude/tools/board_batch.py priorities --id ENG-123 --priority 2
    python3 .claude/tools/board_batch.py state --id ENG-123 --state "In Review"
    python3 .claude/tools/board_batch.py edges --pairs edges.json
    python3 .claude/tools/board_batch.py edges --pairs edges.json --remove
    python3 .claude/tools/board_batch.py edges --blocker ENG-1 --blocked ENG-2
    python3 .claude/tools/board_batch.py edges --blocker ENG-1 \
        --blocked ENG-2,ENG-3,ENG-4
    python3 .claude/tools/board_batch.py edges --blocker ENG-1,ENG-2 \
        --blocked ENG-3 --blocked ENG-4 --remove
    python3 .claude/tools/board_batch.py inherit --from ENG-1
    python3 .claude/tools/board_batch.py inherit --from ENG-1 --parent-children \
        --strike-child ENG-3 --strike-pair ENG-4 ENG-9
    python3 .claude/tools/board_batch.py aged
    python3 .claude/tools/board_batch.py aged --write

``--dry-run`` prints what each write subcommand *would* do and writes nothing.
Rehearse an ``edges`` run that way first: a blocking edge drops an issue out
of the operator's available set, so a wrong one is expensive. It is accepted
in either position (``--dry-run edges …`` or ``edges … --dry-run``).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone

import issue_title
import linear_api
import launch_order
import linear_issue
import todo_age

ENDPOINT = linear_api.ENDPOINT

# How many issues one page of a listing query reads. Reads follow the cursor, so
# this is a page size and not a board ceiling. It used to be both, with a comment
# asserting the board was "far under this" — that went false in August 2026 at
# roughly 575 issues, and because the resolver read was project-wide and
# unfiltered, every write subcommand failed outright until these reads paged.
PAGE_SIZE = 250

# The custom-view read's page. Nesting `issues` under `customView` multiplies
# Linear's complexity score: a 250-row page measured 83,801 against a 10,000
# ceiling and was refused outright, so this page stays well under a tenth.
VIEW_PAGE_SIZE = 25

# How many issue numbers one resolver query names. A write path resolves only the
# issues its own payload references, so this bounds a chunk of that lookup rather
# than the board. The reason to keep it modest is **query size**, not truncation:
# `_fetch_filtered` pages, so a chunk cannot truncate however many cross-team
# number collisions it contains. (An earlier comment here claimed the opposite
# and was wrong in both directions.)
RESOLVE_CHUNK = 100

# The resolver's one retry for a number its project-filtered read missed. Linear
# serves a just-created issue to a direct fetch before its project filter returns
# it: `edges` refused one twice within two minutes of filing ("not in this
# project"), pushing the relation writes onto the MCP. One wait, one re-read of
# only the missing numbers, then the usual hard refusal.
FRESH_RETRY_SECONDS = 5.0

# Runaway backstop on a cursor-following read: 40 pages is ~10k issues, far above
# any real project, so tripping this means an endpoint returning a cursor that
# never terminates rather than a board that grew.
MAX_PAGES = 40

# Overall per-request timeout, so a hung endpoint can't wedge a run.
REQUEST_TIMEOUT = 30

# Linear's priority scale, accepted by name so an updates file stays readable.
PRIORITY_NAMES = {
    "none": 0,
    "urgent": 1,
    "high": 2,
    "medium": 3,
    "low": 4,
}
PRIORITY_LABELS = {v: k for k, v in PRIORITY_NAMES.items()}

# The field names `fields` accepts, mapped to their issueUpdate argument.
# Anything not listed here is rejected rather than passed through, so a typo
# fails loudly instead of silently updating nothing.
SCALAR_FIELDS = {
    "priority": "priority",
    "state": "stateId",
    "parent": "parentId",
    "milestone": "projectMilestoneId",
    "assignee": "assigneeId",
    "labels": "labelIds",
    # `title` is here because retitling had exactly one route otherwise — an MCP
    # `save_issue`, which echoes the ENTIRE stored body back to write a short
    # string. That is structurally worst on the issues most likely to need it:
    # retitling the whole-pool fold task returned 116,512 characters and
    # overflowed the tool-result cap, because a fold body is proportional to the
    # parked pool and the title is exactly the field that needs correcting once
    # the body has grown past the scope the original title described.
    "title": "title",
}

# Free-text fields: a human-readable value is CORRECT here, so the id-shaped
# refusal below must not apply to them. Kept as a named set rather than an
# inline check so the asymmetry with `ID_ONLY_FIELDS` is visible.
TEXT_FIELDS = ("title",)

# A worked example of each input file shape, printed in its subcommand's
# `--help` and in the refusal a malformed payload earns. Board sessions were
# learning these shapes from errors, one round trip per field.
FIELDS_FILE_EXAMPLE = (
    '{"ENG-123": {"priority": "high", "milestone": null}, '
    '"ENG-124": {"state": "Canceled", "reason": "Folded into ENG-120."}, '
    '"ENG-125": {"parent": "ENG-120"}}'
)
PRIORITIES_FILE_EXAMPLE = '{"ENG-123": 2, "ENG-124": "urgent"}'
EDGES_FILE_EXAMPLE = '[{"blocker": "ENG-1", "blocked": "ENG-2"}]'

FIELDS_EPILOG = f"""\
updates file (--updates FILE), keyed by ENG-### or bare number:
  {FIELDS_FILE_EXAMPLE}
  fields: {", ".join(SCALAR_FIELDS)}; null clears. state and parent take
  names / ENG-###; priority 0-4 or a name; title is text; milestone,
  assignee and labels (a list) take ids. "reason" rides only beside "state".
one inline write:
  board_batch.py fields --id ENG-123 --set state=Todo --set milestone=null
a title write keeps its leading [Verb/Substrate] / Claude: token unless
--retoken is passed."""

PRIORITIES_EPILOG = f"""\
priorities file (--updates FILE), number -> 0-4 or a name
({", ".join(PRIORITY_NAMES)}):
  {PRIORITIES_FILE_EXAMPLE}
one inline write:
  board_batch.py priorities --id ENG-123 --priority 2"""

EDGES_EPILOG = f"""\
pairs file (--pairs FILE), a list of blocker/blocked objects:
  {EDGES_FILE_EXAMPLE}
the set form, no file:
  board_batch.py edges --blocker ENG-1 --blocked ENG-2,ENG-3 --dry-run"""

# A title's leading launch-line token run (`issue_title.token_run`). A retitle
# rewrites the subject the body outgrew; the token is the issue's launch line
# and its meta-work signal, so a title write that changes it is refused unless
# `--retoken` says that is the point. The curator never passes it: its token
# changes go through `ratify_staged.py retoken`, on the operator's tick only.
title_token = issue_title.token_run


def refuse_retoken(issue: dict, title: str) -> None:
    """Refuse a title write whose leading token run differs from the current
    title's."""
    current = title_token(str(issue.get("title") or ""))
    proposed = title_token(title)
    if current != proposed:
        raise BoardBatchError(
            f"{issue.get('identifier')}: the title write changes the leading "
            f"token {' '.join(current) or '(none)'!r} to "
            f"{' '.join(proposed) or '(none)'!r} — a retitle keeps the token; "
            "pass --retoken only when changing it is the point"
        )


class BoardBatchError(Exception):
    """A user-facing failure: surfaced to stderr, exits non-zero."""


def env_var(name: str) -> str:
    return linear_api.env_var(name, error=BoardBatchError)


def linear_project() -> str:
    """The Dropset project's id, from the dev config."""
    return linear_api.project_id(error=BoardBatchError)


def _post(api_key: str, query: str, variables: dict) -> dict:
    """POST a GraphQL operation and return its ``data``, surfacing transport
    and GraphQL-level errors with their messages.

    Delegates to the shared transport rather than keeping a second HTTP idiom
    in this directory — which is also what gives this tool the redirect refusal
    (a followed 3xx would re-send the ``Authorization`` header to a new host).
    """
    return linear_api.post(
        api_key,
        query,
        variables,
        endpoint=ENDPOINT,
        timeout=REQUEST_TIMEOUT,
        error=BoardBatchError,
    )


#: The nested page of each listing issue's ``relations`` and
#: ``inverseRelations``, with the page info that says when an issue's edges did
#: not fit (:func:`_complete_relations` reads the rest). Sized to the custom-view
#: read, the one that multiplies: its 25-row page scores about 4.5 per nested
#: edge per row, so 25 here measured about 5,750 against the 10,000 ceiling,
#: under the old unbounded read's ~8,400, where Linear's default of 50 measured
#: 11,381 and was refused. The project listing and ``aged`` fit with room.
NESTED_RELATIONS_FIRST = 25

#: What each edge node selects, per connection. Shared by the listing node and
#: the per-issue completion read, so the two can never disagree on shape.
_EDGE_NODES = {
    "relations": "type relatedIssue { identifier state { type } }",
    "inverseRelations": "type issue { identifier state { type } }",
}

_ISSUE_NODE = """
      id
      identifier
      number
      title
      priority
      createdAt
      state { name type }
      projectMilestone { name }
      parent { number state { name } }
      team { id }
      # Blocking edges, in the SAME query as the listing.
      #
      # "Is this issue blocked" is the scheduler's most-asked question by
      # construction — Next IS the unblocked Todo, and edge curation is that
      # session's own job — yet the cheap listing used to be blind to edges, so
      # the answer came either from the previous close-out's prose summary or
      # from a full issue fetch. Measured: a session asked about three Next
      # issues answered from the summary and was **wrong** (an edge existed the
      # summary never carried), then paid two full-body echoes (~5k) to recover
      # the truth.
      #
      # Selecting `relations` here costs one nested field on a query that was
      # already being made, and still never selects `description`.
      # `state { type }` on the nested issue is load-bearing, not decoration: a
      # blocker that has been COMPLETED no longer blocks, and that is the steady
      # state of a curated edge — the blocker gets done, the blocked issue becomes
      # available. Without it the marker fires forever, which renders a spurious
      # edge, and per `CLAUDE.md` a spurious edge costs more than a missing one
      # because it drops an issue out of the set the operator schedules from.
      #
      # Both nested reads are bounded and carry their page info. Unbounded, they
      # took Linear's default page with no signal of truncation, so an issue
      # with more edges than that could list as unblocked while a live blocker
      # stood on a later page. An overflowing connection is completed per issue
      # by `_complete_relations`; `blockers_of` refuses one that was not.
      # No nested `endCursor`: completion restarts from the first edge, so the
      # whole connection comes from one consistent read.
      relations(first: %(first)d) {
        pageInfo { hasNextPage }
        nodes { %(relations)s }
      }
      inverseRelations(first: %(first)d) {
        pageInfo { hasNextPage }
        nodes { %(inverseRelations)s }
      }
""" % {"first": NESTED_RELATIONS_FIRST, **_EDGE_NODES}

# One issue's edge connection, read to the end. `_complete_relations` runs it
# only for an issue whose nested listing page overflowed, so the usual board
# pays nothing for it.
_EDGE_PAGE_QUERY = """
query($id: String!, $first: Int!, $after: String) {
  issue(id: $id) {
    %(key)s(first: $first, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { %(nodes)s }
    }
  }
}
"""

_ISSUES_QUERY = (
    """
query($filter: IssueFilter, $first: Int!, $after: String) {
  issues(filter: $filter, first: $first, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {"""
    + _ISSUE_NODE
    + """    }
  }
}
"""
)

# The operator's named custom view, resolved by NAME so no view id is committed.
# `view` exists because "Next" is a view the operator curates in Linear, and the
# scheduler session's own reconstruction of it (unblocked, un-milestoned Todo)
# can drift from what the operator actually sees — which is the gap a hold
# recorded only in prose fell through. Reading the view itself closes it.
_VIEWS_QUERY = """
query($name: String!) {
  customViews(filter: { name: { eq: $name } }, first: 10) {
    nodes { id name }
  }
}
"""

_VIEW_ISSUES_QUERY = (
    """
query($id: String!, $first: Int!, $after: String) {
  customView(id: $id) {
    issues(first: $first, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes {"""
    + _ISSUE_NODE
    + """      }
    }
  }
}
"""
)

# The team's workflow states, for resolving a state NAME to its UUID. Linear's
# `stateId` takes an id and nothing else: a name reaches it as an opaque string
# and dies as an unnamed `Argument Validation Error`, which cost one session six
# round trips to diagnose because the documented example prescribed a name.
_STATES_QUERY = """
query TeamStates($teamId: String!) {
  team(id: $teamId) { states(first: 100) { nodes { id name } } }
}
"""

# A Linear id is a UUID. Used to tell "already an id" from "a name to resolve",
# and to refuse a name on the fields this tool cannot resolve for you.
UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)

# Fields this tool cannot resolve for you: their value must already be an id.
# Named individually so the refusal below can say which one.
ID_ONLY_FIELDS = ("milestone", "assignee")

# The two sets must stay disjoint. `apply_fields` dispatches on membership in an
# if/elif chain, so a name appearing in both silently takes whichever branch is
# written first — the id-only refusal would stop firing for a field that needs
# it, or a prose field would be rejected for not looking like a UUID. Neither
# failure names the real cause, and the chain is where a future field gets
# added, so the invariant is asserted at import rather than left to a reader.
assert not set(TEXT_FIELDS) & set(ID_ONLY_FIELDS), (
    "TEXT_FIELDS and ID_ONLY_FIELDS must be disjoint; "
    f"overlap: {sorted(set(TEXT_FIELDS) & set(ID_ONLY_FIELDS))}"
)


def _fetch_filtered(api_key: str, issue_filter: dict) -> list[dict]:
    """Every issue matching ``issue_filter``, following the cursor to the end.

    Selects only the fields a listing or a number-to-id lookup needs — never
    ``description``, which is the whole point of this tool.

    Paging rather than refusing is the fix for the failure this tool shipped
    with: one page plus a guard meant that crossing the page size turned every
    write into a hard error, and the documented fallback for that error was the
    full-body MCP ``save_issue`` — the exact echo cost the tool exists to remove.
    """
    return _complete_relations(
        api_key,
        _page_through(
            api_key,
            _ISSUES_QUERY,
            {"filter": issue_filter},
            lambda data: data.get("issues") or {},
        ),
    )


def _page_through(
    api_key: str, query: str, variables: dict, connection, page_size: int = PAGE_SIZE
) -> list[dict]:
    """Every node of the connection ``connection(data)`` selects, following the
    cursor to the end. Shared by the project listing, the custom-view read, the
    ``aged`` read and the one-pair relations read so all keep the same
    truncation refusals."""
    nodes: list[dict] = []
    after: str | None = None
    for _ in range(MAX_PAGES):
        data = _post(
            api_key,
            query,
            {**variables, "first": page_size, "after": after},
        )
        conn = connection(data)
        page = conn.get("nodes") or []
        nodes.extend(page)
        info = conn.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            # The old code carried a truncation backstop independent of the
            # server's own claim; paging replaced it with trust in `hasNextPage`.
            # Keep a floor for the one case where that trust has nothing behind
            # it: a FULL page with no `pageInfo` at all. On the resolver path a
            # short read degrades to a loud `resolve_issue` refusal, but `list`
            # has no such net and would print a truncated board as the whole one.
            if not info and len(page) >= page_size:
                raise BoardBatchError(
                    f"read returned a full page of {page_size} with no pageInfo "
                    "— refusing to report a possibly-truncated read as complete"
                )
            return nodes
        after = info.get("endCursor")
        if not after:
            raise BoardBatchError(
                "Linear reported another page but returned no cursor — refusing "
                "to loop or to report a truncated read"
            )
    raise BoardBatchError(
        f"read did not terminate within {MAX_PAGES} pages of {page_size} — "
        "refusing to keep paging"
    )


def _complete_relations(api_key: str, issues: list[dict]) -> list[dict]:
    """``issues`` with every overflowing edge connection read to the end.

    The listing's nested edge page is bounded, so an issue with more edges than
    :data:`NESTED_RELATIONS_FIRST` arrives with ``hasNextPage`` set on that
    connection. Completing it beats both alternatives: refusing the whole
    listing would blind every bootstrap to the board for one busy issue, and
    marking its blocked state uncertain would leave the dispatch gate a
    question it cannot answer. Only an overflowing connection costs a read, so
    an ordinary board pays nothing. A null connection is refused, never read
    as empty (:func:`_listed_connection`). Mutates and returns ``issues``.
    """
    for issue in issues:
        for key, selection in _EDGE_NODES.items():
            conn = _listed_connection(issue, key)
            if not (conn.get("pageInfo") or {}).get("hasNextPage"):
                continue
            if not issue.get("id"):
                raise BoardBatchError(
                    f"{issue.get('identifier', 'an issue')} overflowed its "
                    f"{key} page but carries no id to read the rest by"
                )
            issue[key] = {
                "pageInfo": {"hasNextPage": False},
                "nodes": _page_through(
                    api_key,
                    _EDGE_PAGE_QUERY % {"key": key, "nodes": selection},
                    {"id": issue["id"]},
                    lambda data, key=key, issue=issue: _edge_connection(
                        data, key, issue
                    ),
                    page_size=INHERIT_FIRST,
                ),
            }
    return issues


def _listed_connection(issue: dict, key: str) -> dict:
    """The listing's ``key`` connection on ``issue``, refusing a null one.

    The twin of :func:`_edge_connection` on the listing side. A key the read
    never selected is absent and reads as no edges, so a path that skips
    ``relations`` still lists. A key that is present but null (or whose
    ``nodes`` is null) was selected and came back unread: read as empty, its
    zero nodes would judge the issue complete and list it unblocked, so it is
    refused instead.
    """
    if key not in issue:
        return {}
    conn = issue[key]
    if not isinstance(conn, dict) or not isinstance(conn.get("nodes", []), list):
        raise BoardBatchError(
            f"{issue.get('identifier', 'an issue')} returned no readable "
            f"{key} connection on its listing read — unread, never reported "
            "as unblocked"
        )
    return conn


def _edge_connection(data: dict, key: str, issue: dict) -> dict:
    """The ``key`` connection of a completion read, refusing a null issue.

    A null ``issue`` means it vanished or lost visibility between the listing
    and this read. Read as an empty connection, its zero nodes would judge the
    issue complete, so it would read unblocked; it is refused as unread.
    """
    node = data.get("issue")
    if not isinstance(node, dict):
        raise BoardBatchError(
            f"{issue.get('identifier', 'an issue')} returned no issue on its "
            f"{key} completion read — unread, never reported as unblocked"
        )
    conn = node.get(key)
    if not isinstance(conn, dict):
        raise BoardBatchError(
            f"{issue.get('identifier', 'an issue')} returned no {key} "
            "connection on its completion read — unread, never reported as "
            "unblocked"
        )
    return conn


def fetch_issues(
    api_key: str,
    project_id: str,
    states: list[str] | None = None,
    updated_since: str | None = None,
) -> list[dict]:
    """Issues in the project, optionally filtered to named workflow states and
    to activity since ``updated_since`` (see :func:`parse_updated_since`).

    The **listing** read. Write paths must not use this: they want
    :func:`fetch_issues_by_number`, whose cost tracks the payload rather than
    the board.
    """
    issue_filter: dict = {"project": {"id": {"eq": project_id}}}
    if states:
        issue_filter["state"] = {"name": {"in": states}}
    if updated_since:
        issue_filter["updatedAt"] = {"gte": updated_since}
    return _fetch_filtered(api_key, issue_filter)


_ISO_DURATION = re.compile(
    r"-?P(?=\d|T\d)(\d+Y)?(\d+M)?(\d+W)?(\d+D)?(T(?=\d)(\d+H)?(\d+M)?(\d+S)?)?"
)


def parse_updated_since(raw: str) -> str:
    """An ISO timestamp, or an ISO duration meaning "that long ago".

    Linear's ``updatedAt`` comparator takes both, a duration only when negative
    (``-P2D`` is two days ago), so an unsigned one is signed here: nobody asking
    for activity since ``P2D`` means two days in the future. Anything else is
    refused at parse time rather than sent and silently matched against nothing.
    """
    value = raw.strip()
    if _ISO_DURATION.fullmatch(value):
        return value if value.startswith("-") else f"-{value}"
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{raw!r} is neither an ISO timestamp nor an ISO duration (e.g. P2D)"
        ) from None
    return value


def fetch_open_in_milestones(
    api_key: str, project_id: str, milestones: list[str]
) -> list[dict]:
    """Open issues carrying any of the named milestones — the parked pools, in
    one read rather than one per milestone."""
    return _fetch_filtered(
        api_key,
        {
            "project": {"id": {"eq": project_id}},
            "projectMilestone": {"name": {"in": list(milestones)}},
            "state": {"type": {"nin": ["completed", "canceled"]}},
        },
    )


def fetch_view_issues(api_key: str, name: str) -> list[dict]:
    """The issues in the operator's custom view named ``name``, as Linear itself
    filters them.

    Resolves the view by exact name and refuses zero or several matches rather
    than guessing: printing the wrong view as "what the operator sees" is the
    exact drift this read exists to remove.
    """
    views = (_post(api_key, _VIEWS_QUERY, {"name": name}).get("customViews") or {}).get(
        "nodes"
    ) or []
    if not views:
        raise BoardBatchError(f"no custom view named {name!r}")
    if len(views) > 1:
        raise BoardBatchError(
            f"{len(views)} custom views are named {name!r} — refusing to guess which"
        )
    return _complete_relations(
        api_key,
        _page_through(
            api_key,
            _VIEW_ISSUES_QUERY,
            {"id": views[0]["id"]},
            lambda data: (data.get("customView") or {}).get("issues") or {},
            page_size=VIEW_PAGE_SIZE,
        ),
    )


def fetch_issues_by_number(
    api_key: str, project_id: str, numbers: list[int]
) -> list[dict]:
    """Just the issues a write payload names, resolved for number-to-id lookup.

    The resolver read. Indexing the whole project to resolve a handful of
    numbers is what coupled every write to board size; filtering on the numbers
    actually referenced removes the cliff instead of relocating it, and chunking
    keeps a large updates file working too.

    A number absent from the first read is re-read **once**, after
    :data:`FRESH_RETRY_SECONDS`, because a just-filed issue lags the project
    filter (see that constant). One still absent is left absent —
    :func:`resolve_issue` turns that into a hard error naming the reference,
    which is the same outcome as before and still never a guess.
    """
    unique = sorted({int(n) for n in numbers})
    if not unique:
        return []
    nodes = _fetch_numbers(api_key, project_id, unique)
    found = {int(n["number"]) for n in nodes if n.get("number") is not None}
    missing = [n for n in unique if n not in found]
    if missing:
        time.sleep(FRESH_RETRY_SECONDS)
        nodes.extend(_fetch_numbers(api_key, project_id, missing))
    return nodes


def _fetch_numbers(api_key: str, project_id: str, numbers: list[int]) -> list[dict]:
    """One project-filtered read of ``numbers``, in chunks of RESOLVE_CHUNK."""
    nodes: list[dict] = []
    for start in range(0, len(numbers), RESOLVE_CHUNK):
        chunk = numbers[start : start + RESOLVE_CHUNK]
        nodes.extend(
            _fetch_filtered(
                api_key,
                {
                    "project": {"id": {"eq": project_id}},
                    "number": {"in": chunk},
                },
            )
        )
    return nodes


# The `aged` read: the listing node plus each issue's history in ONE query, so
# history costs no call per issue — one call per page of `AGED_PAGE_SIZE`. History
# nests under every issue, which multiplies Linear's complexity score the way the
# custom-view read does, so the page stays small.
_AGED_QUERY = (
    """
query($filter: IssueFilter, $first: Int!, $after: String, $historyFirst: Int!) {
  issues(filter: $filter, first: $first, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {"""
    + _ISSUE_NODE
    + todo_age.HISTORY_SELECTION
    + """    }
  }
}
"""
)

AGED_PAGE_SIZE = 25


def fetch_todo_with_history(api_key: str, project_id: str) -> list[dict]:
    """Every Todo issue in the project, each with its history."""
    return _complete_relations(
        api_key,
        _page_through(
            api_key,
            _AGED_QUERY,
            {
                "filter": {
                    "project": {"id": {"eq": project_id}},
                    "state": {"name": {"eq": todo_age.TODO_STATE}},
                },
                "historyFirst": todo_age.HISTORY_FIRST,
            },
            lambda data: data.get("issues") or {},
            page_size=AGED_PAGE_SIZE,
        ),
    )


def judge_aged(issues: list[dict], days: int, now: datetime) -> list:
    """The :class:`todo_age.Aged` verdict for each issue, by number.

    The blocked and title-token reads are this tool's, passed in, so the rule
    module needs no copy of either."""
    return [
        todo_age.judge(
            issue,
            days=days,
            now=now,
            blocked=bool(blockers_of(issue)),
            tokens=title_token(str(issue.get("title") or "")),
        )
        for issue in sorted(issues, key=lambda i: int(i.get("number") or 0))
    ]


def format_aged(verdicts: list) -> tuple[list[str], str]:
    """The bump set and the unknown ages, one line each, plus a summary.

    An under-threshold or skipped issue prints no line — the set is what the
    curator says out loud — but is counted, so a short set is visibly a
    judgment and not a short read."""
    lines, counts = [], {"bump": 0, "unknown": 0, "under": 0, "skipped": 0}
    for v in verdicts:
        level = PRIORITY_LABELS.get(v.priority, "none")
        if v.proposed is not None:
            counts["bump"] += 1
            lines.append(
                f"BUMP {v.identifier} | {v.age_days}d | {level} -> "
                f"{PRIORITY_LABELS[v.proposed]} ({v.note})"
            )
        elif v.note.startswith("age unknown"):
            counts["unknown"] += 1
            lines.append(f"UNKNOWN {v.identifier} | age ? | {level} ({v.note})")
        elif v.note.startswith("skipped"):
            counts["skipped"] += 1
        else:
            counts["under"] += 1
    summary = (
        f"-- {counts['bump']} bump(s), {counts['unknown']} age unknown, "
        f"{counts['under']} under threshold, {counts['skipped']} skipped, "
        f"of {len(verdicts)} un-parked Todo"
    )
    return lines, summary


def run_aged(api_key: str, project_id: str, args: argparse.Namespace) -> int:
    """``aged``: print the bump set; with ``--write``, apply it in one batch."""
    days, why = todo_age.resolve_threshold()
    if days is None:
        print(why)
        return 0
    # Parked Todo is dropped, as the curator's `list --state Todo` drops it: a
    # milestone means the item is not sequenced, so its age is not the gap.
    issues = drop_milestoned(fetch_todo_with_history(api_key, project_id))
    verdicts = judge_aged(issues, days, datetime.now(timezone.utc))
    lines, summary = format_aged(verdicts)
    for line in lines:
        print(line)
    print(f"{summary} (threshold {days}d)", file=sys.stderr)
    updates = {
        v.identifier: {"priority": v.proposed}
        for v in verdicts
        if v.proposed is not None
    }
    if args.write and updates:
        apply_fields(api_key, updates, index_by_number(issues), dry_run=args.dry_run)
    return 0


def index_by_number(issues: list[dict]) -> dict[int, dict]:
    """Issues keyed by their integer number, for number-to-id resolution.

    Raises on a duplicate number rather than letting the last one win. Linear
    numbers are per-**team**, so a project spanning two teams can legitimately
    contain two issues numbered 123 — and silently resolving to whichever came
    back last is exactly the wrong-issue mutation this tool must not make.
    """
    index: dict[int, dict] = {}
    for issue in issues:
        if issue.get("number") is None:
            continue
        number = int(issue["number"])
        existing = index.get(number)
        if existing is not None:
            raise BoardBatchError(
                f"issue number {number} is ambiguous in this project "
                f"({existing.get('identifier')} and {issue.get('identifier')}) "
                "— refusing to guess which one a reference means"
            )
        index[number] = issue
    return index


#: Workflow-state TYPES that mean a blocker no longer blocks. Deliberately the
#: same status types `startup.py` prunes a worktree on: both are answering "is
#: this finished?", and answering it two different ways would be a drift nobody
#: would notice.
RESOLVED_STATE_TYPES = ("completed", "canceled")


def _live_blocker(node: dict, key: str, owner: str) -> str | None:
    """A blocker's identifier, or ``None`` when it no longer blocks.

    The state filter is the whole point. A **completed** blocker is the steady
    state of a curated edge — the blocker gets done and the blocked issue becomes
    available — so counting one makes the marker permanent. A permanent marker is
    a *spurious* edge, and per ``CLAUDE.md`` that is the expensive direction: a
    missing edge costs a rebase, a spurious one costs work never being scheduled
    at all, because the operator's available view is the unblocked Todo.

    A blocking edge whose ``key`` issue came back null, or without an
    identifier, is refused rather than dropped: dropping it would list the
    blocked issue as available on an edge it never read.
    """
    related = node.get(key)
    ident = related.get("identifier") if isinstance(related, dict) else None
    if not ident:
        raise BoardBatchError(
            f"{owner}'s {node.get('type')} edge returned no readable {key} — "
            "unread, never reported as unblocked"
        )
    if (related.get("state") or {}).get("type") in RESOLVED_STATE_TYPES:
        return None
    return ident


def blockers_of(issue: dict) -> list[str]:
    """Identifiers of the issues **still** blocking ``issue``.

    Both edge directions are read, but they are not symmetric and claiming they
    were would be misleading. `IssueRelationType` is a *forward* vocabulary and
    this repo only ever creates ``blocks`` (see :func:`place_edges`), so a blocked
    issue's blocker arrives on ``inverseRelations`` with type ``blocks`` — that is
    the load-bearing path. The ``relations`` / ``blocked_by`` branch is a
    defensive read for an edge shaped that way by hand or by Linear's UI.

    A blocker in a completed or canceled state is excluded; see
    :func:`_live_blocker` for why that is the case that actually matters.

    A connection still reporting ``hasNextPage`` is refused, never judged: its
    blocker may stand on the unread page, and an empty answer from a partial
    read lists a blocked issue as available — the missing edge the dispatch gate
    would act on. The listing reads complete every such connection first
    (:func:`_complete_relations`), so this fires only on a read that skipped it.
    A connection that is present but null is refused the same way
    (:func:`_listed_connection`).
    """
    conns = {key: _listed_connection(issue, key) for key in _EDGE_NODES}
    for key, conn in conns.items():
        if (conn.get("pageInfo") or {}).get("hasNextPage"):
            raise BoardBatchError(
                f"{issue.get('identifier', 'an issue')}'s {key} read is "
                "partial — refusing to judge it unblocked"
            )
    owner = issue.get("identifier", "an issue")
    found: list[str] = []
    for node in conns["relations"].get("nodes", []):
        if node.get("type") == "blocked_by":
            ident = _live_blocker(node, "relatedIssue", owner)
            if ident and ident not in found:
                found.append(ident)
    for node in conns["inverseRelations"].get("nodes", []):
        if node.get("type") == "blocks":
            ident = _live_blocker(node, "issue", owner)
            if ident and ident not in found:
                found.append(ident)
    return found


def _is_urgent_claude(issue: dict) -> bool:
    """An un-parked Urgent ``Claude:`` row with no live blocker: the class the
    scheduler dispatches first in first out. A parked row the view's filter lets
    through keeps its number place, never the head of the order."""
    return (
        issue.get("priority") == 1
        and not (issue.get("projectMilestone") or {}).get("name")
        and issue_title.is_claude(issue.get("title"))
        and not blockers_of(issue)
    )


def dispatch_order(issues: list[dict]) -> list[dict]:
    """``view``'s order: the unblocked Urgent ``Claude:`` rows first, oldest
    ``createdAt`` first, then every other row by number.

    The scheduler launches that class first in first out by creation date, so
    the order is read off the listing, never computed in the session. ISO-8601
    UTC timestamps sort as strings; the number breaks a tie, and a row with no
    ``createdAt`` sorts last in its class rather than looking oldest.
    """

    def by_number(issue: dict) -> int:
        return int(issue.get("number") or 0)

    urgent = [i for i in issues if _is_urgent_claude(i)]
    rest = [i for i in issues if not _is_urgent_claude(i)]
    urgent.sort(
        key=lambda i: (not i.get("createdAt"), i.get("createdAt") or "", by_number(i))
    )
    return urgent + sorted(rest, key=by_number)


def format_listing(
    issues: list[dict],
    *,
    show_milestone: bool = False,
    compact: bool = False,
    ordered: bool = False,
) -> list[str]:
    """One compact ``number | priority | title`` line per issue.

    This is the whole reason `list` exists: the same information the MCP
    listing carries, minus the bodies nobody asked for.

    A blocked issue is marked ``[blocked by ENG-###]``, so the question the
    scheduler session asks every bootstrap — "is this blocked" — is answered by
    the cheap listing rather than by a full-body fetch or by the previous
    close-out's prose summary. That summary stays useful as context and is **not**
    the authority: it was measured giving a wrong answer about three Next issues,
    because an edge existed that it never carried.

    ``compact`` drops the marker, for a reader that needs only ids and titles:
    on a heavily edged board the repeated blocker lists were most of the bytes.

    ``ordered`` keeps the caller's order (``view`` passes
    :func:`dispatch_order`'s) in place of the by-number sort.
    """
    if not ordered:
        issues = sorted(issues, key=lambda i: int(i.get("number") or 0))
    lines = []
    for issue in issues:
        priority = PRIORITY_LABELS.get(issue.get("priority") or 0, "none")
        row = (
            f"{issue.get('identifier', '?')} | {priority:<6} | {issue.get('title', '')}"
        )
        if show_milestone:
            milestone = (issue.get("projectMilestone") or {}).get("name") or "-"
            row = f"{row}  [{milestone}]"
        blockers = [] if compact else blockers_of(issue)
        if blockers:
            row = f"{row}  [blocked by {', '.join(blockers)}]"
        lines.append(row)
    return lines


def drop_milestoned(issues: list[dict]) -> list[dict]:
    """Issues carrying no project milestone.

    A milestone means **parked** (see the `schedule` skill's board schema), and
    Linear's issue-list API has no milestone filter — so the drop is
    client-side, which is exactly why it lives here rather than in a query.
    """
    return [i for i in issues if not (i.get("projectMilestone") or {}).get("name")]


def read_issues(refs: list[str], by_number: dict[int, dict]) -> list[str]:
    """``read``: one ``ENG-### | state | milestone | priority | title`` line per
    reference, in the order given.

    Verifying one issue's state and milestone after a write used to cost a whole
    listing — measured at 3.8k tokens of 128 parked issues to confirm one
    milestone, a shape that recurs at every promotion. Each reference goes
    through :func:`resolve_issue`, so a wrong team prefix or an issue outside the
    project is a hard error, never a near miss printed as the answer.
    """
    lines = []
    for raw in refs:
        issue = resolve_issue(raw, by_number)
        state = (issue.get("state") or {}).get("name") or "?"
        milestone = (issue.get("projectMilestone") or {}).get("name") or "-"
        priority = PRIORITY_LABELS.get(issue.get("priority") or 0, "none")
        row = (
            f"{issue.get('identifier', '?')} | {state} | {milestone} | "
            f"{priority} | {issue.get('title', '')}"
        )
        blockers = blockers_of(issue)
        if blockers:
            row = f"{row}  [blocked by {', '.join(blockers)}]"
        lines.append(row)
    return lines


_UPDATE_MUTATION = """
mutation($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) { success }
}
"""


def normalize_priority(value) -> int:
    """A priority given as a name or a number, as Linear's integer scale."""
    if isinstance(value, bool):
        raise BoardBatchError(f"priority {value!r} is not a priority")
    if isinstance(value, int):
        if value not in PRIORITY_LABELS:
            raise BoardBatchError(
                f"priority {value} out of range — expected 0-4 or one of "
                f"{', '.join(PRIORITY_NAMES)}"
            )
        return value
    if isinstance(value, str):
        key = value.strip().lower()
        if key in PRIORITY_NAMES:
            return PRIORITY_NAMES[key]
    raise BoardBatchError(
        f"priority {value!r} unrecognized — expected 0-4 or one of "
        f"{', '.join(PRIORITY_NAMES)}"
    )


def build_update_input(fields: dict) -> dict:
    """Translate a caller's field map into an ``IssueUpdateInput``.

    Rejects unknown field names outright: a typo that silently updated nothing
    would be reported as success, which is worse than failing.
    """
    if not isinstance(fields, dict):
        raise BoardBatchError(
            f"expected an object of fields, got {type(fields).__name__}; "
            f"e.g. {FIELDS_FILE_EXAMPLE}"
        )
    unknown = set(fields) - set(SCALAR_FIELDS)
    if unknown:
        raise BoardBatchError(
            f"unknown field(s) {', '.join(sorted(unknown))} — supported: "
            f"{', '.join(sorted(SCALAR_FIELDS))}"
        )
    update: dict = {}
    for name, value in fields.items():
        arg = SCALAR_FIELDS[name]
        if name == "priority":
            update[arg] = normalize_priority(value)
        elif name == "labels":
            if not isinstance(value, list):
                raise BoardBatchError("labels must be a list of label ids")
            for item in value:
                _refuse_obvious_name("labels", item)
            update[arg] = value
        elif name in TEXT_FIELDS:
            # No `_refuse_obvious_name` here — a title is human-readable prose
            # by definition, so the whitespace heuristic would reject every
            # real value. Instead reject what Linear cannot accept: a title is
            # not clearable, so `null` or blank is a caller mistake rather than
            # a documented way to unset it.
            if not isinstance(value, str) or not value.strip():
                raise BoardBatchError(
                    f"{name} must be a non-empty string; unlike a milestone it "
                    "cannot be cleared, so null/blank is refused rather than "
                    "sent"
                )
            update[arg] = value
        elif name in ID_ONLY_FIELDS:
            _refuse_obvious_name(name, value)
            update[arg] = value
        else:
            # `null` clears the field — which is how a milestone is cleared to
            # un-park a finding, so it must pass through rather than be dropped.
            # `state` and `parent` are resolved later, once the issue (and so its
            # team) is known; see `_resolve_field_values`.
            update[arg] = value
    if not update:
        raise BoardBatchError("no fields to update")
    return update


def _refuse_obvious_name(field: str, value) -> None:
    """Refuse a value that is plainly a human-readable name, not an id.

    Linear takes an id here and nothing else, and a name reaches it as an opaque
    string that dies as an unnamed ``Argument Validation Error`` — the same trap
    that cost one session six round trips on ``state``. ``state`` and ``parent``
    are *resolved* rather than refused; these fields have no cheap lookup, so the
    next best thing is failing with a message that names the problem.

    The test is deliberately **whitespace**, not UUID-shape: the ids callers pass
    are opaque strings this tool must not second-guess, while every real instance
    of the trap (``"Session pending"``, ``"In Review"``, a person's name) contains
    a space. That keeps the guard free of false positives.
    """
    if isinstance(value, str) and value.strip() and any(c.isspace() for c in value):
        raise BoardBatchError(
            f"{field} was given {value!r}, which is a name rather than an id. Linear "
            f"accepts only ids for {field}, and a name fails as an unnamed "
            "Argument Validation Error — look the id up and pass that."
        )


def resolve_state_name(nodes: list, wanted: str) -> str:
    """A state id for ``wanted``, matched case-insensitively by name."""
    lowered = wanted.strip().lower()
    for node in nodes:
        if str(node.get("name", "")).strip().lower() == lowered:
            return str(node["id"])
    names = ", ".join(sorted(str(n.get("name")) for n in nodes))
    raise BoardBatchError(f"no state named {wanted!r} on this team — have: {names}")


def _team_states(api_key: str, team_id: str, cache: dict) -> list:
    """The team's workflow states, read once per team per run."""
    if team_id not in cache:
        data = _post(api_key, _STATES_QUERY, {"teamId": team_id})
        cache[team_id] = (((data.get("team") or {}).get("states")) or {}).get(
            "nodes"
        ) or []
    return cache[team_id]


def _resolve_field_values(
    api_key: str,
    issue: dict,
    update: dict,
    by_number: dict[int, dict],
    cache: dict,
) -> None:
    """Turn caller-friendly ``state`` / ``parent`` values into ids, in place.

    Resolution happens in the pre-flight, **including on a dry run**. That is
    the point: ``--dry-run`` used to resolve issue numbers but never field
    values, so a state name gave a confident green and then failed for real —
    a false green is worse than no check.
    """
    state = update.get("stateId")
    if isinstance(state, str) and not UUID_RE.match(state):
        team_id = (issue.get("team") or {}).get("id")
        if not team_id:
            raise BoardBatchError(
                f"{issue['identifier']} carried no team, so state {state!r} cannot "
                "resolve — pass a state UUID instead"
            )
        update["stateId"] = resolve_state_name(
            _team_states(api_key, team_id, cache), state
        )

    parent = update.get("parentId")
    if parent is not None and not (isinstance(parent, str) and UUID_RE.match(parent)):
        # An issue number or `ENG-###` — resolved through the same lookup the
        # tool already uses for the issues being updated.
        update["parentId"] = resolve_issue(parent, by_number)["id"]


def apply_fields(
    api_key: str,
    updates: dict,
    by_number: dict[int, dict],
    *,
    dry_run: bool = False,
    retoken: bool = False,
    emit=None,
) -> list[str]:
    """Apply each issue's field map. Returns one report line per issue.

    A ``title`` that changes the current title's leading token run is refused
    in the pre-flight unless ``retoken`` (see :func:`refuse_retoken`).

    **Validates the whole batch before issuing any write.** Resolution and
    input-building are pure, so doing them up front means a typo in the fifth
    entry fails with nothing mutated — rather than leaving four writes applied
    and the rest not. ``emit`` (default ``print``) reports each write as it
    lands, so an error partway through still leaves an audit trail of what
    actually happened; the returned list is the same lines, for callers that
    want them.
    """
    emit = print if emit is None else emit
    # Pre-flight: resolve and build everything, mutating nothing. Field VALUES
    # are resolved here too, so a dry run validates them rather than reporting a
    # green it has not earned.
    planned = []
    state_cache: dict = {}
    for raw_number, fields in updates.items():
        issue = resolve_issue(raw_number, by_number)
        fields, reason = split_reason(fields, issue)
        update = build_update_input(fields)
        if "title" in update and not retoken:
            refuse_retoken(issue, update["title"])
        _resolve_field_values(api_key, issue, update, by_number, state_cache)
        summary = ", ".join(f"{k}={fields[k]!r}" for k in sorted(fields))
        if reason is not None:
            summary += f", +reason ({len(reason)} char(s))"
        planned.append((issue, update, summary, reason))

    lines = []
    for issue, update, summary, reason in planned:
        if dry_run:
            line = f"WOULD SET {issue['identifier']} | {summary}"
        else:
            data = _post(
                api_key, _UPDATE_MUTATION, {"id": issue["id"], "input": update}
            )
            if not (data.get("issueUpdate") or {}).get("success"):
                raise BoardBatchError(
                    f"{issue['identifier']}: issueUpdate reported failure"
                )
            line = f"SET {issue['identifier']} | {summary}"
            if reason is not None:
                # After the state write, never before: a reason appended to an
                # issue whose cancel then failed would record a kill that did
                # not happen. A failed append after a landed state write is
                # reported on this issue's line and stops the batch, so the
                # caller knows exactly which reason to re-append. The append
                # does not dedup, so a re-run of the WHOLE file would append
                # every earlier entry's reason a second time — the error says
                # so rather than leaving the natural recovery to double them.
                try:
                    linear_issue.append_body(
                        api_key, issue["identifier"], reason, dry_run=False
                    )
                except linear_issue.LinearIssueError as exc:
                    emit(f"{line} — but the reason append failed: {exc}")
                    raise BoardBatchError(
                        f"{issue['identifier']}: state set, reason not appended "
                        "— re-append it with linear_issue.py append; every entry "
                        "printed SET above is done, so re-run only the entries "
                        "after this one, never the whole file (it would append "
                        "their reasons twice)"
                    ) from exc
                line += " | reason appended"
        emit(line)
        lines.append(line)
    return lines


def split_reason(fields, issue: dict) -> tuple[object, str | None]:
    """``fields`` without its ``reason``, and the reason (or ``None``).

    A reason rides only with a ``state`` write — it is the why of a cancel or
    a hold, and appended alone it would be a body edit this field-only tool
    otherwise refuses. Blank text is refused rather than appended.
    """
    if not isinstance(fields, dict) or "reason" not in fields:
        return fields, None
    rest = {k: v for k, v in fields.items() if k != "reason"}
    reason = fields["reason"]
    if "state" not in rest:
        raise BoardBatchError(
            f"{issue['identifier']}: 'reason' rides only beside 'state' — "
            "append a note alone with linear_issue.py append"
        )
    if not isinstance(reason, str) or not reason.strip():
        raise BoardBatchError(f"{issue['identifier']}: 'reason' must be non-empty text")
    return rest, reason


def _as_ref(raw) -> tuple[str | None, int]:
    """An issue reference as ``(team_prefix_or_None, number)``.

    Accepts ``123``, ``"123"``, or ``"ENG-123"``. The prefix is **kept** rather
    than discarded: Linear numbers are per-team, so throwing it away would let
    ``"FIN-123"`` silently resolve to ``ENG-123`` and mutate the wrong issue.
    :func:`resolve_issue` is what enforces it.
    """
    if isinstance(raw, bool):
        raise BoardBatchError(f"cannot read an issue number from {raw!r}")
    if isinstance(raw, int):
        number = raw
        prefix = None
    else:
        text = str(raw).strip().upper()
        prefix = None
        if "-" in text:
            prefix, _, text = text.rpartition("-")
            prefix = prefix or None
        try:
            number = int(text)
        except ValueError as e:
            raise BoardBatchError(f"cannot read an issue number from {raw!r}") from e
    if number <= 0:
        raise BoardBatchError(f"issue number must be positive, got {raw!r}")
    return prefix, number


def resolve_issue(raw, by_number: dict[int, dict], label: str = "issue") -> dict:
    """The issue ``raw`` names, or a hard error — never a guess.

    Validates a caller-supplied team prefix against the resolved issue's own
    ``identifier``, so a reference from another team fails loudly instead of
    mutating this project's issue of the same number.
    """
    prefix, number = _as_ref(raw)
    issue = by_number.get(number)
    if issue is None:
        raise BoardBatchError(
            f"{label} {raw!r} is not in this project — refusing to "
            "guess; check the number and the project"
        )
    if prefix is not None:
        actual = str(issue.get("identifier", "")).rpartition("-")[0].upper()
        if actual and prefix != actual:
            raise BoardBatchError(
                f"{label} {raw!r} names team {prefix}, but issue {number} in "
                f"this project is {issue.get('identifier')} — refusing to "
                "mutate a different team's issue"
            )
    return issue


def referenced_numbers(refs) -> list[int]:
    """The issue numbers an iterable of references names, to bound a read.

    Deliberately lenient: a reference it cannot parse is skipped rather than
    rejected, because :func:`apply_fields` and :func:`place_edges` already
    pre-flight the whole payload and their errors name the offending entry
    precisely. Raising here would duplicate that validation in a second place
    and change those messages; the only consequence of a skip is that the
    resolver does not fetch an issue the pre-flight is about to reject anyway.
    """
    numbers: list[int] = []
    for raw in refs:
        try:
            numbers.append(_as_ref(raw)[1])
        except BoardBatchError:
            continue
    return numbers


def update_refs(updates: dict) -> list:
    """The issue references a ``fields`` payload names: every key, plus each
    ``parent`` value that is not already a UUID.

    The parent is a reference too, and :func:`_resolve_field_values` resolves
    it through the same bounded lookup — so a read scoped to the keys alone
    never fetched it, and every parent given as a number was refused as "not in
    this project" while being exactly that.
    """
    refs: list = list(updates)
    for fields in updates.values():
        parent = fields.get("parent") if isinstance(fields, dict) else None
        if parent is not None and not (
            isinstance(parent, str) and UUID_RE.match(parent)
        ):
            refs.append(parent)
    return refs


#: The reference keys an ``edges`` pair carries. Named once so `pair_refs` and
#: `place_edges` cannot disagree: a third key added to one and not the other
#: would be silently under-fetched, surfacing as a spurious "not in this project"
#: error on a payload that is actually valid.
EDGE_REF_KEYS = ("blocker", "blocked")


def pair_refs(pairs: list) -> list:
    """Every issue reference in an ``edges`` payload, in order.

    Skips a malformed pair for the same reason :func:`referenced_numbers` skips
    a malformed reference — :func:`place_edges` owns that error.
    """
    return [
        pair[key]
        for pair in pairs
        if isinstance(pair, dict)
        for key in EDGE_REF_KEYS
        if key in pair
    ]


_RELATION_MUTATION = """
mutation($input: IssueRelationCreateInput!) {
  issueRelationCreate(input: $input) { success }
}
"""

# Removal needs the relation's own id, which the pair does not carry — so the
# edge is looked up on the blocker first. Selecting only what identifies the
# relation keeps this as cheap as the rest of the tool. The read pages: an
# unbounded `relations` took Linear's default page, so on a blocker with more
# edges than that an existing edge could be missed — a duplicate create on a
# place, a copy left standing on a removal.
_RELATIONS_QUERY = """
query($id: String!, $first: Int!, $after: String) {
  issue(id: $id) {
    relations(first: $first, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { id type relatedIssue { id identifier } }
    }
  }
}
"""

_RELATION_DELETE = """
mutation($id: String!) {
  issueRelationDelete(id: $id) { success }
}
"""


def find_relation_ids(
    api_key: str, blocker: dict, blocked: dict, relation_type: str = "blocks"
) -> list[str]:
    """Every id of a ``blocker -> blocked`` relation, empty if absent.

    Every copy, not the first: Linear can hold one pair twice (two sessions
    placing the same edge minutes apart did), and a removal that deleted only
    the first match would leave the edge standing while printing that it
    unlinked.
    """
    nodes = _page_through(
        api_key,
        _RELATIONS_QUERY,
        {"id": blocker["id"]},
        lambda data: (data.get("issue") or {}).get("relations") or {},
        page_size=INHERIT_FIRST,
    )
    return [
        node["id"]
        for node in nodes
        if node.get("id")
        and node.get("type") == relation_type
        and (node.get("relatedIssue") or {}).get("id") == blocked["id"]
    ]


def place_edges(
    api_key: str,
    pairs: list,
    by_number: dict[int, dict],
    *,
    dry_run: bool = False,
    remove: bool = False,
    emit=None,
    relation_type: str = "blocks",
) -> list[str]:
    """Add (or, with ``remove``, delete) operator-directed ``blocks`` edges.

    ``relation_type="related"`` places a non-gating ``related`` link instead
    (a fold carrying its folded issues' links); the pair's order is then
    immaterial and an existing link either way counts as present.

    Refuses an empty list on purpose. This subcommand has no discovery mode and
    must never be handed a list it computed itself: an edge that nobody decided
    is exactly the spurious edge the human-curated rule exists to prevent.
    Removal is the same policy in reverse — a human decided the edge should go.
    """
    if not pairs:
        raise BoardBatchError(
            "edges refuses an empty pair list — it executes an operator's "
            "decision and has no discovery mode"
        )
    # Pre-flight the whole list before placing any edge, for the same reason
    # apply_fields does: a bad pair halfway down must not leave the earlier
    # edges placed. A half-applied set of blocking edges is worse than none —
    # it silently drops issues out of the available set.
    planned = []
    for pair in pairs:
        if not isinstance(pair, dict) or any(k not in pair for k in EDGE_REF_KEYS):
            raise BoardBatchError(
                f"each pair needs 'blocker' and 'blocked' keys, got {pair!r}"
            )
        blocker = resolve_issue(pair["blocker"], by_number, "blocker")
        blocked = resolve_issue(pair["blocked"], by_number, "blocked")
        if blocker["id"] == blocked["id"]:
            raise BoardBatchError(f"{blocker['identifier']} cannot block itself")
        planned.append((blocker, blocked))

    emit = print if emit is None else emit
    lines = []
    for blocker, blocked in planned:
        verb = "blocks" if relation_type == "blocks" else "relates to"
        arrow = f"{blocker['identifier']} {verb} {blocked['identifier']}"

        def existing(blocker=blocker, blocked=blocked) -> list[str]:
            ids = find_relation_ids(api_key, blocker, blocked, relation_type)
            if relation_type != "blocks":
                ids += find_relation_ids(api_key, blocked, blocker, relation_type)
            return ids

        if dry_run:
            line = f"WOULD {'UNLINK' if remove else 'LINK'} {arrow}"
        elif remove:
            relation_ids = existing()
            if not relation_ids:
                # Report rather than raise: removing an edge that is already
                # gone is the operator's intended end state either way, and
                # aborting would strand the rest of the batch.
                line = f"ABSENT {arrow} (no such edge — nothing removed)"
            else:
                for removed, relation_id in enumerate(relation_ids):
                    data = _post(api_key, _RELATION_DELETE, {"id": relation_id})
                    if not (data.get("issueRelationDelete") or {}).get("success"):
                        # Name the copies already gone, so a re-run's ABSENT
                        # or UNLINKED is read against what this run removed.
                        raise BoardBatchError(
                            f"{arrow}: issueRelationDelete reported failure "
                            f"({removed} of {len(relation_ids)} copies removed)"
                        )
                copies = len(relation_ids)
                line = f"UNLINKED {arrow}" + (
                    f" ({copies} copies)" if copies > 1 else ""
                )
        elif existing():
            # Skip rather than post a second relation: a repeated create is
            # how one pair comes to be held twice, and the edge is already the
            # operator's intended end state, as the set form treats it.
            line = f"PRESENT {arrow} (already linked — nothing posted)"
        else:
            data = _post(
                api_key,
                _RELATION_MUTATION,
                {
                    "input": {
                        "issueId": blocker["id"],
                        "relatedIssueId": blocked["id"],
                        "type": relation_type,
                    }
                },
            )
            if not (data.get("issueRelationCreate") or {}).get("success"):
                raise BoardBatchError(f"{arrow}: issueRelationCreate reported failure")
            line = f"LINKED {arrow}"
        emit(line)
        lines.append(line)
    return lines


# --- inherit: the advisor filing's two edge rules -----------------------------
#
# Rule 1: the governing issue blocks each child it filed. Rule 2: each child
# blocks every OPEN issue the governing issue blocks. Both are proposals in the
# `ratify-staged` filing ask; this computes the pairs from Linear so the session
# never lists them in its context, and places only what the operator's yes did
# not strike.

# The three sizes below serve both chunked edge writers: `inherit` and the
# `edges` set form (`place_edge_set`). They carry the `INHERIT_` name because
# `inherit` introduced them.

#: Connection page for an issue's relations (and the governing issue's
#: children). An issue past it is refused rather than half-read: a truncated
#: read would place a partial set and report it complete. The one-pair
#: `edges` read (`find_relation_ids`) pages at this size instead, since it
#: reads one blocker and nests nothing.
INHERIT_FIRST = 100

#: Issues per relations read (inherit's children, the set form's blockers),
#: kept small because each nests its own relations connection and Linear
#: scores the product.
INHERIT_READ_CHUNK = 25

#: Relation writes per request, creates or deletes. A large set never rides on
#: one API call, and a chunk that fails leaves every earlier chunk written,
#: which a re-run skips.
INHERIT_CHUNK = 20

_INHERIT_PARENT_QUERY = """
query($id: String!, $first: Int!) {
  issue(id: $id) {
    id
    identifier
    relations(first: $first) {
      pageInfo { hasNextPage }
      nodes { type relatedIssue { id identifier state { type } } }
    }
    children(first: $first) {
      pageInfo { hasNextPage }
      nodes { id identifier state { type } }
    }
  }
}
"""

_INHERIT_CHILDREN_QUERY = """
query($ids: [ID!], $first: Int!, $relFirst: Int!) {
  issues(filter: { id: { in: $ids } }, first: $first) {
    nodes {
      id
      relations(first: $relFirst) {
        pageInfo { hasNextPage }
        nodes { type relatedIssue { id } }
      }
    }
  }
}
"""


def _connection(node: dict, key: str, owner: str) -> list[dict]:
    """The nodes of ``node[key]``, refusing a truncated page."""
    conn = node.get(key) or {}
    if (conn.get("pageInfo") or {}).get("hasNextPage"):
        raise BoardBatchError(
            f"{owner} has more than {INHERIT_FIRST} {key} — refusing a "
            "partial read that would place a partial set"
        )
    return conn.get("nodes") or []


def _is_open(node: dict) -> bool:
    return (node.get("state") or {}).get("type") not in RESOLVED_STATE_TYPES


def read_inheritance(api_key: str, parent_id: str) -> dict:
    """The governing issue's open children, the open issues it blocks, and
    every ``blocks`` edge already present among them.

    The blocked set excludes the parent's own children: once rule 1 has run,
    the parent blocks them too, and a child must not inherit an edge onto its
    sibling. A closed child is left out as well, since a rejected task (a
    canceled child) should carry no edge.
    """
    data = _post(
        api_key, _INHERIT_PARENT_QUERY, {"id": parent_id, "first": INHERIT_FIRST}
    )
    issue = data.get("issue")
    if not issue:
        raise BoardBatchError(f"issue {parent_id!r} not found")
    ident = issue["identifier"]
    kids = _connection(issue, "children", ident)
    child_ids = {kid["id"] for kid in kids}
    children = [
        {"id": kid["id"], "identifier": kid["identifier"]}
        for kid in kids
        if _is_open(kid)
    ]
    existing: set[tuple[str, str]] = set()
    targets, closed = [], 0
    for rel in _connection(issue, "relations", ident):
        related = rel.get("relatedIssue") or {}
        if rel.get("type") != "blocks" or not related.get("id"):
            continue
        existing.add((issue["id"], related["id"]))
        if related["id"] in child_ids:
            continue
        if not _is_open(related):
            closed += 1
            continue
        targets.append({"id": related["id"], "identifier": related["identifier"]})

    ids = [child["id"] for child in children]
    for start in range(0, len(ids), INHERIT_READ_CHUNK):
        chunk = ids[start : start + INHERIT_READ_CHUNK]
        nodes = (
            _post(
                api_key,
                _INHERIT_CHILDREN_QUERY,
                {"ids": chunk, "first": len(chunk), "relFirst": INHERIT_FIRST},
            ).get("issues")
            or {}
        ).get("nodes") or []
        if len(nodes) != len(chunk):
            # A child missing here would lose its existing edges and have them
            # created again, so it is refused like a truncated page.
            raise BoardBatchError(
                f"{ident}: read {len(nodes)} of {len(chunk)} children's "
                "relations — refusing a partial read"
            )
        for node in nodes:
            for rel in _connection(node, "relations", node.get("id", "a child")):
                related = rel.get("relatedIssue") or {}
                if rel.get("type") == "blocks" and related.get("id"):
                    existing.add((node["id"], related["id"]))
    return {
        "parent": {"id": issue["id"], "identifier": ident},
        "children": children,
        "targets": targets,
        "closed_targets": closed,
        "existing": existing,
    }


def _unlinked_children(snapshot: dict) -> list[str]:
    """Open children missing any edge a placement run would add: an earlier
    round's tasks, or one whose child, blocked issue or pair an earlier answer
    struck. Before this round's filing no child is new, so each one named is a
    strike that would be silently undone unless the ask repeats it."""
    parent_id = snapshot["parent"]["id"]
    existing = snapshot["existing"]
    return [
        child["identifier"]
        for child in snapshot["children"]
        if (parent_id, child["id"]) not in existing
        or any((child["id"], t["id"]) not in existing for t in snapshot["targets"])
    ]


def format_inherit_preview(snapshot: dict) -> str:
    """The filing ask's one line: how many open issues the parent blocks, and
    any open child already filed that the placement would also cover — so an
    earlier round's strike comes back up for a decision instead of being
    silently undone."""
    targets = snapshot["targets"]
    line = (
        f"INHERIT {snapshot['parent']['identifier']} blocks "
        f"{len(targets)} open issue(s)"
    )
    if targets:
        line += ": " + " ".join(t["identifier"] for t in targets)
    if snapshot["closed_targets"]:
        line += f" ({snapshot['closed_targets']} closed, ignored)"
    unlinked = _unlinked_children(snapshot)
    if unlinked:
        line += "; existing open child(ren) also covered: " + " ".join(unlinked)
    return line


def _names(ref, issue: dict) -> bool:
    """Whether reference ``ref`` names ``issue`` (number, and team if given)."""
    prefix, number = _as_ref(ref)
    team, _, digits = str(issue["identifier"]).upper().rpartition("-")
    return digits == str(number) and (prefix is None or prefix == team)


def plan_inheritance(
    snapshot: dict,
    *,
    strike_children: list = (),
    strike_targets: list = (),
    strike_pairs: list = (),
    no_parent_edges: bool = False,
) -> tuple[list[tuple[dict, dict]], int]:
    """The ratified ``(blocker, blocked)`` pairs, and how many were struck.

    A strike that names nothing in the proposed set is refused before any
    write: a typo would otherwise leave the edge the operator struck to be
    placed, which is the expensive direction.
    """
    parent = snapshot["parent"]
    proposed = [(parent, child, "parent") for child in snapshot["children"]]
    proposed += [
        (child, target, "inherited")
        for child in snapshot["children"]
        for target in snapshot["targets"]
    ]

    def struck(blocker: dict, blocked: dict, kind: str) -> bool:
        child = blocked if kind == "parent" else blocker
        return (
            (kind == "parent" and no_parent_edges)
            or any(_names(ref, child) for ref in strike_children)
            or (
                kind == "inherited"
                and any(_names(ref, blocked) for ref in strike_targets)
            )
            or any(_names(a, blocker) and _names(b, blocked) for a, b in strike_pairs)
        )

    for label, refs, pool in (
        ("--strike-child", strike_children, snapshot["children"]),
        ("--strike-target", strike_targets, snapshot["targets"]),
    ):
        for ref in refs:
            if not any(_names(ref, issue) for issue in pool):
                raise BoardBatchError(
                    f"{label} {ref} names no issue in {parent['identifier']}'s "
                    "proposed set — refusing to place anything"
                )
    for a, b in strike_pairs:
        if not any(_names(a, x) and _names(b, y) for x, y, _ in proposed):
            raise BoardBatchError(
                f"--strike-pair {a} {b} names no proposed edge — refusing to "
                "place anything"
            )

    kept = [(x, y) for x, y, kind in proposed if not struck(x, y, kind)]
    return kept, len(proposed) - len(kept)


#: Per relation mutation: the variable's GraphQL type and the argument it binds.
_CHUNK_SHAPES = {
    "issueRelationCreate": ("IssueRelationCreateInput!", "input"),
    "issueRelationDelete": ("String!", "id"),
}


def _chunk_mutation(size: int, op: str = "issueRelationCreate") -> str:
    """One request running ``op`` ``size`` times under aliases ``e0 …``."""
    var_type, arg = _CHUNK_SHAPES[op]
    decls = ", ".join(f"$i{n}: {var_type}" for n in range(size))
    fields = " ".join(f"e{n}: {op}({arg}: $i{n}) {{ success }}" for n in range(size))
    return f"mutation({decls}) {{ {fields} }}"


def _write_in_chunks(
    api_key: str,
    op: str,
    values: list,
    labels: list[str],
    stopped,
    hint: str,
) -> int:
    """Run ``op`` once per value, :data:`INHERIT_CHUNK` per request, and return
    how many landed. A failed chunk raises with ``stopped(done)`` and ``hint``;
    the caller's re-run resumes, since its read skips what already landed."""
    done = 0
    for start in range(0, len(values), INHERIT_CHUNK):
        chunk = values[start : start + INHERIT_CHUNK]
        variables = {f"i{n}": value for n, value in enumerate(chunk)}
        try:
            data = _post(api_key, _chunk_mutation(len(chunk), op), variables)
            failed = [
                labels[start + n]
                for n in range(len(chunk))
                if not (data.get(f"e{n}") or {}).get("success")
            ]
            if failed:
                raise BoardBatchError(f"{op} reported failure for " + ", ".join(failed))
        except BoardBatchError as e:
            # "At least": the failed chunk is never counted, though some of its
            # writes may have landed (a raised `_post` discards partial data; a
            # per-alias failure leaves its siblings written).
            raise BoardBatchError(
                f"{stopped(done)}: {e} — re-run the same command (what landed "
                f"is skipped); {hint}"
            ) from e
        done += len(chunk)
    return done


def place_inherited(
    api_key: str,
    snapshot: dict,
    pairs: list[tuple[dict, dict]],
    struck: int,
    *,
    dry_run: bool = False,
) -> str:
    """Place ``pairs`` in chunks, skipping any edge that already exists, and
    return the one summary line.

    Only creates, never deletes: the parent's own edges are not touched. A
    chunk that fails stops the run with the count already placed, and the same
    command resumes it, since a placed edge is skipped as existing.
    """
    existing = snapshot["existing"]
    todo = [(x, y) for x, y in pairs if (x["id"], y["id"]) not in existing]
    skipped = len(pairs) - len(todo)
    placed = 0
    if not dry_run:
        placed = _write_in_chunks(
            api_key,
            "issueRelationCreate",
            [
                {"issueId": x["id"], "relatedIssueId": y["id"], "type": "blocks"}
                for x, y in todo
            ],
            [f"{x['identifier']} blocks {y['identifier']}" for x, y in todo],
            lambda done: (
                f"inherit stopped after placing at least {done} of {len(todo)} edge(s)"
            ),
            "if one pair fails every time, re-run with --strike-pair for it",
        )
    verb = f"would place {len(todo)}" if dry_run else f"placed {placed}"
    # The targets are named, not just counted: this read happens at placement,
    # so a target added since the ask's preview is visible here.
    targets = " ".join(t["identifier"] for t in snapshot["targets"]) or "none"
    return (
        f"INHERIT {snapshot['parent']['identifier']}: {verb}, "
        f"skipped {skipped} existing, struck {struck} "
        f"({len(snapshot['children'])} open child(ren); "
        f"inherited targets: {targets})"
    )


# --- edges set form: every blocker blocks every blocked ----------------------
#
# A mass placement used to be a hand-authored pair file or a throwaway script
# (one curator session wrote four pair files and generated a 435-pair one).
# The operator names both sets; the product is theirs, not a derived edge.

_SET_RELATIONS_QUERY = """
query($ids: [ID!], $first: Int!, $relFirst: Int!) {
  issues(filter: { id: { in: $ids } }, first: $first) {
    nodes {
      id
      relations(first: $relFirst) {
        pageInfo { hasNextPage }
        nodes { id type relatedIssue { id } }
      }
    }
  }
}
"""


def split_refs(values: list[str], flag: str) -> list[str]:
    """Repeatable, comma-listed references, de-duplicated in order. An empty
    item (``ENG-1,,ENG-2``) is refused: a typo must not narrow the set."""
    refs: list[str] = []
    for value in values:
        for item in str(value).split(","):
            item = item.strip()
            if not item:
                raise BoardBatchError(f"{flag} {value!r} has an empty item")
            if item.upper() not in (r.upper() for r in refs):
                refs.append(item)
    return refs


def _unique_by_id(issues) -> list[dict]:
    """``issues`` with repeats of one resolved issue dropped, order kept."""
    seen: set[str] = set()
    unique = []
    for issue in issues:
        if issue["id"] not in seen:
            seen.add(issue["id"])
            unique.append(issue)
    return unique


def read_set_edges(api_key: str, blockers: list[dict]) -> dict:
    """Every ``blocks`` edge leaving ``blockers``, as ``(blocker id, blocked
    id) -> [relation id, …]`` — a list, since Linear can hold a pair twice and
    a removal must delete every copy. A truncated or partial read is refused,
    since a missing edge would be placed twice or reported absent."""
    edges: dict[tuple[str, str], list[str]] = {}
    ids = [b["id"] for b in blockers]
    for start in range(0, len(ids), INHERIT_READ_CHUNK):
        chunk = ids[start : start + INHERIT_READ_CHUNK]
        nodes = (
            _post(
                api_key,
                _SET_RELATIONS_QUERY,
                {"ids": chunk, "first": len(chunk), "relFirst": INHERIT_FIRST},
            ).get("issues")
            or {}
        ).get("nodes") or []
        if len(nodes) != len(chunk):
            raise BoardBatchError(
                f"read {len(nodes)} of {len(chunk)} blockers' relations — "
                "refusing a partial read"
            )
        for node in nodes:
            for rel in _connection(node, "relations", node.get("id", "a blocker")):
                related = rel.get("relatedIssue") or {}
                if rel.get("type") == "blocks" and related.get("id"):
                    edges.setdefault((node["id"], related["id"]), []).append(
                        rel.get("id")
                    )
    return edges


def place_edge_set(
    api_key: str,
    blocker_refs: list[str],
    blocked_refs: list[str],
    by_number: dict[int, dict],
    *,
    dry_run: bool = False,
    remove: bool = False,
) -> str:
    """Add (or, with ``remove``, delete) ``blocker x blocked`` in chunks,
    skipping edges already in the wanted end state, and return the one summary
    line. Every reference resolves, and no issue sits in both sets, before
    anything is read or written."""
    # De-duplicated by resolved id, not by reference text: `2` and `ENG-2` are
    # one issue, and a pair named twice would be written (or deleted) twice.
    blockers = _unique_by_id(
        resolve_issue(r, by_number, "blocker") for r in blocker_refs
    )
    blocked = _unique_by_id(
        resolve_issue(r, by_number, "blocked") for r in blocked_refs
    )
    both = {b["id"] for b in blockers} & {b["id"] for b in blocked}
    if both:
        names = " ".join(b["identifier"] for b in blockers if b["id"] in both)
        raise BoardBatchError(f"{names} in both sets — an issue cannot block itself")
    product = [(x, y) for x in blockers for y in blocked]
    existing = read_set_edges(api_key, blockers)
    present = [(x, y) for x, y in product if (x["id"], y["id"]) in existing]
    todo = present if remove else [p for p in product if p not in present]
    skipped = len(product) - len(todo)
    head = (
        f"EDGES {' '.join(b['identifier'] for b in blockers)} x "
        f"{' '.join(b['identifier'] for b in blocked)}"
    )
    verb, noun = ("remove", "absent") if remove else ("place", "existing")
    if dry_run:
        return f"{head}: would {verb} {len(todo)}, skipped {skipped} {noun}"
    past = "removed" if remove else "placed"
    if remove:
        # Every relation id of each present pair: a pair Linear holds twice is
        # deleted twice, so the edge is gone rather than reported gone.
        rels = [(x, y, rel) for x, y in todo for rel in existing[(x["id"], y["id"])]]
        labels = [f"{x['identifier']} blocks {y['identifier']}" for x, y, _ in rels]
        values = [rel for _, _, rel in rels]
        op = "issueRelationDelete"
    else:
        labels = [f"{x['identifier']} blocks {y['identifier']}" for x, y in todo]
        values = [
            {"issueId": x["id"], "relatedIssueId": y["id"], "type": "blocks"}
            for x, y in todo
        ]
        op = "issueRelationCreate"
    _write_in_chunks(
        api_key,
        op,
        values,
        labels,
        lambda n: f"edges stopped with at least {n} of {len(values)} {past}",
        "if one pair fails every time, drop its issue from the set"
        + ("" if remove else " and place that pair with the one-pair form"),
    )
    # Counted in pairs, as the dry run counts, so a rehearsal predicts the
    # run; a removal that deleted a pair Linear held twice says so beside it.
    extra = f" ({len(values)} relations)" if len(values) != len(todo) else ""
    return f"{head}: {past} {len(todo)}{extra}, skipped {skipped} {noun}"


def load_json_file(path: str) -> object:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError as e:
        raise BoardBatchError(f"no such file: {path}") from e
    except (OSError, json.JSONDecodeError) as e:
        raise BoardBatchError(f"cannot read {path}: {e}") from e


def _add_dry_run(parser: argparse.ArgumentParser, *, top_level: bool) -> None:
    """``--dry-run``, registered on the top level *and* on each write
    subcommand so it is accepted in either position.

    Registering it only on the top-level parser made
    ``edges --pairs f --dry-run`` — the form anyone would type — exit 2 on an
    unrecognized argument. For the one flag whose entire job is to rehearse a
    destructive write safely, failing on the natural spelling is the wrong
    default.

    The subcommand copies default to ``SUPPRESS`` rather than ``False``: a
    subparser writes its defaults into the SAME namespace after the top-level
    parse, so a plain ``False`` default there would silently overwrite
    ``--dry-run edges …`` back to a live run — turning the rehearsal flag into
    a no-op exactly when it was passed correctly.
    """
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False if top_level else argparse.SUPPRESS,
        help="print what would be written without writing it",
    )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="board_batch.py")
    _add_dry_run(parser, top_level=True)
    sub = parser.add_subparsers(dest="cmd", required=True)

    listing = sub.add_parser("list", help="compact board listing")
    listing.add_argument(
        "--state",
        default="Backlog",
        help="workflow state to list (default Backlog); 'all' for every state",
    )
    listing.add_argument(
        "--include-milestoned",
        action="store_true",
        help="include parked (milestoned) issues, which are dropped by default",
    )
    listing.add_argument(
        "--show-milestone",
        action="store_true",
        help="append each issue's milestone name",
    )
    listing.add_argument(
        "--compact",
        action="store_true",
        help="id, priority and title only: drop each row's blocked-by list",
    )
    listing.add_argument(
        "--updated-since",
        type=parse_updated_since,
        default=None,
        metavar="WHEN",
        help="only issues changed since WHEN: an ISO timestamp, or an ISO "
        "duration ago (P1D, PT6H)",
    )

    view = sub.add_parser("view", help="the operator's named custom view, as listed")
    view.add_argument("--name", default="Next", help="custom view name (default Next)")

    launch = sub.add_parser(
        "launch", help="the rows to launch, in order, read fresh off the view"
    )
    launch.add_argument("--name", default="Next", help="custom view (default Next)")
    launch.add_argument(
        "--first", type=int, default=None, metavar="N", help="operator-named row"
    )
    launch.add_argument(
        "--live",
        default="",
        metavar="N,N",
        help="numbers whose session is already live (left out)",
    )
    launch.add_argument(
        "--all", action="store_true", help="the full order, not the first five"
    )

    read = sub.add_parser(
        "read", help="state, milestone, priority and title of named issues"
    )
    read.add_argument("refs", nargs="+", metavar="ENG-###", help="issues to read")

    for name, help_text, epilog in (
        ("fields", "batch non-body issue-field updates", FIELDS_EPILOG),
        (
            "priorities",
            "batch priority updates (a thin alias of fields)",
            PRIORITIES_EPILOG,
        ),
    ):
        p = sub.add_parser(
            name,
            help=help_text,
            epilog=epilog,
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        source = p.add_mutually_exclusive_group(required=True)
        source.add_argument("--updates", help="path to the updates JSON")
        source.add_argument("--id", help="ENG-### for one inline write")
        if name == "priorities":
            p.add_argument("--priority", help="with --id: 0-4 or a priority name")
        else:
            p.add_argument(
                "--set",
                action="append",
                default=[],
                metavar="FIELD=VALUE",
                help="with --id (repeatable); VALUE is JSON-decoded when it "
                "parses (null, 2, [...]) and a plain string otherwise",
            )
        _add_dry_run(p, top_level=False)
        if name == "fields":
            p.add_argument(
                "--retoken",
                action="store_true",
                help="allow a title write to change the leading [Verb/Substrate] "
                "/ [Operator] / Claude: token run",
            )

    state_cmd = sub.add_parser(
        "state",
        help="transition ONE issue's workflow state (a thin alias of fields)",
    )
    state_cmd.add_argument("--id", required=True, help="ENG-### identifier")
    state_cmd.add_argument("--state", required=True, help="target workflow state name")
    _add_dry_run(state_cmd, top_level=False)

    edges = sub.add_parser(
        "edges",
        help="add or remove operator-directed blocking edges",
        epilog=EDGES_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pair_source = edges.add_mutually_exclusive_group(required=True)
    pair_source.add_argument("--pairs", help="path to the pair-list JSON")
    pair_source.add_argument(
        "--blocker",
        action="append",
        help="ENG-### blocker (repeatable or comma-listed: the set form)",
    )
    edges.add_argument(
        "--blocked",
        action="append",
        help="with --blocker: the ENG-### it blocks (repeatable or comma-listed)",
    )
    edges.add_argument(
        "--remove",
        action="store_true",
        help="delete the named edges instead of creating them",
    )
    edges.add_argument(
        "--related",
        action="store_true",
        help="with --pairs or one --blocker/--blocked pair: place a non-gating "
        "'related' link instead of a blocking edge",
    )
    _add_dry_run(edges, top_level=False)

    inherit = sub.add_parser(
        "inherit",
        help="an advisor filing's ratified edges: the parent blocks its "
        "children, which inherit its open blocked set",
    )
    inherit.add_argument("--from", dest="parent", required=True, help="parent ENG-###")
    inherit.add_argument(
        "--parent-children",
        action="store_true",
        help="place the edges; without it, print the preview line only",
    )
    inherit.add_argument(
        "--strike-child",
        action="append",
        default=[],
        metavar="ENG-###",
        help="drop every edge of this child (repeatable)",
    )
    inherit.add_argument(
        "--strike-target",
        action="append",
        default=[],
        metavar="ENG-###",
        help="drop this inherited blocked issue (repeatable)",
    )
    inherit.add_argument(
        "--strike-pair",
        action="append",
        default=[],
        nargs=2,
        metavar=("BLOCKER", "BLOCKED"),
        help="drop one edge (repeatable)",
    )
    inherit.add_argument(
        "--no-parent-edges",
        action="store_true",
        help="drop the parent-blocks-child edges as a set",
    )
    _add_dry_run(inherit, top_level=False)

    aged = sub.add_parser(
        "aged", help="the Todo age bump set; --write applies it in one batch"
    )
    aged.add_argument("--write", action="store_true", help="apply the printed bump set")
    _add_dry_run(aged, top_level=False)

    return parser.parse_args(argv[1:])


def _normalize_priority_updates(raw: object) -> dict:
    """`priorities` takes a flat ``{number: priority}`` map; widen it to the
    ``{number: {field: value}}`` shape `fields` applies."""
    if not isinstance(raw, dict):
        raise BoardBatchError(
            "priorities expects an object of number -> priority, e.g. "
            f"{PRIORITIES_FILE_EXAMPLE}"
        )
    return {number: {"priority": value} for number, value in raw.items()}


def _normalize_state_update(identifier: str, state: str) -> dict:
    """``state`` takes one ``ENG-###`` and a state name; widen it to the
    ``{ref: {field: value}}`` shape `fields` applies.

    It exists because the per-session lifecycle transitions — `init-pr`'s move
    to In Progress at bootstrap, the merge gate's to In Review at the local
    green — are single-issue, single-enum writes, and routing them through
    `fields` meant composing a JSON file to carry one value. Through the MCP
    those writes echo the entire stored body back: measured at ~3.6k to
    transmit one enum, on a session where the Linear writes cost roughly three
    times every shell command combined.

    The identifier is passed straight through as the key rather than parsed to
    an int, so it inherits :func:`_as_ref`'s team-prefix validation — a
    ``FIN-123`` cannot silently resolve to ``ENG-123``.
    """
    return {identifier: {"state": state}}


def _inline_value(raw: str) -> object:
    """A ``--set`` value: JSON when it parses, so ``null`` clears a milestone
    and ``2`` is a number, else the plain string (a state or title)."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def inline_updates(args: argparse.Namespace) -> dict:
    """``fields`` / ``priorities`` given ``--id``: the one-entry payload the
    file form would have carried, so it meets the same validation."""
    if args.cmd == "priorities":
        if args.priority is None:
            raise BoardBatchError("priorities --id needs --priority")
        value = args.priority.strip()
        return {args.id: {"priority": int(value) if value.isdecimal() else value}}
    if not args.set:
        raise BoardBatchError(
            "fields --id needs at least one --set FIELD=VALUE, e.g. "
            "--set state=Todo --set milestone=null"
        )
    fields: dict = {}
    for item in args.set:
        name, sep, raw = item.partition("=")
        if not sep or not name.strip():
            raise BoardBatchError(f"--set {item!r} is not FIELD=VALUE")
        if name.strip() in fields:
            raise BoardBatchError(f"--set names {name.strip()!r} twice")
        fields[name.strip()] = _inline_value(raw)
    return {args.id: fields}


def inline_sets(args: argparse.Namespace) -> tuple[list[str], list[str]]:
    """``edges`` given ``--blocker``: the two reference sets, split and
    de-duplicated. One of each is the one-pair form."""
    if not args.blocked:
        raise BoardBatchError("edges --blocker needs --blocked")
    return split_refs(args.blocker, "--blocker"), split_refs(args.blocked, "--blocked")


def _refuse_stray_inline(args: argparse.Namespace) -> None:
    """An inline-only flag beside the file form would be silently ignored."""
    stray = []
    if args.cmd == "edges":
        if args.pairs is not None and args.blocked is not None:
            stray.append("--blocked")
    elif args.cmd == "priorities":
        if args.updates is not None and args.priority is not None:
            stray.append("--priority")
    elif args.updates is not None and args.set:
        stray.append("--set")
    if stray:
        raise BoardBatchError(f"{stray[0]} goes with the inline form, not the file")


def run_inherit(api_key: str, project_id: str, args: argparse.Namespace) -> int:
    """``inherit``: the preview line, or (``--parent-children``) the placement
    summary line. Strikes beside the preview are refused, not ignored."""
    strikes = (
        args.strike_child or args.strike_target or args.strike_pair,
        args.no_parent_edges,
    )
    if any(strikes) and not args.parent_children:
        raise BoardBatchError("strike flags go with --parent-children")
    parent = resolve_issue(
        args.parent,
        index_by_number(
            fetch_issues_by_number(
                api_key, project_id, referenced_numbers([args.parent])
            )
        ),
        "parent",
    )
    snapshot = read_inheritance(api_key, parent["id"])
    if not args.parent_children:
        print(format_inherit_preview(snapshot))
        return 0
    pairs, struck = plan_inheritance(
        snapshot,
        strike_children=args.strike_child,
        strike_targets=args.strike_target,
        strike_pairs=[tuple(p) for p in args.strike_pair],
        no_parent_edges=args.no_parent_edges,
    )
    print(place_inherited(api_key, snapshot, pairs, struck, dry_run=args.dry_run))
    return 0


def run(argv: list[str]) -> int:
    args = _parse_args(argv)
    api_key = env_var("DROPSET_LINEAR_API_KEY")
    project_id = linear_project()

    if args.cmd == "aged":
        return run_aged(api_key, project_id, args)

    if args.cmd == "inherit":
        return run_inherit(api_key, project_id, args)

    if args.cmd == "read":
        # Refuse a malformed reference before any read, rather than after the
        # fetch (and its fresh-issue wait) of the well-formed ones.
        for raw in args.refs:
            _as_ref(raw)
        by_number = index_by_number(
            fetch_issues_by_number(api_key, project_id, referenced_numbers(args.refs))
        )
        for line in read_issues(args.refs, by_number):
            print(line)
        return 0

    if args.cmd == "launch":
        live = {int(n) for n in re.findall(r"\d+", args.live)}
        ordered = dispatch_order(fetch_view_issues(api_key, args.name))
        to_launch, left_out = launch_order.plan(
            ordered, blockers_of, live=live, first=args.first
        )
        limit = None if args.all else launch_order.DEFAULT_LIMIT
        for line in launch_order.format_plan(to_launch, left_out, limit=limit):
            print(line)
        return 0

    if args.cmd in ("list", "view"):
        if args.cmd == "view":
            # No client-side milestone drop: the view's own filter is the point.
            # Milestones are shown so a parked issue the filter lets through is
            # visible, which is the drift this read exists to catch.
            issues = dispatch_order(fetch_view_issues(api_key, args.name))
            lines = format_listing(issues, show_milestone=True, ordered=True)
        else:
            states = None if args.state == "all" else [args.state]
            issues = fetch_issues(api_key, project_id, states, args.updated_since)
            if not args.include_milestoned:
                issues = drop_milestoned(issues)
            lines = format_listing(
                issues, show_milestone=args.show_milestone, compact=args.compact
            )
        for line in lines:
            print(line)
        print(f"-- {len(lines)} issue(s)", file=sys.stderr)
        return 0

    # Every write path loads its payload FIRST, then resolves numbers to ids from
    # a read scoped to what that payload names — so a write's cost tracks the
    # handful of issues it touches rather than the size of the board.
    if args.cmd in ("fields", "priorities", "state"):
        if args.cmd == "state":
            updates = _normalize_state_update(args.id, args.state)
        elif args.id is not None:
            updates = inline_updates(args)
        else:
            _refuse_stray_inline(args)
            raw = load_json_file(args.updates)
            updates = (
                _normalize_priority_updates(raw) if args.cmd == "priorities" else raw
            )
        if not isinstance(updates, dict):
            raise BoardBatchError(
                f"fields expects an object of number -> fields, e.g. "
                f"{FIELDS_FILE_EXAMPLE}"
            )
        if not updates:
            example = (
                PRIORITIES_FILE_EXAMPLE
                if args.cmd == "priorities"
                else FIELDS_FILE_EXAMPLE
            )
            raise BoardBatchError(
                f"nothing to update — the updates file is empty; e.g. {example}"
            )
        by_number = index_by_number(
            fetch_issues_by_number(
                api_key, project_id, referenced_numbers(update_refs(updates))
            )
        )
        # apply_fields reports each write as it lands (see its `emit`), so the
        # caller must not re-print the returned lines.
        apply_fields(
            api_key,
            updates,
            by_number,
            dry_run=args.dry_run,
            retoken=getattr(args, "retoken", False),
        )
        return 0

    if args.blocker is not None:
        blockers, blocked = inline_sets(args)
        if len(blockers) == 1 and len(blocked) == 1:
            pairs = [{"blocker": blockers[0], "blocked": blocked[0]}]
        elif args.related:
            raise BoardBatchError("--related takes --pairs or one single pair")
        else:
            by_number = index_by_number(
                fetch_issues_by_number(
                    api_key, project_id, referenced_numbers(blockers + blocked)
                )
            )
            print(
                place_edge_set(
                    api_key,
                    blockers,
                    blocked,
                    by_number,
                    dry_run=args.dry_run,
                    remove=args.remove,
                )
            )
            return 0
    else:
        _refuse_stray_inline(args)
        pairs = load_json_file(args.pairs)
    if not isinstance(pairs, list):
        raise BoardBatchError(
            "edges expects a list of {blocker, blocked} objects, e.g. "
            f"{EDGES_FILE_EXAMPLE}"
        )
    by_number = index_by_number(
        fetch_issues_by_number(
            api_key, project_id, referenced_numbers(pair_refs(pairs))
        )
    )
    place_edges(
        api_key,
        pairs,
        by_number,
        dry_run=args.dry_run,
        remove=args.remove,
        relation_type="related" if args.related else "blocks",
    )
    return 0


def main() -> int:
    try:
        return run(sys.argv)
    except BoardBatchError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
