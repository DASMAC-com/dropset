<!-- cspell:word antichain -->

<!-- cspell:word GBPA -->

# `schedule` rulings and doctrine

The operator's standing rulings, the fleet doctrine and the
standing decisions a scheduler session obeys. They are
**instruction, not state**, so they live here, committed and
reviewed, rather than in the Planning document. A bootstrap reads
its slice of this file **before** the document (`SKILL.md` step 1);
the entry file states the method and is never a copy of this.

The numbering is stable — issues and messages cite "ruling 7" —
so a retired ruling keeps its number with a strike note rather
than being renumbered away. Live instances of a ruling (which
issues a freeze names, which chain a split re-pointed) are
**state**, and live in the document; a ruling here states only
the rule.

**A new ruling is messaged to the curator**, which notes it
dated and files a task writing it into the skill or doc it
governs, never this file (`linear-automation.md` → "Where a
ruling or finding goes"). Never park a ruling in the document's
state sections.

## Reading by verb

No bootstrap reads this file whole. Each advisor verb reads its
own slice, `python3 .claude/tools/rulings.py --verb <verb>`: the
numbered rulings and the sections its row names. A ruling in
question is read alone (`--ruling <n>`), and the whole file only
when the question is the file itself. A new or amended ruling
joins the row of every verb it binds in the same PR;
`rulings.py --check` (the tools suite) fails on a row naming a
missing ruling or section, and on a live ruling no row reads.

| Verb      | Rulings                                                                                                       | Sections                                                                    |
| --------- | ------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------- |
| architect | 1, 2, 11, 12, 14, 18, 21, 22, 25, 26, 27, 30, 31, 32, 33, 35, 38, 39                                          | Rulings index (beyond the numbered set), Standing decisions                 |
| curate    | 2, 3, 7, 12, 20, 23, 24, 27, 30, 33, 38, 39                                                                   | Rulings index (beyond the numbered set)                                     |
| schedule  | 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 15, 16, 17, 20, 23, 24, 27, 28, 29, 30, 31, 33, 34, 36, 37, 38, 39 | Rulings index (beyond the numbered set), Fleet doctrine, Standing decisions |

## The numbered rulings

1. **Tier names are advisor / executor / helper / background.** Advisor:
   `architect` on its issue token's substrate (the Claude subscription for web
   search or deep research, else Bedrock with executor-tier sub-agents),
   `schedule` on Bedrock. Executor: task workers on Bedrock, and the analyst
   (`analyze`), which runs the lever fold in its own tab (`housekeeping`, once
   the subscription exception here, is retired). Helper: `chore` sessions,
   Sonnet-class, Bedrock by default, pinned with the 1M suffix in the runtime
   config. Model ids live only in the operator's runtime config; unset refuses
   the launch. Role nouns (2026-10-26; the analyst 2026-10-30): the
   **scheduler** (`schedule`), the **curator** (`curate`) and the **analyst**
   (`analyze`).

