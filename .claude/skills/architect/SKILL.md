---
name: architect
description: Run an architect session, launched with `architect <n>` on its governing issue — the one read-only advisor verb, whose body sets its shape (design, survey or audit) — is the thing on the board the right thing to build? Bootstraps from the Planning document only. Two reviewed stages: a spec (an optional file the operator edits in place, NEEDS- markers on open items) ending in the task list, with nothing filed before the operator's yes; then the tasks, filed Backlog plus the `Session pending` milestone and ratified per task through the shared `ratify-staged` skill, moving to Todo in one batch on the operator's final yes. Makes no scheduling writes of its own: it files its own tasks, places only the edges the filing yes ratified, and moves its own issue to In Review, then hands conclusions to planning through the Planning document's notes and a direct message. Runs in a temporary worktree but is READ-ONLY toward the repo — no commits, no PR.
user-invocable: true
model: fable
---

# `architect`

**Deferred tools, loaded in one `ToolSearch` `select:` at entry:**
`SendMessage`.

The **CEO hat**. Where a scheduler session keeps the board
coherent, this one asks whether the thing on the board is the
right thing to build — "market-making versus volatility", not
"which of these three issues goes first".

**Same advisor tier, different job.** `plan` is not a weaker
version of this: its steps are board bookkeeping, with no
mandate to expand or cut scope, so these are two sessions,
not one skill with a mode toggle.

## Where it runs

**Its own worktree, on the mandated model, launched with
`architect <n>`**, where `<n>` is the thread's **governing
issue** — the only argument; there is no topic form. A design
thread is a board-tracked task like any other that happens to
do read-only spec work, so a thread with no governing issue
files or names one first. The verb is **idempotent**: it
creates the session if absent and resumes it if present. One
verb, no resume twin. It is also the **only read-only advisor
verb**: `explore` is retired into it, its survey and audit work
now the shapes below.

The session, its tab and its worktree are all the **bare
number** (`1572`), the name every issue-keyed session carries.
The launch passes `ENG-<n>` to this skill as its argument, so
the governing issue is known from the first turn. **The
worktree is temporary working state and nothing more** —
somewhere to iterate a spec or plan file with the operator. Its
contents are **expendable by construction**.

### This session is read-only toward the repo

**No commits. No PR. No branch to rename.** Anything that
belongs in the repo for the longer term — a ratified spec
included — lands via a **follow-up worker task**, not from
here. The durable record of everything decided is **Linear**.

The failure this guards against is a spec file being the **only
copy of live work**; an open PR protecting it was superseded on
2026-09-14 by **durable state in Linear**. So if you reach for
`git commit` or `gh pr create`, the answer is a Linear task.

**Keyed on the issue, the worktree is pruner-eligible** once the
issue is Done or canceled, kept while In Progress or In Review;
the pruner removes it, spec file and all, unless a commit of its
own or a live session's lock holds it. A pre-rename
`ceo-<topic>` worktree is reported, cleaned by hand.

It runs the **advisor** tier, like `plan`: this session
argues strategy, so it runs the top tier. Its substrate is the
title token's: `[Architect/Anthropic]` when the work needs web
search or deep research, `[Architect/Bedrock]` otherwise. If the shell arrived
carrying Bedrock exports from an earlier `task` in the same
tab, an anthropic launch clears them and says so.

The issue number is load-bearing: each design thread gets its
**own resumable session**, so parallel threads never share
context, and `fleet` resumes it by number like any other.

**There is no in-session model check.** `architect` pins the
advisor tier at launch and refuses to start when it does not
resolve; `architect bedrock <n>` is the credit-pinch
override, as for `plan`.

<!-- render:begin board-tool-shapes -->

**Board-tool call shapes** — copy whole, never probe `--help`:

```sh
python3 .claude/tools/board_batch.py state --id ENG-<n> --state '<State>'
python3 .claude/tools/board_batch.py edges --pairs <file>
python3 .claude/tools/board_batch.py edges --blocker ENG-<a>[,…] \
  --blocked ENG-<b>[,…] [--remove]
python3 .claude/tools/board_batch.py inherit --from ENG-<n> \
  [--parent-children] [--strike-child ENG-<c>] [--strike-target ENG-<t>] \
  [--strike-pair ENG-<a> ENG-<b>] [--no-parent-edges]
python3 .claude/tools/linear_issue.py read ENG-<n> --out <file>
python3 .claude/tools/linear_issue.py comments ENG-<n> --out <file> \
  [--grep '<re>']
python3 .claude/tools/linear_issue.py append --id ENG-<n> --file <file>
python3 .claude/tools/linear_issue.py create --body-dir <dir> \
  --state Backlog --milestone 'Session pending' [--parent ENG-<n>]
python3 .claude/tools/linear_patch.py patch --ops <file> ENG-<n>
python3 .claude/tools/session_dispatch.py [--wait <min>] \
  [--kickoff <n>=<file>] task <n>
```

`--pairs`: a JSON list of `{"blocker": "ENG-<a>", "blocked": …}`.
Comma-listed or repeated, `--blocker` / `--blocked` place their
product, existing edges skipped. `inherit` bare
prints the preview line; `--parent-children` places the set, every
strike flag repeatable. A `--body-dir` file is a
`title:` line, optional `state:` /
`milestone:` / `priority:` / `verb:` / `substrate:` / `parent:`
lines, a blank line, the body; a priority is 0–4 or a name
(`urgent`, `high`, `medium`, `low`, `none`). `comments` spills the
whole thread and prints a count line, plus the matching paragraphs
under `--grep`. `--kickoff` boots that
issue's `task` / `chore` / `architect` with the file's text, one flag
per verb. Every write takes `--dry-run`; every flag precedes a
dispatched verb.

<!-- render:end board-tool-shapes -->

## Bootstrap: minimal, deliberately

Read **the Planning document** (`LINEAR_PLANNING_DOC_ID`) by section, plus the
architect slice of the committed rulings and standing decisions,
`python3 .claude/tools/rulings.py --verb architect` — never the whole file; a
ruling in question is `--ruling <n>`. This is the non-negotiable read — strategy
direction, settled decisions, the vocabulary the operator uses. Arguing
architecture without it re-derives settled ground.

```sh
python3 .claude/tools/planning_doc.py --sections \
  '^(Current direction|In-session notes|Notes for the next planning session)'
```

Never `get_document`, and never the whole body: the board-state
sections the scheduler and the upkeep pass maintain —
`Fleet state and chains`, `Collision clusters`, `Audit state`,
`Session-metrics state` and the `Upkeep report` — are about two
fifths of the document, and are deliberately skipped. Should
a design question turn on one of them, read that one section
with `--section`.

The governing issue's **comments** are spilled, never listed. The
MCP comment list is not used for a governing issue: its whole
payload lands in context and is replayed every later turn
(measured 10–12.5k a session, up to about 75k characters on a long
thread). Spill them, then slice-read only what the work needs:

```sh
python3 .claude/tools/linear_issue.py comments --out <file> ENG-<n>
```

It prints the count and size alone; read the file only when the
count is non-zero, and then by `Grep` plus a slice.

That is the whole bootstrap, plus a child design's read of its parent's spec
section (see "Spec trees"). **No Backlog read, no parked counts, no audit
heartbeat, no folds, no PR checks.** Those are bookkeeping duties and they
belong to `plan`. Booting is roughly **twenty times cheaper** than `plan`, and
every token not spent on board state is left for the thinking.

## Work shapes: design, survey, audit

**The issue body decides the shape** — no launcher flag, no mode
word. **State the shape in your first message**, beside the scope
posture, so a misread is corrected before any work.

1. **Design** — whether to build something, and how. Round zero's
   outline, the spec, then the tasks, as the rest of this skill
   describes.
