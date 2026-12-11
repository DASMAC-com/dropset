---
name: schedule
description: Run a scheduler session — board work, the complement to a worktree implementation session, in the base repo and never a worktree. Warm-boots from the state of play the curator's start-of-day bootstrap writes to the "Planning" Linear document (`linear.planning_doc_id`) — no board read — and holds the fleet resume and first wave for the operator's start trigger in its one ask. Then reads the board and dispatches: Todo dispatched as standing authorization once the day is started (Urgent Claude: rows oldest first), file collisions reconciled by reading, and every edge, priority or body change it wants sent to the curator, the board's one writer, by message, save its own overlap edge; only one filing (a live-day chore, defect or operator item). Writes its checkpoint notes to the Planning document as it goes; at close-out it winds the fleet down and hands the curator the close-out rewrite.
user-invocable: true
model: fable
---

<!-- cspell:word startable -->

# `schedule`

**Deferred tools, loaded in one `ToolSearch` `select:` at entry:**
`SendMessage`.

Implementation sessions run one deterministic spec to completion
in a worktree (`/init-pr` → build → `/review-pr`). Scheduler
sessions are their complement: they stage that work, keep the
board coherent, and carry direction across days. This skill is
their method. Measured incidents and retired designs behind the
rules are in [`history.md`](history.md).

## The Planning document is the living state

The session's memory between days is the Linear document
"Planning", whose id is the dev config's `linear.planning_doc_id`.
`planning_doc.py` reads it itself (`docs/conventions/linear-automation.md`);
if it is unset, the tool's first call refuses, naming the key: say so and
stop — never search Linear for it by title, or decisions land in the
wrong place.

**The document is ephemeral state only.** Every standing
instruction is committed in the skill or convention doc it
governs. Work items live in issues. The document is **not** an
append log, and it is the **curator's**: its bootstrap and
close-out rewrites each produce exactly these headings, in this
order, and nothing else:

1. **Current direction and checkpoints** — the phase, the live
   tracks, and the next bootstrap's first moves.
1. **Fleet state and chains** — in flight, in review, queued,
   held with reasons, and the parked counts.
1. **Collision clusters** — the curator's first cut; this
   session's revisions go in its notes (step 1).
1. **Session-metrics state** (step 7).
1. **In-session notes** — this session's checkpoint notes, its one document
   write (step 6), beside the curator's dated notes whose task has not merged;
   after a close-out, only those notes.
1. **Notes for the next planning session** — the only heading
   other sessions write under. The upkeep tool's machine-written
   report is its level-2 subsection, carried verbatim.

Above them, a header of one line — which also states the
ownership: the curator's bootstrap and close-out rewrites and
dated notes, and the scheduler's checkpoint notes under
`In-session notes` — plus
the `Bootstrap stamp`.

**A new ruling or finding is messaged to the curator that day**
(`linear-curator.md` → "Where a ruling or finding goes").

## Where it runs

The **base repo**, never a worktree. Start or resume with a bare
`schedule` — idempotent; it creates or resumes today's
`schedule-<day-of-month>` on the advisor tier's model, with `/schedule`
as a new session's prompt, on Bedrock; `schedule anthropic` is the
Claude subscription override, and a reopen keeps its recorded substrate.
**Read-only toward the repo**: Linear state only, bar a base
fast-forward, runtime-config edits on the operator's word and memory
notes. Verbs:
`docs/conventions/session-helpers.md` → "The verb table".

Flag a message turn that needs the operator, and lead a typed turn with
the message count: `docs/conventions/iterm-integration.md` → "Quiet
message turns".

**Never relay another session's wait**: a session that needs the
operator colors its own tab. Your checkpoints list no other session's
pending ask, no issue awaiting the operator's Done, no attended chore
"yours to run"; only your own asks, and a hold only the operator can
lift that blocks a dispatch you are about to make.

<!-- render:begin task-scratch -->

