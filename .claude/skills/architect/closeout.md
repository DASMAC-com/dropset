# `architect` close-out

The close branch of [`SKILL.md`](SKILL.md): the governing issue's
states, the close tool and the two-channel handoff. Read this file
when the deliverable is ready to hand off.

## The governing issue, and its three states

The state machine is **In Progress while the session runs → In
Review when the deliverable is handed off → Done only on the
operator's ratification**.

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
In Review handoff or a park: the tool admits untracked root files on
the advisor tier once the issue says where the spec lives in Linear
(`docs/conventions/fleet-winddown.md` → "The stand-down act"). The
gate reads the issue body (a park, the resume brief) for **one
paragraph** naming the spec beside its home — Linear, a comment, a
document, the issue body, in this issue, or the Design spec section — so
write that line before the close: `**Spec**: this issue's body`.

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

**Move the governing issue to In Review as part of this
handoff** — that is what the handoff *is* — running
`/session-metrics`, the shared tail, immediately before that
write; the curator executes every board consequence (`schedule`
ruling 2).

**The close ask** is the last step, never a bare stop. Put it once
the work is gated: a design or a survey with tasks,
`ratify_staged.py gate` passes over every filed id; a survey with
an empty list, the findings comment is posted; an audit,
`audit-scope`'s close gate has passed. While stage 1 is open, a task
is still under `Session pending` or the operator could not be
reached, offer no Done: say why in one line and end at In Review.
Otherwise one `AskUserQuestion`, "Handoff complete: mark Done and
delete the worktree?":

- **Mark Done and close** — nothing is left here: write the
  leftovers ledger and run the close tool ("Lifecycle") as the
  last tool call.
- **Park, leave In Review** — append what the question named as
  left, with any note typed on the answer, as the issue body's
  last paragraph, the resume brief (`linear_issue.py append`); when
  neither names anything, the brief is one line saying the
  operator parked it at the close ask. End on
  `close_session.py --park --issue ENG-###`.

Done is first, labeled "(Recommended)", when everything is done; with something
left that still allows a close later (an open leftover, a follow-up awaiting the
operator), park is first and recommended, and the question names what is left.
Following the final review answer, it is a second ask licensing a different
thing.

**If any part of the outcome belongs in the repo, the note says
so as a filed task**: this session cannot commit, so a
repo-bound conclusion nobody filed will not happen.

**A fleet wind-down message mid-conversation** is a pause: write
the next step as a resume brief, then stand down by park
(`docs/conventions/fleet-winddown.md`); the session resumes by
number tomorrow.
