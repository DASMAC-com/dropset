---
name: merge-tasks
description: Consolidate several Linear issues into one, given their numbers. Folds each non-survivor's body into the lowest-numbered survivor as a labeled # Part section (preserving every Fingerprint), carries a legacy Touches line forward as one consolidated union when the folded bodies have one (the field is retired, so nothing invents one), carries relatedTo append-only while surfacing every inherited blockedBy/blocks as a proposal for the user to approve (blocking is human-curated), applies the Claude: prefix when every issue is meta-work, and cancels the folded issues through the zero-echo field batch. Every write is zero-echo: title via merge_tasks.py head, body via linear_patch.py, edges and cancels via board_batch.py. Files no collision links — the automated file-overlap machinery is retired. Confirms the plan via AskUserQuestion before any write. The deterministic parsing/assembly lives in the merge_tasks.py tool.
user-invocable: true
---

# `merge-tasks`

Consolidate several Linear issues into one — codifying the
manual fold done by hand (e.g. rolling a cluster of
`Claude:` agent-infra issues into a single mega-task). The
**deterministic** parts (number parsing/dedup, survivor
resolution, body-section assembly, the `**Touches**:`
union, and the `Claude:`-prefix decision) live in the
committed Python tool `.claude/tools/merge_tasks.py` (per
`CLAUDE.md` → "Skill tooling"); the skill drives the board-tool
reads and writes around it.