**Working files go in `<scratch>`, which a tool hands out** — never
choose a path yourself. `python3 .claude/tools/scratch_path.py dir`
prints it, creating it: a worktree's `.claude/scratch/`, or in the
base checkout `.claude/scratch/<session>/`, keyed by
`$CLAUDE_SESSION_ID`, so two base sessions never share a file and a
reopened one gets its own back. Every `<scratch>/…` path below means
that directory: a spilled body, an ops, pairs or commit-message file,
a body directory, a sub-agent brief, a helper script. It is
git-ignored and survives an overnight resume. Never write a working
file to a temp root, the client's scratchpad, the top level of the
checkout's `.claude/` or a fixed shared name. A worktree's scratch
goes with the worktree; a base session's is due for the purge 7 days
after its last write (the upkeep purge's `scratch` bucket, removed at
the analyst's purge ask).

<!-- render:end task-scratch -->

<!-- render:begin board-tool-shapes -->

**Board-tool call shapes** — copy whole, never probe `--help`:

```sh
python3 .claude/tools/board_batch.py state --id ENG-<n> --state '<State>'
python3 .claude/tools/board_batch.py list --state Todo --compact
python3 .claude/tools/board_batch.py edges --pairs <scratch>/pairs.json
python3 .claude/tools/board_batch.py edges --blocker ENG-<a>[,…] \
  --blocked ENG-<b>[,…] [--remove]
python3 .claude/tools/board_batch.py inherit --from ENG-<n> \
  [--parent-children] [--strike-child ENG-<c>] [--strike-target ENG-<t>] \
  [--strike-pair ENG-<a> ENG-<b>] [--no-parent-edges]
python3 .claude/tools/linear_issue.py read ENG-<n> --out <scratch>/<n>.md
python3 .claude/tools/linear_issue.py comments ENG-<n> \
  --out <scratch>/<n>-comments.md [--grep '<re>']
python3 .claude/tools/linear_issue.py append --id ENG-<n> \
  --file <scratch>/<file>
python3 .claude/tools/linear_issue.py create --body-dir <scratch>/<dir> \
  --state Backlog [--milestone 'Session pending'] \
  [--parent ENG-<n>] [--claude-urgent]
python3 .claude/tools/linear_patch.py patch --ops <scratch>/ops.json ENG-<n>
python3 .claude/tools/session_dispatch.py [--wait <min>] \
  [--kickoff <n>=<scratch>/<file>] [--notes <scratch>/notes.md] issue <n>
```

`--compact` lists id, priority and title, no blocked-by lists: the
read for building an edge file. `--pairs`: a JSON list of
`{"blocker": "ENG-<a>", "blocked": …}`.
Comma-listed or repeated, `--blocker` / `--blocked` place their
product, existing edges skipped. `inherit --dry-run`
previews; `--parent-children` places the set, every
strike flag repeatable. A `--body-dir` file is a
`title:` line, optional `state:` /
`milestone:` / `priority:` / `verb:` / `substrate:` / `parent:`
lines, a blank line, the body; a priority is 0–4 or a name
(`urgent`, `high`, `medium`, `low`, `none`). `comments` spills the
whole thread and prints a count line, plus the matching paragraphs
under `--grep`. `--kickoff` boots that `issue <n>` with the file's
text, one flag per issue. Every write takes `--dry-run`; every flag
precedes a dispatched verb.

<!-- render:end board-tool-shapes -->

## Cycling

The hub's prefix only grows, so the session **cycles**:
checkpoint, exit, and the `schedule` helper relaunches it in the same tab
under a fresh id and the same name. Compaction is a manual
operator lever, never this mechanism: an automatic one is a defect.

- **The operator types `cycle`** → the hold, then the procedure,
  no ask.

- **The trigger is a hook, not an idle point.** `.claude/hooks/cycle_due.py`
  runs the busy-path check (`plan_cycle.nudge`) after every tool call and
  arriving message, and withholds every ask while due until the hold is
  recorded; its `cycle due` line comes once per crossing, and whatever is
  mid-flight, the hold and the ask come next. `due` fires on dollars (250k at
  the advisor read rate; tokens if unpriced). Unwired (`make hook-wiring`;
  wiring in `docs/conventions/cycle-due-hook.md`), run `plan_cycle.py check`
  by hand before every ask, filing and dispatch.

- **The hold, then the ask.** Message each live sender the hold line the
  `cycle due` line quotes, and `plan_cycle.py hold NAME...` (bare when none is
  live). Senders: here the curator and every live worker; for `curate` the
  scheduler, the analyst and any session that handed it a filing today. Then ask
  once: cycle now? — yes recommended. On no, `plan_cycle.py snooze`, then the
  release.

- **The procedure.** Step 6's checkpoint, every buffered decision
  and open proposal landed under `In-session notes` and verified;
  then `plan_cycle.py cycle`, which leaves the marker and ends
  the client.

- **The release.** `plan_cycle.py release`, then send each name it
  prints "Ready: re-send what you held." The hook prompts it on the
  relaunch's first start while any sender is held.

- **An automatic compaction is a defect.** The hook flags it at the
  compacted start: tell the operator in that turn, then cycle
  (`check` reads the shrunken prefix, so it cannot show the miss).

- **Every bootstrap is warm.** The curator's start-of-day
  bootstrap writes the `Bootstrap stamp: <YYYY-MM-DD>` line with
  the state of play, so a first launch and a cycle relaunch boot
  alike: step 1. A relaunch asks the start trigger alone, and only
  when `In-session notes` carries no `Fleet start:` line for today
  or `ListAgents` shows no worker session (`task`, `chore`,
  `architect`) live (a machine restart; step 5).

## Steps

**1. Warm-boot from the state of play.** The start-of-day bootstrap — the
landing check, the board read, Next and the holds, the parked counts, the first
cut of the collision clusters and the state-of-play write — is the **curator's**
(`curate` → "Bootstrap: the state of play"), so this session reads the result
and keeps the live day. Read the Planning document with
`python3 .claude/tools/planning_doc.py --out <scratch>/planning.md`, which
spills it and prints only the heading map, and slice the dump with
`read_result.py <scratch>/planning.md --section <re>` (**never a whole
`Read`**), and never `In-session notes` but on a relaunch (its predecessor's
checkpoint). **The document is read once**; a later check is a `--section` read,
never the whole body twice.

**No `Bootstrap stamp` of today** means the curator's write has not
landed. Run `ListAgents`: with a live `curate-<day>`, say
`waiting on curate-<day>'s state of play` and end the turn; its
`state of play written` resumes this session, which spills the
document again — the one licensed second read, since the first
held yesterday's. With no curator live, reopen it (below) and
wait the same way: its `state of play written` reaches a live
`schedule-<day>`. **The start trigger waits for the write**;
nothing is dispatched before it.

**The curator is live whenever this session is.** Check `ListAgents` for
`curate-<day>` at the start trigger and before any proposal (step 2); when it is
absent, reopen it through the dispatcher (`session_dispatch.py curate`, the
pre-launch's own act) and say so. A proposal waits for the reopened session,
never becomes this session's write — save the pinch
(`docs/conventions/linear-curator.md` → "The scheduler's proposals"), each
recorded under `In-session notes` in the same turn.

**No board read, no PR read, no parked counts** at boot: each
is in the curator's write — the fleet state, the counts, the
clusters, the holds pending the operator's tick in the curator's tab. Then:

- **Recite no operator list.** An operator action is asked for
  **when it binds**, in the tab that needs it, through
  `AskUserQuestion` — the scheduler for a Done that releases an
  edge or a login the gate needs (during a bootstrap, joining
  step 8's ask), a worker for a ratification, the curator for a
  kill. One that cannot be done in the moment is filed at Urgent
  (step 4) and the curator surfaces it once: `[Operator]`, held
  in Todo until the operator's Done, or a chore when a session can
  do the surrounding work, run to In Review. There is no third
  path.
- **Release chains** the state of play names as landed; confirm
  a link's state with `linear_issue.py state ENG-<a> …`, one line
  each, never its body.

**Say the fold line.** The lever fold runs in the analyst's own
tab (`analyze`), never here:

```sh
python3 .claude/tools/upkeep.py fold-today
```

Say its line verbatim — `fold ran at HH:MM, N batches` or
`no fold today`; `no fold today` with a live `analyze-<day>` means
not yet stamped, likely still folding: say that, not "no fold".
The new batches reach the inbox, where the curator reviews them.

**The boot runs to its one ask.** Then stop at step 8's
consolidated ask. **`fleet resume` and every dispatch wait for that
ask's start trigger**. A duty needing
the operator's word joins that ask. A question open in the
curator's tab never holds the trigger or a dispatch.

**Which tier an issue sits in is the whole scoping signal:**

- **Backlog is the review inbox** — specs awaiting the
  operator's review. Priority there is review order.
- **Todo is the approved queue** — the operator's move to Todo is
  standing authorization to dispatch (step 5); priority there is
  advisory. Planning never moves an issue to Todo.
- **A project milestone means parked** — Backlog plus a parking
  milestone, not this phase. Out of scope unless the operator
  names it.

Pull a body or a listing only when a decision turns on it; the
board read itself is the curator's.

**The fold protocol**, which every reviser reuses: fold the
comment into the body, reply saying how it was addressed, then
resolve the thread (`linear_gate.py resolve <comment-id>`).
Resolved means addressed-and-how, never approval. Never fold an
In Progress spec; a fold into an approved (Todo) body moves it
back to Backlog, priority and edges unchanged. Folds are the
curator's; the protocol is stated here for every reviser that
cites it.

**Bound the Planning document.** It grows between rewrites: other
sessions append, and an abrupt close skips the close-out. So:

- **Both rewrites are the curator's**, and sweep foreign and
  unconsolidated notes, which the document's header line states.
- **This session's incremental notes** live under one
  `In-session notes` heading, so a rewrite sweeps one section.
- **Sessions other than the scheduler and the curator append only
  under** `Notes for the next planning session` —
  stated wherever those sessions are told to write here.

**Reconcile file collisions as you dispatch — by reading.** The
curator's bootstrap records a **first cut** of the collision
clusters, as prose per shared area
(`docs/conventions/linear-filing.md` → "Overlap is a cluster,
never an ordering"). **Revise the cut** from the prose you hold as
each wave is chosen; the revision lands in the next checkpoint's
notes. Step 2 uses the clusters for merge proposals, step 5 for
file-disjoint waves.

**2. Keep the Queue honest.** The Queue — the unblocked Todo,
which the operator calls **"Next"** — is the safe-to-start set:
an implementation session pulls from it and runs to completion
without re-planning, so every member must be startable *now*,
with no refactor-later burden a later issue will undo.

- An issue is in Next **iff** it is in Todo with no live
  blocking edge. "Put it in Next" means resolving or re-scoping
  what blocks it — **never** silently dropping a real dependency.
- **Edges, priorities and bodies are the curator's**: this
  session reads them and writes none, save the pinch and the
  overlap edge (below). A wave
  dispatches on the priorities as they stand at that moment. To
  change one, message the curator the issue, the level and the
  reason; it applies or declines with a reason, and a decline you
  still dispute is one question to the operator in the curator's
  tab. A word of direction the operator gives here ("this before
  that") is messaged to the curator in that turn, and dispatched
  on once it answers that the word does not conflict with the
  board; an ordinary wave waits on no one.
- **Read the scheduling smells the state of play records** — an
  edge whose blocker is already closed, an unblocked Urgent issue
  sitting behind one — and propose each fix the curator has not
  already put to its first ask (step
  3), or record why it stands.
- **A hold is an edge or it does not exist.** A row
  that should not dispatch (an in-flight surface, a sequencing
  reason, a smell) is messaged to the curator in that turn as an
  edge proposal, the pair and the reason, and is **not dispatched**
  until the curator's tick places it or its refusal comes back; the
  open proposal goes in the next checkpoint's notes. A completed
  blocker stops blocking on its own; removing a hold on a
  re-sequence is proposed the same way.
- **The overlap edge is the one you place** (operator, 2026-12-07): when
  launching an unblocked Urgent `Claude:` row would force a rebase on a live
  session, place the edge yourself, no tick, from that session's issue onto the
  row (`board_batch.py edges --blocker ENG-<live> --blocked ENG-<n>`), record it
  in the next checkpoint's notes and tell the curator in your next message.
  Remove none by hand. Every other row's hold stays a proposal.
- **A hold message to a reviewed, green PR says park.** Tell the
  worker to append its resume brief and end the session with
  `close_session.py --park` (`review-pr` step 20), not to wait
  resident; dispatch the resume
  once the PR it waits on lands, as a fresh session.

An issue that isn't startable gets reordered behind what it
depends on, re-scoped, or split so its first actionable unit is
its own task. "Startable if you also do X first" is a scheduling
bug.

**Propose merge groups aggressively** to the curator, to minimize
open PRs: Backlog clusters that would land as one PR (same subsystem,
crate, language-domain) fold via `/merge-tasks`, step 1's collision
clusters the raw material. The
**coherence floor** binds: never across apps, languages or deploy
units.

**3. Propose blocking edges; place only the overlap edge.** Edges
mean **semantic rollout ordering** or **a dispatch hold** (step 2),
human-ticked and curator-placed, the overlap edge excepted
(`docs/conventions/linear-filing.md` → "Blocking relations"). A
proposal is one `SendMessage` to the
curator in the turn that finds it — the pair and the reason —
riding the curator's next ask; this session's own ask carries no
edge question. Not edges: **file overlap** on its own (a
collision cluster — it costs a rebase, not an ordering);
**coupling that belongs in one PR** (a merge proposal); **a
suspicion** (an unsure edge costs more than a missing one).

**4. File the one filing to house convention.** This session
files exactly one kind of issue — a chore, defect or `[Operator]`
item met in the live day, in Backlog with no milestone or edge, its
number sent to the curator; a fold, re-scope or split of an issue on
the board is the curator's. Read [`filing.md`](filing.md) first:
dedup, size, scope posture, house fields.

**5. Coordinate with in-flight sessions.** When a decision
invalidates an implementation session's ground truth — a
re-scope, a changed sequencing, a retired approach — **message
it** (find it with `ListAgents`) rather than letting review
discover it. Message freely: it is cheap, and it prevents
duplicated work. The message is the amendment, within its
ratified body; when the change must persist on the
body, hand it to the curator to file or fold, as with a
ratified spec file to copy into an implementing issue. Context for a
session not yet launched goes in its kick-off file, never on its
frozen Todo body.

**A mid-flight split is the curator's** (`linear-curator-procedures.md`
→ "The curator's branch procedures"); the worker copies this session.
**Hold the dependents** until the curator's message says the re-point
to the chain's tail landed, since the board briefly shows them free.

**Dispatching is the other half; Todo is its standing authorization, once the
day is started.** The start is the operator's: `fleet resume` and the first wave
wait for step 8's start trigger, then `fleet resume` runs first and the wave
after it. On "start now and dispatch at will" the day runs with no per-wave ask;
on "this wave only" each later wave is one ask; on "not yet" nothing is
dispatched and the curator runs regardless, until the operator's word in this
tab starts the day. **Record the answer** as one
`Fleet start: <YYYY-MM-DD>, at will` (or `, per wave`) line, the first under
`In-session notes`, so a cycled session knows the day is started and in which
mode. A curator tick moving an issue to Todo before the trigger is dispatchable
at the trigger like any Todo. A warm bootstrap finding today's line, with the
fleet live, asks no trigger; one finding no line, or no worker session live (a
machine restart mid-day), asks it again. The gate is two checks: state Todo
(`linear_gate.py approvals ENG-<n>…`, exit 1 if any is not; In Progress or In
Review is a resume) and unblocked (Next, no pending hold: step 2). An open
thread on a Todo issue is no refusal — only the operator makes that move
(2026-10-21); the probe's count feeds a later fold. Dispatch unblocked Todo as
the dispatcher's reading admits, in file-disjoint sets judged here on the
collision clusters, overlap paid as a rebase, with no per-dispatch ask. **The
order**: a task the operator names to go first goes first; then the unblocked
Urgent `Claude:` rows, oldest first, in the order `board_batch.py view` lists
them, each launched into a free slot ahead of any non-Claude row (an overlap
that would force a live rebase becomes step 2's overlap edge); then the rest. A
non-Claude launch while such a row waits names its limit in the next checkpoint
note (the architect cap, an attended chore, a proposal awaiting its tick).
Moving an issue back to Backlog is the operator's "not now".

```sh
python3 .claude/tools/session_dispatch.py issue 1234
```

It opens a **tab in this session's own window** (operator ruling,
2026-09-10) and types the verb. Several verbs go in one call,
separated by a bare `+`:

```sh
python3 .claude/tools/session_dispatch.py issue 1234 + schedule
```

It admits one verb per fresh reading, under a machine-wide lock and
a reservation ledger shared with `fleet go`. It prints each
`verb -> tty` line as the tab opens, a `held` line per verb the
machine refused (a hold on the total also names the **finished**
sessions: idle tab, issue In Review or Done; a hold on the architects'
cap, `architects (N of C)`, names the finished architects), then a
roll-call of open sessions — the confirmation to relay. **Only one dispatch call
is in flight at a time**: the tool refuses a second `--wait` form
while one is open, and only serializes a plain dispatch, so the
rule is yours to keep. **Never retry a held verb by hand**: re-dispatch the
held verbs once in the wait form, with `run_in_background: true`.
It places them as slots open and exits once they are placed or the
minutes run out:

```sh
python3 .claude/tools/session_dispatch.py --wait 30 issue 1234
```

**Dispatch the number, never a role** (`linear-automation.md` → "The
issue token"): `issue 1234` on a `[Chore/Bedrock]` title launches a
chore on Bedrock, the role and substrate read from the token. The
dispatcher reads that token before it admits (a task builds, an
architect is free, a chore is as its body says), and **refuses the
batch** on a title with no token, an `[Operator]` mark (leading or
after a launch token), or one Linear cannot read — a reopen of a
recorded session excepted, which reads no title. A bare title is
the curator's to retoken, never this session's; a filing's token is
in [`filing.md`](filing.md).

- **Best effort.** If iTerm's Python API or Automation access is
  off, the tool fails loudly and prints the verbs — relay them
  rather than retrying. `--dry-run` shows them.
- **A batch is all-or-nothing on validation** — fix the typo and
  re-run the whole call.
- **A kick-off travels with the launch**: write it to a file and
  pass `--kickoff <n>=<file>` on the dispatch, not a `SendMessage`
  after it — a just-launched session is unreachable for minutes, so
  the message bounces and is re-sent whole. A session that already
  exists gets it as its next message. Pass a held verb's kick-off
  again with its re-dispatch; message only one the dispatcher reports
  `not written`.
- **A kick-off file holds only its issue's lines.** Every fresh task launch (a
  reopen skips the standing lines) boots with the standing lines in
  `.claude/shared/kickoff-standing.md` after them, then the day's notices: keep
  those (a sibling merged, a settings change) in one scratch file passed as
  `--notes <file>` on every dispatch, and edit that one file when a sibling
  merges, never each kick-off. A line that stands for good goes in the shared
  file.
- **A line for N sessions is one turn** — a fleet-wide notice, a
  relay to the affected few ("merged, rebase") or a correction to
  either. Compose the text once, name the recipients from one
  `ListAgents` read, and send all N `SendMessage` calls in the
  same turn — never one recipient per turn. The wind-down's
  per-session lines go the same way, each verbatim from the
  `fleet down` listing. The turn count is the cost; there is no
  broadcast tool, and typing into tabs is ruled out (it lands as
  operator input and can clobber a half-typed prompt).
- **An `architect` kick-off is this fixed text, never a
  paraphrase:** "Two stages: agree the spec and file nothing,
  then run `ratify-staged`; open your handoff with the task list
  and where it stands." Never call either stage optional. A
  handoff lacking that line is unratified. The dispatch gate is
  unchanged (state Todo plus unblocked); an architect's Todo
  moves are its `ratify-staged` batch.

**6. Write back — checkpoint notes under `In-session notes`,
this session's one document write.** Scheduler sessions are often
closed abruptly, and an unwritten decision is lost; the curator
writes the close-out from these notes, so a decision
left out of a checkpoint never reaches it. A session that decides without
writing back has dropped its main deliverable — the board shows
*what*, only the document carries *why*. But write at
**checkpoints**, not once per incoming peer message: a dispatch
wave, a proposal sent or answered, and the close-out. Buffer the
decisions in between and land them in one append at the next
checkpoint, as terse lines rather than prose paragraphs the
curator's rewrite will delete ([`history.md`](history.md)). A
decision another seat must see **at once** (a curator ruling
it depends on, a hold that stops a dispatch) is still written
immediately.

**A checkpoint is
`planning_doc.py append-under --heading 'In-session notes' --file <note>`**:
no anchor, no ops file; a note with a code span, a bold or italic
span wrapped across a line, or a bare `name.ext` (give its
directory) is refused unwritten. Any other in-session write is
`planning_doc.py patch --ops <path>` (`linear_patch.py`'s ops), never
the MCP `save_document` `patch`. Both read the write back and
print a hash, not the body; never re-read the document to
confirm — `patch --verify <hash>` answers that, and a `MISMATCH`
means another writer landed since.

**The close-out is its own branch: read [`closeout.md`](closeout.md) before you
offer it** (wrap-up signaled, or a lull after significant decisions — offer it
unasked). It holds the gate, the fleet wind-down, the last checkpoint with the
day report's figures, the every-PR notification sweep and the "closed out,
notes written" message that hands the curator the rewrite.

**7. Run `/session-metrics` at close-out**, the shared tail,
before the last checkpoint — its id and cost line are in
[`closeout.md`](closeout.md).

**A planning-derived lever must be quality-preserving**: a cheaper
fetch or a removed re-read qualifies; a model downgrade, a skipped
bootstrap read or a thinner decision context never does.

**8. Ask once: the start trigger.** The counts are the curator's, said in its
tab and read here from the state of play — never re-listed. **The consolidated
ask is the start trigger alone** (skipped only when step 5's `Fleet start:` line
for today is present and the fleet is live): "ready to resume the fleet (N
sessions) and dispatch the first wave (the file-disjoint set, named)?", answered
**"Start now and dispatch at will today (Recommended)"**, **"Start now, this
wave only; ask before later waves"** or **"Not yet"**, the question naming the
count of Todo `[Operator]` items the state of play records, which the curator
carries one per batch until Done (step 5 runs each answer). The holds' edges are
the curator's first ask, never this one. A cancel or Done the operator directs
first-hand here is this session's write ([`filing.md`](filing.md)).

**`Session pending` is never promoted here**: a count is an advisor
session that died mid-review — offer to resume it.

## Notes

- **No source edits.** This skill writes to Linear and the
  Planning document; it authors no diff and commits nothing.
- **It is not a one-shot** — a scheduler session spans hours or
  days.
- **The curator writes the board; this session reads it.** The
  curator messages each batch's Todo moves, edges
  placed or declined, Todo priority writes and hand-overs filed;
  re-plan around each, and around a rebase ruling that changes an
  in-flight issue's scope, like any re-scope (step 5).
- **One node staging turn is out at a time.** A session asks by
  message naming its PR; give the turn when none is out, record the
  holder (session and PR) in the checkpoint notes, and give the next
  on the holder's turn-over message or once `staging` is back on main.
  It never force-releases or approves a prod run
  (`docs/conventions/node-staging.md` → "Taking a turn").
- **A release turn starts the soft hold.** From giving a release PR
  its turn until it merges or is given up, enqueue and let through no
  PR that changes the node's inputs; a session with one ready waits
  for your word. An exception is yours or the curator's, knowing the
  release stages again; record the hold in the checkpoint notes
  (`docs/conventions/node-staging.md` → "The soft hold"). The release
  keeps its turn that whole time: `staging` back on main does not end
  it, since a wall failure in the queue stages again.
