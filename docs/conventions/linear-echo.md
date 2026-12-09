# Linear write paths and the echo budget

The field-only write path, the zero-echo append, fold and tick paths,
and the per-issue, per-session echo budget with its structural floor.
Split out of
[`linear-automation.md`](linear-automation.md).

## Field-only writes go through `board_batch.py`, not the MCP

There is one way to make the echo vanish entirely, and it is to leave
the MCP. Linear's `issueUpdate` returns whatever the caller **selects**,
so a mutation selecting `success` alone returns a single boolean:

```sh
python3 .claude/tools/board_batch.py fields --updates <file>
```

Use it for **every non-body issue field** — priority, state, parent,
milestone, labels, assignee, and **title**. (Relations are not issue
fields; they are a separate mutation pair, so adding or removing a
blocking edge is the `edges` subcommand below, not `fields`. Passing a
relation key to `fields` is rejected.)

**`title` is on that list**, so a retitle never takes an MCP
`save_issue`, which echoes the **entire stored body** back to write a
short string — worst on a fold body, the issue most likely to need a
retitle (one such echo overflowed the tool-result cap at 116,512
characters). Two notes on its shape: the
id-shaped refusal does **not** apply (a title is prose, so the
whitespace heuristic that protects `milestone` and `assignee` would
reject every real value), and unlike a milestone a title **cannot be
cleared**, so `null` or blank is refused rather than sent.

One scheduler
session made 21 writes of which **17 touched no body at all** (a
priority change, three parent/state/priority moves, eleven milestone
stamps, one relation removal) and paid roughly **40k** echoing bodies to
confirm changes that fit on 17 lines. The same session then cleared four
priorities through a throwaway script for about **60 tokens** of output
carrying identical information.

Its `list` subcommand is the same trade for reads: a compact
`number | priority | title` listing measured ~600 tokens where the MCP
`list_issues` equivalent measured ~11k, on a call the planning and
filing skills make every pass. **Verifying one write is `read`, not
`list`**: `board_batch.py read ENG-### …` prints state, milestone,
priority and title on one line per named issue, with the listing's
`[blocked by …]` marker when a blocker is live, where confirming one
milestone through a listing measured 3.8k for 128 parked issues. Its
resolver re-reads a number the project filter missed once, after a
short wait, because a just-filed issue lags that filter; `edges` on a
fresh issue goes through the same lookup.

**ANCHORED body edits stay on the MCP `patch` path**, and that is a
deliberate boundary rather than an unfinished job. Linear's API has no
patch primitive — `description` is a whole string — so a Python
body-writer would have to fetch, apply locally, and write back
**wholesale**. For an anchored edit that reintroduces the round-trip
corruption hazard documented in `linear-patch.md` → "Write-mangle rules
for every body you file", and it throws away the part worth keeping: the
MCP `patch` does anchor matching with **atomic abort on ambiguity**,
safety that has correctly refused writes whose anchor matched two
locations rather than guessing.

**An `append` is the exception, and the distinction is anchoring.** An
append has no anchor, so there is nothing to match ambiguously and
nothing for an atomic abort to protect — "add at the end" is well
defined against any stored body. So it may leave the MCP:

```sh
python3 .claude/tools/linear_issue.py append --id ENG-### --file <path>
```

That matters most exactly where the MCP costs most. The echo is a fixed
cost per call against the body **as it now stands**, and an append
*grows* that body — so each write echoes everything the previous ones
added, and the cost is **quadratic in the number of appends, not
linear**. "Fewer calls" is the usual answer and often has no purchase
here: one scheduler session made six appends to a single accumulating
issue as decisions arrived across hours, echoes growing to 6.2k, 6.9k,
7.1k and twice 7.7k — five of that session's seven largest single
results, all the same issue, roughly 35k combined. Each append recorded
something that had just arrived from another session, so deferring one
risked losing it to a restart.

