#!/usr/bin/env python3
"""ratify_staged.py — stage-two ratification of an advisor session's filed tasks.

The machinery behind the ``ratify-staged`` skill. A session on the advisor
tier (``plan``) files its tasks ``Backlog`` plus
the ``Session pending`` milestone on the operator's filing yes; this tool
drives the review that follows, so the language and the writes live in one
place rather than in each consumer skill.

Five subcommands, every one but ``list`` naming the session's own tasks —
as ids (``--ids``, ``ENG-###``, space- or comma-separated) or as the
sub-issues of its governing issue (``--parent``, see "The parent switch"):

* ``list`` — every open issue under ``Session pending``, one compact line
  each. The milestone is shared by every advisor session, so this is the
  backstop view; a session reviews only its own ids.
* ``ask --ids …`` — the ``AskUserQuestion`` payload for the review ask: one
  checkbox per staged task, never grouped, at most four per question and four
  questions per call (so sixteen tasks fit one ask; more spill into further
  calls). Each description leads with the task's current priority — for a
  freshly staged task, the filer's proposal — so the operator reviews it in
  the same tick, and ends with the body's ``Reviewer concerns`` block when it
  carries one. Printed as compact JSON,
  ``{"calls": [{"questions": [...]}, ...]}``; with ``--out`` the file takes
  the same payload, indented, and stdout prints a ``WROTE`` summary, then each call's
  questions as one ``CALL <n> questions: [...]`` line, ready to pass to
  ``AskUserQuestion`` unchanged — so the file is never read back.
* ``review --ids …`` — for the tasks the operator ticked: each one is
  ``APPROVED`` (no open comment thread — the tick is the approval) or
  ``HELD`` (an open thread, printed with its id and body so the session can
  fold it by the fold protocol).
* ``approve --ids … [--cancel … [--reply-file …]] [--dry-run]`` — the one
  batch write at the end: every approved task loses the milestone and moves
  to Todo, every rejected one is canceled. Refuses the whole batch, writing
  nothing, while any approved task still holds an open thread or is not
  staged, or a canceled one holds an open thread with no ``--reply-file``.
  With one (a shared reason, or one file per ``--cancel`` id in order), each
  open thread on a canceled task gets the reply and is resolved by it before
  the cancel — a curator ``drop`` in one call. Priority is never written
  here; it stands as already set on the issue. A task an earlier, partly
  failed run already moved reports ``ALREADY`` and is skipped, so the same
  command re-runs cleanly.
* ``gate --ids …`` — the close gate: exits 1, naming them, while any of the
  ids is still open under ``Session pending``.
* ``resolve --pairs FILE [--dry-run]`` — the fold's thread write: ``FILE`` is a
  JSON list of ``{"thread": <comment id>, "reply": <text>}``; each reply is
  posted into its thread and the thread resolved by it, one line per thread
  and no body echoed. Every thread is checked before any write (exists, is
  top-level); one already resolved reports ``ALREADY`` and is skipped, so a
  partly failed run re-runs cleanly. One plan session's seven folds cost
  fourteen calls (a reply, then a resolve, each) at a 200k-plus prefix.

**The pool switch.** Every subcommand takes ``--pool staged|inbox``.
``staged`` (the default, so every existing caller is unchanged) is the
``Session pending`` pool above. ``inbox`` is the operator's review inbox —
every open issue in ``Backlog`` with no project milestone — which the curator
drives through the same machinery:

* ``list --pool inbox`` ranks the pool by priority, marking ``[Operator]``
  items (members like any other) with ``[operator]``.
* ``ask`` takes ``--notes`` (a JSON object, inline or a file path, mapping
  id to the one-line commentary that becomes that checkbox's description; the
  title otherwise) and ``--proposals`` (a JSON list of edges
  ``{"edge": {"blocker": …, "blocked": …}, "reason": …}``, and the auditor's
  hand-off kills ``{"kill": …, "reason": …}``, merges
  ``{"merge": [… two or more], "reason": …}``, priority changes
  ``{"priority": {"id": …, "to": …}, "reason": …}`` and retokens
  ``{"retoken": {"ids": [...], <change>}, "reason": …}``, rendered as a further
  multi-select question whose ticks the session executes — an edge or a
  priority through ``board_batch.py``, a retoken through ``retoken``, a kill
  as a cancel, a merge through ``merge-tasks``). Both work on either pool.
* ``approve --pool inbox`` takes **at most one** ``--ids`` — the
  one-at-a-time rule, enforced here rather than in prose — plus any number of
  ``--cancel`` rejects. The approved id moves to Todo; the rest is as above.
  ``--ticked`` names the rejects whose kill the operator ticked: each may also
  be a Todo row with no parking milestone, refused while a session holds it.
  ``--title`` retitles that one task in the same write, through
  ``board_batch.py``'s title guard: a title that changes the leading
  ``[Verb/Substrate]`` / ``[Operator]`` / ``Claude:`` token run is refused.
  A token change is its own write, ``retoken``, never a retitle's.

**The retoken.** A leading-token change is written only on the operator's
tick of a ``retoken`` proposal; a sweep is one proposal naming every member.
The change names any of ``verb`` and ``substrate`` (the launch token's
halves) and the ``operator`` and ``claude`` marks (true / false); a part not
named is kept, and the rest of the title is kept byte for byte. A change
naming the verb or the substrate writes the explicit launch token on every
member, a bare title included (``--verb task --substrate bedrock`` turns a
bare title into ``[Task/Bedrock]``); a change to the marks alone leaves a bare
title bare, the elision standing. The ask reads each member's title and
renders one checkbox listing each as number, old token, new token, a bare
title's old token shown as ``(no token: task on Bedrock)``.
``retoken --ids … [--verb V] [--substrate S] [--tier helper|executor|none]
[--operator on|off] [--claude on|off] [--dry-run]`` writes the ticked change,
a ``--tier`` part (the Task token's optional third part, ``[Task/Bedrock/Helper]``)
only on a body carrying its ``**Tier**: helper`` rationale line, which the ask
shows beside the tick (``none`` removes the part);
the token run and nothing else (the state stays: a Todo item stays in
Todo), and checks every member first: one In Progress, In Review or closed,
or whose result ``verb_check.py``'s title check would refuse, refuses the
whole sweep. A member already at the result is reported ``ALREADY`` and
skipped, so a partly failed sweep re-runs cleanly.
* ``gate --pool inbox`` is refused: nothing is staged in that pool.

**The operator walk.** ``--pool operator`` is the Todo ``[Operator]`` items
with no milestone — the hand-executed work a tick moved to Todo, which the
curator carries one per batch until Done. A chore-token item is never a
member: it is Todo work the scheduler dispatches.

* ``list --pool operator`` ranks it Urgent first, then oldest (lowest
  number) first, so its first line is the item the next ask carries.
* ``ask --operator <id>`` adds that one item as its own question after the
  review checkboxes — the "fifth box", since a question holds four. ``--ids``
  may then be omitted: the operator-items-only ask. The tool reads the item's
  comments and counts the curator's dated deferral replies (a comment whose
  body starts ``Deferred YYYY-MM-DD:``), so the description says how often
  and how long it has waited, and from the third deferral on it recommends
  cancel under the necessity gate.
* ``approve --pool operator`` takes at most one ``--ids`` and moves it to
  Done; ``--cancel`` cancels as above.
* ``approve --chore <id>`` retitles the operator item's ``[Operator]`` token to
  ``[Chore/Bedrock]`` and changes nothing else, leaving it in Todo for the
  scheduler to dispatch under the fleet gate. The operator's ``chore``
  comment (``attended chore`` still reads the same) is what licenses that one
  token change. It also takes an inbox ``[Operator]`` item — ticked, its one
  comment ``chore`` — and moves it to Todo in the same write, refused while that thread is
  still open (the curator replies and resolves it first).
* ``review --pool operator`` reads the item's open threads like any pool;
  ``gate`` is refused for it.

**The curator's mark.** An inbox member carrying the ``Curator pending``
milestone is still an inbox member: ``list --pool inbox`` lists it (marked
``[curator pending]``) and ``approve --pool inbox`` accepts it, clearing the
milestone in the same write. Two inbox-only subcommands write it, the
milestone resolved by name:

* ``mark --ids … [--dry-run]`` — stamp the batch before its ask; an
  out-of-pool id is skipped and named.
* ``unmark (--ids … | --all) [--dry-run]`` — clear it; ``--all`` is the close
  sweep and the next bootstrap's leftover sweep. Clears only that milestone.

An out-of-pool id (Todo, parked under any other milestone, closed) is skipped and
named, never silently dropped.

**The parent switch.** An advisor session files its tasks as sub-issues of its
governing issue (``linear_issue.py create --parent``), so ``--parent ENG-###``
names the set wherever ``--ids`` does — ``ask``, ``review``, ``approve`` and
``gate`` — and narrows ``list`` to it: a session that died mid-review resumes
from its issue number alone. ``review`` and ``approve`` take the sub-issues
still staged (``approve --parent`` approves every one not given to
``--cancel``, reports one an earlier run moved as ``ALREADY``, names any
other as ``SKIPPED``, and refuses a ``--cancel`` id outside the set); ``gate``
judges them all. ``ask --parent`` records the children it carried in the base
checkout's substrate directory, and ``approve --parent`` refuses the batch,
naming them, while any child it would move is missing from that last record
— one filed after the ask, or left by an earlier session — unless ``--allow``
names it. ``--cancel`` and ``--allow`` take ``ENG-###`` or a bare number. A parent with no sub-issues is refused, never a vacuous
``CLEAR``, and ``--parent`` is refused on every pool but ``staged``: the
inbox and operator pools approve by id.

**The discussion.** A title that is plain ``Discussion`` or leads with
``[Discussion]`` (``verb_check.is_discussion``) is the operator's thread with the curator, in no pool: ``ask`` skips and
names it, ``approve`` (``--cancel`` and ``--chore`` too), ``retoken`` and a
kill or merge proposal refuse it, and ``list --pool inbox`` marks it
``[discussion]``. Its state lives in a store beside the ask records (moved
or not, the ledger's hash, the last read, the replies not yet shown):

* ``discussions`` — each open one, ``READ`` or ``UNREAD``, with its new
  comments since the last read, its open threads, and whether the body
  holds text the ledger did not write. ``--begin <id>`` is the move: post
  the body as a top-level comment, confirm it, clear the body, then stamp
  ``Curator pending``, kept until the close; a re-run finds the post and
  only clears, and a body changed mid-move is refused.
* ``ledger --id --file`` — append ledger lines, keeping the hash; operator
  text found in the body is flagged and kept.
* ``close-discussion --id --topics --ledger-file [--date]`` — the last
  ledger lines, the rename ``[Discussion] <date>: <topics>``, Done with
  the mark cleared; its
  ``OPEN`` lines (thread, link, first words) are the carry's points.
* ``review --pool inbox`` is the shared fetch: a discussion id beside the
  ticked tasks prints its open threads under a ``DISCUSSION`` line.
  ``resolve`` on a discussion's thread keeps the reply, and ``reply --pairs``
  answers a thread and leaves it open (a point pending); ``mark`` adds each
  read discussion and each holding one, and ``ask`` carries the latter as a flagged review item
  (its own question when the checklist is full, alone with no task);
  ``unmark`` on it clears the replies shown, never its mark (nor does
  ``unmark --all``).

``resolve`` keeps a reply whose resolve failed, with its text's hash, so the
re-run resolves by it and never replies twice. A reply in the discussion
store (not that pending one) whose discussion was deleted or moved out of the
project by hand has its entry dropped by ``mark`` and ``ask``, one
``DROPPED`` line each, never a refusal, ``--dry-run`` included. The stores
are unlocked read-modify-write files, so two sessions writing one at once
can lose an entry.

**The write is the operator's, executed.** ``approve`` runs only on the
operator's final answer in the session's own tab; it never decides that a task
is ratified. A tick with no comment is the approval, an open thread is the
per-task "not yet", and an unticked task is simply not passed to ``review`` or
``approve``.

An "open thread" is a top-level comment that is not resolved. The fold
protocol resolves each thread once its fold lands, so a task the session has
fully folded reads ``APPROVED`` on the next round.

Configuration: ``DROPSET_LINEAR_API_KEY`` and the dev config's ``linear.project_id``,
as for ``board_batch.py``, whose resolver and field writer this reuses.

Usage:
    python3 .claude/tools/ratify_staged.py list
    python3 .claude/tools/ratify_staged.py ask --ids ENG-1 ENG-2 --out ask.json
    python3 .claude/tools/ratify_staged.py review --ids ENG-1 ENG-2
    python3 .claude/tools/ratify_staged.py approve --ids ENG-1 --cancel ENG-2
    python3 .claude/tools/ratify_staged.py gate --ids ENG-1 ENG-2
    python3 .claude/tools/ratify_staged.py review --parent ENG-9
    python3 .claude/tools/ratify_staged.py approve --parent ENG-9 --cancel ENG-2
    python3 .claude/tools/ratify_staged.py approve --parent ENG-9 --allow ENG-4
    python3 .claude/tools/ratify_staged.py gate --parent ENG-9
    python3 .claude/tools/ratify_staged.py list --pool inbox
    python3 .claude/tools/ratify_staged.py ask --pool inbox --ids ENG-1 ENG-2 \\
        --notes notes.json --proposals proposals.json --out ask.json
    python3 .claude/tools/ratify_staged.py approve --pool inbox --ids ENG-1 \\
        --cancel ENG-2
    python3 .claude/tools/ratify_staged.py mark --ids ENG-1 ENG-2
    python3 .claude/tools/ratify_staged.py unmark --all
    python3 .claude/tools/ratify_staged.py list --pool operator
    python3 .claude/tools/ratify_staged.py ask --pool inbox --ids ENG-1 \\
        --operator ENG-9 --notes notes.json --out ask.json
    python3 .claude/tools/ratify_staged.py approve --pool operator --ids ENG-9
    python3 .claude/tools/ratify_staged.py approve --chore ENG-9
    python3 .claude/tools/ratify_staged.py retoken --ids ENG-1 ENG-2 \\
        --verb plan
    python3 .claude/tools/ratify_staged.py resolve --pairs folds.json
    python3 .claude/tools/ratify_staged.py discussions
    python3 .claude/tools/ratify_staged.py discussions --begin ENG-9
    python3 .claude/tools/ratify_staged.py ledger --id ENG-9 --file ledger.md
    python3 .claude/tools/ratify_staged.py close-discussion --id ENG-9 \\
        --topics "node hold" --ledger-file ledger.md --date 2026-12-07
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import TextIO

import board_batch
import issue_title
import machine_load
import read_result
import session_dispatch
import verb_check
from issue_title import TOKEN_SUBSTRATES, TOKEN_VERBS, is_discussion

MILESTONE = "Session pending"
# The curator's under-review mark: stamped on a batch before its ask, cleared by
# the ticked move, the close sweep or the next bootstrap. Only the curator
# writes it, and an inbox member carrying it is still an inbox member.
CURATOR_MILESTONE = "Curator pending"

POOLS = ("staged", "inbox", "operator")
# How each pool's membership reads in a refusal or a skip.
POOL_WHERE = {
    "staged": f"open under {MILESTONE}",
    "inbox": f"open in Backlog with no milestone or {CURATOR_MILESTONE}",
    "operator": "an [Operator] item open in Todo with no milestone",
}
INBOX_STATE = "Backlog"
OPERATOR_STATE = "Todo"
OPERATOR_TOKEN = issue_title.OPERATOR_MARK.lower()
# The state an approval moves a task to, per pool: a staged or inbox task is
# approved into Todo, an operator item's tick is its Done.
APPROVED_STATE = {"staged": "Todo", "inbox": "Todo", "operator": "Done"}
# The chore retoken: an operator item the operator's `chore` comment hands to
# the scheduler as a chore. Any other token change is `retoken`'s.
CHORE_TOKEN = issue_title.build_token("chore", "bedrock")
# The comment keyword; the retired `attended chore` still reads the same until a
# later task removes it.
CHORE_KEYWORDS = ("chore", "attended chore")


def is_chore_comment(body: str) -> bool:
    """Whether a comment is the operator's chore keyword, by itself."""
    return body.strip().strip("`").strip().lower() in CHORE_KEYWORDS


