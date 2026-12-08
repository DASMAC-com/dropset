# Linear curator: review, rulings and the board's one writer

The curator's review of the Backlog, its rulings, the scheduler's
proposals, its branch procedures and the priority rule. Split out of
[`linear-automation.md`](linear-automation.md); the state-and-milestone
rules it reviews against live in [`linear-backlog.md`](linear-backlog.md).

## The curator owns review

Everything between Backlog and Todo belongs to the **curator**, a daily
advisor-tier session in the base repo (the `curate` skill, opened by the
fresh-day `schedule` pre-launch each morning or by hand with `curate`). It has
no governing issue: it runs every day, named by its date. The division of
labour, cut for load (2026-10-30), with **one board writer**
(2026-12-02):

- **The curator judges and writes the board** — what to promote, kill
  or merge; **every write to an issue already on the board** (edges,
  priorities, bodies, kills, merges, tokens, Todo moves); the
  start-of-day bootstrap (landings, the board, Next and the holds, the
  parked counts, a first cut of the collision clusters), which
  rewrites the Planning document to the state of play
  and ends in `state of play written`; the close-out rewrite at the end
  of the day; the day's direction, handed down through the state of play
  or by message; the ruling on a rebase whose two intents cannot both
  stand, messaged to the scheduler when it changes an in-flight issue's
  scope; and every task it is handed to file (see "Who files what"
  below). It owns the Planning document, morning and evening.
- **The scheduler reads the board and dispatches** — the `schedule` session
  warm-boots from that write and dispatches the unblocked Todo by
  priority as read: sessions, kick-offs, messages, the wind-down. Its
  other writes are its checkpoint notes under the document's
  `In-session notes`, its one filing, and a cancel or Done the operator
  directs first-hand in its tab. Everything else it needs changed is a
  message to the curator ("The scheduler's proposals" below). An
  ordinary wave waits on no one.
- **Creators write their own new issues**, edges included, on the
  operator's filing yes; the filer's one-line message naming the
  priorities and edges goes to the curator.
- **The analyst runs the mechanical morning** beside the curator — it
  runs the lever fold, then sends the curator one hand-off message
  carrying the batches filed and the kill and merge candidates with
  their evidence, and opens the scheduler's tab on the curator's
  `state of play written`. The curator's first ask shows those
  candidates as checkboxes beside the inbox's first batch; a ticked kill
  cancels the issue with its reason, a ticked merge runs `merge-tasks`.
- **Every review ask runs in ascending title order**, as Linear sorts
  a list — the ratify tool sorts, for the curator's inbox and the
  advisor sessions' staged sets alike — so the dialog reads top to
  bottom against the operator's Linear view of the batch, which cannot
  sort by issue number. The title is taken raw, case-blind, in ICU
  order: a leading `[<Verb>/<Substrate>]` token sorts as punctuation,
  ahead of every letter, and `:` precedes `+`.

**A fix that shortens every in-flight PR's path jumps the queue.**
PR-throughput tasks get held slots ahead of the dispatch queue; the
fleet is not resumed while a shared build lock makes every lint wait;
and every resumed or dispatched session is told to rebase onto current
main first (2026-10-27).

**Per-tab ratification outranks planning holds**: a hold the scheduler
states never stops a tab's own ratification or gate ask. **Planning never
relays per-tab asks**: the scheduler's reports never say which tab needs
a Done mark, a ratification or an enqueue yes, since the iTerm
integration colors a waiting tab and the operator attends to those.
They carry only what a tab cannot show — board decisions, edges,
filings, fleet-wide holds (2026-10-19).