**The main caller is the curator's inbox review**, folding
coupled pool members into **small themed batches** — so the
`Claude:`-prefix decision and the size bound below are on the hot
path rather than being edge cases. A survivor carries **no
blocking edge**: nothing serializes the batches.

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
after its last write (the startup purge's `scratch` bucket, removed at
the auditor's purge ask).

<!-- render:end task-scratch -->

## Input

<!-- render:begin pr-target -->

**The planned PR size is the dev config's, one value per kind of task**: read
the first for a Claude task (a title carrying the `Claude:` token), the second
for any other, and plan each PR at or under it:

```sh
python3 .claude/tools/dev_config.py get breakdown.pr_target_lines_claude
python3 .claude/tools/dev_config.py get breakdown.pr_target_lines_product
```

It binds when work is planned, never on a PR in flight, and no session asks
about size at review or whether to review, split or go on: a PR past it goes
into the regular review. A task's `**Estimate**` line past its value is said to
the curator, who decides whether it splits before it starts.

<!-- render:end pr-target -->

The issue numbers to merge — bare (`615`) or tagged
(`ENG-615`), in any order, **deduped**:
`/merge-tasks 615 622 623 624`. The **survivor** (the issue
the rest fold into) defaults to the **lowest-numbered**;
to override, the user names one explicitly (e.g. "merge
622 623 into 624").

## What it does — and does not

- **Append-only on relations, and it never carries a
  blocking edge unasked.** It unions `relatedTo` onto the
  survivor freely and never clears an existing edge. An
  inherited `blockedBy` / `blocks` is a **proposal** shown in
  the step-4 plan — carrying it would be the automation
  redirecting a human-placed edge onto an issue the human
  never judged it against (per `CLAUDE.md` → "Blocking
  relations").

- **Never drops a `**Fingerprint**:` line** — each folded
  body is preserved verbatim under its `# Part` heading, so
  the per-lever dedup keys all survive.

- **Carries a legacy `**Touches**:` line without inventing
  one.** The declared-scope glob field is **retired** — no
  filing emits it any more
  (`docs/conventions/linear-filing.md` → "Structured filing
  fields"). Issues filed before that still have one, so when
  any folded body carries globs the merged issue keeps a
  single consolidated line holding their union, and when none
  does it gets no line at all. Never add globs by hand to
  give it one.

- **Confirms before any write** (see step 4). Nothing is
  mutated until the human approves the plan.

- **Won't grow a survivor past the point of being
  readable.** When the survivor's body is already large (past
  roughly **20KB**, or a dozen-plus `# Part` sections), say so
  at the step-4 confirmation and recommend **splitting**
  rather than growing: land what's there, or keep the
  aggregate's detail in a repo doc with the issue carrying
  only pointers and the `**Fingerprint**:` lines.

  The reason is **human**, not mechanical. An earlier version
  of this rule rested on cost and transcription risk — every
  fold re-emitting the survivor's entire description. That was
  wrong: a patch ops file lets a fold add a `# Part` without
  re-sending the body, applied atomically (no corruption
  risk) — see `docs/conventions/linear-patch.md` → "Partial
  edits". The advice survives anyway on the
  merit that actually matters: a 28KB issue with a dozen
  `# Part` sections is a bad artifact for a human to read,
  prioritize, or scope a PR from, however cheaply it was
  assembled. Recommend the split for that reason, and don't
  claim a cost argument that no longer holds.

  **The `Claude:` meta class is size-bound too** (operator
  rule, 2026-09-11): meta work folds into
  **small themed batches of roughly 4–5 parts**, so this
  warning fires on a `Claude:`-prefixed survivor exactly as it
  does on any other.

  The exemption's own reasoning is what fell. It rested on a
  scheduling claim — that at most one meta task ever runs in
  flight, since they all contend on the same skill files, so a
  second issue buys no parallelism and costs a merge conflict.
  The contention is real; what changed is its price relative to
  the alternative. Session cost is roughly **quadratic in
  session length**
  (`docs/conventions/context-economy.md` → "Session length is
  itself a cost lever"), so serializing meta work into one
  unbounded batch buys that quadratic in exchange for avoiding
  a **rebase** — which inside a short session costs cents. The
  measured counterexample is the ENG-1194 batch: the whole
  parked pool in one issue, worked in a 19-hour, \$409 run.
  Churn speed through the self-improvement loop still matters
  most, and small batches are now how it is bought.

  The readability argument above therefore applies to meta work
  as well, rather than being outweighed by it. The **coherence
  floor** is untouched and still binds absolutely: meta work
  never folds together with product code, and a set that must
  land as one PR is never scattered — it splits into
  *sequential* PRs instead of growing past a short session.

## Steps

**1. Resolve the survivor and the deduped set.** Pass the
user's tokens to the tool (add `--survivor N` only if the
user named one); it parses, dedups, and picks the survivor:

```sh
python3 .claude/tools/merge_tasks.py plan 615 622 623 624
```

It prints `{"survivor": "ENG-###", "ids": [...]}`. If the
user named a survivor, append `--survivor <number>`. The
tool errors if fewer than two distinct issues remain.

**2. Fetch the bodies with the tool.**
One bare command reads every body over GraphQL **in its own
process** and writes the file step 3 consumes:

```sh
python3 .claude/tools/merge_tasks.py fetch --survivor 615 \
  --out <scratch>/merge-tasks.json 615 622 623 624
```

It prints identifiers and a byte count — never a body. **No
body transits context at any point in this step.**

That is the whole reason it exists. Folded bodies used to
transit context roughly **three** times per fold: once as
each `get_issue` echo, once as the hand-written `Write`
composing that same JSON, and once as the `Read` of the
generated ops. About **50k of one scheduler session's ~135k
output** was body re-emission. This removes the first two —
measured on a real pair, 68KB of body handled at zero
context cost.

The third is **structural and stays**: the ops go through
`linear_patch.py patch`, whose anchor matching with atomic
abort is load-bearing safety. It shrank anyway: a fold is
appends only, save a `replace` of the survivor's
`**Touches**:` or `**Grows**:` line.

**Relations are a separate read.** The tool fetches bodies,
not relations. When the fold has to carry
`blockedBy` / `blocks` / `relatedTo` (step 3's union below),
one call prints a line per relation, no body:

```sh
python3 .claude/tools/linear_issue.py relations ENG-615 ENG-622 ENG-623
```

Skip it when no issue in the set has relations worth carrying.

**3. Assemble the merged issue.** Run the tool over the file
step 2 wrote, passing **both** `--out` and
`--ops-out` so neither large payload is echoed to stdout
(per `CLAUDE.md` → "Context economy"):

```sh
python3 .claude/tools/merge_tasks.py assemble \
  <scratch>/merge-tasks.json --out <scratch>/merge-body.md \
  --ops-out <scratch>/merge-ops.json
```

It returns the metadata inline — `title`, `touches`,
`grows`, `estimate`, `all_meta`, `cross_area` — plus a path to each of
the two ways it expressed the fold:

- **`patch_ops_path`** (+ `patch_ops_count`) — the fold as
  Linear `patch` operations: one `append` per `# Part`
  section, plus one `replace` deleting the survivor's
  `**Touches**:` (legacy), `**Grows**:` or `**Estimate**:`
  line, when it carries one, before the consolidated one is
  appended.
  A malformed stored `**Grows**:` or `**Estimate**:` line stays
  verbatim, listed in `grows_malformed` or `estimate_malformed`.
  **Prefer this.** The
  ops carry only the *folded* bodies, so the survivor's own
  text — 28KB is unremarkable — is never re-sent at all.
  `null` when no safe anchor exists, with
  `patch_fallback_reason` naming the rule it tripped (two
  such lines, an `ENG-###` in the anchor, or over
  Linear's 50-op cap).
- **`description_path`** — the whole merged body, the
  wholesale fallback for exactly that case.

The merged body is the survivor body + each non-survivor
folded as a `# Part N — <title>` section (every fingerprint
preserved, a consolidated `**Touches**:` line only if some
folded body had one, every `**Grows**:` summed per path into
one, and every `**Estimate**:` summed into one line); the `title`
carries the **`Claude:`** prefix when `all_meta` is true (per
`CLAUDE.md` → "Claude: meta-work prefix"), and `cross_area`
is set when the merge mixes meta-work with product code.
Neither payload ever transits context as a tool result — in
step 5 you `Read` whichever file you're going to use.

Union the relations yourself (a plain set union the tool
doesn't need the network for): collect every
`blockedBy` / `blocks` / `relatedTo` id across all the
fetched issues, and **drop any that point at one of the
issues being merged** (a folded issue must not end up
blocking the survivor).

Then split what remains, because the two kinds are not
carried the same way:

- **`relatedTo`** transits freely — it gates nothing, so
  carrying it forward costs nothing.
- **`blockedBy` / `blocks` do not transit silently.**
  Blocking is **human-curated** (`CLAUDE.md` → "Blocking
  relations"), and carrying an inherited edge onto the
  survivor is the automation **redirecting a human-placed
  edge** onto an issue the human never placed it on — one
  with a wider scope than the edge was ever judged
  against. So treat every inherited blocking edge as a
  **proposal**: list it in the step-4 plan, naming which
  folded issue it came from, and pass it only for the ones
  the user approves. Unapproved edges are recorded as prose
  in the survivor's body (`**Suspected dependency**: …`), so
  the ordering claim survives the merge even when the edge
  doesn't.

**4. Confirm the plan — via `AskUserQuestion`.** Before any
write, show the plan and wait for the go-ahead (the same
TUI-selector pattern the other skill handoffs use):

- the chosen **survivor** and the issues folding into it,

- the consolidated `**Touches**:` union — **only when a folded
  body carries a legacy one**. The field is retired, so a fold
  of post-retirement issues has no union to show and this line
  is simply absent,

- the resulting title (note when the `Claude:` prefix is
  applied),

- every **inherited blocking edge** (per step 3), each
  naming the folded issue it came from, so the user can say
  which carry over to the survivor — the default for any
  edge not explicitly approved is **not carried**, and

- a **cross-area warning** when `cross_area` is true — the
  issues span unrelated surfaces (meta-work mixed with
  product / on-chain code), so the merge may not be
  intended; surface it so the user can confirm, and

- an **oversized-survivor warning** when the merged body
  exceeds roughly **20KB** — per "What it does — and does
  not" above, a survivor this large stops being a readable
  artifact for whoever has to prioritize it and scope a PR
  from it. Name the size and recommend **splitting** instead
  of growing; that makes "cancel" the honest default for this
  one case, so say which way you'd go.

  **This warning applies to a `Claude:`-prefixed survivor as
  well.** The old skip-for-meta exemption is retired (operator
  rule, 2026-09-11): meta work is now size-bound like everything
  else, at roughly 4–5 parts per batch, so an oversized meta
  survivor is exactly the case worth flagging. See "What it does
  — and does not" above for why the one-in-flight reasoning that
  justified the exemption no longer holds.

Offer "yes, merge" (**first**, the recommended default) and
"cancel". Proceed only on an explicit yes.

**5. Write the survivor, then cancel the rest.** On
approval:

- **First, before any other write**, the new `title` through the tool,
  naming every issue in the merge:

  ```sh
  python3 .claude/tools/merge_tasks.py head \
    --survivor 615 --title <title> 615 622 623 624
  ```

  A Todo survivor moves back to Backlog in that write (`LEFT TODO`):
  a fold changes a ratified body, so it reaches Todo again only on the
  operator's tick; say so in the step-6 report. A refusal (an issue
  started, closed, `Session pending` or holding a live session) stops
  the merge with nothing written.

- Then the `relatedTo` union (`board_batch.py edges --related --pairs <file>`, a
  `[{"blocker": "<survivor>", "blocked": "<other>"}]` list), and **only
  the blocking edges the user approved** in step 4, by the same
  `edges --pairs <file>` without `--related`.

  **Apply the body through the patch tool.** When step 3
  reported a `patch_ops_path`, hand that path straight to the
  committed writer — never `Read` the ops file:

  ```sh
  python3 .claude/tools/linear_patch.py patch \
    --ops <patch_ops_path> <survivor>
  ```

  Note the shape: `patch` is a **subcommand**, the identifier is
  **positional**, and `--ops` takes the ops **file path** (the
  tool reads it in its own process — that is what makes this
  zero-echo).

  It applies the ops and prints only a size, so neither the
  ops file nor the survivor's stored body enters context (one
  fold's ops file reached **≈53k**). Anchor matching and the
  atomic abort refuse the whole sequence if any single op
  cannot be applied.

  **A fold is appends only, save a field line.** A `replace`
  deletes the survivor's `**Touches**:` (legacy),
  `**Grows**:` or `**Estimate**:` line, emitted only when the
  survivor carries one, before the union or the sum is
  appended.

  **Fall back to wholesale** when `patch_ops_path` is `null`:
  hand `description_path` to the writer, which prints one
  line:

  ```sh
  python3 .claude/tools/linear_patch.py body \
    --file <description_path> <survivor>
  ```

  `patch_fallback_reason` says why the anchor couldn't be made
  safe; relay it in the step-6 report so a recurring cause is
  visible rather than silent.

- **Cancel the non-survivors through the zero-echo field
  batch, in one call**:

  ```sh
  python3 .claude/tools/board_batch.py fields \
    --updates <scratch>/cancel.json
  ```

  with `{"<number>": {"state": "Canceled"}}` per non-survivor. If it fails
  partway, re-run this call alone: `head` refuses a set holding a canceled
  issue.

  **The `duplicateOf` marker is dropped deliberately.** It is
  not an issue field, so it cannot ride `fields`, and the
  survivor's `# Part` headings already name every folded issue
  — which is the same information, in the artifact a reader
  actually opens. Do not reintroduce a body-echoing write to
  restore a marker the body already carries.

**6. Report.** One line: the survivor (with its final
title), the issues folded in and canceled, and which
inherited blocking edges were carried (and which were left
as prose).

**No collision step.** Nothing records overlap — the
automated file-collision machinery is retired, and so is the
declared-scope field it read. A survivor whose scope has
obviously widened is worth a line in the report as prose,
since it is a signal for the next consolidation pass, but it
produces no relation write. Reconciling overlap is
scheduler work.

## Notes

- **This skill is how aggressive folding lands on the
  board.** The filing/audit default is to file the **fewest
  coherent PRs** (`docs/conventions/linear-filing.md` →
  "Fold coupled findings into one issue"); when coupled
  issues nonetheless landed separately, `merge-tasks` folds
  them back into one, usually on a scheduler session's
  proposal. The **coherence floor** — never fold
  across separate apps, languages, or deploy units — is
  enforced by the `cross_area` warning in step 4: don't
  confirm a merge that mixes unrelated surfaces.
- **Read-only with respect to source.** This skill writes
  only to Linear (the survivor update and the
  cancellations). It authors no code or skill diff, and
  never commits or pushes.
- **Shell discipline** (per `docs/conventions/shell-commands.md` → "every Bash
  invocation should reduce"): every command is a single bare call that reduces
  to an allow-glob — the tool calls match `Bash(python3 .claude/tools/*)`; pass
  the issues JSON through a file, never a heredoc or pipe.
