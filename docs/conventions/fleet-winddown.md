# Fleet wind-down

When the operator says the fleet is closing out, the scheduler winds it down:
sessions In Review try to merge, an In Progress PR waiting only on its checks
tries on green, everything else pauses, every worktree session parks (a chore on
its terminal brief is listed `awaiting Done` and sent no message; any other
chore and the curator stand down in their own way, below), and at the next start
`fleet go` resumes the fleet from the closed tabs. No client stays running
overnight. Sessions already resume from their transcripts, so a closed tab costs
nothing once each session has written its resume brief and pushed its
checkpoint; this document is the protocol, and `fleet down` is the verb.

## The listing: `fleet down`

`fleet down` (`.claude/tools/fleet_winddown.py`, read-only) lists
every in-flight issue (state type `started`, the set `fleet go`
reopens) and splits it with **no time argument**:

- **finish**: the issue is In Review. For a PR session that is
  [**terminal**](#the-terminal-session): the merge gate wrote it at the local
  green, so only waits and asks remain (remote checks, the enqueue, the queue,
  the merge, the Done question). Each row names its stage: `on checks`,
  `queued` or `merged`. An `architect` parent has put its filing ask
  ([the parent's finisher rule](#the-parents-finisher-rule)); any other
  `architect` session listed here (an empty-list survey at its close
  ask) parks at In Review as a pauser does;
- **finish-on-green**: the issue is In Progress and its open PR's head
  is the **trigger commit** (the head message lacks the skip trailer),
  `mergeable` exactly `MERGEABLE`, `mergeStateStatus` `BLOCKED`,
  `CLEAN`, `DRAFT` or `HAS_HOOKS` (no rebase or red check owed), check
  rollup `PENDING` or `SUCCESS`, and no review thread unresolved, **draft
  or not**: the draft flag only holds the PR until the local green and is
  never read. A session in this **race window** still has its local gate
  running, and enters the terminal state at its verdict. An
  `UNKNOWN` mergeable state, a skip-trailer head or an unread PR column
  is pause;
- **awaiting Done**: an In Progress chore whose issue ends in the terminal
  brief; listed, never messaged, counted accounted for;
- **pause**: everything else, chores included, however close the
  session thinks it is.

Each row says whether the session's **tab is open** (its iTerm
session name is the tag) and, from one GraphQL call over every
branch, its open PR's `mergeable`, `mergeStateStatus`, check rollup,
draft flag, open threads and merge-queue entry. A finisher with an
open tab whose PR already needs a rebase (`CONFLICTING` or `DIRTY`)
is flagged **doomed**. The tool prints all three message texts after
the listing.

An open tab is not a live client: a parked tab stays open until the
operator closes it, and the listing cannot tell whether its client
exited. **The roll-call is the stand-down messages of the paused sessions**:
the scheduler counts each `Standing down; ready to resume tomorrow.` against
the pausers it messaged, and re-runs the listing when one arrives, for the
doomed flags. A row marked **TERMINAL** (finish or finish-on-green, its issue
with a PR) is not counted ([the terminal session](#the-terminal-session)).
Nothing polls.

## The messages

The scheduler sends one `SendMessage` per live session, the text for
its verdict, verbatim from the listing. Each is **one line**: the
recipient's verdict and a pointer to the next section, which every
session reads itself (finish-on-green's also names its wait bound and
what it does on green and on anything else). `SendMessage`
has no broadcast, so a long text was paid once per recipient — about
180 words into thirteen messages at one close-out, 900 characters
into ten at another.

## The stand-down (read this when messaged)

A wind-down message names your verdict, **finish**, **finish-on-green**
or **pause**, and points here. Do this, in order, and start nothing new:

1. **Finish** (you are In Review): with a PR you are
   [terminal](#the-terminal-session) (print its line); proceed only while your
   path to merge stays linear (the next section); the first event needing local
   work or a retry stands you down at once. Once merged, run `post-merge`
   through the whole close, its Done question included: on the operator's yes,
   send the scheduler `Closed Done; nothing to resume.` if `ListAgents` still
   lists the scheduler, then run the close tool, which writes Done, removes the
   worktree unless kept and ends the session, with no park. A no, a check the
   dry run refuses (fixing it is local work, so tomorrow's), or a close call
   that refuses (exit 1) leaves the issue In Review and stands you down (step
   4), whose line supersedes any `Closed Done`. Exit 2 means Done landed and
   only the removal failed: the `Closed Done` stands, relay the note, no park.
   The operator answers the question in your tab or parks you from it. An
   `architect` parent follows [its own rule](#the-parents-finisher-rule)
   instead.
1. **Finish on green** (In Progress, your trigger head's checks running): send
   the scheduler
   `Local check running; enqueuing on its green, standing down on a red.` and do
   exactly that, waiting at most 1800 seconds after the message so a hung check
   cannot hold the wind-down open: await the gate's backgrounded call if one is
   in flight, else make one `wait_for_checks.py --pr <n> --timeout 1800` call.
   You are [terminal](#the-terminal-session) from the verdict: move to In
   Review and print its line first. On green, carry
   on through `review-pr` steps 19–20: the summary, the mergeability re-check
   and the enqueue, **unasked**: the verdict is the approval. From the enqueue
   you are a finisher, under step 1 and the linear-path rule. A local
   red, a red check, a timeout, a conflicting rebase, uncommitted work, a
   dequeue, a review thread or anything else wanting work: pause (step 3) and
   stand down.
1. **Pause** (everything else): reach your first safe point, push a
   checkpoint and write your next step as the resume brief
   ([Pausers](#pausers)).
1. **Stand down** by [the stand-down act](#the-stand-down-act): the
   resume brief, a clean pushed tree, the line
   `Standing down; ready to resume tomorrow.` printed and sent to the
   scheduler, then `close_session.py --park` as your last tool call.
   A chore, in the base checkout park refuses, ends with
   `close_session.py --end --issue ENG-<n>` instead (no state written).

## The linear-path rule (finishers)

After the wind-down message, an In Review session proceeds only while
its remaining path to merge is **linear**: CI green or running,
enqueue, queue run, merged, with no local work between. A terminal
session waits for its checks, enqueues unasked once they are green and
never rebases or fixes. The first event needing local work or a retry
ends terminal and is grounds to stand down at once:

- a rebase (the base moved; `mergeable` reads `CONFLICTING` or
  `DIRTY`). A base that moved but leaves the PR conflict-free is **not**
  a trigger, even when its change interacts with the PR's: the merge queue
  is the freshness check, so the terminal session enqueues (the gate run
  with `--terminal`), and a failure in the merge group dequeues the PR to
  resume at the next development session;
- CI red on the PR's own checks;
- a dequeue of any kind, or any re-enqueue;
- a lens finding or a reopened review.

The stand-down's park writes **In Progress** for an In Review issue
whose PR is open and unmerged (`close_session.py --park`), so the board
shows a paused session, not a handed-off one; an advisor-tier worktree
(an `architect` session) writes no state, and a merged PR's park stays
In Review. The gate, at entry, likewise writes In Progress for an issue
reading In Review, so a later commit racing the gate again is not shown
as terminal. A failed Linear write at the local green is a note on the
gate's line and never changes its exit; a local red after the trigger
writes no mark and the PR stays a draft.

The rebase and the second review are tomorrow's, in one pass: a
rebase at wind-down buys a second review, unsupervised after the
operator has left. A finisher mid-queue when the message arrives
waits, since that path is linear, and a dequeue during the wait is a
stand-down. A finisher that merges finishes the close that night:
with `post-merge`'s checklist clear it asks the Done question, and a
yes closes Done (removing the worktree unless kept) rather than
parking, since a parked, merged session is reopened on a cold cache
only to ask it. Done stays the operator's yes, never self-marked; a
no, or a checklist that is not clear, parks at In Review, and
tomorrow's `fleet go` reopens it. Normal-hours behavior (`review-pr`'s
queue watch) is unchanged.

## The terminal session

A **terminal** session has the verdict finish or finish-on-green **and** an
issue with a PR; an `architect` parent at its filing ask has none, waits on the
operator and is not terminal. The listing marks each such row `TERMINAL`.

- **Entering.** On its verdict the session moves its issue to In Review
  (`board_batch.py state --id ENG-<n> --state "In Review"`) **before** it
  enqueues (a finisher already In Review writes nothing), and prints the line
  "Entering terminal state: issue In Review; I will carry the merge and my own
  close or park through alone." The board then shows what the night leaves open.
  The move is the session's own write on the wind-down message's instruction; no
  tool changed, since a single call already serves.
- **Alone.** It never rebases or fixes; a red check, a conflict or any dequeue
  is a stand-down, whose park writes In Progress again with the resume brief, so
  In Review never covers a PR that needs work. A finish-on-green session
  enqueues unasked on green (the verdict is the approval), the 1800-second bound
  on the checks standing.
- **Sends.** `Closed Done`, `Standing down` or a leftover's note goes only to a
  recipient `ListAgents` still lists; with none, nothing is sent and the issue's
  state, its resume brief and the Backlog filing are the record.
- **Not waited on.** The roll-call completes when every **paused** session has
  stood down, closed or gone unreachable. The lane wipe, the hand-over to the
  curator and the scheduler's unasked end follow from that point, with terminal
  sessions open (none starts a build after its gate's local check). The
  scheduler no longer names merged finishers to the operator, nor asks
  `end this session?` for one: each finisher's own Done ask, in its own tab, is
  the one ask. A doomed row is terminal too: it stands down at once and its
  `Standing down` is not counted.
- **Queued at close.** The scheduler's last checkpoint lists each terminal
  session still open and unmerged (issue, PR, `queued` or `on checks`, the
  latter for a finish-on-green row, which the listing gives no stage); a merged
  one awaiting its Done ask counts as merged. The curator's
  close-out carries the list under Fleet state as `queued at close`; the next
  bootstrap checks each PR against the git log (landed, or not landed with its
  resume brief on the issue), and `fleet go` reopens either kind.

## The parent's finisher rule

**A parent In Review keeps going to Done.** A parent is an `architect` design,
or a survey with tasks, whose agreed spec ends in at least one task to file; it
is In Review from the moment it puts the filing ask (`architect` →
`closeout.md`). On the wind-down message it carries on with whatever is open —
the filing ask, the filing, the review rounds with their folds, the review pass,
the batch to Todo, the handoff note, the close ask — and closes on the
operator's Done that night. It starts nothing else. It stands down by park at In
Review only when the operator does not answer an ask; on a no to the filing ask
it is In Progress again and pauses. There is no time limit.

The reason: such a session is normally a few turns from its end,
and a parked one is reopened at the next start on a cold cache to
spend those same turns. It differs from a PR finisher on purpose: it
may still do local work after the message, where a PR finisher stands
down at the first event needing it, since a fold is done with the
operator present in the tab, so it is not unattended work as a rebase
is, and its Done is what unblocks the children. The stand-down's
step 1 and the linear-path rule above are the PR finisher's and are
unchanged by this one.

## Pausers

A pauser reaches its **first safe point** (a build in flight finishes,
so its lane lock frees), pushes a checkpoint (unsigned is fine:
`review-pr` signs at the gate), and writes its next step as the resume
brief. It starts nothing new.

## The stand-down act

Every worktree worker (`task`, `architect`) stands down the same way:

1. Append a **Resume brief** on the issue, one paragraph, naming the next step,
   and the PR when one is open (`linear_issue.py append`). An `architect`
   session holding a spec file or findings record also says in it where that
   lives in Linear (a Linear comment, the issue body, a document).
1. Confirm the tree is clean and pushed — apart from an advisor session's
   untracked spec file, below.
1. Print `Standing down; ready to resume tomorrow.` as the last line,
   and send the scheduler that same line.
1. Run `close_session.py --park [--no-exit]` as the last tool call (the
   session id defaults to `CLAUDE_SESSION_ID`; `--no-exit` keeps the tab).

Park writes no state, keeps the worktree and branch, appends the cost line, then
marks the open PR's notification threads done with the subscription kept
(best-effort, a failure is a note), so a parked PR leaves none showing. It
refuses on a dirty or unpushed tree, a missing resume brief, a brief that does
not name the open PR when there is one, or a live worktree lock this session
does not hold. A tree with **no** session lock belongs to a resumed session
(`claude --resume` locks nothing), so the park takes the client from its own
process, the nearest `claude` ancestor, and says so. That client must be
running in this worktree (its working directory, read with `lsof`); when no
ancestor runs `claude`, or the nearest runs elsewhere, the park refuses, naming
the re-run `close_session.py --park --no-exit`.
A **stale** lock, whose pid is no longer running (the CLI can leave one behind
when its session exits), is not a refusal: the park releases it, says so, and
ends no client, as `--no-exit` does; a Done or Canceled close releases one the
same way before its removal. A pauser with no PR parks on the brief alone, which
must then be the issue body's last paragraph (there is no PR number to tie it
to). It ends through the close tool's shared last step, as every session kind
does (below): the operator sees one green tab first per parked
session and closes it. The mark outlives the client: it is a parked mark
(`iterm-attend.sh --mark --parked`), so the client's SessionEnd hook re-asserts
it rather than clearing it, and a park with `--no-exit` or over a stale lock
keeps it through that client's later exit. The attend shortcut or any plain
`--mark`, a new session on the tab, the window reset, and the reorderer once a
new tab reuses the tty clear it (iterm-integration convention → "The
scripts").

**An advisor session's spec file does not block the park.** When the worktree's
recorded tier is advisor (`architect`) and its only uncommitted
changes are untracked files at the worktree root, the park admits them and
names them in its output, provided the resume brief says where the spec lives in
Linear, so the file is never the only copy. A tracked change, a file below the
root, a quoted (unusual) file name or an unpushed commit still refuses, as does
any untracked file in a `task` worktree. The same carve-out admits the In Review
handoff and the Done or Canceled close (the body must then name the spec's
Linear home in some paragraph); a Done or Canceled close deletes the named files
after its unlock and before its `--force`-free removal.

The base-checkout sessions the wind-down reaches cannot park (the park
refuses the base checkout; only `--end` runs there):

- **A chore** stands down with the resume brief, the printed line and
  its message to the scheduler, then the stateless
  `close_session.py --end --issue ENG-<n>`: the tab green and first,
  then the client ended, as every other terminal state ends. A tab
  signal on a client left running is repainted by its own hooks. A chore
  has no In Review: In Progress while it runs, is parked or has its one Done
  question up, Done on the operator's yes. A chore with that ask up holds a
  **terminal brief** on its issue, a resume brief whose last line is exactly
  `Only the Done question is left`; the listing prints it `awaiting Done`, with
  no message, and the scheduler counts it accounted for, waiting only on the
  operator, and closes without it (a session with a question on screen cannot
  read a message). A no replaces the brief with the real next step.
- **The curator** is never stood down by the listing: it is the last session of
  the day. Once every other session has stood down, the scheduler messages it
  "closed out, notes written"; it writes the close-out rewrite of the Planning
  document and its tail ends in `close_session.py --end`, unasked (`curate` →
  `closeout.md`). The rewrite deletes history rather than archiving it: a
  passage whose issues are all Done or canceled, or that a later state of play
  supersedes, goes, and what a design decided stays on its issue. Each section
  or total the startup report marks over its advisory size target gets a delete
  or a one-line reason. The curator carries no resume brief; tomorrow's curator
  is a fresh session.

## The day's end order

**Every session kind ends itself through one last step**, the close tool's
(`close_session.py`): a task or architect `--state Done`, a chore
`--end --state Done --issue ENG-<n>`, a park `--park`, and the auditor,
scheduler and curator a bare `--end` (no issue, no state, the cost line only
printed). The step signals the tab (the green parked mark, then the move
to first), records the outcome, then ends the client. **The tab stays; the
operator closes it. No tool closes a tab.** The outcome is in two records: one
line in `.claude/scratch/close-log.jsonl` in the main checkout (marked, moved,
each miss, whether the client exited), and a line a detached child writes onto
the tab once the client is gone (`<n> marked Done, tab marked green`, the
misses by name, or that the client outlived the SIGTERM). The tab line is
skipped once the tab's own shell no longer holds its tty (no tty, a closed or a
reused tab), the log alone then carrying the outcome. Each line also holds the
session's `role` and `tty_held`, whether that shell still held the tty; either
`client_exited` or `tty_held` left `null` means no child recorded it (a kept
client, a child that died, or no tty to check).
A failed color or move is recorded and never stops the end.

The order falls out of the hand-over, and no session waits on another's end:
fleet sessions park or finish at the wind-down; the scheduler, once every
paused session has stood down, ends after its hand-over message and the
`day_totals.py` line (a paused one unreachable or not stood down, it asks
first; a terminal session never holds it); the
curator ends last, on "closed out, notes written". A curator not live at the
hand-over is ended by nothing; its notes stand.

## The fleet resume

`fleet go` resumes every started-type issue without an open tab. That
includes an In Review issue whose PR has merged: that session may
still carry follow-ups and must ask for its state transition in its
own tab, so it is reopened, never skipped. The roll-call marks it
`PR merged, tail outstanding` so the operator knows what it will
ask. The operator's Done or Cancel before `fleet go` is the control
for a session they meant to drop.

## The lane wipe

The end of the wind-down is the one moment every cargo lane is known
idle, so the scheduler wipes the lanes there, with the existing tool
unchanged:

```sh
python3 .claude/tools/cargo_lanes.py --apply
```

It runs **after the roll-call is complete** (every paused session
has stood down or is counted unreachable) and **before the day
report**, which carries the tool's one-line summary. It is a cache
clean, applied unasked, as the startup wipe is. A lane with a cargo
process on it is **held and named, never forced**: the tool's own
build probe decides, not the scheduler.

The startup pass's wipe stays as the **backstop**. It
covers a day with no close-out, a lane the wind-down held, and
anything built by hand overnight (`fleet-and-cargo-pool.md` → "There
are two wipes").

## The day report

When the last worker has parked and the lanes are wiped, the
scheduler prints this block as part of its close-out, beside the
metrics cost line and the dismissed-notifications summary, and lands
it in its last checkpoint under the Planning document's
`In-session notes`; the curator's close-out rewrite moves it under
`Session-metrics state`:

- **PRs merged today**: `N merged, M queued at close`, then each merged as
  PR number and issue, from the merge tail's existing read;
- **Spend since the previous close-out**: Bedrock metered plus
  subscription usage at Bedrock rates, from the local-cost report's
  today row plus yesterday's slice after the previous close;
- **The lane wipe**: `cargo_lanes.py`'s one-line summary, which only
  counts the held entries, then each held entry named from the
  per-entry rows the tool prints beneath it.

Two numbers, a list and a line, not a narrative. Then the hand-over
to the curator.

The scheduler's **last output** is separate from this block: one
spoken line, `day_totals.py`'s `Today's progress:` with PRs merged,
specs drafted and chores completed since local midnight, said after
the hand-over to the curator
(`.claude/skills/schedule/closeout.md` → "The last line: today's
progress"). It summarizes; the block above lists.

## Failure paths

- A park refused on an unpushed commit or a brief missing the PR
  number is fixed and retried. A push that cannot happen leaves the
  one residual manual tab.
- A worker whose tab is open but whose client has exited is messaged
  anyway. No stand-down reply by the next listing re-run counts as
  parked, and the day report says `N listed as live, unreachable`.
- A pause message to a session mid-build leaves its lane lock held
  until the build ends, which is why the stand-down's pause step asks
  for the first safe point.
- A finisher still in the merge queue at the lane wipe loses nothing:
  its path is linear, with no local build.
- A terminal session dequeued after everyone has gone stands down with its
  brief; the bootstrap finds it not landed and `fleet go` reopens it. One that
  merges with the operator gone keeps its Done ask in its tab, the issue In
  Review, nothing pruned. One that dies without a brief is named by the
  bootstrap as not landed and briefless, by PR number. A PR that merges after
  the hand-over is in `queued at close`, not `merged`; the bootstrap settles it.
- A parent that dies with its filing ask on screen is In Review, so
  the fleet resume reopens it, and its first act puts the ask
  again.
- A parent's long review at shutdown is bounded only by the
  operator, who can park it from any ask.
- A build the process table missed fails and reruns. The lane is a
  cache.
- A build probe that fails holds every lane; the day report's wipe
  line says so, and the startup wipe clears them.
- No close-out that day, or a scheduler that dies before the wipe:
  the startup wipe runs as before.
- A hand build after the wind-down is cleared by the startup wipe, at
  one extra cold build.

## Rejected

- A deadline argument (`--minutes 20`): Linear and the linear-path
  rule decide, not a clock.
- Letting a finisher rebase once at wind-down: the rebase buys a
  second review, unsupervised.
- Keeping clients alive with only an attention mark: a park that pins
  a fleet slot is worse than a client that exits. The mark is added
  after the exit, not offered instead of it.
- Skipping a merged In Review issue on the fleet resume.
- Dropping the startup wipe once the wind-down wipes: a day without a
  close-out would never be bounded.
- Letting the last session to park trigger the wipe: no session can
  know it is the last.
- A timed wipe at night: a new moving part that can fire under a late
  hand build.
- Wiping inside the `fleet down` listing: it runs before the messages
  go out, with every session live.
- Force-wiping a busy lane: it fails a build about to finish to save
  one day of growth.
- Lanes under the system temp directory, or lanes named after the
  day: the system's midnight sweep deletes file by file under running
  builds and does not bound a lane read daily; day names strand
  yesterday's directory and still need the wipe.