# The fifth box: one operator item, its own question after the review ticks.
OPERATOR_TEXT = (
    "Is this one done? Tick it once it is. Leave a comment to put it off, "
    "`drop` to cancel it, or `chore` to hand it to the scheduler."
)
OPERATOR_HEADER = "Operator"
NOT_TODAY_OPTION = {
    "label": "Not today",
    "description": "Leave it unticked; it stays in Todo and comes back next batch.",
}
# The curator's dated deferral reply, which the next ask counts.
DEFERRAL = re.compile(r"\s*Deferred (\d{4}-\d{2}-\d{2}):")
# The deferral count from which the ask recommends cancel under the necessity
# gate (`linear-backlog.md` → "Backlog reviews, Todo pulls").
CANCEL_AT_DEFERRALS = 3

# The verbatim review ask (operator direction, 2026-10-23).
ASK_TEXT = (
    "Have you looked at these? Check each one once you have. Leave a comment "
    "on it and I will revise it; leave nothing and I will take it as approved."
)
ASK_HEADER = "Reviewed"

PROPOSALS_TEXT = (
    "Should I make these board changes? Tick each one to have it written; "
    "leave it unticked and I will not."
)
PROPOSALS_HEADER = "Proposals"
SKIP_PROPOSAL_OPTION = {
    "label": "None",
    "description": "Write none of these; the board stays as it is.",
}

# AskUserQuestion's bounds: 2-4 options per question, 1-4 questions per call.
MAX_OPTIONS = 4
MIN_OPTIONS = 2
MAX_QUESTIONS = 4

# A lone task still needs a second option to make a valid question.
NOT_YET_OPTION = {
    "label": "Not yet",
    "description": "Leave it unticked; it stays parked and is asked again.",
}

# `duplicate` too: a task marked Duplicate is closed, so it must neither block
# the close gate nor be approvable.
RESOLVED_TYPES = ("completed", "canceled", "duplicate")

# One page of comments, replies included. A task with more is refused rather
# than paged: an open thread on a later page would otherwise read as approved.
COMMENTS_PAGE = 250

_COMMENTS_QUERY = """
query($id: String!, $first: Int!) {
  issue(id: $id) {
    comments(first: $first) {
      pageInfo { hasNextPage }
      nodes { id body resolvedAt parentId quotedText user { name } }
    }
  }
}
"""


_THREAD_QUERY = """
query($id: String!) {
  comment(id: $id) { id body parentId resolvedAt issue { id identifier title } }
}
"""

# A discussion's whole read: its body and every comment, with the times and
# links the listing and the carry need.
_DISCUSSION_QUERY = """
query($id: String!, $first: Int!) {
  issue(id: $id) {
    id identifier title description state { name type }
    projectMilestone { name }
    comments(first: $first) {
      pageInfo { hasNextPage }
      nodes { id body resolvedAt parentId createdAt url }
    }
  }
}
"""

_BODY_UPDATE = board_batch._UPDATE_MUTATION

# The discussion item's flag and its own question, when the review checklist
# has no room left for it.
DISCUSSION_TEXT = (
    "Have you read my replies on the discussion? Tick it once you have; a tick "
    "writes nothing and does not close it."
)
DISCUSSION_HEADER = "Discussion"
UNREAD_OPTION = {
    "label": "Not yet",
    "description": "Leave it unticked; it is shown again in the next ask.",
}
# The store a fresh curator reads a discussion's state from: moved or not, the
# ledger's hash, the last read, the replies not yet shown.
DISCUSSION_STORE = "ratify-discussions.json"
# A reply that landed while its resolve failed: thread -> reply id, so the
# re-run resolves by it and never replies twice.
PENDING_STORE = "ratify-pending-resolves.json"
EXCERPT_WORDS = 8

_REPLY_MUTATION = """
mutation($issueId: String!, $body: String!, $parentId: String) {
  commentCreate(input: { issueId: $issueId, body: $body, parentId: $parentId }) {
    success
    comment { id }
  }
}
"""

_RESOLVE_MUTATION = """
mutation($id: String!, $resolvingCommentId: String) {
  commentResolve(id: $id, resolvingCommentId: $resolvingCommentId) { success }
}
"""


class RatifyError(Exception):
    """A user-facing failure: surfaced to stderr, exits non-zero."""


def parse_pairs(raw: object) -> list[tuple[str, str]]:
    """``(thread, reply)`` pairs from the ``resolve`` file, validated whole."""
    if not isinstance(raw, list) or not raw:
        raise RatifyError(
            'resolve expects a non-empty JSON list of {"thread", "reply"}'
        )
    pairs, seen = [], set()
    for n, entry in enumerate(raw):
        if not isinstance(entry, dict) or set(entry) != {"thread", "reply"}:
            raise RatifyError(f'entry {n}: exactly the keys "thread" and "reply"')
        thread, reply = entry["thread"], entry["reply"]
        if not isinstance(thread, str) or not thread.strip():
            raise RatifyError(f"entry {n}: thread must be a comment id")
        if not isinstance(reply, str) or not reply.strip():
            raise RatifyError(f"entry {n}: reply must be non-empty text")
        thread = thread.strip()  # before the dedup, so " c-1" is c-1 again
        if thread in seen:
            raise RatifyError(f"entry {n}: thread {thread} is named twice")
        seen.add(thread)
        pairs.append((thread, reply))
    return pairs


def resolve_threads(
    api_key: str,
    pairs: list[tuple[str, str]],
    *,
    dry_run: bool = False,
    resolve: bool = True,
) -> list[str]:
    """Reply into each thread and resolve it by that reply; one line each.
    With ``resolve`` false (``reply``) the thread is answered and left open:
    a discussion point still pending.

    Every thread is read before any write, so a mistyped id or a reply (not a
    thread) fails with nothing posted. The reply lands before the resolve: a
    thread resolved with no reply would hide the fold's answer from the
    operator, while a reply left unresolved only shows the thread still open.
    A posted reply is kept in the pending store with its text's hash, so a
    re-run of the same pair resolves by it and never replies twice, while a
    different reply into that thread is posted; a reply on a discussion is
    kept, by its id, for the next ask's flagged item
    (:func:`discussion_options`).
    """
    planned = []
    for thread, reply in pairs:
        node = board_batch._post(api_key, _THREAD_QUERY, {"id": thread}).get("comment")
        if not isinstance(node, dict) or not (node.get("issue") or {}).get("id"):
            raise RatifyError(f"thread {thread} did not resolve to a comment")
        if node.get("parentId"):
            raise RatifyError(
                f"{thread} is a reply, not a thread — name its top-level comment"
            )
        planned.append((thread, reply, node))
    lines = []
    pending = read_json_store(PENDING_STORE)
    was = dict(pending)
    for thread, reply, node in planned:
        ident = node["issue"]["identifier"]
        if node.get("resolvedAt"):
            pending.pop(thread, None)
            line = f"ALREADY {ident} thread {thread} | resolved, nothing posted"
        elif dry_run:
            verb = "RESOLVE" if resolve else "REPLY"
            line = f"WOULD {verb} {ident} thread {thread} | reply {len(reply)} char(s)"
        else:
            kept = pending.get(thread)
            reply_id = (
                kept.get("id")
                if isinstance(kept, dict) and kept.get("digest") == _digest(reply)
                else None
            )
            fresh = reply_id is None
            if fresh:
                data = board_batch._post(
                    api_key,
                    _REPLY_MUTATION,
                    {"issueId": node["issue"]["id"], "body": reply, "parentId": thread},
                )
                created = data.get("commentCreate") or {}
                reply_id = (created.get("comment") or {}).get("id")
                if not created.get("success") or not reply_id:
                    raise RatifyError(f"{ident}: the reply into {thread} failed")
                # Kept before anything else can fail, so no re-run replies twice.
                pending[thread] = {"id": reply_id, "digest": _digest(reply)}
                write_json_store(PENDING_STORE, pending)
            if is_discussion(node["issue"].get("title") or ""):
                # Idempotent by reply id: a resumed re-run records it once.
                record_reply(ident, node.get("body") or "", reply, reply_id)
            if not resolve:
                said = "REPLIED" if fresh else "ALREADY REPLIED"
                line = f"{said} {ident} thread {thread} | left open"
                print(line)
                lines.append(line)
                continue
            data = board_batch._post(
                api_key,
                _RESOLVE_MUTATION,
                {"id": thread, "resolvingCommentId": reply_id},
            )
            if not (data.get("commentResolve") or {}).get("success"):
                raise RatifyError(
                    f"{ident}: replied ({reply_id}) but resolving {thread} failed "
                    "— re-run the same pairs: the reply is kept, so the re-run "
                    "resolves by it without replying twice"
                )
            pending.pop(thread, None)
            write_json_store(PENDING_STORE, pending)
            line = f"RESOLVED {ident} thread {thread} | reply {len(reply)} char(s)"
        print(line)
        lines.append(line)
    if not dry_run and pending != was:
        write_json_store(PENDING_STORE, pending)
    return lines


def parse_ids(raw: list[str]) -> list[str]:
    """``ENG-###`` ids from space- and/or comma-separated arguments, in order,
    de-duplicated."""
    out: list[str] = []
    for chunk in raw:
        for part in chunk.split(","):
            ident = part.strip().upper()
            if ident and ident not in out:
                out.append(ident)
    if not out:
        raise RatifyError("no task ids given")
    return out


def in_pool(issue: dict, pool: str) -> bool:
    """Open and a member of ``pool``: still carrying the parking milestone for
    ``staged``; in Backlog with no milestone, or the curator's own
    ``Curator pending`` mark, for ``inbox``; an ``[Operator]`` item in Todo
    with no milestone, never a chore-token one, for ``operator``."""
    milestone = (issue.get("projectMilestone") or {}).get("name")
    state = issue.get("state") or {}
    # A discussion is in no pool: never asked as a task, approved or canceled.
    if state.get("type") in RESOLVED_TYPES or is_discussion(issue.get("title", "")):
        return False
    if pool == "inbox":
        return milestone in (None, "", CURATOR_MILESTONE) and (
            str(state.get("name", "")).lower() == "backlog"
        )
    if pool == "operator":
        tokens = [t.lower() for t in issue_title.token_run(issue.get("title", ""))]
        return (
            not milestone
            and str(state.get("name", "")).lower() == OPERATOR_STATE.lower()
            and OPERATOR_TOKEN in tokens
            and not issue_title.has_chore_token(issue.get("title", ""))
        )
    return milestone == MILESTONE


def curator_marked(issue: dict) -> bool:
    return (issue.get("projectMilestone") or {}).get("name") == CURATOR_MILESTONE


def is_todo_row(issue: dict) -> bool:
    """An open Todo issue with no parking milestone (the curator's mark aside):
    what a ticked kill may cancel outside the inbox."""
    milestone = (issue.get("projectMilestone") or {}).get("name")
    state = issue.get("state") or {}
    return (
        milestone in (None, "", CURATOR_MILESTONE)
        and str(state.get("name", "")).lower() == "todo"
        and state.get("type") not in RESOLVED_TYPES
        and not is_discussion(issue.get("title", ""))
    )


def live_numbers() -> set[str]:
    """`session_dispatch.live_issue_numbers`, an unreadable process table a
    refusal: a row is never canceled on a guess that no session holds it."""
    try:
        return session_dispatch.live_issue_numbers()
    except machine_load.NoReading as exc:
        raise RatifyError(f"cannot tell which sessions are live: {exc}") from exc


