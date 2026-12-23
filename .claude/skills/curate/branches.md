# `curate`: inbound messages and the rare branches

Read from the entry's "One writer" when a message from the scheduler or
the fleet arrives, an executor asks for a rebase ruling, or a spec's
design turns out to be open.

## What arrives by message

The scheduler writes no edge, priority or body save the pinch and its
**overlap edge**, the single unticked edge an automated session writes
that adds a new ordering, and sends, one message per turn that needs it:

- **An edge proposal** (pair, reason), its row held — it rides the
  next ask's question 2; message the answer back. A hold's
  removal goes the same way.
- **A plan agent's edge cross-check**: answer the plan agent, never the
  operator (`linear-filing.md` → "Proposals and human-placed edges").
- **An overlap edge it placed**: a live session's issue onto an
  unblocked Urgent `Claude:` row whose launch would force that
  session a rebase. It is a notice, not a proposal; record it and
  leave it in place.
- **A priority request** (issue, level, reason) — apply it or
  decline with a reason; a disputed decline is one question to the
  operator here. You are the one priority writer, on judgment or a
  tick (`board_batch.py priorities`); Backlog writes are not messaged.
- **A body change or spec file to hand over.**
- **A word of direction** from its tab — answer whether it
  conflicts with the board, or make it fit (a priority on judgment,
  an edge only on a tick).
- **A mid-flight split**, from the worker, the scheduler copied:
  file and chain the units, re-point the dependents' edges to the
  tail **with no tick**, then message the scheduler it
  landed. Steps: `linear-curator.md` → "The curator's branch
  procedures".
- **A ruling or finding**: a dated note, then a task to its home
  (`linear-curator.md` → "Where a ruling or finding goes"). The note
  is `planning_doc.py append-under --heading 'In-session notes' --file <note>`,
  no anchor or ops file; a code span, a bold or italic span wrapped
  across a line, or a bare `name.ext` in it is refused unwritten.

## What it files

**It files only what it is handed** — no yes first, Backlog, no
edge, the sender acknowledged with the number (the convention's "Who files
what"); a small leftover instead joins an open task of its kind or starts
its grab-bag (`linear-curator-procedures.md` → "Filing a handed task")
— plus the architect task below and a ruling note's task. Each body whose
task adds text to a size-limited file carries the `**Grows**:` line
(`linear-filing.md` → "The Grows field").

## Rebase adjudication

An executor rebasing onto main can meet two intents that cannot
both stand, and messages this session both with its proposed
resolution. **Rule on it in the same turn**, the batch in flight
notwithstanding: read the `Collision clusters` section and the two
bodies, rule, reply to the executor, and **message the
scheduler** when the ruling changes an
in-flight issue's scope. The ruling is never a body write. The
steps: `docs/conventions/linear-curator-procedures.md` → "The
curator's branch procedures".

## The architecture spin-off

When a spec cannot be ratified because the design under it is
open — the operator's comment says so, or the operator agrees in
the tab when you raise it — it needs an architect, not another
fold: draft the brief with the operator in the tab (open items
marked `NEEDS-CONFIRM` / `NEEDS-FEEDBACK`, a proposed priority,
Urgent by default), file it `[Architect/Bedrock]` in Backlog with
no milestone, message the scheduler the id and priority in the
same turn, ask once whether to launch it, and leave the displaced
spec in the pool as "awaiting design". Steps and call shapes:
`docs/conventions/linear-curator.md` → "The curator's branch
procedures".
