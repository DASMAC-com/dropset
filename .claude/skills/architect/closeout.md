# `architect` close-out

The close branch of [`SKILL.md`](SKILL.md): the governing issue's
states, the close tool and the two-channel handoff. Read this file
when the deliverable is ready to hand off.

## The governing issue, and its four states

A **parent** is a design, or a survey with tasks, whose agreed spec
or findings record ends in at least one task to file, a child
design or a task alike. Its governing issue reads:

- **Todo** before the session opens.
- **In Progress** while the spec is drafted, through every stage 1
  round.
- **In Review** from the moment the session puts the filing ask,
  through the filing and for as long as the filed tasks are being
  ratified.
- **Done** once the spec (or findings record) is on the Linear
  issue and every filed task has left `Session pending` — only on
  the operator's close yes, which runs the close tool: Done first,
  then the worktree's removal ("Lifecycle").

**The In Review write comes immediately before the filing ask**
(`ratify-staged` → "The filing ask"); a failed write is retried,
and the ask is never put under In Progress. A no to the filing ask
writes In Progress again and returns to stage 1. A survey with an
empty task list writes In Review when its findings comment is
posted.

Nothing refuses a park and no tool refuses a state write: this is
prose. The morning resume reopens every In Review session, and a
resumed parent's first act is the filing ask or the review ask if
one is open, otherwise the close ask.

The yeses are distinct: the **filing yes** licenses filing and
the edges it names, never a Todo move; the **review ticks**, with
no comment left, license the one batch to Todo; the **close yes**
(see "The close ask" below) is what moves the issue to Done.

**Never self-mark Done** — an issue once marked Done while its
read-back loop was open left live work unrecognized. Done is the
operator's word.

## Lifecycle: nothing to close, nothing to clean

There is **no PR to close and no branch to delete**. When the work
is dispatched, the curator folds any ratified spec file into the
implementing issue's body and the file is deleted. The worktree is
expendable, but it goes **through the close tool**, on the
close ask's Done ("Close-out" → "The close ask"), so Done lands
before the removal (the branch is not `eng-###`, so name the
issue):

```sh
python3 .claude/tools/close_session.py --state Done --issue ENG-### \
  --leftovers-file .claude/scratch/leftovers.json
```

The session id defaults to `CLAUDE_SESSION_ID`, with no `printenv`
turn.

A spec file left at the worktree root does not block this close, the
handoff or a park: the tool admits untracked root files on
the advisor tier once the issue says where the spec lives in Linear
(`docs/conventions/fleet-winddown.md` → "The stand-down act"). The
gate reads the issue body (a park, the resume brief) for **one
paragraph** naming the spec beside its home — Linear, a comment, a
document, the issue body, in this issue, or the Design spec section — so
append this line, verbatim, before the close (the refusal prints the same
one; `linear_issue.py append --text`):
`**Spec**: the Design spec section of this issue's body.`

The ledger names every open thread the session did not land as a
task, each filed, handed or dropped first (`linear-automation.md` →
"Every leftover has a disposition before the close"); `[]` when the
filed tasks hold everything.

## Close-out: hand off through two channels

Both, not either — they fail differently.

1. **Append to the Planning document**, under the one marked
   heading `Notes for the next planning session`, never a
   free-floating section, so the `schedule` bootstrap consolidates
   in one rewrite. Write it in one zero-echo call,
   `planning_doc.py append-under --file <note.md>` (that heading is
   its default), which resolves the heading by text and refuses an
   inline code span, an emphasis span open across a line break or a
   bare file name with its extension before it writes.

   This channel is **durable across session death**, which is
   why it is not optional.

1. **Message the live scheduler and curator, each if running**
   (`ListAgents`, then `SendMessage`), so integration does not wait
   for the next bootstrap: the scheduler dispatches, the curator
   executes any board consequence.

   This channel is **fast but not durable** — the message is
   lost if that session ends without acting. Hence both.

**Both channels carry a POINTER, not the content.** The note
names the **governing issue**, the **Linear tasks** the session
produced, the spec file's **path** if there is one, and the
affected track or issue numbers — plus a few lines on what was
decided, never restating the decisions, alternatives or
failure paths, which live in Linear.

**Both channels open with the task list** and where it stands —
filed and moved to Todo in the batch (with the date), still
under `Session pending` mid-review, or not yet filed because the spec
is still in stage 1; a survey with an empty list opens "no tasks
filed, findings on the issue". Planning treats a handoff
**without** that line as unratified, its tasks awaiting review.

**The handoff's state write.** A parent is already In Review from
its filing ask, so once `ratify_staged.py gate` passes over every
filed id, `/session-metrics` (the shared tail), the Planning note
and the scheduler message go out with **no state write**, and the
close ask follows in the same turn. A survey with an empty list
moves the governing issue to In Review as part of the handoff
instead, running `/session-metrics` immediately before that
write. The curator executes every board consequence (`schedule`
ruling 2).

**The close ask** is the last step, never a bare stop. Put it once
the work is gated: a parent, the gate above passes; a survey with
an empty list, the findings comment is posted. **While the filing ask is
open or a task is still under `Session pending` there is no close
ask**: put that ask again; if the operator leaves, park at In
Review with a resume brief naming what is open. Otherwise one `AskUserQuestion`,
"Handoff complete: mark Done and delete the worktree?":

- **Mark Done and close** — nothing is left here: with a spec
  file at the root, append the spec line ("Lifecycle") first; write
  the leftovers ledger and run the close tool as the last tool call.
  It ends the session: the tab goes green at the left edge and the
  client exits, with no Control-C.
- **Park, leave In Review** — append what the question named as
  left, with any note typed on the answer, as the issue body's
  last paragraph, the resume brief (`linear_issue.py append`), which
  carries the spec line when a spec file is at the root; when
  neither names anything, the brief is one line saying the
  operator parked it at the close ask. End on
  `close_session.py --park --issue ENG-###`. For a parent, its
  description says **every child stays blocked until this issue is
  Done**.

**For a parent, Done is always first**, labeled "(Recommended)", and park
second: a leftover is filed, handed or dropped before the ask
(`linear-automation.md` → "Every leftover has a disposition before the close"),
never a reason to park. For a survey, Done is first and recommended when
everything is done; with something left that still allows a close later (a
follow-up awaiting the operator), park is first and recommended, and the
question names what is left. Following the final review answer, it is a second
ask licensing a different thing.

**A session that cannot reach the operator before the spec is
agreed parks at In Progress**, the spec written to the governing
issue first (`linear_issue.py spec`), so a spec file is never the
only copy.

**If any part of the outcome belongs in the repo, the note says
so as a filed task**: this session cannot commit, so a
repo-bound conclusion nobody filed will not happen.

**A fleet wind-down message mid-conversation** depends on the
state. **A parent In Review keeps going to Done**: it carries on
with whatever is open and closes on the operator's Done that night,
parking at In Review only when the operator does not answer an ask
(`docs/conventions/fleet-winddown.md` → "The parent's finisher
rule"). Any other session pauses: write the next step as a resume
brief, then stand down by park; it resumes by number tomorrow.