def is_operator_item(issue: dict) -> bool:
    """An ``[Operator]`` (hand-executed) item, by its title token."""
    return issue_title.mentions_operator(str(issue.get("title", "")))


def chore_title(issue: dict) -> str:
    """``issue``'s title with its leading ``[Operator]`` token swapped for
    ``[Chore/Bedrock]``, the rest kept byte for byte; refused when the leading
    token run carries no ``[Operator]``, or a ``[Verb/Substrate]`` token beside
    it that the swap would leave as a second launch line."""
    title = str(issue.get("title") or "")
    head = issue_title.parse(title)
    end = head.brackets_end
    run = title[:end]
    if any("/" in t for t in head.brackets):
        raise RatifyError(
            f"{issue.get('identifier')}: the title already carries a "
            "[Verb/Substrate] token — fix the title by hand, not by a swap"
        )
    swapped = issue_title.swap_operator(run, CHORE_TOKEN)
    if swapped == run:
        raise RatifyError(
            f"{issue.get('identifier')}: no leading [Operator] token to hand over"
        )
    return swapped + title[end:]


#: A retoken's change: the launch token's two halves and the two marks, any
#: subset; a part not named is kept.
CHANGE_PARTS = ("verb", "substrate", "tier", "operator", "claude")
#: The tier a retoken writes: ``helper`` / ``executor`` as the Task token's
#: third part, or ``none`` to remove it.
RETOKEN_TIERS = (*issue_title.TOKEN_TIERS, "none")
#: The verbs a retoken may write: the launch verbs, never ``Operator``, which
#: is the ``operator`` mark, not a verb.
RETOKEN_VERBS = tuple(v for v in TOKEN_VERBS if v != "operator")
#: A member a session has started, or one already closed, keeps its launch
#: line: a started session's substrate is already recorded.
RETOKEN_REFUSED_TYPES = ("started", *RESOLVED_TYPES)
SWITCHES = {"on": True, "off": False}


def parse_change(raw: object) -> dict:
    """A retoken change, validated: ``verb`` / ``substrate`` by name,
    ``operator`` / ``claude`` as booleans, at least one part."""
    if not isinstance(raw, dict) or not raw:
        raise RatifyError(f"retoken change {raw!r} names no part to change")
    stray = sorted(set(raw) - set(CHANGE_PARTS))
    if stray:
        raise RatifyError(f"retoken change names unknown parts: {', '.join(stray)}")
    change: dict = {}
    for part, allowed in (("verb", RETOKEN_VERBS), ("substrate", TOKEN_SUBSTRATES)):
        if part in raw:
            value = str(raw[part]).strip().lower()
            if part == "verb":
                value = issue_title.canon_verb(value)
            if value not in allowed:
                raise RatifyError(
                    f"retoken {part} {raw[part]!r} is not one of {', '.join(allowed)}"
                )
            change[part] = value
    if "tier" in raw:
        if not isinstance(raw["tier"], str):
            raise RatifyError(
                f"retoken tier {raw['tier']!r} is not one of {', '.join(RETOKEN_TIERS)}"
            )
        value = raw["tier"].strip().lower()
        if value not in RETOKEN_TIERS:
            raise RatifyError(
                f"retoken tier {raw['tier']!r} is not one of {', '.join(RETOKEN_TIERS)}"
            )
        change["tier"] = value
    for part in ("operator", "claude"):
        if part in raw:
            if not isinstance(raw[part], bool):
                raise RatifyError(f"retoken {part} takes true or false (on / off)")
            change[part] = raw[part]
    return change


def _token_parts(title: str) -> tuple[str | None, str | None, list[str], bool, str]:
    """``title``'s leading run as ``(launch, mark, others, claude, rest)``: the
    first ``[X/Y]`` bracket, the first ``[Operator]`` spelling (every spelling
    is the one mark), the other brackets in order, the ``Claude:`` prefix,
    and the subject after the run."""
    head = issue_title.parse(title)
    brackets = head.brackets
    launch = next((b for b in brackets if "/" in b), None)
    marks = [b for b in brackets if b.lower() == OPERATOR_TOKEN]
    others = [b for b in brackets if b != launch and b not in marks]
    rest = title[head.end :].lstrip()
    return launch, (marks[0] if marks else None), others, head.claude, rest


def _token_key(title: str) -> tuple:
    """What a token run says, order, spacing and case aside: two titles with
    one key launch alike, so a rebuild that only changes spacing is no change."""
    launch, mark, others, claude, _ = _token_parts(title)
    return (
        launch.lower() if launch else None,
        mark is not None,
        tuple(o.lower() for o in others),
        claude,
    )


def retoken_title(title: str, change: dict) -> str:
    """``title`` with ``change`` applied to its leading token run and the
    subject kept byte for byte; the run is rebuilt launch token, mark, any
    other bracket, ``Claude:``. A token-less title reads as task on Bedrock,
    the one elision. A change naming the verb or the substrate always writes
    the explicit launch token, ``[Task/Bedrock]`` included, so a sweep can
    retire the elision; a change to the marks alone adds no launch token. A
    kept half outside the token vocabulary is refused, never guessed."""
    launch, mark, others, claude, rest = _token_parts(title)
    if "verb" in change or "substrate" in change or "tier" in change:
        # No launch bracket reads as task on Bedrock.
        kept_verb, kept_sub = (
            issue_title.bracket_halves(launch) if launch else ("task", "bedrock")
        )
        # The substrate half runs on into a third part, the tier.
        kept_sub, _, kept_tier = kept_sub.partition("/")
        verb = issue_title.canon_verb(change.get("verb", kept_verb))
        substrate = change.get("substrate", kept_sub)
        tier = change.get("tier", kept_tier)
        if verb not in RETOKEN_VERBS or substrate not in TOKEN_SUBSTRATES:
            raise RatifyError(
                f"the launch token {launch} is not one to keep half of — name "
                "both the verb and the substrate"
            )
        if tier == "none" or verb != issue_title.TIER_VERB:
            if change.get("tier") not in (None, "none"):
                raise RatifyError(
                    f"a tier part is for the {TOKEN_VERBS[issue_title.TIER_VERB]} "
                    f"verb only, not {verb}"
                )
            tier = ""
        if tier and tier not in issue_title.TOKEN_TIERS:
            raise RatifyError(f"the launch token {launch} has an unknown tier {tier!r}")
        launch = issue_title.build_token(verb, substrate, tier or None)
    operator = change.get("operator", mark is not None)
    mark = (mark or issue_title.OPERATOR_MARK) if operator else None
    claude = change.get("claude", claude)
    head = [t for t in (launch, mark) if t] + others
    head += [issue_title.CLAUDE_MARK] if claude else []
    return " ".join(head + [rest]) if head else rest


def plan_retoken(issues: list[dict], change: dict) -> tuple[dict[str, dict], list[str]]:
    """``(updates, already)`` for a ticked retoken: each member's new title,
    and the members already at the result, skipped so a partly failed sweep
    re-runs cleanly. Every member is checked before anything is written: one
    a session has started or that is closed, or whose result the launcher's
    own title check would refuse, refuses the whole sweep."""
    updates: dict[str, dict] = {}
    already: list[str] = []
    problems: list[str] = []
    for issue in issues:
        ident = issue["identifier"]
        state = issue.get("state") or {}
        if is_discussion(issue.get("title") or ""):
            problems.append(f"{ident} is a discussion, whose token never changes")
            continue
        if state.get("type") in RETOKEN_REFUSED_TYPES:
            problems.append(f"{ident} is {state.get('name') or state.get('type')}")
            continue
        title = str(issue.get("title") or "")
        if change.get("tier") in issue_title.TOKEN_TIERS and (
            issue_title.tier_line(issue.get("description")) != change["tier"]
        ):
            problems.append(
                f"{ident} has no `**Tier**: {change['tier']}` line with its "
                "rationale in the body — whoever proposes the override writes it first"
            )
            continue
        try:
            new = retoken_title(title, change)
            # The launcher refuses any [Operator] title an agent, which is the
            # mark working; so the check reads the result with the mark off,
            # where the first bracket the launcher reads still shows.
            found = verb_check.token(retoken_title(new, {"operator": False}))
        except RatifyError as exc:
            problems.append(f"{ident}: {exc}")
            continue
        if _token_key(new) == _token_key(title):
            already.append(ident)
            continue
        if isinstance(found, str):
            problems.append(f"{ident}: {found}")
            continue
        updates[ident] = {"title": new}
    if problems:
        raise RatifyError(
            "refusing the retoken, nothing written — " + "; ".join(problems)
        )
    return updates, already


#: How the ask shows a token-less title's run: the elision it stands for.
NO_TOKEN_RUN = "(no token: task on Bedrock)"


def token_run(title: str) -> str:
    """``title``'s leading token run as the retoken ask shows it."""
    return " ".join(issue_title.token_run(title)) or NO_TOKEN_RUN


def deferrals(comments: list[dict]) -> list[datetime.date]:
    """The dates of the curator's deferral replies, oldest first."""
    dates = []
    for comment in comments:
        match = DEFERRAL.match(comment.get("body") or "")
        if match:
            try:
                dates.append(datetime.date.fromisoformat(match.group(1)))
            except ValueError:
                continue
    return sorted(dates)


def operator_note(base: str, dates: list[datetime.date], today: datetime.date) -> str:
    """The fifth box's description: the curator's line (or the title), then
    the deferral history and, from the third deferral on, the cancel
    recommendation."""
    if not dates:
        return base
    waited = (today - dates[0]).days
    note = (
        f"{base} — deferred {len(dates)} time{'s' if len(dates) > 1 else ''} "
        f"since {dates[0].isoformat()} (waited {waited} day"
        f"{'' if waited == 1 else 's'})"
    )
    if len(dates) >= CANCEL_AT_DEFERRALS:
        note += (
            "; I recommend cancel under the necessity gate — comment `drop` "
            "and I will cancel it"
        )
    return note


def priority_rank(issue: dict) -> tuple[int, int]:
    """Urgent first, no priority last, then by number."""
    priority = issue.get("priority") or 0
    # Linear's scale is 1 (Urgent) to 4 (Low), 0 meaning none.
    return (priority or 5, int(issue.get("number") or 0))


def format_pool_listing(issues: list[dict]) -> list[str]:
    """The inbox listing: ``board_batch.py``'s line format, ranked by priority,
    operator items marked."""
    lines = []
    for issue in sorted(issues, key=priority_rank):
        (line,) = board_batch.format_listing([issue])
        if is_operator_item(issue):
            line = f"{line}  {OPERATOR_TOKEN}"
        if is_discussion(issue.get("title") or ""):
            line = f"{line}  [discussion]"
        if curator_marked(issue):
            line = f"{line}  [{CURATOR_MILESTONE.lower()}]"
        lines.append(line)
    return lines


def load_json_arg(raw: str | None) -> object:
    """A JSON argument given inline or as a file path; ``None`` when absent."""
    if raw is None:
        return None
    text = raw.strip()
    if text[:1] in ("{", "["):
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise RatifyError(f"inline JSON does not parse: {exc}") from exc
    return board_batch.load_json_file(raw)


def parse_notes(raw: object, ids: list[str]) -> dict[str, str]:
    """``{id: note}``, ids normalized. A note for an id not in the ask is a
    typo, refused rather than dropped."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RatifyError("--notes expects an object of id -> one-line note")
    notes = {str(k).strip().upper(): str(v).strip() for k, v in raw.items()}
    stray = sorted(set(notes) - set(ids))
    if stray:
        raise RatifyError(f"--notes names ids not in the ask: {', '.join(stray)}")
    return notes


PROPOSAL_KINDS = ("edge", "kill", "merge", "priority", "retoken")
ISSUE_ID = re.compile(r"ENG-(\d+)")


def _issue_id(raw: object) -> tuple[str, int]:
    """A hand-off id as ``("ENG-<n>", n)``, leading zeros dropped so
    ``ENG-09`` and ``ENG-9`` are one issue; anything else is refused."""
    match = ISSUE_ID.fullmatch(str(raw).strip().upper())
    if not match:
        raise RatifyError(f"hand-off id {raw!r} is not ENG-###")
    number = int(match.group(1))
    return f"ENG-{number}", number


def _hand_off_ids(proposal: dict) -> list[str]:
    """The issues a kill or merge consumes; an edge consumes none."""
    if "kill" in proposal:
        return [_issue_id(proposal["kill"])[0]]
    if "merge" in proposal:
        return sorted({_issue_id(i)[0] for i in proposal["merge"]})
    return []


def _priority_target(proposal: dict) -> str | None:
    """The issue a priority proposal re-ranks; ``None`` for any other kind."""
    if "priority" not in proposal:
        return None
    change = proposal["priority"]
    if not isinstance(change, dict) or "id" not in change:
        raise RatifyError(f"priority {change!r} needs an object with an id")
    return _issue_id(change["id"])[0]


def retoken_ids(proposal: object) -> list[str]:
    """The members a retoken proposal names, in order; none for another kind."""
    if not isinstance(proposal, dict) or "retoken" not in proposal:
        return []
    spec = proposal["retoken"]
    if not isinstance(spec, dict) or not isinstance(spec.get("ids"), list):
        raise RatifyError(f"retoken {spec!r} needs an object with a list of ids")
    ids = list(dict.fromkeys(_issue_id(i)[0] for i in spec["ids"]))
    if not ids:
        raise RatifyError("a retoken names at least one member")
    return ids


def retoken_option(proposal: dict, members: dict[str, dict]) -> dict:
    """A retoken as one checkbox: every member as its number, old token and
    new token — a sweep is one proposal, one tick. Checked as the write
    will check it, so the operator never ticks a change that is refused."""
    ids = retoken_ids(proposal)
    change = parse_change({k: v for k, v in proposal["retoken"].items() if k != "ids"})
    issues = [members[i] for i in ids]
    updates, already = plan_retoken(issues, change)
    if not updates:
        # A checkbox whose tick writes nothing is not a proposal.
        raise RatifyError(
            f"retoken of {', '.join(ids)}: every member is already at the result"
        )
    rows = [
        f"{i['identifier']} {token_run(i['title'])} → "
        f"{token_run(updates[i['identifier']]['title'])}"
        for i in issues
        if i["identifier"] in updates
    ]
    rows += [f"{ident} already there" for ident in already]
    if change.get("tier") in issue_title.TOKEN_TIERS:
        # The override's rationale, shown beside the tick it asks for.
        for i in issues:
            line = issue_title.tier_rationale(i.get("description"))
            if line and i["identifier"] in updates:
                rows.append(f"{i['identifier']} {line}")
    label = f"Retoken {ids[0]}" + (f" +{len(ids) - 1}" if len(ids) > 1 else "")
    return {
        "label": label,
        "description": f"{'; '.join(rows)} — {str(proposal['reason']).strip()}",
    }


def priority_name(value: object) -> str:
    """A priority, by name or Linear's integer, as the ask shows it."""
    try:
        number = board_batch.normalize_priority(value)
    except board_batch.BoardBatchError as exc:
        raise RatifyError(str(exc)) from exc
    return "No priority" if number == 0 else board_batch.PRIORITY_LABELS[number].title()