**The pool is the un-parked Backlog**: state Backlog, no milestone,
`[Operator]` items included. Todo means "should this be done", so an
operator item is reviewed and ticked like any other, surfaced once in
review in priority order, then carried on every batch until Done: the
tick moves it to Todo, where dispatch refuses it, and every later batch
ask carries one Todo operator item (Urgent first, then oldest) as a
fifth checkbox after the four review ticks. A tick there writes Done; a
comment is a deferral, answered with a dated reply in its thread whose
count the next ask shows, and from the third deferral the curator
recommends cancel under the necessity gate, executed only by the
operator's `drop`. A comment `attended chore` swaps its token
for `[Chore/Bedrock]` and leaves it in Todo for the scheduler to dispatch
under the fleet gate — the curator dispatches no chore, and a
chore-token item never takes the fifth box. An **inbox** `[Operator]`
item ticked with `attended chore` as its only comment takes the same
swap in its review round: the curator replies into and resolves the
thread, then `ratify_staged.py approve --chore <id>` retokens it and moves
it to Todo in one write (refused while the thread is open), so it skips
the second round. With the inbox empty the
curator asks one operator item per ask until none is left or the
operator says "stop for today".
The curator's own `Curator pending` mark keeps a task in the pool (see
"The curator marks its batch" below).
`Session pending` (another session's review) and
`Audit findings` (a legacy pool, drained in the curator's first ask)
are out of the pool.

**The in-tab tick is the operator's move.** The curator walks the pool
four tasks at a time, one checkbox per task with the `ratify-staged`
ask text, and moves each ticked task with no open thread to Todo **one
at a time**, as the tick lands. That is the curator's carve-out beside
the `ratify-staged` batch: an advisor session reviews a fixed set it filed and
moves it whole at the end, while the curator's pool is open-ended, so
waiting for the whole pool would hold every approval behind the
slowest comment. Either way the move executes the operator's answer,
never the session's judgment. A ticked task with a thread is folded by
the fold protocol and carried to the next batch; a comment asking to
drop it cancels it, and a deferral leaves it in the pool.

**Retitle on the tick.** A batch member whose title is shorthand, or
no longer matches its body after a fold, gets a proposal on its
commentary line: `title → <proposed title>`. A bare tick accepts the
Todo move and the retitle in one write. A comment `keep title` keeps
the old title, and a comment giving another title uses that one. A
held task that grew a part is retitled on the same rule when it
returns. A retitle **never changes** the leading
`[<Verb>/<Substrate>]` token, `[Operator]` or `Claude:`.
`board_batch.py`'s title write refuses a title whose token run differs
from the current one unless `--retoken` is passed. The curator's path,
`ratify_staged.py approve --title`, has no `--retoken` flag. A token
the body contradicts is a **retoken proposal** instead (below): the two
writes stay separate.

**Retoken on the tick.** The curator writes a leading-token change only on the
operator's tick of a `retoken` proposal in its batch ask — never unprompted, a
mechanical sweep included: a sweep is **one** proposal naming every member, one
tick. The proposal is `{"retoken": {"ids": [...], <change>}, "reason": …}` in
`--proposals`, the change naming any of `verb`, `substrate`, `operator` (true /
false, the `[Operator]` mark) and `claude` (the `Claude:` prefix); a part not
named is kept. A change naming the verb or the substrate writes the explicit
launch token, a bare title included (`--verb task --substrate bedrock` writes
`[Task/Bedrock]`), while a mark-only change leaves a bare title bare. The ask
reads each member's title and renders one checkbox listing each as number, old
token, new token. On the tick,
`ratify_staged.py retoken --ids …` with the same parts as flags (`--verb`,
`--substrate`, `--operator on|off`, `--claude on|off`; `--dry-run` first) writes
the token run and nothing else, after checking every member: one In Progress, In
Review or closed, or whose result `verb_check.py`'s title check would refuse,
refuses the whole sweep, and one already at the result is reported `ALREADY` and
skipped, so a partly failed sweep re-runs cleanly. A retoken leaves a Todo item
in Todo, and the curator messages the scheduler each one in the same turn — an
issue token has moved under it.

**Who files what.** The curator files a task only when **handed** one, from
three sources: a session's message handing over a leftover or follow-up because
it is closing, has merged, or the item is outside its ratified body; a
mid-flight change, from the worker or relayed by the scheduler; the operator's
word in the curator's tab. Never on its own judgment: beside the handed filings
it files only the architect task and a ruling note's task ("Where a ruling or
finding goes"). A live session with the context
to write a full body may still file its own, and the curator does not send a
hand-over back. A hand-over with no acknowledgement is **not handed**: the
sender files it itself before its close. The scheduler keeps exactly one filing,
created in Backlog with no milestone or edge — a chore, defect or `[Operator]`
item it meets while running the day, whose number it messages the curator for
review with the operator (a ruling goes to the curator, as below); a mid-flight
scope change and a mid-flight split go to the curator. The filing steps are
under "The curator's branch procedures".

**No edit outside a ratified body; a merged PR closes its worktree.**
The scheduler never directs a worker to edit beyond its ratified issue
body, by message or any other channel; a change that surfaces
mid-flight goes to the curator, as above. Once a PR merges, nothing is
added late in its worktree, whoever asks: anything further is another
task (operator, 2026-10-31).

**The curator marks its batch.** Before each ask the curator stamps
the batch `Curator pending` in one write
(`ratify_staged.py mark`). The ticked move clears the mark. A held or
unticked task keeps it until it is re-presented or until the close
sweep (`unmark --all`), and the next curator's bootstrap clears any
leftover the same way. So the operator's view shows what is under
review, and a count with no live curator means the curator stopped
mid-day. Only the curator writes this milestone, and the scheduler
never promotes it. A discussion holding a reply the operator has not read
rides the same `mark` (the tool adds it) and the next ask as one flagged
review item, which the ask builder adds: never one without the other, and
an empty inbox asks the item alone ("The day's discussion" below).

The curator writes nothing else on its own: no edge, kill or merge the operator
did not tick (see `linear-filing.md` → "Blocking relations"), bar a mid-flight
split's re-point, no other milestone beyond its own mark, no token change the
operator did not tick (bar `approve --chore` on an `attended chore` comment), no
task it was not handed, no other issue's state or body beyond the fold and a
hand-over. It messages the scheduler, one message per batch, every Todo move,
Done, cancel, merge, retoken, edge placed or declined, Todo priority written and
hand-over filed with its number — Backlog priority writes are not messaged — and
hands it any kill or merge that reaches outside the pool.

**The curator is live whenever the scheduler is.** The scheduler checks
for it at the start trigger and before any proposal, and reopens it
through the dispatcher when absent (`session_dispatch.py curate`, the
pre-launch's own act). The fleet wind-down never stands it down: it is
the **last session of the day**.

**The close** (2026-12-02). On the operator's close-out yes the scheduler winds
the fleet down, runs its metrics tail and lands its last checkpoint under
`In-session notes` — the day report's figures (PRs merged, spend) and any
proposal still unanswered. Once every session but the curator has stood down it
messages the curator "closed out, notes written"; the brief is that notes
section, not the message, so it survives either session dying. The curator takes
no new batch, finishes one mid-tick, closes each read discussion, sweeps its
`Curator pending` marks, rewrites the document to the close-out shape from the
notes and the board, states the inbox remaining (count and ids), runs its
session-metrics tail with its cost, and prints
`CLEAR TO CLOSE — close this window`, so its tab goes yellow once (`curate` →
`closeout.md`). With no curator live at the close the notes stand, and the
morning bootstrap's rewrite consolidates them. (The order before 2026-12-02 ran
the other way: the scheduler sent "closing for the day", the curator stopped,
and the scheduler wrote the close-out rewrite and the day report.)

### Where a ruling or finding goes

The Planning document is temporary memory, and the curator's: anything lasting
is written into the skill or convention doc it governs, by an ordinary task, and
the document never accumulates (operator, 2026-12-02). A central rulings file,
since deleted, failed this way: its rulings task, owed from 2026-11-21, was
never filed, and eleven days of rulings sat in the document. So a ruling or
finding takes one path:

1. A session that hears a ruling from the operator, or meets a finding worth
   keeping, **messages the curator that day**.
1. The curator **notes it in the Planning document, dated**, under
   `In-session notes`.
1. The curator works out with the operator **where it belongs in the repo** —
   the skill or convention doc it governs, never a central rulings file — and
   files a task that writes it there. The note carries that task's number.
1. The note is **removed when the task merges**. A note that needs no home in
   the repo is dropped, not kept.
1. A **practice note** — a session's reading of the operator's words, not yet
   confirmed — takes the same path, and is raised with the operator as a plain
   question in the curator's tab.
1. At each bootstrap the curator asks the operator in its tab about **every
   note older than 14 days**; on the operator's answer each is given a task,
   re-dated or dropped. No note ages past 14 days unseen. Both asks are plain
   questions, never a batch checkbox: the ratify tool has no proposal kind for a
   note (operator, 2026-12-03).

A dated direction for the day or week (which work goes first, a fleet size) is
state, not a ruling: it stays in the document's direction section under that
section's rules.

### The scheduler's proposals

The scheduler writes no edge, priority or body, save its overlap edge
(`linear-filing.md` → "Blocking relations"). What it needs changed it
sends the curator, **one message per turn that needs it**:

- **An edge proposal** — the pair and the reason, sent in the turn the scheduler
  finds a row that should not dispatch (an in-flight surface, a sequencing
  reason, a smell). It withholds the row, which needs no write, and records the
  open proposal in its in-session notes. The proposal rides the curator's next
  ask (question 2 of the batch, or the first ask at bootstrap); a tick places
  it, and a refusal is messaged back and the row dispatches. Removing a hold on
  a re-sequence goes the same way. The scheduler's own ask carries no edge
  question.
- **A priority request** — issue, level, reason. The curator applies it or
  declines with a reason; a decline the scheduler still disputes is one
  question to the operator in the curator's tab.
- **A body change to hand over** — a mid-flight change that must persist,
  or a ratified spec file to copy into an implementing issue ("Who files
  what"'s mid-flight source). The scheduler appends no note to a Todo body:
  context for a session not yet launched goes in its kick-off file,
  context for a live one is a message.
- **A word of direction** the operator gave in the scheduler's tab ("this
  before that") — messaged in that turn; the scheduler dispatches on it
  once the curator answers that it does not conflict with the board, or
  has written the priority or edge that makes it so.

**The pinch** is the scheduler's one narrow license to make such a write
itself: one write, only when the curator cannot be reached or reopened, the
operator has said the write first-hand in the scheduler's tab, and waiting
would launch or strand work. It records the write under `In-session notes` in
the same turn and messages the curator when it is back. No tool refuses a
scheduler write; those notes are the only check, so the curator's close-out
sees how often a pinch happened.

### The curator's branch procedures

The `curate` skill keeps the rule for each of these and points here for the
steps, since a curator reads them only when the branch fires.

**Executing a ticked kill.** Cancel every ticked kill first, in one call that
keeps the pool guard
(`ratify_staged.py approve --pool inbox --cancel <id> <id> …`). The guard
refuses the **whole** call, writing nothing, when any id is out of the pool, or
holds an open thread with no `--reply-file`: drop the ids it names and re-run.
Then append every killed issue's evidence in **one**
`board_batch.py fields --updates <file>` call, each entry
`{"state": "Canceled", "reason": "<evidence>"}` (the state re-write is a no-op;
the reasons land after it, zero-echo), never an append per issue. **That call
has no pool guard and writes the cancel itself**, so build its file only from
the ids `approve` reported canceled. A kill the guard refused is not executed:
no reason, and the batch message hands it to the scheduler.

**Executing a ticked merge.** Only when every id is in the last pool
listing — a merge never closes a Todo or dispatched issue from the
curator's tab. Run `merge-tasks` over its ids; the label names the
survivor. A merge reaching outside the pool is handed to the scheduler like
a refused kill.

**Filing a handed task.** No operator yes comes before the filing; the
operator reviews it in the pool like any spec. For each hand-over:

1. Check the fingerprints and the Backlog titles first; a near-match is
   folded into that issue as a new part rather than filed beside it.
1. File it with a `**Fingerprint**:`, the source and the handed text
   verbatim in the body's first lines, and its issue token, in Backlog
   with no milestone and **no edge**.
1. Acknowledge the sender with the new number, in the same turn.
1. Write its priority in the creating call — the curator's own, a
   Backlog write, so not messaged.
1. In the batch that carries it, open its commentary line
   `curator-filed, from <source>`.

**A mid-flight split.** A worker that finds its issue too big
for one PR finishes the first, self-contained PR and messages the curator
the remainder as pullable units, copying the scheduler. The curator:

1. **Files each unit** as a handed task (above), **sized by its parts,
   never as a fraction of the parent**: a write-path half is its
   transaction builder, status hook, UI wiring and tests, so sum those,
   and split a half whose honest sum passes the band at the seam before
   filing. One half filed at ≈400 lines landed at ≈1,300 and 154 turns.
1. **Chains them** and **re-points the dependents' blocking edges to the
   chain's tail**, so the operator's Done on the first issue does not
   release work that needs the whole — **with no tick**: the chain and the
   re-point preserve the meaning of edges a human already placed and add
   no new ordering. This is the curator's one edge write without a tick.
   Rehearse with `board_batch.py edges --pairs <file> --dry-run` first.
1. **Messages the scheduler** that the re-point landed. The scheduler
   holds the dependents until then, since the board briefly shows them
   free.

**The legacy `Audit findings` drain**, in the curator's first ask (moved
from the scheduler's consolidated ask on 2026-12-02). List the pool
**field-selected** (title, priority); promote a finding by **clearing the
milestone** in one `board_batch.py fields` write, never by closing and
refiling, or offer it for a kill by the necessity gate as a question 2
checkbox. Every kill on the operator's tick is one
`board_batch.py fields --updates <file>` call whose entries carry
`{"state": "Canceled", "reason": "<why>"}` (`--dry-run` first names the
reason per issue). **Do not re-adjudicate a finding** — it was
cross-checked before filing. The milestone leaves the parking set once
empty.

**Rebase adjudication.** An executor rebasing onto main can meet two
intents that cannot both stand — its issue's and a landed sibling's — where
a mechanical merge would silently drop one. It messages the curator the two
intents and its proposed resolution, and the curator rules in the same
turn, the batch in flight notwithstanding:

1. Read the state of play's `Collision clusters` section
   (`planning_doc.py --section 'Collision clusters'`) and the two issues'
   bodies.
1. Rule: which intent stands, or the combined form both survive as, with
   the reason in a line. Accepting the executor's proposal is a ruling too.
1. Reply to the executor with the ruling.
1. **Message the scheduler** when the ruling changes an in-flight issue's
   scope — what is built, not only how the conflict resolves — since the
   live picture and any re-sequencing are its. The message is the
   reconciliation point when a ruling and a dispatch cross.

The ruling is never a body write: the executor carries it in its own PR,
and a scope change that needs a follow-up is filed by whoever owns it,
messaged like any filing.

**The architecture spin-off.** When a spec cannot be ratified because the
design under it is open, the curator:

1. **Drafts the architect task's brief with the operator, in the tab**:
   the question; what is known; the open items, each with its
   `NEEDS-CONFIRM` / `NEEDS-FEEDBACK` marker, indexed at the top and
   inline; the tasks it should produce; and its **proposed priority** with
   its reason in a word (Urgent by default, since an open design holds a
   spec back).

1. **Files it** with the `Architect/Bedrock` token, the priority the draft
   settled, Backlog, no milestone, and messages the scheduler the id and
   priority in the same turn:

   ```sh
   python3 .claude/tools/linear_issue.py create --verb architect \
     --substrate bedrock --priority <1-4> --state Backlog \
     --title <title> --body-file <scratchpad>/brief.md
   ```

1. **Asks once** whether to launch it now; on yes,
   `python3 .claude/tools/session_dispatch.py issue <n>` — the role and
   substrate are the `[Architect/Bedrock]` off the title it was just
   filed with. The fleet bound lives in the dispatcher, so this
   launch is gated like any other.

1. **Leaves the displaced spec in the pool** with a thread naming the
   design task, listed as "awaiting design" in later batches.

The architect task itself sits in the pool like any spec (Urgent, so it
leads the next ranking); a tick moves it to Todo.

### Priorities: the curator writes them

**The curator is the one priority writer** (operator ruling,
2026-12-02), in Backlog and in Todo alike, on its own
judgment or the operator's tick. Every skill that writes or requests a
priority cites this section rather than restating it:

1. The scheduler **requests** a change by message — issue, level,
   reason ("The scheduler's proposals" above).
1. The curator **applies it or declines** with a reason.
1. A decline the scheduler still disputes is **one question to the
   operator** in the curator's tab.

The curator messages the scheduler every priority it writes on a Todo
item, since that changes dispatch order as read; Backlog priority
writes are not messaged. The scheduler dispatches on the priorities as
they stand at the moment of the wave.

**Stale Todo is raised by age**. Dispatching on
priorities as read means a Low item under a steady flow of High and
Urgent work is never reached, so the curator's bootstrap runs
`board_batch.py aged --write` once and writes the set as one batch:

- **The clock** runs from the later of the issue's last move into
  Todo and its last priority change, both read from its history. A
  bump is a priority change, so it restarts the clock, as does any
  later write; a second bootstrap the same day finds nothing. An
  issue created straight into Todo has no entry in its history
  (Linear records no state change at creation), so a complete
  history with none dates the entry from the issue's creation, which
  is then its Todo entry rather than Backlog time. A move between
  two teams' Todo states is not an entry.
- **The bump**: a clock at or past `DS_TODO_AGE_BUMP_DAYS` (the
  runtime config's knob; its default lives only in the manifest row)
  raises the priority one level — none to Low to Medium to High. It
  never writes Urgent.
- **Skipped**: a blocked item (its clock is not reset), an
  `[Operator]` item and an item already High or Urgent; a parked item
  is dropped before judging, as the Todo listing drops it. A history
  that fails to read or is truncated is printed as age unknown and
  never bumped.
- **A lowered item is not exempt**: the decrease restarts the clock,
  and once the threshold passes again it is raised like any other —
  it is canceled or it comes back up. When the lowering is what
  started its clock, its bump line reads `priority lowered`, the
  curator's prompt to cancel it instead.

The write is an ordinary Todo priority write: the curator messages
the live scheduler the set in one line, reason aged, in the same
turn, and with no scheduler live the write stands
and is named in the state of play. Rejected, not to be reintroduced:
age from `updatedAt` (any append resets it) or from `createdAt` for
an item that entered Todo from Backlog (it counts Backlog time);
aging at dispatch, or an age tiebreak with no priority write
(invisible on the board); raising a blocked item's blockers (edge
reasoning stays human); exempting a lowered item; the threshold as
a literal in a tool or skill; a checkbox per bump.

**Every filer proposes.** The `ratify-staged` filing ask carries a priority per
task, with the filer's reasoning in a word; the yes writes it in the creating
call; the filer then messages the curator alone the set, with any edges its yes
placed, in one line. The curator confirms by silence or rewrites it; with no
curator live the proposal stands and is named in the handoff. `linear-task`
proposes the same way; the curator's architect spin-off writes its own priority
and messages the scheduler the id. `[Operator]` items stay fixed at Urgent. A
`Claude:` issue is proposed at Urgent, so it lands ahead of product work rather
than piling up into merge conflicts (operator, 2026-12-01); in the
`ratify-staged` filing it is the default, which
`linear_issue.py create --claude-urgent` writes on every `Claude:` title with no
stated priority (`ratify-staged` step 2). The curator writes Urgent on one that
reaches Todo below it; no edge follows, save the scheduler's overlap edge. The
review ask shows each task's filed priority: an inflated one is a tick and a
comment from correction.

## The day's discussion

One of the curator's branch procedures, kept in its own section. The operator
files the discussion (`[Discussion]` and any title) and writes the first notes
into its body; more than one may be open. The curator is its only writer and
files none but the carry. Every verb is `ratify_staged.py`'s.

1. **Readiness, the day's first question.** `discussions` lists each
   open one, `READ` or `UNREAD`, reading none aloud. Per unread one:
   "Are you ready for me to read the discussion `<n>`?" — ready, or not
   yet (asked again before the next batch). With none open: is one
   coming — none today, or ask again.
1. **The move, on the yes.** `discussions --begin <n>`: posts the body
   verbatim as a top-level comment, confirms it, then clears the body. A
   re-run after a failure only clears; a body typed into during the move
   is refused, and the re-run posts the rest.
1. **After the yes** everything the operator says is a comment, and the
   body is the curator's ledger. Operator text found there is flagged
   (`discussions`, `ledger`), kept, asked for as a comment and never
   acted on.
1. **The read is the shared fetch.** After each batch answer, the
   `review --pool inbox` of the ticked tasks takes the open discussions'
   ids in the same call and prints each one's open threads under a
   `DISCUSSION` line: no second call, and no read between asks. Typing
   `discussion` in the tab forces one.
1. **Answering, at once.** Each open thread gets one reply and is resolved
   (`resolve --pairs`); a thread it cannot finish gets a reply saying what is
   pending and stays open (`reply --pairs`). A reply reads as a short document:
   a one-line answer, then one item per point in the comment's order, each
   leading with a bold label of a few words and naming what was decided or done,
   issue numbers included. A comment directs any write the curator makes,
   executed and named; a kill or merge it names rides the next ask as a
   proposal. Every other top-level comment is the operator's (the tools write
   under the operator's key, so this rule carries the authority). The tab says
   one line: responses added on the issue.
1. **The ledger.** `ledger --id <n> --file <f>` appends one line per write
   (tasks filed, Todo moves, priorities, edges, relays, each numbered),
   never a copy of the replies.
1. **The flagged item.** A reply is kept for the next ask, which carries the
   discussion as a review item (label the number, description `Discussion ·` and
   what was answered), its own question when the checklist is full. Once a reply
   is recorded, `mark` (it adds the discussion) then the ask run in the same
   turn, an operator-only ask included, and with both pools empty the ask is the
   item alone. A tick means read and writes nothing: drop its id before
   `approve`, which refuses a discussion. On a tick with no new comment,
   `unmark --ids <n>` clears the mark and the replies shown.
1. **The close**, on the scheduler's `closed out, notes written` and before
   the rewrite: `close-discussion` per read discussion, its `--date` the
   bootstrap's, appends the last ledger lines, renames it
   `[Discussion] <date>: <topics>` (`nothing raised` when none) and moves
   it Done; no closing comment. Run each `--dry-run` first: its `OPEN`
   lines are the carry, one `[Discussion] carried from <date>` for the day
   (Backlog, no milestone), a line per open point with its comment link,
   filed before the real closes so its number rides their ledger lines
   and the tab. Nothing open, no carry. A read one left open from an
   earlier day is closed at the bootstrap; an unread one is the first
   readiness question.