1. **Survey** — research whose main output is findings, not tasks.
   Stage 1 writes a **findings record** in place of a spec: what
   was asked; what was found, each with its source; what was
   looked for and **not** found; and what the findings imply for
   named tracks or issues (by number, per "Flag, don't touch"). It
   ends with the task list it will file, which **may be empty**.
   The operator edits it in place and it is read back once per
   round, as a spec is. On agreement it is posted as **one comment
   on the governing issue** — the durable survey data, which the
   handoff points at. Stage 2 runs `ratify-staged` only for a
   non-empty list; with an empty one, skip to the handoff, whose
   opening line is "no tasks filed, findings on the issue".
   A survey of more than a few findings drafts **straight into the
   file** at the worktree root, never the scratchpad first. A
   survey fan-out returns **bounded summaries**: each sub-agent
   writes its full findings to an appendix file and ends on at most
   ~300 words, one line per finding (slug, severity, one-line
   claim, appendix heading), deduped against the sibling lenses its
   brief names; slice an appendix only by that heading.
1. **Audit** — the body names one audit-registry target. Run
   `audit-scope`, which **governs wholesale**: no spec loop, the
   findings filed staged, the issue held In Progress while the
   findings loop is open, entry to `ratify-staged` at the review
   rounds. The audit shape may skip the rulings read at bootstrap.

A body naming an audit-registry target is always an audit. Every
limit below — no scheduling writes, nothing on another issue,
never self-marking Done — binds the survey and audit shapes too.

## No SCHEDULING writes — but it files its own output

**The prohibition is on board *structure*, not on recording
what this session produced.** Getting that boundary right
matters, because the two halves used to be stated as one
absolute rule and they are not the same thing.

**What this session may write:**

- **Its own Linear tasks** — the durable record of what it
  decided. This is not a concession, it is the mechanism the
  whole design rests on: durable state must reach Linear
  *before* the handoff, so a session that could not file would
  have no way to make its output durable. They are filed **only
  after the operator's filing yes**, `Backlog` plus the
  `Session pending` milestone, each a **sub-issue of the governing
  issue** (`linear_issue.py create --parent <n>`), after the agreed
  spec is posted to the governing issue as one comment (unless the
  design lives in its body), and ratified one by one through
  `ratify-staged` (see "The loop" below). **Each title carries
  its launch line** — the
  `[<Verb>/<Substrate>]` token, before any `Claude:`, omitted
  only for a task on Bedrock; `[Operator]` for an item the
  operator executes by hand (`docs/conventions/linear-automation.md`
  → "The verb/substrate title token").
- **Its own governing issue's state**, In Progress → In Review
  at handoff. Never Done — that is the operator's. This is the
  only state write the session makes on its own judgment.

**It never moves a task to Todo on its own judgment.** The one
Todo write is `ratify-staged`'s batch at the end — every filed
task ticked and uncommented, the whole set moved at once on the
operator's final answer (ruling 12's carve-out), the review's
rejects canceled. A move the operator directs is the operator's
own; one on this session's judgment that the tasks are reviewed
is forbidden.

**What it must not write, and this is the real monopoly:**

- **no blocking edges** beyond those the operator's filing yes
  ratified, which it places on filing — one may name an existing
  issue, since the yes named it, and that relation is the only
  touch on that issue;
- **no re-prioritizing** — its one priority write is the proposal
  on each of its own tasks, written at filing as the filing yes left
  it (`ratify-staged` steps 1 and 2); no milestone changes beyond its own
  tasks' `Session pending`, no closing beyond its own rejects;
- **nothing on another issue** — not its state, not its body,
  except an ancestor design's spec section (see "Spec trees").