def proposal_option(proposal: object, members: dict[str, dict] | None = None) -> dict:
    """One proposal as a checkbox: an edge, a priority change, a retoken
    (``members`` holding each member issue, its title read), or a kill or
    merge from the auditor's hand-off, its reason (the evidence) as the
    description."""
    if not isinstance(proposal, dict) or not str(proposal.get("reason", "")).strip():
        raise RatifyError(f"proposal {proposal!r} needs a one-line reason")
    kinds = [k for k in PROPOSAL_KINDS if k in proposal]
    if len(kinds) > 1:
        raise RatifyError(f"proposal {proposal!r} mixes {' and '.join(kinds)}")
    if kinds == ["retoken"]:
        if members is None:
            raise RatifyError("a retoken proposal needs its members' titles read")
        return retoken_option(proposal, members)
    reason = str(proposal["reason"]).strip()
    edge, kill, merge = (proposal.get(k) for k in ("edge", "kill", "merge"))
    target = _priority_target(proposal)
    if target is not None:
        if "to" not in proposal["priority"]:
            raise RatifyError(f"priority for {target} needs a target 'to'")
        to = priority_name(proposal["priority"]["to"])
        return {"label": f"{target} to {to}", "description": reason}
    if isinstance(edge, dict) and edge.get("blocker") and edge.get("blocked"):
        blocker = str(edge["blocker"]).strip().upper()
        blocked = str(edge["blocked"]).strip().upper()
        return {"label": f"{blocker} blocks {blocked}", "description": reason}
    if kill is not None:
        return {"label": f"Cancel {_issue_id(kill)[0]}", "description": reason}
    if isinstance(merge, list) and len(merge) >= 2:
        # merge-tasks folds into the lowest-numbered survivor; name it.
        numbers = sorted({_issue_id(i)[1] for i in merge})
        if len(numbers) < 2:
            raise RatifyError(f"merge {merge!r} needs two distinct ids")
        ids = [f"ENG-{n}" for n in numbers]
        return {
            "label": f"Merge {' '.join(ids[1:])} into {ids[0]}",
            "description": reason,
        }
    raise RatifyError(
        f"proposal {proposal!r} is neither an edge {{blocker, blocked}}, a "
        "priority {id, to}, a retoken {ids, change}, a kill (an id) nor a "
        "merge (two or more ids)"
    )


def parse_proposals(raw: object, members: dict[str, dict] | None = None) -> list[dict]:
    """The proposals as checkboxes; ``members`` maps each retoken member's id
    to its issue (see :func:`retoken_ids`)."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RatifyError(
            "--proposals expects a list of edges, priorities, retokens, kills "
            "and merges"
        )
    options = [proposal_option(p, members) for p in raw]
    labels = [o["label"] for o in options]
    repeated = sorted({label for label in labels if labels.count(label) > 1})
    if repeated:
        # Two checkboxes with one label make the operator's ticks ambiguous.
        raise RatifyError(f"--proposals repeats: {', '.join(repeated)}")
    consumed = [i for p in raw for i in _hand_off_ids(p)]
    contested = sorted({i for i in consumed if consumed.count(i) > 1})
    if contested:
        # Ticking both a kill and a merge of one issue cannot both execute.
        raise RatifyError(
            f"--proposals names an issue in two kills or merges: {', '.join(contested)}"
        )
    ranked = [t for t in (_priority_target(p) for p in raw) if t]
    twice = sorted({t for t in ranked if ranked.count(t) > 1})
    if twice:
        # Two ticked targets for one issue: whichever ran last would win.
        raise RatifyError(f"--proposals re-ranks an issue twice: {', '.join(twice)}")
    tokened = [i for p in raw for i in retoken_ids(p)]
    twice = sorted({i for i in tokened if tokened.count(i) > 1})
    if twice:
        raise RatifyError(f"--proposals retokens an issue twice: {', '.join(twice)}")
    return options


def group_sizes(n: int) -> list[int]:
    """Balanced question sizes for ``n`` checkboxes: as few questions as the
    four-option cap allows, with no question left holding a single task
    unless the whole ask is one task."""
    if n <= 0:
        return []
    questions = -(-n // MAX_OPTIONS)
    base, extra = divmod(n, questions)
    return [base + 1] * extra + [base] * (questions - extra)


def _questions(options: list[dict], text: str, header: str, filler: dict) -> list[dict]:
    """``options`` as balanced multi-select questions, numbered when more than
    one, a lone option padded with ``filler``."""
    sizes = group_sizes(len(options))
    questions = []
    start = 0
    for index, size in enumerate(sizes):
        chunk = options[start : start + size]
        start += size
        if len(chunk) < MIN_OPTIONS:
            chunk.append(dict(filler))
        q_text, q_header = text, header
        if len(sizes) > 1:
            q_text = f"{text} ({index + 1} of {len(sizes)})"
            q_header = f"{header} {index + 1}"
        questions.append(
            {
                "question": q_text,
                "header": q_header,
                "multiSelect": True,
                "options": chunk,
            }
        )
    return questions


def _number(issue: dict) -> int:
    """``issue``'s number, read from its identifier when the field is absent."""
    if issue.get("number"):
        return int(issue["number"])
    return _issue_id(issue["identifier"])[1]


# Printable ASCII in the order `Intl.Collator('en').compare` puts it (ICU's
# root collation, case folded): punctuation, then symbols, then digits, then
# letters. It matches the list the operator reads in the Linear app: their
# 2026-11-23 batch showed `indexer: two-sided …` before `indexer+frontend: …`,
# the reverse of byte order, which puts `+` before `:`. Linear's GraphQL
# `sort: title` is NOT this order: it behaves as if punctuation and spaces
# were ignored (it put that `indexer+frontend` title first), so never
# re-derive the key from an API read — the app's list is the one the dialog
# sits beside.
_COLLATION = " _-,;:!?.'\"()[]{}@*/\\&#%`^+<=>|~$0123456789abcdefghijklmnopqrstuvwxyz"
_RANK = {c: i for i, c in enumerate(_COLLATION)}
_DASHES = str.maketrans({"–": "-", "—": "-"})


def _title_key(issue: dict) -> tuple:
    """``issue``'s place in the app's title-ascending list: the whole title
    compared case-blind first, lowercase winning a tie, then the number. The
    title is taken raw, so a leading `[<Verb>/<Substrate>]` token sorts as
    punctuation, ahead of every letter, and `Claude:` as the word it is."""
    title = issue.get("title") or ""
    # Lowered whole, not per character: one character's lowercase can be two
    # (`İ`), and `ord` takes exactly one.
    primary = tuple(
        _RANK.get(c, len(_COLLATION) + ord(c)) for c in title.translate(_DASHES).lower()
    )
    case = tuple(ch.isupper() for ch in title)
    return primary, case, _number(issue)


CONCERN_TITLE = "Reviewer concerns"
# A line that can continue a block: indented, a list item or a quote.
BLOCK_LINE = re.compile(r"\s|[-*>]")
# What the ask shows of a body's blocks before it points at the body.
CONCERN_CHARS = 900


def concern_lines(body: str) -> list[str]:
    """The lines of every concern block in ``body``, a quoted heading inside a
    code fence aside. A block opens with one plain paragraph line (the notice)
    and ends at the next heading, or at a later unindented paragraph: text
    added to the body afterwards is not the reviewer's."""
    lines = body.splitlines()
    heads = list(read_result.iter_headings(lines))
    kept: list[str] = []
    for n, (start, _, title) in enumerate(heads):
        if title != CONCERN_TITLE:
            continue
        end = heads[n + 1][0] if n + 1 < len(heads) else len(lines)
        opened = False
        for line in lines[start + 1 : end]:
            if opened and line and not BLOCK_LINE.match(line):
                break
            opened = opened or bool(line.strip())
            kept.append(line)
    return kept


def concern_note(issue: dict) -> str:
    """``issue``'s ``Reviewer concerns`` blocks flattened to one line for its
    checkbox description, cut with a pointer to the body when long; empty when
    the body carries none. The operator ticks from the question, so a block
    only printed beside it would not be seen."""
    # Quote and list markers go; Linear may rewrite a `-` item to `*`.
    kept = [
        re.sub(r"^\s*(?:(?:>|[-*]\s)\s*)*", "", line)
        for line in concern_lines(issue.get("description") or "")
    ]
    text = " ".join(" ".join(kept).split())
    if len(text) > CONCERN_CHARS:
        pointer = f" … (cut; the rest is in {issue['identifier']}'s body)"
        text = text[:CONCERN_CHARS].rstrip() + pointer
    return f"Reviewer concerns: {text}" if text else ""


def with_concerns(description: str, issue: dict) -> str:
    note = concern_note(issue)
    return f"{description} · {note}" if note else description


def build_ask(
    issues: list[dict],
    notes: dict[str, str] | None = None,
    proposals: list[dict] | None = None,
    operator: dict | None = None,
    discussions: list[dict] | None = None,
) -> dict:
    """The review ask as ``AskUserQuestion`` payloads, one per call: a checkbox
    per task (its priority, then its note or else its title, as the
    description), in ascending title order across the whole set, then the
    flagged ``discussions`` items (already described), then the one
    ``operator`` option (the fifth box, already described) as its own
    question, then any proposals as further questions.

    A discussion item rides the last review question while it has room,
    taking a lone task's filler's place; past four it gets its own question
    after the review ticks, and with no task it is the review alone.

    The order is the operator's, never the caller's (operator direction,
    2026-11-23): the operator reviews the batch beside the dialog in a
    Linear list ordered by title (the list cannot be ordered by issue
    number), so both run by title. A ranking or a carried task shows in its
    note, not its position."""
    notes = notes or {}
    issues = sorted(issues, key=_title_key)
    options = [
        {
            "label": issue["identifier"],
            "description": with_concerns(
                # Linear types priority as a Float; the scale is integral.
                f"{priority_name(int(issue.get('priority') or 0))} · "
                f"{notes.get(issue['identifier']) or issue['title']}",
                issue,
            ),
        }
        for issue in issues
    ]
    questions = _questions(options, ASK_TEXT, ASK_HEADER, NOT_YET_OPTION)
    flagged = list(discussions or [])
    if questions and flagged:
        last = questions[-1]["options"]
        if last[-1] == NOT_YET_OPTION:
            last.pop()
        while flagged and len(last) < MAX_OPTIONS:
            last.append(flagged.pop(0))
        if len(last) < MIN_OPTIONS:
            last.append(dict(NOT_YET_OPTION))
    questions += _questions(flagged, DISCUSSION_TEXT, DISCUSSION_HEADER, UNREAD_OPTION)
    if operator is not None:
        questions += _questions(
            [operator], OPERATOR_TEXT, OPERATOR_HEADER, NOT_TODAY_OPTION
        )
    questions += _questions(
        list(proposals or []), PROPOSALS_TEXT, PROPOSALS_HEADER, SKIP_PROPOSAL_OPTION
    )
    calls = [
        {"questions": questions[i : i + MAX_QUESTIONS]}
        for i in range(0, len(questions), MAX_QUESTIONS)
    ]
    return {"calls": calls}


def open_threads(comments: list[dict]) -> list[dict]:
    """Top-level comments not yet resolved: the per-task "not yet"."""
    return [c for c in comments if not c.get("parentId") and not c.get("resolvedAt")]


def format_thread(comment: dict) -> list[str]:
    author = (comment.get("user") or {}).get("name") or "unknown"
    lines = [f"  thread {comment['id']} ({author})"]
    if comment.get("quotedText"):
        lines.append(f"    on: {comment['quotedText'].strip()}")
    lines.extend(f"    {line}" for line in (comment.get("body") or "").splitlines())
    return lines


def fetch_comments(api_key: str, ident: str) -> list[dict]:
    data = board_batch._post(
        api_key, _COMMENTS_QUERY, {"id": ident, "first": COMMENTS_PAGE}
    )
    issue = data.get("issue")
    if issue is None:
        raise RatifyError(f"{ident}: no such issue")
    comments = issue.get("comments") or {}
    if (comments.get("pageInfo") or {}).get("hasNextPage"):
        raise RatifyError(
            f"{ident}: more than {COMMENTS_PAGE} comments — refusing to judge its "
            "threads from a partial read; review it in Linear by hand"
        )
    return comments.get("nodes") or []


_PARENT_QUERY = """
query($id: String!) {
  issue(id: $id) { id identifier }
}
"""

PARENT_ID = re.compile(r"[A-Z]+-\d+")
NOT_FOUND = "Entity not found"