1. **Next means dispatchable right now.** A planning hold is a
   blocking edge the operator can see, never prose-only state.
   Automated filers never place an edge; the human sources are an
   advisor session's filing yes in the operator's tab
   (`ratify-staged`) and an edge the operator ticks in the curator's
   tab (ruling 12).
   **The coordination rule** (2026-10-26, rewritten 2026-12-02):
   three roles, cut for load, and **one board writer**. Creators
   write their own new issues, edges included, on the operator's
   filing yes; **every write to an issue already on the board is
   the curator's**. The **curator judges, writes the board and owns
   the Planning document**: promote, kill, merge; every edge (on
   the operator's tick, ruling 7's split re-point its one write
   with no tick), every priority and every Todo body revision; the
   bootstrap and close-out rewrites of the document; the ruling on a
   rebase whose two intents cannot both stand, messaged to the
   scheduler when it changes an in-flight issue's scope; and every
   task it is **handed** to file (ruling 38), never one on its own
   judgment (2026-11-30). The day's direction is the curator's to
   hand down, through the state of play or by message. The
   **scheduler reads the board and dispatches** the unblocked Todo
   by priority as read. Its whole write list: dispatch (sessions,
   kick-off files, messages, the wind-down); its incremental notes
   under the document's `In-session notes` heading; one filing
   created in Backlog with no edge (a chore or defect it meets in
   the live day); and a state write the
   operator directs first-hand in its tab (a cancel with its
   reason, a Done). Anything else it wants changed is a message to
   the curator, in the turn that needs it: an edge proposal (pair,
   reason), whose row it does not dispatch until the tick or its refusal
   comes back, a hold's removal likewise; a priority request
   (issue, level, reason), which the curator applies or declines
   with a reason, a disputed decline being one question to the
   operator in the curator's tab; a body change or a ratified spec
   file to hand over; and a
   word of direction the operator gives in its tab, dispatched on
   once the curator answers that it does not conflict with the
   board. An ordinary wave waits on no one. The curator messages
   the scheduler, one message per batch, its Todo moves, Done,
   cancels, merges, retokens, edges placed or declined, Todo
   priority writes and hand-overs filed; Backlog priority writes
   are not messaged. The **analyst** runs the mechanical morning in
   parallel with the curator — the lever fold, the prune, the
   destructive ask — hands the curator its kill and merge
   candidates, and opens the scheduler's tab on the curator's
   `state of play written`. **Every filer proposes**: the filing ask
   carries a priority per task, the yes writes it in the creating
   call, and the filer messages the curator the set and its edges
   in one line; with no curator live the proposal stands and is
   named in the handoff. `[Operator]` items stay fixed at Urgent.
   **Stale Todo rises by age** (2026-11-24): the curator's bootstrap
   runs `board_batch.py aged --write` once, raising each un-parked,
   unblocked, non-operator item below High one level once its clock
   — the later of its last Todo entry and its last priority change
   — reaches `DS_TODO_AGE_BUMP_DAYS`; never to Urgent, a lowered
   item not exempt, the set one batch messaged as reason aged
   (`docs/conventions/linear-automation.md` → "Priorities: the
   curator writes them"). **The pinch**: the scheduler writes no
   edge, priority or body, but may make one such write when the
   curator cannot be reached or reopened, the operator has said the
   write first-hand in the scheduler's tab, and waiting would launch
   or strand work; it records the write under `In-session notes` in
   the same turn and messages the curator when it is back. No tool
   refuses a scheduler write. **The curator is live whenever the
   scheduler is**: the scheduler checks at the start trigger and
   before any proposal, and reopens it through the dispatcher when
   absent. **The close**: on the operator's close-out yes the
   scheduler winds the fleet down, runs its metrics tail and lands
   its last checkpoint under `In-session notes` (the day report's
   figures — PRs merged, spend, the close-out lane wipe's line — and
   any proposal unanswered); once
   every session but the curator has stood down it messages the
   curator "closed out, notes written". The curator finishes a
   batch mid-tick, takes no new one, rewrites the document to the
   close-out shape from the notes and the board, states the inbox
   remaining, runs its metrics tail and prints
   `CLEAR TO CLOSE — close this window`; with no curator live the
   notes stand and the morning bootstrap consolidates them. (Struck
   2026-12-02: the 2026-10-29 **agreement rule** — both advisors
   writing priorities, the same-turn message, the counter-write and
   the third exchange — the two edge writers with their
   touched-edge messages, the scheduler's direction, splits, body
   amendments, close-out rewrite and day report written under
   `Session-metrics state`, and the curator
   stopping at "closing for the day".)

1. **The necessity kill gate.** A pool member
   that cannot name a concrete recurring cost larger than its
   landing-plus-ratification cost is closed, and doubt still
   kills. Doubt means doubt the issue is worth doing, never "not
   this week". Relocated 2026-10-26: the curator's commentary
   recommends cancel with the reason; the operator's drop comment
   executes it. The one-time cull of the whole meta stock ran on
   2026-10-15 (34 closed, 12 folds).

1. **Headroom ratchet.** A shrinking PR commits its ceiling at
   size times 1.10; bytes-per-token measured at 2.76 to 2.78.

1. **Queue watch.** A review session never hands the merge wait
   to the operator.

1. **AWS.** Every suggested login lets the operator pick the
   identity: the login gate runs
   `aws sso login --use-device-code --no-browser` against an SSO
   profile, and refuses a non-SSO one with the `aws configure sso`
   instruction. The spend cap
   is live at 2,000 dollars per rolling 24 hours;
   **on a sudden Bedrock access-denied, check the kill switch
   before credentials.** Key rotation is yearly.

1. **Mid-flight splits: one task per PR.** A worker that finds
   its issue too large finishes one self-contained PR, messages
   the curator the remainder as pullable units, copying the
   scheduler, and ends its session; the curator files them, chains
   them and **re-points the dependents' edges to the chain's
   tail** with no tick, since that preserves edges a human already
   placed, so ratifying the first issue does not release work that
   depends on the whole; the scheduler holds the dependents until
   the curator says the re-point landed (2026-12-02; the
   scheduler's from 2026-10-26).

1. **Meta stack deliberateness.** Meta work is dispatched
   deliberately, not as a constant stream.

1. **Atomic session close.** Mark Done first, remove the
   worktree second; the close tool is the session's last call.

1. **AWS operator chores are one attended session.** A program
   probe (the loader-v4 probe) stays a separate program item.

1. **Fan-out gate.** Invoking a verb pre-approves its
   regular sub-agent fan-out — `review-pr`'s reviewers,
   `audit-scope`'s cross-check. Invoking `analyze` likewise
   authorizes its lever fold's Linear writes.

1. **Architect read-back: two stages, two questions.** Stage 1 is
   the spec: a design's first round is an **outline** (the
   sections, one paragraph of intent each, and a proposed altitude
   — one item-level spec, or an overview plus named child designs),
   answered in the file, and item-level drafting starts only once
   the altitude is answered (2026-12-02). Fold the operator's
   comments into it in place; it lives at the worktree root, never
   under a repo-shaped path, is expendable once the rulings are on
   the issue, and ends with the task list. Nothing is filed in
   stage 1. Stage 2 is the tasks, through `ratify-staged`
   (2026-10-23): the **filing ask** names the N tasks and the
   proposed edges — by default including the parent's blocked set,
   inherited by every child, as one line of count and numbers
   (ruling 39; 2026-12-02) — and its yes files them
   `Backlog` plus `Session pending` and places the edges it did
   not strike; the **review ask** is one checkbox per task, a tick
   with no comment approving it, repeated over the held and
   unticked until none is held. The carve-out: on that final
   answer the session moves the whole set to Todo in one batch —
   never on its own judgment — and its close gate asserts none is
   still parked. The same machinery serves an architect's survey
   and audit findings. **The
   curator's carve-out** (2026-10-26): it moves a ticked,
   uncommented pool member to Todo one at a time, the tick in its
   tab being the operator's move, and executes an edge, kill,
   merge or leading-token change the operator ticks in the same
   tab, and writes priorities, the one priority writer (ruling 2) —
   messaging the scheduler each Todo one. Its one edge write with no
   tick is ruling 7's split re-point, which preserves edges a human
   already placed (2026-12-02). A token change is written only
   on that tick, never unprompted (a sweep is one proposal, one
   tick; the operator's `attended chore` comment is the one other
   license), and leaves a Todo item in Todo (2026-11-30).

1. **Planning is read-only toward the repo.** A scheduler session
   writes Linear state only; a fast-forward of the base checkout
   is not a planning edit. Edits to the operator's runtime config
   on the operator's word are outside the repo and allowed, and so
   are memory notes, which live outside it.

1. **The deploy ceremony is code.** Committed commands with
   deterministic 1Password secret references; the agent never
   holds a secret. The program keypair is stored as a
   128-character hex string of the 64-byte keypair; the cockpit
   decodes hex, base58 or JSON in memory.

1. **Session metrics is a digest, not a session step.** A session
   prints a tool estimate at its end, writes its account, and files
   nothing; upkeep digests every transcript each morning and the
   analyst's lever fold files from the digest. The cost line on
   the issue is the close tool's write.

1. **Housekeeping never costs an extra tab visit.** Upkeep runs
   as the pre-launch in the typed tab, its report in the
   curator's bootstrap; the lever fold runs in the analyst's
   tab, and destructive items are asked once there, in one ask,
   applied only on a yes (2026-10-28). The cargo-lane wipe is a
   cache clean, not a destructive item: upkeep applies it unasked,
   armed or not. The ask keeps the transcript purge, allowlist
   cruft and memories (2026-10-30). The disk digest
   (`disk_report.py`) prints in the launching tab on every `schedule`
   (a cycle relaunch skips it), the pre-launch's after the pass;
   it is advisory, runs no command and asks nothing (2026-12-02).

1. **Dispatch never steals focus, and no notification for
   self-waiting.** A yellow tab is a trigger problem, not a window
   problem: it turns yellow only for a request actually waiting on
   the operator, never for classifier-approved requests in rapid
   succession; a parked tab's green mark qualifies, since it waits
   on exactly one operator action, its close. The debounce is an
   environment variable with a 5-second default.

1. **No hardcoded 200ms.** Expiry defaults derive from the
   observed slot pace.

1. ~~**Meta freeze until C2.**~~ Retired 2026-10-23: a parking
   milestone means "not yet reviewed or assembled", never "not
   now", so nothing sits in a giant backlog (ruling 3).

1. **Parked hygiene is a rhythm.** Every full bootstrap — the
   curator's, from 2026-10-30 — says each parked milestone's count
   with its direction, machine-written by upkeep, `Curator pending`
   included (still inbox, the curator's to clear); the digest's
   levers fold there (ruling 23), Audit findings drains by
   promotion or kill in the curator's first ask (2026-12-02), and
   Session pending gets a count-and-offer line. Follow-ups and
   Claude meta left the
   rhythm 2026-10-26: filers no longer park.

1. **Alpenglow proof is explicit.** The v3 port closes only with
   a recorded end-to-end deploy on an Alpenglow-enabled 4.3
   localnet; C2 is the real-cluster proof; a pre-C2 devnet
   rehearsal is asked, not assumed.

1. **The tGBP basis is observed, not pinned.**

1. **Trim tasks must not accumulate.** Sessions report levers in
   their account and file none; the analyst's lever fold
   files from the digest every morning, folding a near-duplicate
   into the open Backlog issue rather than filing a sibling, and
   the curator recommends cancel on doubt (ruling 3). A Backlog of similar trim
   tasks is an analyst defect (raise the reservoir bar), not a
   backlog. A couple hundred dollars a day is acceptable spend;
   unbounded growth is the only failure watched.

1. **Chores are separate issues from tasks.** A chore worktree is
   the bare issue number; minor non-repo work (key grinding, local
   deploys, probes) is titled `[Chore/Bedrock]`, never `[Task/…]`,
   `[Chore/Anthropic]` for web research, and dispatches as
   `issue <n>`.

1. **No placeholder at the localnet program id.** The localnet
   secret is public, so occupying that address on mainnet invites
   a land-grab race planning will not enter. The SDK alone
   defends: the cluster or program id is a required argument on
   every client path, and the SDK refuses a non-localnet cluster
   with the localnet id.

1. **The first mainnet publish carries admin-teardown** — the
   documented early-mainnet build. The upgrade authority is
   retained after the publish, probably in perpetuity (operator,
   2026-10-30, on 1923); admin-teardown may be removed by a later
   upgrade on its own, and no fully immutable deploy is assumed or
   scheduled. A later upgrade is an additive change under that
   authority, never a republish.

1. **Operator-executed items are never dispatched.** An item
   executed in a vendor dashboard, credentials or deploy env is
   asked through `AskUserQuestion` in the tab that needs it, or
   filed at Urgent, Backlog, no milestone, surfaced once in review
   by the curator: as an `[Operator]` task, which lives in Todo,
   carried one per curator batch until the operator's Done, or as
   a chore when a session can do the
   surrounding work, which runs its normal course to In Review.
   An operator action is an ask or an Urgent task, never a list
   entry (2026-10-26, amended 2026-10-27). Anything required for
   launch, or that could result in a program update, is never left
   under a parking milestone; it sits in the un-parked Backlog at
   High or above for the operator's review (operator direction,
   2026-10-23).

1. **Cost telemetry is reconciled against the bill.**
   Session-reported costs are projections;
   `.claude/tools/fleet_cost.py` reconciles them per complete
   UTC day against Cost Explorer with a drift flag, attributed
   per issue, subscription sessions listed separately.

1. **A chore is specified in Linear.** Every chore gets a spec
   issue; a skill kicks the session off and it reads the Linear
   text as its whole brief, on Sonnet-class Bedrock, and the
   launch fails fast if the model is not enabled.

1. **Non-additive program-touching work (a frozen constant, a
   layout, an existing instruction's behavior) lands before the
   mainnet publish**; the performance-fee issue is the one ruled
   exception after C2. The publish ceremony chore carries
   the merged-at-recorded-commit check (2026-10-26). Additive
   upgrades under the retained authority (ruling 26) are possible
   after C2 and are deferred rather than rushed in; what must land
   before the publish is any change to a frozen constant, a layout
   or an existing instruction's behavior, since those are what a
   republish would mean (2026-10-30).

1. **Docs move with behavior.** A PR that changes behavior the
   architecture or interface docs describe updates those docs in
   the same PR; every dispatch carries that line in its kick-off
   (2026-10-26).

1. **A first execute rehearsal, on localnet, precedes the
   publish** as
   ceremony precondition 7: kill the ladders, close the vault,
   drain the leader through the confirm path. The C4 real-vault
   rehearsal stays (2026-10-26).

1. **Demo first, in three phases.** Throughput is bounded by how
   many sessions and ratifications run at once, so the board is
   sequenced in phases and priority follows the phase: A, the
   localnet demo, until a person swaps USDC to tGBP and back on a
   phone against the passive ladder; B, the pre-publish program
   set and the SDK freeze; C, custody and the mainnet publish with
   funds (2026-10-26).

1. **A fix that shortens every in-flight PR's path jumps the
   queue.** PR-throughput tasks get held slots ahead of the
   dispatch queue; the fleet is not resumed while a shared build
   lock makes every lint wait; every resumed or dispatched session
   is told to rebase onto current main first (2026-10-27).

1. **A blank vault name renders as `#` plus the per-market
   sequence number** on every surface, TUI and frontend alike,
   never the sector index; the leader stays visible in the vault
   dialog and the cell's hover title (product ruling, 2026-10-26).

1. **Fleet limits are the runtime config's alone.** The fleet
   total and the load gate (`DS_FLEET_TOTAL`,
   `DS_FLEET_CPU_LOAD_MAX`) are read by the dispatch tooling and
   by nothing else; no ruling, Planning-document line or scheduler
   states a value. The scheduler simply dispatches, and the
   dispatcher's refusal is how it learns a limit is reached
   (2026-10-29).

1. **Remote CI runs once per PR, after the local suite.** A PR's
   remote run starts only after the full local suite passes and the
   session judges the PR ready; superseded runs are cancelled.
   GitHub stays the merge gate and every required check stays
   required; the org plan is untouched. This supersedes the 1928
   cancellation ("no change to GitHub Actions concurrency") and
   strikes that line from the standing cuts; the Planning
   document's Cuts line is the curator's to amend, at its next
   rewrite. Mechanism:
   `docs/ci.md` → "8. Local-first remote runs" (operator's
   direction, 2026-10-31).

1. **No edit outside a ratified body; a merged PR closes its
   worktree.** The scheduler never tells a worker to edit a file
   beyond what the worker's ratified issue body says, by message or
   any other channel. A change that surfaces mid-flight goes to the
   curator, who files it as its own task for the operator's review
   (a split of the worker's own issue stays ruling 7's). The curator
   files only what it is handed (2026-11-30), from three sources: a
   session's message handing over a leftover or follow-up (it is
   closing, has merged, or the item is outside its ratified body); a
   mid-flight change, from the worker or relayed by the scheduler;
   the operator's word in the curator's tab. It acknowledges each
   with the new number; a hand-over with no acknowledgement is not
   handed, and the sender files it itself before its close. A live
   session with the context to write a full body may still file its
   own; the curator does not send a hand-over back. When a PR
   merges, its session closes: the issue goes to the operator's Done
   and the worktree is closed; anything further is done in another
   task, never added late in the same worktree, whether by the
   scheduler's message, the worker's own initiative or anyone
   else's. A Done issue gets no follow-up PR (operator, 2026-10-31).

1. **Spec trees: Done is not frozen, the parent blocks its
   children.** A design's Done means its session closed; its spec
   is frozen only when no design beneath it, at any depth, is open
   — computed by `spec_tree.py status`, never written. The filing
   ask proposes by default one edge from the governing issue onto
   each child it files, designs and tasks alike, and that every
   child inherits the parent's blocked set (each open issue the
   parent blocks, read at filing time), both placed on the
   operator's yes; an implementation task that waits on part of the
   tree takes an ordinary proposed edge from the child design it
   waits on. A parent's spec is presumptive and a parent that has
   filed children is Done, never reopened; a child design appends
   its findings after the parent's spec, never editing its text —
   the one exception to writing nothing on another issue, never an
   ancestor's state, title or edges (2026-12-02). Mechanism:
   `docs/conventions/linear-automation.md` → "Spec trees: two
   default edge proposals".