The scheduling monopoly stays with the scheduler: two sessions
scheduling the board recreate the conflicting conclusions it
exists to prevent. That still forbids the tempting cases: an issue this
conversation obviously obsoletes, a priority that is obviously
wrong, a blocking edge that obviously belongs. Obvious is not
the test; **ownership** is. Name them in the handoff and let the
scheduler session execute.

## Flag, don't touch

When a decision affects existing work, **name the tracks or
issues by number** in the handoff — and do not read or edit
their bodies. The scheduler knows where to reconcile,
and reading a dozen issue bodies to describe an impact you can
state in a sentence is precisely the bookkeeping this session
skipped at bootstrap.

## How to work

- **Deep code reads are allowed** — that is the job. Reading a
  matching engine closely to reason about whether it can carry
  a new product is not a context lapse.

- **Delegate big surveys to sub-agents**, briefed per
  `docs/conventions/sub-agent-brief.md`, with a named path
  allowlist and a turn budget. Keep the conversation at
  decision altitude; a survey narration in the main context is
  what drops it.

- **No source edits, and no commits at all.** A design that
  needs code to exist before it can be judged is a spike, and a
  spike is an implementation session.

  The spec file is the one file you may **write**, and writing
  it is not committing it: it lives in the worktree as working
  state for the read-back loop. If you find yourself editing a
  crate to test an idea, stop and say the design needs a spike.

## The deliverable: Linear tasks, and optionally a spec file

**Linear tasks are the durable output.** What is optional is the spec *file*,
never the ratification. Reach for a file only when the thinking is too large to
hold in the governing issue's body, or when a longer-term repo artifact is
genuinely warranted; a short design can be written into that body's spec section
instead. Either way it goes through the read-back loop below.

**The file is an iteration medium; Linear is the record.** Filing is not
ratifying: on 2026-10-19 a session filed seven tasks and handed
off without the operator ever seeing the design.

**Nothing is filed during the spec stage.** The 2102 shape filed
tasks as the design settled; it retired because the operator then
reviewed a moving set. Now the spec ends with the task list it
will file, and the tasks are filed only on the filing yes, parked
under `Session pending` so the review inbox never sees them
before the operator has.

When you do write one, it goes at the **worktree root**, never
under a repo-shaped path (ruling 12), named
`<issue-number>-<topic>.md` — a bare number; the literal token
`ENG-` is not part of the filename.

**You do not commit it.** If the operator decides the ratified
spec should live in the repo for the longer term, that commit
is a **follow-up worker task** — file it in Linear like any
other repo-bound work.

Two things follow from the file being working state rather than
an artifact:

- **Say its path in plain text the moment it exists**, so the
  operator can open it in a real editor. This is a hard
  requirement of the process, not a courtesy — the whole gain
  is that they edit faster than they answer questions, and they
  cannot edit a path they were never told.
- **Nothing is lost when the worktree goes.** Whatever mattered
  is in Linear by then. If that is not true, the fix is to
  write the Linear task, not to protect the file.

### The loop: two stages, spec then tasks