def parent_ident(parent: str) -> str:
    ident = parent.strip().upper()
    if not PARENT_ID.fullmatch(ident):
        raise RatifyError(f"--parent wants an ENG-### identifier, got {parent!r}")
    return ident


def ask_record_dir() -> Path:
    """Where ``ask --parent`` records the set it carried: the base checkout's
    substrate directory, so the record outlives a temporary worktree."""
    return machine_load.default_state_dir()


def ask_record_path(parent: str) -> Path:
    return ask_record_dir() / f"ratify-ask-{parent_ident(parent)}.json"


def write_ask_record(parent: str, ids: list[str]) -> None:
    """Record the children the last ``ask --parent`` carried, replacing any
    earlier round's record."""
    path = ask_record_path(parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"parent": parent_ident(parent), "ids": ids}) + "\n")


def read_ask_record(parent: str) -> list[str] | None:
    """The ids the last ``ask --parent`` carried, or ``None`` with no record."""
    path = ask_record_path(parent)
    if not path.is_file():
        return None
    try:
        return list(json.loads(path.read_text())["ids"])
    except (ValueError, KeyError, TypeError) as exc:
        raise RatifyError(f"unreadable ask record {path}: {exc}") from exc


def resolve_among(
    raw: list[str], children: list[dict], flag: str, parent: str
) -> list[dict]:
    """The children ``raw`` names, by ``ENG-###`` or bare number as on the ids
    path; one that is not a sub-issue of ``parent`` refuses the batch. Two
    spellings of one child (``3`` and ``ENG-3``) name it once."""
    by_number = board_batch.index_by_number(children)
    found, stray = [], []
    for ident in raw:
        try:
            issue = board_batch.resolve_issue(ident, by_number, label=flag)
        except board_batch.BoardBatchError:
            stray.append(ident)
            continue
        if issue not in found:
            found.append(issue)
    if stray:
        raise RatifyError(
            f"refusing the batch, nothing written — {flag} names ids that are "
            f"not sub-issues of {parent_ident(parent)}: {', '.join(stray)}"
        )
    return found


def not_asked(
    moving: list[dict], asked: list[str] | None, allowed: set[str]
) -> list[str]:
    """The ids about to move that the last ask did not carry and ``--allow``
    did not name: a child filed after the ask, or left by an earlier session,
    that the operator never ticked."""
    carried = set(asked or [])
    return [
        i["identifier"]
        for i in moving
        if i["identifier"] not in carried and i["identifier"] not in allowed
    ]


def fetch_children(api_key: str, project: str, parent: str) -> list[dict]:
    """The sub-issues of ``parent`` within the project, by number — the set an
    advisor session filed with ``linear_issue.py create --parent``.

    This is what makes a session that died mid-review resumable from its
    governing issue's number alone. A parent that does not resolve, or has no
    children, is refused: an empty set would read as a vacuous ``CLEAR``.
    """
    ident = parent_ident(parent)
    try:
        issue = board_batch._post(api_key, _PARENT_QUERY, {"id": ident}).get("issue")
    except board_batch.BoardBatchError as exc:
        # Linear answers an unknown id with a GraphQL error, not a null node;
        # surface it as this tool's own refusal, not the transport's.
        if NOT_FOUND not in str(exc):
            raise
        issue = None
    if not (issue or {}).get("id"):
        raise RatifyError(f"parent {ident}: no such issue")
    children = board_batch._fetch_filtered(
        api_key,
        {"project": {"id": {"eq": project}}, "parent": {"id": {"eq": issue["id"]}}},
    )
    if not children:
        raise RatifyError(f"{ident} has no sub-issues in this project")
    return sorted(children, key=lambda i: int(i.get("number") or 0))


def resolve_all(api_key: str, project: str, ids: list[str]) -> list[dict]:
    """The named issues, resolved within the project — a hard error on any
    reference that does not resolve, never a guess."""
    numbers = board_batch.referenced_numbers(ids)
    by_number = board_batch.index_by_number(
        board_batch.fetch_issues_by_number(api_key, project, numbers)
    )
    return [board_batch.resolve_issue(ident, by_number) for ident in ids]


_BODIES_QUERY = """
query($ids: [ID!]!, $first: Int!) {
  issues(filter: { id: { in: $ids } }, first: $first) {
    nodes { id description }
  }
}
"""


def attach_bodies(api_key: str, issues: list[dict]) -> None:
    """Set each issue's ``description``. ``board_batch``'s listing reads never
    select it, so anything judged from a body has to read it here."""
    for start in range(0, len(issues), board_batch.RESOLVE_CHUNK):
        chunk = issues[start : start + board_batch.RESOLVE_CHUNK]
        data = board_batch._post(
            api_key,
            _BODIES_QUERY,
            {"ids": [i["id"] for i in chunk], "first": len(chunk)},
        )
        nodes = (data.get("issues") or {}).get("nodes") or []
        bodies = {n["id"]: n.get("description") for n in nodes}
        missing = [i["identifier"] for i in chunk if i["id"] not in bodies]
        if missing:
            raise RatifyError(f"no body read for {', '.join(missing)}")
        for issue in chunk:
            issue["description"] = bodies[issue["id"]]


def review_lines(
    api_key: str, issues: list[dict], pool: str = "staged", read: list | None = None
) -> tuple[list[str], list[str]]:
    """``(report lines, held ids)`` for the ticked tasks.

    An open inbox discussion beside them is the shared fetch: its open
    threads print under one ``DISCUSSION`` line and its id joins ``read``,
    never ``held``, so the curator's one read covers both."""
    lines: list[str] = []
    held: list[str] = []
    outside = {
        "staged": "NOT STAGED",
        "inbox": "NOT IN INBOX",
        "operator": "NOT AN OPERATOR ITEM",
    }[pool]
    for issue in issues:
        ident = issue["identifier"]
        if pool == "inbox" and open_discussion(issue):
            threads = open_threads(fetch_comments(api_key, ident))
            lines.append(f"DISCUSSION {ident} | {len(threads)} open thread(s)")
            for thread in threads:
                lines.extend(format_thread(thread))
            if read is not None:
                read.append(ident)
            continue
        if not in_pool(issue, pool):
            lines.append(f"{outside} {ident} | {issue['title']}")
            continue
        threads = open_threads(fetch_comments(api_key, ident))
        if threads:
            held.append(ident)
            lines.append(f"HELD {ident} | {len(threads)} open thread(s)")
            for thread in threads:
                lines.extend(format_thread(thread))
        else:
            lines.append(f"APPROVED {ident} | {issue['title']}")
    return lines, held


def already_moved(issue: dict, cancel: bool, target: str = "Todo") -> bool:
    """A task an earlier, partly failed run of the batch already wrote: an
    approval sits in ``target`` with no milestone, a reject is canceled."""
    state = issue.get("state") or {}
    if cancel:
        return state.get("type") in ("canceled", "duplicate")
    milestone = issue.get("projectMilestone")
    return not milestone and str(state.get("name", "")).lower() == target.lower()


