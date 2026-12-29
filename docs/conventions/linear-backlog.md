# Linear backlog: reviews, pulls and parking

Where an issue sits between filing and dispatch: the state-and-milestone
table, the approval and dispatch rules, parking, and which milestones
park. Split out of [`linear-automation.md`](linear-automation.md); the
curator's review is in `linear-curator.md` → "The curator owns review".

## Backlog reviews, Todo pulls

The state and the milestone together say where an issue sits:

| State                        | Milestone         | Meaning                                                                    |
| ---------------------------- | ----------------- | -------------------------------------------------------------------------- |
| Backlog                      | none              | a spec awaiting the operator's review — the inbox                          |
| Backlog or Todo              | other parking     | **parked**: hidden from the operator's project view, bar `Curator pending` |
| Backlog                      | `Session pending` | an advisor session's filed tasks, under its in-tab review; short-lived     |
| Backlog                      | `Curator pending` | the curator's current batch, still in its pool; short-lived                |
| Todo                         | none              | reviewed and dispatchable; the body is frozen                              |
| In Progress, In Review, Done | —                 | the session state machine, unchanged (see `linear-automation.md`)          |

**The operator's move from Backlog to Todo is the approval.** The
scheduler never makes that move, nor does any session on its own
judgment: the curator's one-at-a-time move executes the operator's
tick in its tab (see `linear-curator.md` → "The curator owns
review"), and an advisor
session's `ratify-staged` batch executes the operator's final answer in
its own. That single-writer rule is why "state is Todo" proves
approval with no reaction read. **Withdrawal** is the reverse move. A
**fold into a Todo body drops it back to Backlog**, because the body the
operator approved is no longer the body on the issue.

**The dispatch gate is two checks: state Todo, and unblocked**; no
reaction plays a part. An
unresolved comment thread on a Todo issue is *not* a refusal, since only
the operator may make that move (operator, 2026-10-21). The **fold
protocol**: fold the comment into the body, **reply in that comment's
thread** saying what changed and where it landed
(`linear_patch.py comment --reply-to <comment-id>`), then resolve the
thread with the reply as its resolving comment. A resolved thread
therefore means addressed-and-how, never approval. A fold whose reply
fails **leaves the thread open**, because a resolved thread with no
answer reads as approval with nothing behind it. The operator's **Next**
view is the
unblocked Todo; it is Linear's server-side blocker filter, which is why a
dispatch hold is expressed as an edge — the scheduler's proposal, the
curator's write (see `linear-filing.md` → "Blocking relations").

## Parking an issue

An issue stamped with a parking milestone — `Session pending` for an advisor
session's tasks under review — is **parked**: filed so it is not lost,
deliberately *not* in the inbox or the queue. A plan session's ratify review
sets **state `Backlog` plus the milestone, in the creating call** (per
`linear-echo.md` → "State and parent belong in the CREATING call"); any other
filing skill files Backlog with no milestone. **Promotion is one write, the
milestone clear**, which lands the issue in the inbox for the operator's review.
Nothing about parking places or implies a blocking edge — see `linear-filing.md`
→ "Blocking relations". A Backlog filing is already out of the queue by state;
the milestone is what keeps a filer's own output out of the operator's **inbox**
until it has been reviewed.

**A parking milestone means "not yet reviewed", never "not now"**
(operator ruling, 2026-10-23: nothing sits in a giant backlog). Who
resolves a filing splits by the filer's tier:

- **An advisor-tier session** (architect) resolves its
  own proposals before it closes: they
  stage under `Session pending` and are ratified in that session's tab,
  its close gate leaving none behind. It messages the curator the numbers
  when it files and again when the final yes moves the set to Todo (or a
  task is rejected). **Only a plan session parks**: `linear_issue.py create`
  refuses the milestone from a task, a chore or an unset role.
- **An executor session** (`task`, `chore`) never holds a review: its
  follow-ups and meta filings land in the inbox (Backlog, no milestone, one
  message to the curator; its trims it files
  not at all — see the trim-lever pipeline in `linear-automation.md`),
  where the curator reviews
  them with the rest of the pool.

**`Session pending` is never promoted by the scheduler or the
curator.** It is the unified
staging lane for every advisor session's filed tasks — a plan
session's design or survey — so the
operator reviews them in one place, in the
filing session's own tab, through the shared `ratify-staged` skill:
one checkbox per task, and once every task is ticked and uncommented
one review pass reads the set, then the session clears the milestone and
moves the whole set to Todo in one batch. It is **short-lived by
design**: a count at bootstrap is a session that died mid-review, and the
count-and-offer line is the backstop — offer to resume that session,
never promote its tasks around it.

**Where an advisor session's spec lands, and the record of what it filed.** At
the filing yes, before the first create, the session posts the agreed spec
verbatim, task list included, as **one comment on its governing issue**
(`linear_patch.py comment`); a design written into the governing issue's body
itself gets no comment. Each task is then filed as a **sub-issue of the
governing issue**: `linear_issue.py create` with `--parent ENG-###` resolves the
parent and sends `parentId` in the one `issueCreate`, so a filing costs no
second write, and a parent that does not resolve refuses before anything is
filed, since a half-parented set is worse than none. The **sub-issue relation is
the filing record**; a reject shows as a canceled child. `ratify_staged.py`
takes `--parent` in place of `--ids` on `ask`, `review`, `approve` and `gate`
(and narrows `list` to it), so a session that died mid-review resumes from its
issue number alone. The curator's architect spin-off takes no parent: it is the
future parent.

The governing issue closes **Done with its sub-issues still open**,
which holds because the Engineering team's `autoCloseParentIssues` and
`autoCloseChildIssues` settings both read `null` — unset, and Linear
treats an unset auto-close as off (read from the GraphQL `Team` type,
2026-10-29). Turning on the child setting would close every open task
when its governing issue goes Done. Sub-issues are ordinary members of
every pool: the pool reads' hand-written filters carry no parent clause
(only `--parent` adds one), and a Backlog child is returned by the same
read the inbox uses (checked on 2026-10-29 against three Backlog
sub-issues, which only their milestones kept out of the pool).

**Every bootstrap says each parked count out loud.** Parked must be
invisible to the queue without being invisible to the operator, and a
count is what keeps those two apart: an issue nobody can see is an issue
nobody can promote. A genuinely urgent stray — a broken guard, a verb
that is actively hurting — is promoted on the spot rather than waiting
for the daily rhythm.

## What the review refuses

**A blocked issue is never a fold input**, because `/merge-tasks` does
not carry an inherited blocking edge silently — it re-proposes it, and
drops it unapproved — so folding an edge-held issue would rewrite or lose
a human-placed edge.

**The review is a necessity gate, and it closes on doubt.** A pool
member that cannot name a concrete recurring cost larger than its
landing-plus-ratification cost gets the curator's cancel
recommendation, with the reason; the operator's drop comment closes it
`Canceled`. A kill candidate's body is read, because the cost a kill
turns on lives there. The asymmetry is what decides doubt: a wrongly
closed issue's cost resurfaces when it recurs and is measured again —
in the next day's digest — while a wrongly kept one spends a session
and an operator ratification on noise. Meta filings otherwise compound,
because nothing ever declines one. **Doubt means doubt the issue is
worth doing, never "not this week"**: deferral is not a kill reason,
and an inbox the operator cannot keep up with is the signal to kill
harder, never to re-park.

## Which milestones park, and which do not

The project's milestones split into two kinds, and only one kind parks.
**Parking** milestones — `Session pending` and `Curator pending` —
mean "filed, not yet reviewed", and an issue
carrying one is read as parked by every rule here, in
`linear-automation.md` and in `linear-curator.md` → "The curator owns
review", with one exception:
`Curator pending` marks the curator's own batch **under** review, so
its issues stay in the curator's pool. It keeps the parked rhythm:
it is counted out loud at every bootstrap, and only the curator's own
tick or sweep clears it, never the scheduler. `Follow-ups` is struck:
filers land in
Backlog and message the curator, and the milestone is deleted once what
it still holds is cleared. The rest —
`Integrations`, `UX features`, `Hardening`, `Mechanisms` — are ordinary
**delivery** milestones grouping pullable work; an issue under one of
those is queued like any other and is *not* parked.

Say which kind you mean when you write a rule against "a milestone",
because the two behave oppositely. The distinction is by **name**, not
by any field Linear exposes, so it lives here rather than being
derivable — and the parking names are the closed set.
`Trim levers` retired with the per-session lever filing and is in
neither kind: startup no longer counts it, so its residue of open
levers is disposed of by hand in the curator's session (folded into one
inbox batch or closed with reasons), which then closes the milestone.

One place the two kinds *do* behave alike, which is easy to misattribute:
`board_batch.py list` drops **every** milestoned issue by default, delivery
milestones included (`--include-milestoned` opts back in). The default separates
the inbox and the queue from the parked lanes, without implying a delivery
milestone parks anything. A hand-rolled read that skips the tool does not
inherit it.

**Anything required for launch, or that could result in a program
update, is never left under a parking milestone**: it sits in the
un-parked Backlog at High or above for the operator's review (operator
direction, 2026-10-23).