Both stages are **mandatory** for a design, file or no file (a
survey's empty list skips stage 2; an audit follows `audit-scope`).

**Stage 1, the spec:**

1. **Write the design** — for a design, round zero's outline first
   (see "Spec trees"), then, once its altitude is answered, the spec file or
   the governing issue's spec section (below) — **ending with the
   task list it will file**.
   Say where it is, in plain text, the moment it exists: in
   this tab **and** in a message to the live scheduler, if one is running.
   A task that adds or changes a model rate carries its verified list
   prices and their source (`docs/conventions/linear-automation.md` →
   "A rate-change task carries its verified prices").

1. **The operator edits it directly**, in a real editor or as
   comments on the issue, between turns.

1. **Read it back exactly once** per round and fold their edits
   and comments in place; repeat until the operator says the
   spec is agreed. A spec **file** is read back as a **diff** (a
   design in the issue body is read with the issue, as before).
   Their comments on the issue come through the same zero-echo
   spill as at bootstrap (`linear_issue.py comments --out`), then
   a slice read, never the MCP comment list.
   The order is **write, then snapshot, then diff**: snapshot after
   every write of your own, so the diff is only their edits — a
   diff before the snapshot counts your own write as a round:

   ```sh
   python3 .claude/tools/spec_markers.py snapshot <spec>
   python3 .claude/tools/spec_markers.py diff <spec>
   ```

   The diff never advances the snapshot; fold, then snapshot again.
   A whole read-back measured about 15k a round on a 1,000-line spec.

   **Pass no `--store`** (a store passed to one of snapshot, diff,
   the check and `reset-rounds` must go to all four). The snapshot
   then sits beside the spec, untracked at the worktree root, which
   survives an overnight park; two resumes lost a scratchpad
   snapshot, one falling back to a 720-line whole read.
   **On a resume, the first read-back is the same `diff`**, never a
   whole read or a modified-time guess.

**One durable copy, replaced in place.** The design's Linear copy
— a spec file's, or the design itself when there is no file — is
**one** `# Design spec` section of the governing issue's body,
which each round replaces whole, zero echo:

```sh
python3 .claude/tools/linear_issue.py spec --id ENG-<n> --file <spec>
```

The first call appends the section; every later one replaces it, so
at agreement it *is* the agreed spec and nothing else is posted —
no comment, no second copy. **Never append a draft** to the body
(`append` is for notes): appended drafts plus an agreed-spec comment
left three copies on one issue and grew another body to 74k, each
paid again on every later read or echo.

**Stage 2, the tasks: run `ratify-staged`** — the filing ask with
the proposed edges, the filing into `Session pending`, the
checkbox review rounds, the one batch to Todo and the close gate.
A no to the filing ask returns to stage 1. (A survey's empty list
skips this stage; see "Work shapes".)

**A session that cannot reach the operator stops at In Review**,
its tasks not yet filed or still parked, the design written to the
governing issue's spec section first (`linear_issue.py spec`) so a
spec file is never the only copy.

**One read-back per round is the budget.** Re-reading the file
to check whether it changed is the failure mode: a spec is
consulted many times across a session, and each full read buys
it again. Grep it, or read the section you are amending.

**In stage 1, `AskUserQuestion` is reserved for calls that must
be answered before the spec can be drafted at all** — a fork where both
branches produce entirely different documents. Everything else
goes in the file as a marked open item, because **the operator
edits faster than they answer serialized questions**. That is
the whole reason this process exists, and **turns are the
cost**: four file rounds are far cheaper than forty questions.
The altitude is not such a call: it is round zero's marked item.

### Mark open items so they are greppable

Every open item carries an explicit marker, and **settled text
carries no marker at all**:

| Marker           | Means                              |
| ---------------- | ---------------------------------- |
| `NEEDS-CONFIRM`  | a decision to ratify or overrule   |
| `NEEDS-FEEDBACK` | input wanted, no decision proposed |

Each open item is **listed and inline, both**: an **index of
the open items at the top of the file**, pointing at the marked
sections, so the operator sees the whole ask before reading
anything, **and** the marker itself where the input is wanted.
Searching for `NEEDS-` then walks every one of them in order.
An entry's `§N` or `#anchor` must name the section the
marker's **own line** sits in (or one enclosing it): a real
reference binds, so one naming a sibling fails the check
even when the entry's text matches. An index names sections,
one entry per marker, never a bare item number:

```markdown
- §3 Rollout order — NEEDS-CONFIRM AUD first
- §5 Pricing — NEEDS-FEEDBACK which basis source?
```

On 2026-10-26 a second draft put its markers in the index only,
and the operator, jumping marker to marker in an editor, could
not find where input was wanted.

So **before announcing any draft** — in this tab or by message
— run the check, and fix what it names first:

```sh
python3 .claude/tools/spec_markers.py <spec-file>
```

**The no-marker-on-settled-text rule is the substantive half**:
a first read-back once tagged edited regions, and a marker
meaning "I changed this" hid the ones meaning "I need you here".

### Spec trees: outline first, break down when due

**Round zero.** A design's first round is an **outline, not a
spec**: its sections with one paragraph of intent each, a
proposed **altitude** (one item-level spec, or an overview plus
named child designs) and the open-items index with inline
markers, the altitude among them. It is a file at the worktree
root, about a page; announce its path and stop, with no question
dialog for the altitude. Item-level drafting starts only once
the altitude is answered; an unanswered altitude is asked again,
never assumed. An overview stays at decision level, its task
list mostly child designs. A survey and an audit are unchanged.

**Break-down.** The marker check reports lines, open items and
rounds against three runtime knobs (`DS_SPEC_MAX_*`). On
`BREAK-DOWN DUE`, the next announcement leads with a break-down
proposal, a `NEEDS-CONFIRM` item at the top of the spec: which
sections become child designs, and the one-paragraph decision
each leaves behind. The operator decides. On a yes, cut each to
its decision paragraph, make its full text a child design's
brief in the task list, snapshot, and restart the count
(`spec_markers.py reset-rounds <spec>`). On a no, record one
line in the spec (declined, the date, the counts) and propose
again only when a different knob trips. The limits bind every
level of the tree.

**Reading down.** A child design's bootstrap reads its direct
parent's `# Design spec` section (`linear_issue.py read --out`,
then heading, then slice, never the whole body), and no higher
ancestor unless a question turns on it.