def reply_texts(paths: list[str], cancel: list[dict]) -> dict[str, str]:
    """``--reply-file``: id -> reply text. One file is a shared reason for
    every canceled id; otherwise one file per ``--cancel`` id, in order."""
    if not paths:
        return {}
    if not cancel:
        raise RatifyError("--reply-file answers a --cancel — name the ids it cancels")
    if len(paths) not in (1, len(cancel)):
        raise RatifyError(
            f"--reply-file takes one shared file or one per --cancel id: got "
            f"{len(paths)} file(s) for {len(cancel)} id(s)"
        )
    texts = []
    for path in paths:
        try:
            text = Path(path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RatifyError(f"--reply-file {path}: {exc}") from exc
        if not text:
            raise RatifyError(f"--reply-file {path} is empty")
        texts.append(text)
    if len(texts) == 1:
        return {i["identifier"]: texts[0] for i in cancel}
    idents = [i["identifier"] for i in cancel]
    if len(set(idents)) != len(idents):
        raise RatifyError(
            "--reply-file pairs one file with each --cancel id, but two of the ids "
            "name one issue — drop the duplicate or pass one shared file"
        )
    return dict(zip(idents, texts))


def cancel_threads(
    api_key: str, cancel: list[dict], replies: dict[str, str]
) -> tuple[list[tuple[str, str]], list[str]]:
    """``(pairs, unanswered)`` for the canceled tasks' open threads: a
    ``(thread, reply)`` pair per thread to resolve before the cancel, and the
    ids holding a thread with no reply to give it. An already-canceled task is
    skipped, so a re-run after a partly failed write posts nothing twice."""
    pairs: list[tuple[str, str]] = []
    unanswered: list[str] = []
    seen: set[str] = set()
    for issue in cancel:
        ident = issue["identifier"]
        # `9` and `ENG-9` resolve to one issue; its threads get one reply.
        if ident in seen or already_moved(issue, cancel=True):
            continue
        seen.add(ident)
        threads = open_threads(fetch_comments(api_key, ident))
        if not threads:
            continue
        if ident not in replies:
            unanswered.append(ident)
            continue
        pairs.extend((t["id"], replies[ident]) for t in threads)
    return pairs, unanswered


def plan_approval(
    approve: list[dict],
    cancel: list[dict],
    held: list[str],
    pool: str = "staged",
    unanswered: list[str] | None = None,
    ticked: set[str] = frozenset(),
    live: set[str] = frozenset(),
) -> tuple[dict[str, dict], list[str]]:
    """``(updates, already)``: the batch ``board_batch.apply_fields`` takes and
    the ids a previous run already moved — or a refusal naming every reason the
    batch cannot run yet. Skipping the already-moved ids is what lets a write
    that failed partway be re-run with the same arguments.

    The inbox and operator pools approve one task per write; the inbox clears
    a task's milestone only when it carries the curator's ``Curator pending``
    mark, and an operator item's approval is its Done."""
    if pool in ("inbox", "operator") and len(approve) > 1:
        raise RatifyError(
            f"refusing the batch, nothing written — the {pool} pool approves one "
            f"task at a time, got {len(approve)}: "
            + ", ".join(i["identifier"] for i in approve)
        )
    target = APPROVED_STATE[pool]
    talk = [i["identifier"] for i in approve + cancel if is_discussion(i["title"])]
    if talk:
        # Ahead of the ALREADY skip: a discussion is never moved by a batch.
        raise RatifyError(
            "refusing the batch, nothing written — a discussion is never approved "
            f"or canceled (it goes Done at the close): {', '.join(talk)}"
        )
    overlap = {i["identifier"] for i in approve} & {i["identifier"] for i in cancel}
    already = [
        i["identifier"]
        for i in approve
        if already_moved(i, cancel=False, target=target)
    ]
    already += [i["identifier"] for i in cancel if already_moved(i, cancel=True)]
    approve = [i for i in approve if i["identifier"] not in already]
    cancel = [i for i in cancel if i["identifier"] not in already]
    problems = []
    if overlap:
        problems.append(f"both approved and canceled: {', '.join(sorted(overlap))}")
    if held:
        problems.append(f"still held by an open thread: {', '.join(held)}")
    if unanswered:
        problems.append(
            "canceled with an open thread and no --reply-file to answer it: "
            + ", ".join(unanswered)
        )
    # A ticked kill reaches a Todo row too, unless a session already holds it.
    held_live = [
        i["identifier"]
        for i in cancel
        if i["identifier"] in ticked and str(i["number"]) in live
    ]
    if held_live:
        problems.append(f"a live session holds: {', '.join(held_live)}")
    outside = [i["identifier"] for i in approve if not in_pool(i, pool)]
    outside += [
        i["identifier"]
        for i in cancel
        if not (in_pool(i, pool) or (i["identifier"] in ticked and is_todo_row(i)))
    ]
    if outside:
        problems.append(f"not {POOL_WHERE[pool]}: {', '.join(outside)}")
    if problems:
        raise RatifyError(
            "refusing the batch, nothing written — " + "; ".join(problems)
        )

    def clear(issue: dict) -> dict:
        if pool == "staged" or curator_marked(issue):
            return {"milestone": None}
        return {}

    updates = {i["identifier"]: {**clear(i), "state": target} for i in approve}
    updates.update({i["identifier"]: {**clear(i), "state": "Canceled"} for i in cancel})
    return updates, already


_MILESTONES_QUERY = """
query($projectId: String!) {
  project(id: $projectId) { projectMilestones { nodes { id name } } }
}
"""


def milestone_id(api_key: str, project: str, name: str) -> str:
    """The id of the project milestone named ``name``; zero or several matches
    are refused rather than guessed."""
    data = board_batch._post(api_key, _MILESTONES_QUERY, {"projectId": project})
    nodes = ((data.get("project") or {}).get("projectMilestones") or {}).get(
        "nodes"
    ) or []
    matches = [n for n in nodes if n.get("name") == name]
    if len(matches) != 1:
        raise RatifyError(
            f"{len(matches)} milestones are named {name!r} in this project — "
            "expected exactly one"
        )
    return str(matches[0]["id"])


def plan_mark(
    issues: list[dict], mark_id: str, read: set[str] | frozenset = frozenset()
) -> tuple[dict[str, dict], list[str]]:
    """``(updates, skipped)`` stamping ``Curator pending`` on the inbox members
    of ``issues``; a member already carrying it needs no write, and an
    out-of-pool id is skipped and named."""
    updates: dict[str, dict] = {}
    skipped: list[str] = []
    for issue in issues:
        if open_discussion(issue):
            # A read discussion (``read``: moved, or holding a reply) carries
            # the mark from the move to the close; an unread one waits for the
            # readiness yes, which stamps it.
            if issue["identifier"] not in read:
                skipped.append(issue["identifier"])
            elif not curator_marked(issue):
                updates[issue["identifier"]] = {"milestone": mark_id}
        elif not in_pool(issue, "inbox"):
            skipped.append(issue["identifier"])
        elif not curator_marked(issue):
            updates[issue["identifier"]] = {"milestone": mark_id}
    return updates, skipped


def plan_unmark(issues: list[dict]) -> dict[str, dict]:
    """The writes clearing ``Curator pending`` from whichever of ``issues``
    carry it — never another milestone, and never an open discussion's,
    which only the close clears."""
    return {
        i["identifier"]: {"milestone": None}
        for i in issues
        if curator_marked(i) and not open_discussion(i)
    }


# The day's discussion: the operator's notes, moved into the first comment on
# the readiness yes, answered thread by thread, its body the curator's ledger.


def read_json_store(name: str) -> dict:
    """One of this tool's stores in the substrate directory; empty when absent."""
    path = ask_record_dir() / name
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except ValueError as exc:
        raise RatifyError(f"unreadable store {path}: {exc}") from exc
    return data if isinstance(data, dict) else {}


def write_json_store(name: str, data: dict) -> None:
    path = ask_record_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def _digest(text: str) -> str:
    return hashlib.sha256((text or "").strip().encode()).hexdigest()


def excerpt(text: str, words: int = EXCERPT_WORDS) -> str:
    """The first few words of ``text`` on one line, for the flagged item."""
    parts = " ".join((text or "").split()).split(" ")
    return " ".join(parts[:words]) + (" …" if len(parts) > words else "")


def open_discussion(issue: dict) -> bool:
    """An open discussion (``Discussion`` or ``[Discussion] …``) in Backlog,
    with no milestone or under the curator's mark."""
    state = issue.get("state") or {}
    milestone = (issue.get("projectMilestone") or {}).get("name")
    return (
        is_discussion(issue.get("title") or "")
        and state.get("type") not in RESOLVED_TYPES
        and str(state.get("name", "")).lower() == INBOX_STATE.lower()
        and milestone in (None, "", CURATOR_MILESTONE)
    )


def record_reply(ident: str, on: str, reply: str, reply_id: str) -> None:
    """Keep one reply on a discussion for the next ask's flagged item; keyed
    by the reply's id, so a re-run that resumes it records it once."""
    store = read_json_store(DISCUSSION_STORE)
    replies = store.setdefault(ident, {}).setdefault("replies", [])
    if any(r.get("id") == reply_id for r in replies):
        return
    replies.append({"id": reply_id, "on": excerpt(on), "reply": excerpt(reply)})
    write_json_store(DISCUSSION_STORE, store)


def clear_replies(idents: list[str]) -> None:
    """The operator's tick: the replies the last ask showed are read; one
    recorded after that ask stays for the next."""
    store = read_json_store(DISCUSSION_STORE)
    touched = False
    for ident in idents:
        entry = store.get(ident) or {}
        replies = entry.get("replies") or []
        shown = entry.pop("shown", len(replies))
        if replies:
            entry["replies"] = replies[shown:]
            touched = True
    if touched:
        write_json_store(DISCUSSION_STORE, store)


def replied_ids() -> list[str]:
    """The discussions holding a reply the operator has not ticked as read."""
    store = read_json_store(DISCUSSION_STORE)
    return sorted(i for i, entry in store.items() if entry.get("replies"))


def read_ids() -> list[str]:
    """The discussions the move has read, whose mark stays to the close."""
    store = read_json_store(DISCUSSION_STORE)
    return sorted(i for i, entry in store.items() if entry.get("moved_at"))


def resolve_replied(
    api_key: str, project: str, idents: list[str], out: TextIO
) -> list[dict]:
    """The stored-reply discussions still in the project, resolved. One
    deleted or moved out of the project by hand has its store entry dropped,
    with one line each on ``out``, rather than refusing the whole run: a
    store entry is the tool's own state, never an operator's reference."""
    by_number = board_batch.index_by_number(
        board_batch.fetch_issues_by_number(
            api_key, project, board_batch.referenced_numbers(idents)
        )
    )
    found: list[dict] = []
    gone: list[str] = []
    for ident in idents:
        try:
            found.append(board_batch.resolve_issue(ident, by_number))
        except board_batch.BoardBatchError:
            gone.append(ident)
    if gone:
        store = read_json_store(DISCUSSION_STORE)
        for ident in gone:
            store.pop(ident, None)
            print(
                f"DROPPED {ident} | stored reply on a discussion no longer in "
                "this project — store entry removed",
                file=out,
            )
        write_json_store(DISCUSSION_STORE, store)
    return found


def prune_replied(issues: list[dict]) -> list[dict]:
    """The open discussions among ``issues``; a store entry for one closed or
    moved by hand is dropped, so its stale replies flag nothing."""
    keep = [i for i in issues if open_discussion(i)]
    stale = {i["identifier"] for i in issues} - {i["identifier"] for i in keep}
    if stale:
        store = read_json_store(DISCUSSION_STORE)
        for ident in stale:
            store.pop(ident, None)
        write_json_store(DISCUSSION_STORE, store)
    return keep


def discussion_options(issues: list[dict]) -> list[dict]:
    """One flagged review item per open discussion with an unread reply,
    labelled ``Discussion`` so it reads apart from the tasks (operator
    direction, 2026-12-10): its description opens with its number, then
    which comments were answered and how, from the store. With two or more,
    each label carries its number too, so a tick stays unambiguous; the
    ``ask`` summary line maps every label back to its id. The count shown
    is kept, so the tick clears those and no later one."""
    store = read_json_store(DISCUSSION_STORE)
    shown = []
    for issue in sorted(issues, key=_number):
        entry = store.get(issue["identifier"]) or {}
        replies = entry.get("replies") or []
        if not open_discussion(issue) or not replies:
            continue
        entry["shown"] = len(replies)
        shown.append((issue["identifier"], replies))
    options = []
    for ident, replies in shown:
        said = "; ".join(f"on “{r['on']}”: {r['reply']}" for r in replies)
        label = DISCUSSION_HEADER if len(shown) == 1 else f"{DISCUSSION_HEADER} {ident}"
        options.append({"label": label, "description": f"{ident} · answered {said}"})
    if options:
        write_json_store(DISCUSSION_STORE, store)
    return options


def discussion_id(option: dict) -> str:
    """The issue id a flagged item stands for: its description's lead."""
    return option["description"].split(" · ", 1)[0]


def fetch_discussion(api_key: str, ident: str) -> dict:
    """A discussion's body and comments in one read; anything else refused."""
    data = board_batch._post(
        api_key, _DISCUSSION_QUERY, {"id": ident, "first": COMMENTS_PAGE}
    )
    issue = data.get("issue")
    if not isinstance(issue, dict) or not issue.get("id"):
        raise RatifyError(f"{ident}: no such issue")
    if not is_discussion(issue.get("title") or ""):
        raise RatifyError(
            f"{ident} is not a discussion — its title is neither Discussion "
            "nor led by [Discussion]"
        )
    comments = issue.get("comments") or {}
    if (comments.get("pageInfo") or {}).get("hasNextPage"):
        raise RatifyError(f"{ident}: more than {COMMENTS_PAGE} comments")
    issue["comments"] = comments.get("nodes") or []
    return issue


def _set_body(api_key: str, issue: dict, body: str) -> None:
    data = board_batch._post(
        api_key, _BODY_UPDATE, {"id": issue["id"], "input": {"description": body}}
    )
    if not (data.get("issueUpdate") or {}).get("success"):
        raise RatifyError(f"{issue['identifier']}: the body write failed")


def _ts(raw: object) -> datetime.datetime | None:
    """An ISO timestamp, ``Z`` or offset, as a comparable datetime."""
    try:
        return datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None


def discussion_line(issue: dict, entry: dict) -> str:
    """One listing line: read or not, the body's state, the new comments since
    the last read and the open threads."""
    ident, text = issue["identifier"], (issue.get("description") or "").strip()
    comments = issue.get("comments") or []
    threads = open_threads(comments)
    if not entry.get("moved_at"):
        body = "notes waiting" if text else "no notes yet"
        return f"UNREAD {ident} | {body} | {len(threads)} open thread(s) | {issue['title']}"
    since = _ts(entry.get("read_at"))
    new = [
        c
        for c in comments
        if not c.get("parentId")
        and (since is None or (_ts(c.get("createdAt")) or since) > since)
    ]
    body = (
        "ledger clean"
        if _digest(text) == entry.get("ledger")
        else "OPERATOR TEXT in the body — ask for it as a comment, act on none of it"
    )
    return (
        f"READ {ident} | moved {entry['moved_at']} | {len(new)} new comment(s), "
        f"{len(threads)} open thread(s) | {body} | {issue['title']}"
    )


def pending_token(comments: list[dict]) -> str:
    """A short digest of the waiting threads and their replies' ids: it moves
    when a thread gains a comment, and stays put while nothing changed. A
    waiting thread is an open one: a new comment is open until resolved."""
    waiting = {c["id"] for c in open_threads(comments)}
    ids = sorted(
        c["id"] for c in comments if c["id"] in waiting or c.get("parentId") in waiting
    )
    return hashlib.sha256(" ".join(ids).encode()).hexdigest()[:12]


def pending_discussions(api_key: str, project: str) -> list[dict]:
    """The read discussions holding an open thread, one ``{id, count, token}``
    each, by number; no comment text. An unread discussion is the move's
    business, never listed here."""
    store = read_json_store(DISCUSSION_STORE)
    inbox = board_batch.fetch_issues(api_key, project, states=[INBOX_STATE])
    found = []
    for issue in sorted((i for i in inbox if open_discussion(i)), key=_number):
        ident = issue["identifier"]
        if not (store.get(ident) or {}).get("moved_at"):
            continue
        try:
            comments = fetch_discussion(api_key, ident)["comments"]
        except RatifyError:
            continue  # One unreadable discussion never mutes the others.
        count = len(open_threads(comments))
        if count:
            found.append(
                {"id": ident, "count": count, "token": pending_token(comments)}
            )
    return found


def now_iso() -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    return now.replace(microsecond=0).isoformat()


def begin_move(
    api_key: str, project: str, ident: str, *, dry_run: bool = False
) -> list[str]:
    """The readiness yes: post the body verbatim as a top-level comment, then
    clear the body — so a failure leaves the text in both places, never in
    neither — and stamp ``Curator pending``, which stays until the close (a
    failed stamp is re-stamped by the next ``mark``, which adds every read
    discussion). A created comment counts as posted (its stored text may differ:
    Linear rewrites an issue number into a mention), and the store keeps how
    much of the body, as read, the posts cover. A re-run posts only past that
    and then clears; a body typed on during the move is refused, and the
    re-run posts the rest; a body edited inside the posted part is refused
    for a hand fix, never re-posted. Text typed between the last read and the
    clear is the one loss window: Linear has no compare-and-set."""
    store = read_json_store(DISCUSSION_STORE)
    entry = store.setdefault(ident, {})
    if entry.get("moved_at"):
        raise RatifyError(
            f"{ident} is already read — its body is the ledger; operator text "
            "there is asked for as a comment, never moved"
        )
    issue = fetch_discussion(api_key, ident)
    if not open_discussion(issue):
        raise RatifyError(f"{ident} is not an open discussion in Backlog")
    text = (issue.get("description") or "").strip()
    covered = int(entry.get("covered") or 0)
    if covered and _digest(text[:covered]) != entry.get("covered_digest"):
        raise RatifyError(
            f"{ident}: the body changed inside the part already posted "
            f"({', '.join(entry.get('posted') or [])}) — nothing posted or "
            "cleared; reconcile the body and those comments by hand"
        )
    post = text[covered:].strip()
    lines = []
    if dry_run:
        return [f"WOULD MOVE {ident} | post {len(post)} char(s), then clear"]
    if post:
        data = board_batch._post(
            api_key,
            _REPLY_MUTATION,
            {"issueId": issue["id"], "body": post, "parentId": None},
        )
        created = data.get("commentCreate") or {}
        comment_id = (created.get("comment") or {}).get("id")
        if not created.get("success") or not comment_id:
            raise RatifyError(f"{ident}: the post failed — the body is untouched")
        entry.update(covered=len(text), covered_digest=_digest(text))
        entry.setdefault("posted", []).append(comment_id)
        write_json_store(DISCUSSION_STORE, store)
        lines.append(f"POSTED {ident} | comment {comment_id} | {len(post)} char(s)")
    elif text:
        lines.append(f"ALREADY {ident} | the body is posted, clearing only")
    current = (fetch_discussion(api_key, ident).get("description") or "").strip()
    if current != text:
        raise RatifyError(
            f"{ident}: the body changed during the move — nothing cleared; "
            "re-run --begin and it posts the rest"
        )
    if text:
        _set_body(api_key, issue, "")
    for key in ("covered", "covered_digest"):
        entry.pop(key, None)
    entry.update(moved_at=today_local(), ledger=_digest(""), read_at=now_iso())
    write_json_store(DISCUSSION_STORE, store)
    lines.append(f"CLEARED {ident} | read; the body is now the ledger")
    if not curator_marked(issue):
        mark = {"milestone": milestone_id(api_key, project, CURATOR_MILESTONE)}
        (board,) = resolve_all(api_key, project, [ident])
        board_batch.apply_fields(
            api_key, {ident: mark}, {int(board["number"]): board}, emit=lines.append
        )
    return lines


def today_local() -> str:
    return datetime.date.today().isoformat()


def append_ledger(api_key: str, ident: str, text: str, *, dry_run: bool = False) -> str:
    """Append ledger lines to a read discussion's body and keep their hash.
    Operator text found there is flagged and kept: the ledger only grows."""
    addition = text.strip("\n")
    if not addition.strip():
        raise RatifyError("refusing to append an empty ledger")
    store = read_json_store(DISCUSSION_STORE)
    entry = store.get(ident) or {}
    if not entry.get("moved_at"):
        raise RatifyError(f"{ident} is not read yet — the body is the operator's notes")
    issue = fetch_discussion(api_key, ident)
    stored = issue.get("description") or ""
    flag = (
        " | FLAGGED: operator text in the body, kept — ask for it as a comment"
        if _digest(stored) != entry.get("ledger")
        else ""
    )
    body = f"{stored.rstrip()}\n\n{addition}\n" if stored.strip() else f"{addition}\n"
    if dry_run:
        return f"WOULD APPEND {ident} | {len(addition)} char(s){flag}"
    _set_body(api_key, issue, body)
    # The hash is of the body as Linear stores it: the ledger names issues,
    # which Linear rewrites into mentions, so the body sent would never match.
    entry["ledger"] = _digest(fetch_discussion(api_key, ident).get("description"))
    store[ident] = entry
    write_json_store(DISCUSSION_STORE, store)
    return f"APPENDED {ident} | {len(addition)} char(s){flag}"


def closing_title(date: str, topics: str) -> str:
    topics = " ".join(topics.split()) or "nothing raised"
    return f"[Discussion] {date}: {topics}"


def close_discussion(
    api_key: str,
    project: str,
    ident: str,
    topics: str,
    ledger: str,
    date: str,
    *,
    dry_run: bool = False,
) -> list[str]:
    """The close's three writes: the last ledger lines, the rename, Done. The
    open threads print with their links for the carry, a dry run included,
    so the carry is filed between a ``--dry-run`` and the close and its
    number rides the ledger. A re-run skips a ledger already appended (kept
    in the store, never judged from the stored text) and a discussion
    already Done; one closed any other way is refused."""
    issue = fetch_discussion(api_key, ident)
    title = closing_title(date, topics)
    (board,) = resolve_all(api_key, project, [ident])
    lines = [
        f"OPEN {ident} thread {c['id']} | {c.get('url') or ''} | {excerpt(c.get('body'))}"
        for c in open_threads(issue["comments"])
    ]
    if (issue.get("state") or {}).get("type") == "completed":
        return lines + [f"ALREADY {ident} | Done"]
    if not open_discussion(issue):
        raise RatifyError(f"{ident} is not an open discussion in Backlog")
    if not read_json_store(DISCUSSION_STORE).get(ident, {}).get("moved_at"):
        raise RatifyError(f"{ident} was never read — nothing to close")
    if not read_json_store(DISCUSSION_STORE)[ident].get("closing"):
        lines.append(append_ledger(api_key, ident, ledger, dry_run=dry_run))
        if not dry_run:
            store = read_json_store(DISCUSSION_STORE)
            store[ident]["closing"] = True
            write_json_store(DISCUSSION_STORE, store)
    board_batch.apply_fields(
        api_key,
        # The close is the one write that clears a discussion's mark.
        {ident: {"title": title, "state": "Done", "milestone": None}},
        {int(board["number"]): board},
        dry_run=dry_run,
        retoken=True,
    )
    if not dry_run:
        store = read_json_store(DISCUSSION_STORE)
        store.pop(ident, None)
        write_json_store(DISCUSSION_STORE, store)
    return lines


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    listing = sub.add_parser("list", help="every open issue in the pool")
    listing.add_argument("--parent", help="only the sub-issues of this ENG-###")
    ask = sub.add_parser("ask", help="the one-checkbox-per-task review ask")
    ask.add_argument(
        "--operator",
        help="the one operator item, its own question after the review ticks; "
        "with no --ids, the operator-items-only ask",
    )
    ask.add_argument("--notes", help="JSON id -> note, inline or a file path")
    ask.add_argument(
        "--proposals",
        help="JSON list of edges / priorities / retokens / kills / merges",
    )
    ask.add_argument(
        "--out",
        help="write the JSON here; stdout then prints a summary and each "
        "call's questions as one compact line",
    )
    review = sub.add_parser("review", help="approved or held, per ticked task")
    approve = sub.add_parser("approve", help="the one batch write at the end")
    approve.add_argument("--cancel", nargs="+", default=[])
    approve.add_argument(
        "--ticked",
        nargs="+",
        default=[],
        help="inbox only: the --cancel ids whose kill the operator ticked; each "
        "may be a Todo row no live session holds",
    )
    approve.add_argument(
        "--reply-file",
        nargs="+",
        default=[],
        help="--cancel only: the reply posted into each canceled task's open "
        "threads, which it resolves before the cancel — one shared file, or "
        "one per --cancel id in order",
    )
    approve.add_argument(
        "--allow",
        nargs="+",
        default=[],
        help="--parent only: approve these sub-issues though the last ask "
        "--parent did not carry them (its record: ratify-ask-<parent>.json in "
        "the base checkout's .claude/session-substrate)",
    )
    approve.add_argument(
        "--title",
        help="inbox only: retitle the one approved task in the same write; the "
        "leading token run must not change",
    )
    approve.add_argument(
        "--chore",
        help=f"retoken this one operator item {CHORE_TOKEN} for the scheduler, "
        "a Todo item left in Todo, an inbox item moved there; on the "
        "operator's `chore` comment only",
    )
    approve.add_argument("--dry-run", action="store_true")
    gate = sub.add_parser("gate", help="fail while any id is still staged")
    for command in (ask, review, approve, gate):
        # The set is named either way: the ids, or the governing issue whose
        # sub-issues they are. approve may name neither (cancels only), and
        # ask neither when it carries only `--operator`; `run` checks those.
        which = command.add_mutually_exclusive_group(
            required=command not in (ask, approve)
        )
        which.add_argument("--ids", nargs="+", default=[])
        which.add_argument("--parent", help="the sub-issues of this ENG-###")
    for command in (listing, ask, review, approve, gate):
        command.add_argument("--pool", choices=POOLS, default="staged")
    mark = sub.add_parser("mark", help=f"stamp an inbox batch {CURATOR_MILESTONE}")
    mark.add_argument(
        "--ids",
        nargs="*",
        default=[],
        help="the batch; every discussion with an unread reply is added",
    )
    mark.add_argument("--dry-run", action="store_true")
    unmark = sub.add_parser("unmark", help=f"clear {CURATOR_MILESTONE}")
    which = unmark.add_mutually_exclusive_group(required=True)
    which.add_argument("--ids", nargs="+")
    which.add_argument(
        "--all",
        action="store_true",
        help="every open issue carrying it: the close and bootstrap sweeps",
    )
    unmark.add_argument("--dry-run", action="store_true")
    resolve = sub.add_parser(
        "resolve", help="reply into and resolve each folded thread, in one run"
    )
    resolve.add_argument(
        "--pairs",
        required=True,
        help='JSON list of {"thread": <comment id>, "reply": <text>}, inline or a '
        "file path",
    )
    resolve.add_argument("--dry-run", action="store_true")
    reply = sub.add_parser(
        "reply", help="reply into each thread and leave it open (a point pending)"
    )
    reply.add_argument("--pairs", required=True, help="as for resolve")
    reply.add_argument("--dry-run", action="store_true")
    retoken = sub.add_parser(
        "retoken", help="the ticked token change; every member checked first"
    )
    retoken.add_argument("--ids", nargs="+", required=True)
    retoken.add_argument("--verb", type=issue_title.canon_verb, choices=RETOKEN_VERBS)
    retoken.add_argument("--substrate", choices=tuple(TOKEN_SUBSTRATES))
    retoken.add_argument("--tier", choices=RETOKEN_TIERS)
    for mark_part in ("operator", "claude"):
        retoken.add_argument(f"--{mark_part}", choices=tuple(SWITCHES))
    retoken.add_argument("--dry-run", action="store_true")
    talk = sub.add_parser(
        "discussions", help="each open discussion's state; --begin moves one"
    )
    talk.add_argument("--begin", help="the readiness yes: post the body, then clear it")
    talk.add_argument(
        "--pending",
        action="store_true",
        help="one `<id> | <n>` line per read discussion with an open thread",
    )
    talk.add_argument("--dry-run", action="store_true")
    ledger = sub.add_parser("ledger", help="append ledger lines to a read discussion")
    ledger.add_argument("--id", required=True)
    ledger.add_argument("--file", required=True)
    ledger.add_argument("--dry-run", action="store_true")
    close = sub.add_parser(
        "close-discussion", help="the close: last ledger lines, the rename, Done"
    )
    close.add_argument("--id", required=True)
    close.add_argument("--topics", required=True, help="`nothing raised` when none")
    close.add_argument("--ledger-file", required=True)
    close.add_argument(
        "--date", help="the operator's local date at the bootstrap; today by default"
    )
    close.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def _read_file(path: str, flag: str) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise RatifyError(f"{flag} {path}: {exc}") from exc
    if not text.strip():
        raise RatifyError(f"{flag} {path} is empty")
    return text


def run_discussion(args: argparse.Namespace, key: str, project: str) -> int:
    """``discussions``, ``ledger`` and ``close-discussion``."""
    if args.cmd == "ledger":
        (ident,) = parse_ids([args.id])
        print(
            append_ledger(
                key, ident, _read_file(args.file, "--file"), dry_run=args.dry_run
            )
        )
        return 0
    if args.cmd == "close-discussion":
        (ident,) = parse_ids([args.id])
        date = args.date or today_local()
        try:
            datetime.date.fromisoformat(date)
        except ValueError as exc:
            raise RatifyError(f"--date wants YYYY-MM-DD, got {date!r}") from exc
        ledger = _read_file(args.ledger_file, "--ledger-file")
        for line in close_discussion(
            key, project, ident, args.topics, ledger, date, dry_run=args.dry_run
        ):
            print(line)
        return 0
    if args.begin:
        (ident,) = parse_ids([args.begin])
        for line in begin_move(key, project, ident, dry_run=args.dry_run):
            print(line)
        return 0
    if args.pending:
        for item in pending_discussions(key, project):
            print(f"{item['id']} | {item['count']}")
        return 0
    store = read_json_store(DISCUSSION_STORE)
    issues = board_batch.fetch_issues(key, project, states=[INBOX_STATE])
    found = sorted((i for i in issues if open_discussion(i)), key=_number)
    for issue in found:
        full = fetch_discussion(key, issue["identifier"])
        print(discussion_line(full, store.get(issue["identifier"]) or {}))
    if not found:
        print("none open — no discussion is in Backlog")
    return 0


def run_mark(args: argparse.Namespace, key: str, project: str) -> int:
    """``mark`` / ``unmark``: the curator's ``Curator pending`` writes, one
    ``board_batch`` field batch each."""
    if args.cmd == "unmark" and args.all:
        issues = board_batch.fetch_open_in_milestones(key, project, [CURATOR_MILESTONE])
    elif args.cmd == "mark":
        # Every read discussion, and any holding a reply, rides the batch's
        # mark: so a stamp the move lost is restored at the next batch.
        talk = replied_ids()
        if talk:
            talk = [
                i["identifier"]
                for i in prune_replied(
                    resolve_replied(key, project, talk, out=sys.stdout)
                )
            ]
        read = set(read_ids()) - set(talk)
        if read:
            # Read off the inbox, never resolved by id: a read discussion
            # deleted or moved by hand is absent here, never a refusal, and
            # its store entry is kept rather than pruned.
            inbox = board_batch.fetch_issues(key, project, states=[INBOX_STATE])
            talk += sorted(
                i["identifier"]
                for i in inbox
                if i["identifier"] in read and open_discussion(i)
            )
        if not args.ids and not talk:
            raise RatifyError("nothing to mark: no --ids and no read discussion")
        issues = resolve_all(key, project, parse_ids(list(args.ids) + talk))
    else:
        issues = resolve_all(key, project, parse_ids(args.ids))
    if args.cmd == "unmark" and not args.all and not args.dry_run:
        # The operator's tick on the flagged item: the replies shown are read.
        # Never on the --all sweep, which would drop replies no one read.
        clear_replies([i["identifier"] for i in issues if is_discussion(i["title"])])
    if args.cmd == "mark":
        updates, skipped = plan_mark(
            issues, milestone_id(key, project, CURATOR_MILESTONE), set(talk)
        )
        talks = {i["identifier"] for i in issues if open_discussion(i)}
        for ident in skipped:
            why = (
                "an unread discussion"
                if ident in talks
                else f"not {POOL_WHERE['inbox']}"
            )
            print(f"SKIPPED {ident} | {why}")
    else:
        updates = plan_unmark(issues)
    if not updates:
        print(f"NOTHING to write — {CURATOR_MILESTONE} already as asked")
        return 0
    by_number = {int(i["number"]): i for i in issues}
    board_batch.apply_fields(key, updates, by_number, dry_run=args.dry_run)
    return 0


def run_retoken(args: argparse.Namespace, key: str, project: str) -> int:
    """``retoken``: the ticked token change, one ``board_batch`` field batch,
    the token run its only write."""
    change = {
        "verb": args.verb,
        "substrate": args.substrate,
        "tier": args.tier,
        "operator": SWITCHES.get(args.operator),
        "claude": SWITCHES.get(args.claude),
    }
    change = parse_change({k: v for k, v in change.items() if v is not None})
    issues = resolve_all(key, project, parse_ids(args.ids))
    # A tier part is written only beside its rationale line in the body.
    attach_bodies(key, issues)
    updates, already = plan_retoken(issues, change)
    for ident in already:
        print(f"ALREADY {ident} | already at the result, skipped")
    if not updates:
        print("NOTHING to write — every member is already at the result")
        return 0
    by_number = {int(i["number"]): i for i in issues}
    board_batch.apply_fields(
        key, updates, by_number, dry_run=args.dry_run, retoken=True
    )
    return 0


def run(argv: list[str]) -> int:
    args = _parse_args(argv)
    if args.cmd == "retoken":
        return run_retoken(
            args,
            board_batch.env_var("DROPSET_LINEAR_API_KEY"),
            board_batch.linear_project(),
        )
    if args.cmd in ("resolve", "reply"):
        pairs = parse_pairs(load_json_arg(args.pairs))
        resolve_threads(
            board_batch.env_var("DROPSET_LINEAR_API_KEY"),
            pairs,
            dry_run=args.dry_run,
            resolve=args.cmd == "resolve",
        )
        return 0
    if args.cmd in ("mark", "unmark", "discussions", "ledger", "close-discussion"):
        handler = run_mark if args.cmd in ("mark", "unmark") else run_discussion
        return handler(
            args,
            board_batch.env_var("DROPSET_LINEAR_API_KEY"),
            board_batch.linear_project(),
        )
    pool = args.pool
    if args.cmd == "gate" and pool != "staged":
        raise RatifyError(
            f"gate is for the staged pool — nothing is staged in the {pool} "
            "pool, so there is nothing for a close gate to hold"
        )
    if args.cmd == "ask" and pool == "operator":
        raise RatifyError(
            "an operator item rides --operator on an inbox ask, never --ids"
        )
    if args.cmd == "ask" and args.operator and pool != "inbox":
        raise RatifyError(
            "--operator rides the curator's inbox batch — pass --pool inbox"
        )
    # `is not None` throughout, never truthiness: `--parent ""` must reach
    # `fetch_children`'s refusal, not fall back to an empty `--ids` set.
    parent = args.parent
    if parent is not None and pool != "staged":
        # Every other pool approves by id: on the operator pool an implicit
        # sweep of a parent's children would move an operator item to Done
        # unnamed.
        raise RatifyError(
            f"--parent names an advisor session's staged set — the {pool} pool is "
            "reviewed by id, one task at a time"
        )
    key = board_batch.env_var("DROPSET_LINEAR_API_KEY")
    project = board_batch.linear_project()

    def named() -> list[dict]:
        """The set the command names: the ids, or the parent's sub-issues."""
        if parent is not None:
            return fetch_children(key, project, parent)
        return resolve_all(key, project, parse_ids(args.ids))

    if args.cmd == "list":
        if parent is not None:
            members = [
                i for i in fetch_children(key, project, parent) if in_pool(i, pool)
            ]
            lines = board_batch.format_listing(members) or [
                f"none of {parent.upper()}'s sub-issues is {POOL_WHERE[pool]}"
            ]
        elif pool == "inbox":
            issues = board_batch.fetch_issues(key, project, states=[INBOX_STATE])
            # A discussion is listed, marked, though it is no member.
            members = [i for i in issues if in_pool(i, pool) or open_discussion(i)]
            lines = format_pool_listing(members) or [f"none {POOL_WHERE[pool]}"]
        elif pool == "operator":
            issues = board_batch.fetch_issues(key, project, states=[OPERATOR_STATE])
            members = sorted((i for i in issues if in_pool(i, pool)), key=priority_rank)
            # One line at a time: format_listing re-sorts by number, and the
            # order here is the walk's.
            lines = [line for i in members for line in board_batch.format_listing([i])]
            lines = lines or [f"none is {POOL_WHERE[pool]}"]
        else:
            issues = board_batch.fetch_open_in_milestones(key, project, [MILESTONE])
            lines = board_batch.format_listing(issues) or [f"none under {MILESTONE}"]
        for line in lines:
            print(line)
        return 0

    if args.cmd == "ask":
        # A discussion with a reply awaiting the operator's read rides every
        # inbox ask as a flagged review item, an empty inbox included.
        replied = replied_ids() if pool == "inbox" else []
        if not args.ids and parent is None and not args.operator and not replied:
            raise RatifyError(
                "nothing to ask: pass --ids or --parent, --operator, or both"
            )
        if parent is not None:
            issues = fetch_children(key, project, parent)
            ids = [i["identifier"] for i in issues]
        else:
            ids = parse_ids(args.ids) if args.ids else []
            issues = resolve_all(key, project, ids) if ids else []
        staged = [i for i in issues if in_pool(i, pool)]
        skipped = [i["identifier"] for i in issues if not in_pool(i, pool)]
        flagged = (
            # stderr: the ask's stdout may be the JSON payload itself.
            discussion_options(
                prune_replied(resolve_replied(key, project, replied, out=sys.stderr))
            )
            if replied
            else []
        )
        if ids and not staged and not flagged:
            raise RatifyError(f"none of these is {POOL_WHERE[pool]}")
        operator_ids = parse_ids([args.operator]) if args.operator else []
        if len(operator_ids) > 1:
            raise RatifyError("--operator takes one item: the fifth box is one box")
        # Checked against the requested ids, so a note for an id that has
        # since left the pool is skipped with it rather than refusing the ask.
        notes = parse_notes(load_json_arg(args.notes), ids + operator_ids)
        raw = load_json_arg(args.proposals)
        tokened = (
            list(dict.fromkeys(i for p in raw for i in retoken_ids(p)))
            if isinstance(raw, list)
            else []
        )
        consumed = (
            list(dict.fromkeys(i for p in raw for i in _hand_off_ids(p)))
            if isinstance(raw, list)
            else []
        )
        looked_up = list(dict.fromkeys(tokened + consumed))
        members = {
            i["identifier"]: i
            for i in (resolve_all(key, project, looked_up) if looked_up else [])
        }
        attach_bodies(key, staged + [members[i] for i in tokened])
        talk = [i for i in consumed if is_discussion(members[i]["title"])]
        if talk:
            # The merge path's guard: a discussion is never killed or merged.
            raise RatifyError(
                f"--proposals kills or merges a discussion: {', '.join(talk)}"
            )
        proposals = parse_proposals(raw, members)
        operator = None
        if operator_ids:
            (item,) = resolve_all(key, project, operator_ids)
            ident = item["identifier"]
            if not in_pool(item, "operator"):
                raise RatifyError(f"{ident} is not {POOL_WHERE['operator']}")
            dates = deferrals(fetch_comments(key, ident))
            base = notes.pop(ident, None) or item["title"]
            attach_bodies(key, [item])
            operator = {
                "label": ident,
                "description": with_concerns(
                    operator_note(base, dates, datetime.date.today()), item
                ),
            }
        payload = build_ask(staged, notes, proposals, operator, flagged)
        if not payload["calls"]:
            # A stale reply on a discussion closed by hand leaves nothing.
            raise RatifyError("nothing to ask: no task, discussion or operator item")
        if parent is not None:
            # What `approve --parent` checks its set against.
            write_ask_record(parent, [i["identifier"] for i in staged])
        if skipped:
            payload["skipped"] = skipped
        if args.out:
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, indent=2) + "\n")
            print(f"WROTE {args.out} | {len(staged)} task(s)", end="")
            # A ticked label read back to its id: `unmark --ids` takes the id.
            talk = ", ".join(f"{o['label']} = {discussion_id(o)}" for o in flagged)
            print(f", discussion {talk}" if flagged else "", end="")
            print(f", operator {operator['label']}" if operator else "", end="")
            print(f", skipped {', '.join(skipped)}" if skipped else "")
            # The questions, ready to pass to AskUserQuestion unchanged, one
            # compact line per call: measured, both curator sessions read the
            # file back after every build only to copy these out of it.
            for n, call in enumerate(payload["calls"], 1):
                compact = json.dumps(call["questions"], ensure_ascii=False)
                print(f"CALL {n} questions: {compact}")
        else:
            print(json.dumps(payload, ensure_ascii=False))
        return 0

    if args.cmd == "review":
        issues = named()
        if parent is not None:
            # A parent names the whole set, already-moved tasks included; only
            # the ones still staged have anything to review.
            issues = [i for i in issues if in_pool(i, pool)] or issues
        read: list[str] = []
        lines, _ = review_lines(key, issues, pool, read)
        print("\n".join(lines))
        if read:
            store = read_json_store(DISCUSSION_STORE)
            for ident in read:
                store.setdefault(ident, {})["read_at"] = now_iso()
            write_json_store(DISCUSSION_STORE, store)
        return 0

    if args.cmd == "approve" and args.chore is not None:
        if (
            args.ids
            or args.cancel
            or args.ticked
            or args.title is not None
            or parent is not None
        ):
            raise RatifyError(
                "--chore is its own write: pass it alone, with no --ids, "
                "--parent, --cancel, --ticked or --title"
            )
        chore_ids = parse_ids([args.chore])
        if len(chore_ids) != 1:
            raise RatifyError("--chore hands over one operator item at a time")
        (item,) = resolve_all(key, project, chore_ids)
        ident = item["identifier"]
        update = {"title": chore_title(item)} if is_operator_item(item) else {}
        if in_pool(item, "inbox") and update:
            # The inbox round: the tick plus a `chore` comment makes
            # it a chore and moves it to Todo in one write, once the curator
            # has replied into and resolved that thread.
            _, held = review_lines(key, [item], "inbox")
            if held:
                raise RatifyError(
                    f"{ident} still holds an open thread — reply into and "
                    "resolve the `chore` comment first"
                )
            update["state"] = "Todo"
            if curator_marked(item):
                update["milestone"] = None
        elif not in_pool(item, "operator"):
            raise RatifyError(
                f"{ident} is not {POOL_WHERE['operator']}, nor an inbox [Operator] item"
            )
        board_batch.apply_fields(
            key,
            {ident: update},
            {int(item["number"]): item},
            dry_run=args.dry_run,
            retoken=True,
        )
        return 0

    if args.cmd == "approve":
        cancel_ids = parse_ids(args.cancel) if args.cancel else []
        approve_ids = parse_ids(args.ids) if args.ids else []
        if args.ticked and pool != "inbox":
            raise RatifyError("--ticked is the curator's kill: pass --pool inbox")
        # `--parent` is refused on every pool but staged, so this refuses a
        # `--title` beside it too.
        if args.title is not None and (pool != "inbox" or len(approve_ids) != 1):
            raise RatifyError(
                "--title retitles the one task an inbox approve moves — "
                "pass it with --pool inbox and exactly one --ids"
            )
        if args.allow and parent is None:
            raise RatifyError(
                "--allow admits a sub-issue the last ask did not carry — pass "
                "it with --parent"
            )
        if parent is not None:
            children = fetch_children(key, project, parent)
            cancel = resolve_among(cancel_ids, children, "--cancel", parent)
            cancel_ids = [i["identifier"] for i in cancel]
            allow_ids = parse_ids(args.allow) if args.allow else []
            allowed = {
                i["identifier"]
                for i in resolve_among(allow_ids, children, "--allow", parent)
            }
            # Every staged sub-issue not rejected is approved — the final
            # answer covers the whole set. One an earlier run already moved
            # rides along so `plan_approval` reports it ALREADY and the same
            # command re-runs cleanly; any other child is named, never
            # silently dropped.
            approve = []
            for issue in children:
                if issue["identifier"] in cancel_ids:
                    continue
                if in_pool(issue, pool) or already_moved(issue, cancel=False):
                    approve.append(issue)
                else:
                    print(f"SKIPPED {issue['identifier']} | not {POOL_WHERE[pool]}")
            # The set was never typed, so it is held to the last ask: a child
            # the operator never saw is not theirs to have approved.
            asked = read_ask_record(parent)
            unseen = not_asked([i for i in approve if in_pool(i, pool)], asked, allowed)
            if unseen:
                why = (
                    f"no ask --parent {parent_ident(parent)} is recorded, so "
                    "none was reviewed"
                    if asked is None
                    else "the last ask did not carry"
                )
                raise RatifyError(
                    f"refusing the batch, nothing written — {why}: "
                    f"{', '.join(unseen)}; ask over them, or pass --allow "
                    "naming each the operator did review"
                )
        else:
            approve = resolve_all(key, project, approve_ids) if approve_ids else []
            cancel = resolve_all(key, project, cancel_ids) if cancel_ids else []
        if not approve and not cancel:
            raise RatifyError("nothing to approve or cancel")
        _, held = review_lines(key, [i for i in approve if in_pool(i, pool)], pool)
        pairs, unanswered = cancel_threads(
            key, cancel, reply_texts(args.reply_file, cancel)
        )
        ticked: set[str] = set()
        live: set[str] = set()
        if args.ticked:
            named_kills = resolve_all(key, project, parse_ids(args.ticked))
            ticked = {i["identifier"] for i in named_kills}
            stray = sorted(ticked - {i["identifier"] for i in cancel})
            if stray:
                raise RatifyError(
                    f"--ticked names an id --cancel does not: {', '.join(stray)}"
                )
            live = live_numbers()
        updates, already = plan_approval(
            approve, cancel, held, pool, unanswered, ticked, live
        )
        if args.title is not None:
            ident = approve[0]["identifier"]
            if ident in updates:
                updates[ident]["title"] = args.title
            else:
                # Already moved by another hand: the move is skipped, and so
                # is the retitle that rode with it — say so, never drop it.
                print(f"TITLE NOT APPLIED {ident} | retitle it with board_batch.py")
        for ident in already:
            print(f"ALREADY {ident} | already in its target state, skipped")
        if pairs:
            # Every refusal above has passed, so the replies land only for a
            # batch that will write; a re-run finds the threads resolved.
            resolve_threads(key, pairs, dry_run=args.dry_run)
        by_number = {int(i["number"]): i for i in approve + cancel}
        board_batch.apply_fields(key, updates, by_number, dry_run=args.dry_run)
        return 0

    issues = named()
    still = [i["identifier"] for i in issues if in_pool(i, pool)]
    if still:
        print(f"OPEN — still under {MILESTONE}: {', '.join(still)}")
        return 1
    # A parent's set was never typed by the caller, so it is named.
    named_set = (
        f" ({', '.join(i['identifier'] for i in issues)})" if parent is not None else ""
    )
    print(f"CLEAR — none of {len(issues)} task(s){named_set} is under {MILESTONE}")
    return 0


def main() -> int:
    try:
        return run(sys.argv[1:])
    except (RatifyError, board_batch.BoardBatchError) as exc:
        print(f"ratify_staged: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