Reach for the tool once a session's appends to one issue exceed two.
`linear_issue.py` does the read-modify-write inside its own process for
an arbitrary issue, and its `find` subcommand is the
title-only projection the MCP does not offer — a compliant dedup probe
with `limit: 5` still returns five whole issue objects (~1.9k) to answer
a question the five titles answer alone.

**A FOLD is the second exception, and it is the primary path for one.**
A `merge-tasks` fold assembles its ops as a file, so passing them through
the MCP costs *two* body-sized transits — reading the ops file into
context, then the MCP's echo of the survivor's whole stored body. Both go
away by handing the path to the committed writer:

```sh
python3 .claude/tools/linear_patch.py patch --ops <path> ENG-###
```

`patch` is a subcommand, the identifier is positional, and `--ops` takes
the ops **file path** — the tool reads it in its own process, which is
what makes the fold zero-echo rather than merely fewer calls.

Measured on one fold: the ops file was **≈9.5k** (that session's
second-largest result) and the `save_issue` echo **≈10.4k** (its
largest), with 24 `save_issue` calls totalling 35.1k as the session's
costliest tool. A later fold's ops file reached **≈53k** — 148 KB of
folded bodies — where reading it to pass it through was not merely
expensive but infeasible.

**The safety argument survives the move**, which is why this is not a
carve-out from the paragraph above: the tool applies the same ops with
the same anchor matching and the same atomic abort, refusing the whole
sequence if any single op cannot be applied. It also accepts the MCP's
argument spellings (`old_string` / `new_string`, `from` / `to`) as
aliases, so an ops file assembled for either path applies unchanged —
which it did not always: a fold was once rejected on its first op with
`'replace' needs a string 'text'`, after the fold had been composed.

**A CHECKLIST TICK is the third exception**, on the same footing as the
fold: `linear_issue.py tick` keeps the refusal, in its own form — a box
text matches exactly, else by prefix, and must match as many boxes as it
is named, never sharing one with another text — and sends back the stored
body with only the box markers changed, so no text is rebuilt by hand. Its
state move (never out of Done / Canceled) rides the same write. Its
concurrency is `append`'s: an edit landing between its read and its write
is overwritten, since the API has no conditional write.

**And a fold's CANCELS are not body writes at all.** Canceling a
non-survivor through `save_issue` re-echoes its whole body to change one
enum — ≈6.0k for one cancel plus ≈6.1k for the `get_issue` before it, and
roughly **33k** for a survivor whose body had reached 130 KB. Cancel them
through `board_batch.py fields` in a single call. The `duplicateOf`
marker is dropped with the echo: it is not an issue field, and the
survivor's `# Part` headings already name every folded issue.

`edges` is covered under `linear-filing.md` → "Blocking relations" —
it executes an operator's decision and is never called by automation.

## The echo budget is per issue, per **session** — not per skill

"Fewer calls" is easy to satisfy inside one skill and still lose, because
a single issue is touched by **two** skills across a worktree session:
`init-pr` reads the body and moves it to In Progress, `review-pr` moves
it to In Review at the handoff. On the MCP, each of those echoed the
entire body (both have since moved to zero-echo tools).

One measured session paid **24.5k across three calls on one issue** —
`get_issue` 8.2k, `save_issue` 8.2k, `save_issue` 8.1k, the top three
single results of the run — for three state transitions. Every skill
involved was individually compliant. Nothing budgeted the handoff.

So the budget is **per issue, per session**, with three consequences that
each skill must honor:

- **`init-pr` has already read the body**, so `review-pr` must **not**
  re-`get_issue` it. Work from what the session already holds.
- **A write that changes nothing is skipped.** If the state is already
  correct, don't re-assert it just because a step says to set it.
- **Fold a state transition into a write you are already making** rather
  than issuing it on its own.

**The nominal budget is three writes on the worktree's own issue**: In
Progress at `init-pr` bootstrap, ticks-plus-state at `review-pr`, and In
Review at the merge-queue handoff. Stating the number is what makes an
overrun *detectable* — without one, a session can have the MCP writer as
its second-costliest tool while every individual skill step is
compliant, which is exactly how ≈20k went unremarked. `review-pr`
reports the count in its summary, so a fourth write is visible rather
than merely regrettable.