**Writing up.** A child's spec ends with a `Changes to the parent` section
listing each change to the parent's spec, or saying there is none; a change to a
higher ancestor is listed the same way, naming it. Once the operator agrees the
child's spec, write those changes into that `# Design spec` section as anchored
edits (`linear_patch.py patch`), and add one dated line to an `Amendments` list
at its foot: which child, what changed, and the sibling designs or filed tasks
it touches, by number, bodies unread. Name the same numbers in the handoff. This
is the one exception to writing nothing on another issue: an ancestor's spec
section only, never its state, title or edges. While the parent is In Progress
its spec file is the live copy, so message the parent's session instead. A patch
failing on a changed anchor usually means another child got there first: re-read
the section and write again.

**Freeze.** Frozen is computed, never written, and Done is not
frozen: `spec_tree.py status ENG-<n>` prints frozen or open.

### The governing issue, and its three states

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

If no number governs the thread yet, **ask which issue governs**
rather than picking one: which issue a design hangs off is the
operator's call, and a self-created umbrella is board structure
the monopoly reserves. That is a legitimate pre-draft
`AskUserQuestion`.

### Lifecycle: nothing to close, nothing to clean

There is **no PR to close and no branch to delete**, so the
cleanup is trivial by construction. When `plan` dispatches the
work, it folds the ratified spec into the implementing issue's
body and deletes the file — **if there was a file at all**;
where the design landed as Linear tasks, which is the common
case, there is nothing to fold and that step is a no-op. Either
way the worktree can go whenever, since its contents are
expendable — but it goes **through the close tool**, on the
close ask's Done ("Close-out" → "The close ask"), so Done lands
before the removal (the branch is not `eng-###`, so name the
issue):

```sh
python3 .claude/tools/close_session.py --state Done --issue ENG-### \
  --leftovers-file <scratchpad>/leftovers.json
```

The session id defaults to `CLAUDE_SESSION_ID`, with no `printenv`
turn.

A spec file left at the worktree root does not block this close, the
In Review handoff or a park: the tool admits untracked root files on
the advisor tier once the issue says where the spec lives in Linear
(`docs/conventions/fleet-winddown.md` → "The stand-down act").

The ledger names every open thread the session did not land as a
task, each filed, handed or dropped first (`linear-automation.md` →
"Every leftover has a disposition before the close"); `[]` when the
filed tasks hold everything.