## Rulings index (beyond the numbered set)

- **The lever reservoir**: file only turn-eliminating,
  prose-subtracting or hardening levers; the payload bar is
  roughly 3k per occurrence.
- **Signing failures never halt work**, but read as an
  unpushed-state alarm.
- **No proceed-gate after bootstrap.**
- **The staging-time scope band**: 4 to 5 parts, 300 to 800
  lines, split at 1,000, with test-heavy and prose-deletion
  overages accepted as one PR when a split would ship inert code.
  The upper figures are ceilings, not targets: the target is the
  smallest coherent PR that opens, builds, reviews and merges inside
  one two-to-three-hour session, since PRs that waited over a
  weekend doubled or tripled in cost, and an issue whose files sit
  in a live collision cluster is sized smaller still so it lands
  before the neighbor moves (2026-10-19).
- **Guards stay on under auto mode.**
- **Per-tab ratification outranks planning holds.**
- **Planning never relays per-tab asks.** The scheduler's reports
  never say which tab needs a Done mark, a ratification or an
  enqueue yes, since the iTerm integration colors a waiting tab and
  the operator attends to those; they carry only what a tab cannot
  show — board decisions, edges, filings, fleet-wide holds
  (2026-10-19).
- **No skill-size exceptions.** The headroom ratchet (ruling 4)
  governs until the frozen baseline is empty, no new baseline entry
  is ever added, and the mechanism retires with 1996 (2026-10-20).