**Count writes and ECHOES separately — they are no longer the same
number.** Of those three, only the second echoes: the bootstrap moves
the state with `linear_patch.py state` and reads the body to a file, and
the In-Review transition goes through `board_batch.py state`. So the
nominal profile is three writes and **one** echo, dropping to zero on
an issue with no checklist (nothing to tick, so nothing to write at
step 3).

One fourth write is **sanctioned**: an issue rewritten mid-run by an
operator scope reframe. That recurs whenever direction changes during
implementation, and naming it here is what stops a legitimate reframe
reading as an overrun.

Two concrete call sites the rule above catches, both measured:

- **Don't re-fetch a body a write just returned.** A state-only
  `save_issue` returns the complete issue, so a `get_issue` right after
  it buys the same payload twice — two ≈1.1k echoes for one body. Read
  the description out of the write's response.
- **Batch checklist ticks into one call, at the end.** One run made four
  `save_issue` calls (≈1.4k, its largest MCP cost), each re-echoing the
  whole body for a one-field write; two were separate checkbox ticks that
  belonged in a single `patch` with two ops. Accumulate the ticks and
  write them once. The **state** transitions are load-bearing and stay
  where they are — it is the per-item ticking that batches.

**The consolidated-spec case is the expensive one.** The larger the
survivor body a `/merge-tasks` consolidation produced, the more *every*
later transition on that issue costs — so a heavily-folded issue is
exactly where re-reading its body is least affordable.

Two generalizations of the checklist rule, both measured:

- **Accumulate a session's `patch` ops for one issue and issue them
  together.** The batching rule above reads as being about repeated
  *ticks*, so it gets skipped for writes of different kinds — but the
  echo does not care what an op says. One run made a mid-session
  narrative append and a later set of box-ticks as two separate `patch`
  calls on the same issue, ≈3.9k avoidable and about a quarter of that
  session's largest sink. A `patch` array takes up to 50 ops; hold them
  until you have them all. The genuine exception is a write **gated on a
  different event** — In Review is gated on CI going green, so it cannot
  fold backwards into a write made before that was known.
- **One call carries priority, body and relations together.** A
  priority-only `save_issue` echoes the whole body for a one-field write,
  and one planning run made ~17 of them, several on issues that took a
  second save within the hour. When a filing decision sets more than one
  thing, set them in a single call rather than one call per field.

**The worst measured case was a scheduler session: 97 `save_issue` calls,
≈164k.** Its top five results were all late folds onto the same
aggregated survivor body. A burst of peer folds is the shape to watch —
several handoffs for one issue arriving within minutes, each taking its
own echo. Buffer them and write once.

**Consolidation has a RECURRING cost, not only a one-time saving.**
Because the echo floor is a function of **body size**, folding issues
trades a one-time merge saving for a per-session tax on every later
transition against the survivor — and the survivor's body is by
construction the largest. Measured: four unavoidable round-trips on one
consolidated issue cost **≈30k**, the biggest concentrated sink of that
run, with every individual call compliant — the bootstrap write, one
justified `get_issue` (a scheduler session had rewritten the body after
the snapshot), the checklist-tick write, and the In-Review write. The
documented lever is "fewer calls", and there were already only four. On
that body a **state-only** transition cost ≈7.6k.

Scoped honestly, because two of those four have since moved: the
In-Review transition now goes through `board_batch.py state` and body
appends through `linear_issue.py append`, both zero-echo. What remains
size-dependent is the anchored `patch` write and any `get_issue`. So the
tax is smaller than 30k today, and it still scales with the body.

Two consequences at fold time: a very large survivor body is a reason to
prefer `patch` over a full-body write, and to **skip any transition
whose state is already correct**. That second one is prescribed generally
elsewhere; a consolidated body is where it pays most.

**None of this argues against `/merge-tasks`.** Folding is correct, and
the one-task ruling makes it *more* common — which is exactly why the
recurring side belongs in writing rather than being rediscovered per
session.