## Required artifacts

These belong in the **deliverable** — the Linear tasks, the
spec file, or the findings record — not narrated in the
conversation and left there. They are what make the session's
output actionable rather than a transcript. **A design** carries
all three below. **A survey** requires its **sources** and its
**not-found list**, and carries the three below only where it
recommends something. **An audit** carries what `audit-scope`
requires.

- **The gap between current and intended state** — stated
  plainly, in the system's own terms.
- **An explicit enumeration of failure paths** — how this
  goes wrong, not only how it goes right. A design conclusion
  without one is an opinion.
- **The rejected alternatives, with the reason each was
  rejected.** This is the half that decays fastest and is
  worth the most later: the next session to raise the same
  idea should find it already argued.

## Scope posture

State one, and commit to it, at the top of the conversation:
**hold**, **expand**, or **cut**. Default it from context —
what the operator asked for and the board's current direction
— and say which you took.

Naming the posture is the substantive part. An unstated
posture defaults to hold by inertia, which is how a design
conversation quietly becomes a status review.

(Per-issue scope challenge at *staging* time is a different
thing and belongs to `plan`, where the board is. This is the
posture for the conversation itself.)

## Close-out: hand off through two channels

Both, not either — they fail differently.

1. **Append to the Planning document**, under the one marked
   heading `Notes for the next planning session`. Never as a
   free-floating section: the document grows without bound
   between close-out rewrites, and post-close notes from
   sessions other than the scheduler are a named cause of that. Confining
   them to one heading is what lets the `plan` bootstrap
   consolidate in a single rewrite. Write it in one zero-echo call,
   `planning_doc.py append-under --file <note.md>` (that heading is
   its default), which resolves the heading by text and refuses an
   inline code span, an emphasis span open across a line break or a
   bare file name with its extension before it writes.

   This channel is **durable across session death**, which is
   why it is not optional.

1. **Message the live scheduler, if one is running** (`ListAgents`, then
   `SendMessage`), so integration does not wait for the next
   bootstrap.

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
write; the scheduler executes every board consequence.

**The close ask** is the last step, never a bare stop. Put it once
the work is gated: a design or a survey with tasks,
`ratify_staged.py gate` passes over every filed id; a survey with
an empty list, the findings comment is posted; an audit,
`audit-scope`'s close gate has passed. While stage 1 is open, a task
is still under `Session pending` or the operator could not be
reached, offer no Done: say why in one line and end at In Review.
Otherwise one `AskUserQuestion`, "Handoff complete: mark Done and
close the worktree?":

- **Mark Done and close** — nothing is left here: write the
  leftovers ledger and run the close tool ("Lifecycle") as the
  last tool call.
- **Park, leave In Review** — ask in one line what is left, append
  it as the issue body's last paragraph, the resume brief
  (`linear_issue.py append`), and end on
  `close_session.py --park --issue ENG-###`.

Done is first, labeled "(Recommended)", when everything is done; with something
left that still allows a close later (an open leftover, a follow-up awaiting the
operator), park is first and recommended, and the question names what is left.
Following the final review answer, it is a second ask licensing a different
thing.

**And if any part of the outcome belongs in the repo, the note
must say so as a task**, not as an instruction to a future
reader. This session cannot commit, so a repo-bound conclusion
nobody filed is one that will not happen.

**A fleet wind-down message mid-conversation** is a pause: write
the next step as a resume brief, then stand down by park
(`docs/conventions/fleet-winddown.md`); the session resumes by
number tomorrow.

## A note on the shared substrate

`plan` and this skill share most machinery — the model tier,
the document conventions, the write-mangle rules, context
economy — and differ in the **briefing** (the duty list and
what each may write) and the **launch directory** (`plan` the
base repo, this a temporary worktree). Verbatim overlap lives
in `make render-skills` regions; the launchers are one helper
(`_ds_session`), differing in session name, initial prompt and
worktree tag.