- **`review-pr`'s adversarial cross-check runs at every tier.** It is
  skipped
  only for a trivial diff, and only through an explicit
  `AskUserQuestion`, never silently (2026-10-20).
- **Lens agents are never a trim lever.** A lever that thins the
  review fan-out is rejected at filing, as a model downgrade is
  (2026-10-20).
- ~~**Follow-ups park under the Follow-ups milestone.**~~ Struck
  2026-10-26: follow-ups file un-parked and are messaged to the
  curator.
- **The resident budget is CI-enforced**, and compression means
  **less text**.
- **Model defaults are runtime-config edits**, never repo changes.
- **Small file-disjoint parallel PRs**, overlap paid as a rebase.
- **Linear's GitHub integration makes no state change on merge** —
  the operator's Done releases dependents.

## Fleet doctrine

1. **Dispatch through the dispatcher tool**, by the scheduler, by
   the curator for the architect tasks it files (2026-10-26), or by
   the analyst, which opens the scheduler's tab once the curator's
   `state of play written` arrives (2026-10-30; it dispatched the
   curator on the scheduler's message from 2026-10-28), as new tabs
   in the dispatcher's window, with one consolidated ask; the fleet
   bound lives in the tool. Ratification and gate approvals are
   per-tab. **Todo is the dispatch authorization** (confirmed
   2026-10-28): a pre-authorized wave needs no ask, and once the
   day is started the scheduler dispatches at will on the
   priorities as they stand (per wave, each one ask, when the
   trigger answered "this wave only") — **save the start of the day**
   (2026-10-29), when `fleet resume` and the first wave wait for
   the operator's start trigger, which the scheduler asks once the
   curator's state of play is written. The answer is recorded as the
   document's `Fleet start:` line; a warm bootstrap finding it, with
   the fleet live, asks no trigger, and a machine restart asks it
   again. On the operator's
   start trigger, run `fleet resume` **before** dispatching new
   tasks. A session resumed outside its verb has no secrets.
1. **The antichain practice**: dispatch file-disjoint sets, and
   publish the dispatchable antichain at every bootstrap; every
   hold is a visible edge.
1. **Messaging is the event-driven backbone.** When a session owns
   the issue, the message is the amendment, within its ratified
   body (ruling 38); when the owning
   session is gone, the amendment is handed to the curator, the
   body's one reviser (ruling 2). A peer message
   is never the operator's approval.
1. **A budget, not a ceiling.** The fleet's size is the machine's
   answer, never a board literal: the machine-load probe
   (`machine_load.py`) says how many more of a class fit. Every
   top-level session, this one included, spends one of
   `DS_FLEET_TOTAL`; nothing new starts while the one-minute load
   is past `DS_FLEET_CPU_LOAD_MAX`. Both are the operator's, set
   in the runtime config. A `task` is a building session, also
   refused while a pool-lock wait is at or past
   `DS_FLEET_BUILD_WAIT_S`. A free session
   (`schedule`, `architect`, a chore with no build in its
   body) is refused only on the total, memory, pressure or load —
   never swap. Builds share the pool's
   `DS_CARGO_LANES` lanes, each at most `CARGO_BUILD_JOBS`
   compilers — both the operator's too, required while the pool
   is on, and their product the fleet's compiler ceiling. On no
   reading (exit 3) fall back to the total and say so — unless
   the total itself is unset, which holds the batch. The
   digest's `## Wait` section measures whether the budget is
   right.
1. **Cost**: the spend cap is the standing fleet guard, and
   `fleet_cost.py` reconciles telemetry against the bill.
1. **Weekly skills audit**: considered weekly through the audit
   heartbeat, with the tier question asked first and the
   tool-usage lens.
1. **Verbs**: `issue <n>` (bare number, idempotent; the one verb for
   every issue-keyed session, its role and substrate the title's
   issue token: a task, a chore, or an architect — the one
   read-only advisor role, its body setting the design, survey or
   audit shape), `issue resume` (the picker), `schedule` (the
   scheduler), `schedule cycle`, `curate` (the curator), `analyze`
   (the analyst), and `fleet` (`fleet down` the wind-down); a daily
   verb's substrate word follows the verb (`schedule anthropic`);
   `task`, `chore` and `architect` are removed with no alias,
   `housekeeping` is retired, its upkeep run by the `schedule`
   pre-launch, and `explore` is retired into the architect role.
   Audit issues are titled `[Architect/…]`.
1. **A wind-down pauses the fleet**: nothing new starts, In Review
   finishes only while its path to merge is linear, and every
   session parks (`docs/conventions/fleet-winddown.md`).
1. **Announce a fleet-wide toolchain change** (a global anchor or
   solana install) to every program-building session by message
   before it happens: an unannounced one once broke `check-solana`
   fleet-wide for ten minutes.

## Standing decisions

Process decisions bind here. **Product facts** are recorded here
as the scheduler's quick reference only: the named product
doc owns each, and where the two disagree the doc wins and the
line here is struck.

- **Board and process**: edges human-ticked and curator-placed;
  Linear tags never in PR bodies; AI attribution never in commits
  or PRs; follow-ups to the un-parked Backlog, messaged to the
  curator; no committed
  model ids; the issue filer and appender are the zero-echo
  paths; the board tool's lookup lags on a just-created
  issue.
- **AWS** (`docs/conventions/aws-infra.md`): identity
  `dropset-bedrock-agent`; CLI-first under SSO, logging in with
  `aws sso login --use-device-code --no-browser`; the credential gate
  precedes the morning
  dispatch; AWS reports in UTC, so cost reconciliation buckets by
  UTC day.
- **CI** (`docs/ci.md`): the merge queue runs the full Rust suite
  per entry; the skill-size gate runs inside the required Lint
  check.
- **Fail-closed** (`docs/market-making.md`): the maker halts on
  Postgres loss, a pair with no live tape, a stalled estimator;
  the fence Closed state empties the FX leg; an alert never lives
  downstream of the halt it reports.
- **Estimator** (`docs/market-making.md`): publishes on its own
  15-second tick, one row per market per tick; an unfed market
  publishes its static peg at a degraded regime; tGBP-USDC
  composes from GBP/USD and the observed tGBP basis off Coinbase
  and Kraken.
- **Storage** (`docs/data-feeds.md`): a single canonical product
  id; reciprocation once, at intake; Postgres is the
  daylight-saving authority; applied migrations are immutable;
  harnesses pinned to Postgres 16 with the tag-pin guard; the
  mapped-port retry is shared.
- **Candidate primacy and feeds** (`docs/data-feeds.md`): OANDA
  tape trusted, Twelve Data untrusted, Pyth parked dark; Kraken
  pair status gates order placement, not market data;
  venue-direct, free-first, keyless where possible; dashboard
  coverage of every feed or a visible scope-out.
- **Surfaces** (`docs/dashboards.md`): Grafana reads; the TUI
  writes plus command-safety state; dashboard JSON is
  single-writer; port 3200 bind-mounts the base repo; the frontend
  deploys on Vercel with RPC, WS and
  batch size from env; the platform fee is off (zero renders no
  fee line).
- **Program and timing** (`docs/architecture.md`): loader v3; quote
  expiry dual-domain per level; v3 ELF only on mainnet, first
  deployment after the Alpenglow activation; seconds sysvar only;
  no level-price bound; one vault per leader; `set_leader`
  co-signed and emitting an event; the program id is per-cluster; reverse
  orders flip every consumed atom in the same fill, no
  half-flips; a single take is heap-bounded at about 10 legs;
  swap clients set a compute-unit limit.
- **Mints** (no product doc records these yet; this line is the
  record until one does): tGBP is classic SPL, 9 decimals; GBPA is Token-2022
  with a permanent delegate, a transfer-hook slot and a fee
  config, roster-only until the program supports Token-2022; the
  program's CPI path serves classic SPL only.
- **Build** (`docs/program-build.md`): the pinned toolchain in one
  cached Docker layer; anchor-cli 1.2.1 builds the program; v3
  only on the 4.x runtime.
- **Calendar** (`docs/market-calendar.md`): sessions-only; a
  November DST observation; a December bar-profile re-run.