**Relations and state belong in the CREATING call.** `blockedBy`,
`blocks`, `relatedTo`, `parentId` and `state` are all accepted at
creation, so a filing that sets any of them and then issues a second
`save_issue` to add them has bought a second full body echo for nothing.
One measured session filed a single issue in two writes for exactly this
— a create, then a follow-up purely to attach `blockedBy` (≈2k). There
is no ordering constraint to respect: file it complete.

### The floor is structural — on the MCP path

This is the single most recurrent observation across mined sessions
(six entries), and most of it is **not** a trim target, which is why it
is recorded here rather than treated as a bug to fix:

- Two *mandated* state transitions on a large consolidated body cost two
  full echoes (≈1.8k–2.4k each) with **zero body sent**. Three sessions
  independently confirmed their writers were individually compliant with
  no within-skill lever left.
- Some pairs genuinely **cannot** be collapsed. One session's two tick
  writes were forced apart because a scheduler session appended mandate
  checkboxes *after* `init-pr` had read the body, so the second batch was
  invisible until the first write's echo returned it. Structural, not
  indiscipline.
- The accumulator cost **compounds rather than being flat per write**.
  Five touches on one issue measured ≈53k, and per-touch cost rose
  monotonically — 8.4k read, then 9.7k, 11.0k, 11.5k, 12.4k appends —
  because each append enlarged what the next would echo.
- **Durability can outrank the echo, and does.** One scheduler session
  measured ~25k on a single growing survivor and *rejected* the
  buffer-and-write-once fix for the operator-directed case, with reason:
  the parts arrived hours apart in separate turns, and incremental
  write-back is what makes an abrupt close lose nothing. Do not "fix"
  that one.

So: assume a floor of **two full echoes per issue per session** on a long
consolidated body — and read that as the floor **on the MCP path**,
which is the only place it still binds. The lever that actually removes
the cost is a write path that does not echo the body at all, and for
three shapes it now exists: non-body field writes go through
`board_batch.py`, body **appends** and title-only searches through
`linear_issue.py`, and the high-volume filing pipelines have their own
carve-out (`linear-patch.md` → "Carve-out: a high-volume automated
pipeline may bypass the MCP"). What remains on the MCP, and is
therefore still floored, is the **anchored** body edit — where `patch`'s
ambiguity abort is worth what the echo costs.

Say that precisely rather than as a general claim about the API. An
earlier reading of this section concluded the only lever was upstream of
anything the repo could edit, which was true of the MCP path and false
of the API, and would have left this section asserting two incompatible
things once the tools landed.

**The old two-echo floor within `review-pr` is now ZERO, and that is a
correction rather than a nuance.** The reasoning that produced it still
holds — `review-pr` folds the In-Progress move into the box-tick write,
an issue with no checkboxes has nothing to fold it into, and the
In-Review move is gated on CI going green at a different point in the
flow so it cannot fold backwards — but it counted **writes**, and what
this section is about is **echoes**. The In-Review transition now goes
through `board_batch.py state`, which echoes nothing. So on a
checklist-free issue `review-pr` makes no echoing write at all, and on
one with a checklist it makes exactly one.

Do not re-derive the old pair as fixable waste; it was fixed. The
bootstrap write no longer echoes either: `init_pr_bootstrap.py` moves
the issue with `linear_patch.py state` and spills the body to a file
with `linear_patch.py read --out`, so the spec reaches context once,
as a file the session reads to plan and slices thereafter.

Two techniques worth keeping, both measured working:

- **Bulk checkbox ticking is three `patch` ops, not one per box.** A
  `replace_all` on the bare open-box prefix, plus one flip-back per box
  that must stay open, ticked **56 of 58** boxes in a single atomic
  anchor-based call.
- **Anchor on the prose *preceding* an `ENG-###` mention.** That successfully
  ticked a tag-bearing checkbox, avoiding the full-body rewrite the anchor rule
  (`linear-patch.md` → "Anchors must match the *stored* text") would
  otherwise force.
