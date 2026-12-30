---
name: trim-context
description: The fold auditor — the method the `audit` session runs in its own tab daily, or run by hand. Reads the day's session digest (every session's numbers beside its own Session account, plus flagged CI lines), judges across all of them at once which trim levers clear the bar, dedups each candidate by fingerprint and by Backlog title, folds a near-match into the existing issue as a new part, and files the rest as small themed `Claude:` batches of about 4–5 parts, one `**Fingerprint**:` per part, straight into Backlog with no milestone. Never edits a skill or convention doc — filing a batch is the proposal.
disable-model-invocation: false
user-invocable: true
---

# `trim-context`

The **auditor** half of the context-economy loop. Sessions report;
the auditor judges. Every session's numbers and its own account of
where it could have gone better land in one deterministic **digest**
the daily startup pass writes
(`docs/conventions/context-economy.md` → "The daily digest"); this
skill reads that digest, decides what is worth filing, and files it.
A session files nothing that is only a trim, so no session spends
context checking what other sessions filed — the auditor sees the
whole day at once, which is where a shared sink is visible.

It runs identically by hand or as the auditor's fold (`audit`
step 1), and **asks nothing**. Filing a batch *is* the proposal: it
never edits a skill, a convention doc or `CLAUDE.md`.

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

The digest is the newest
`<base>/.claude/session-metrics/digest-<YYYY-MM-DD>.md`; the startup
report names it only as a `failed` item when the pass wrote none. No
digest, or one with no session blocks: report that and stop.

The filing destination needs no lookup: `linear_issue.py create` reads
the team, project and assignee from the dev config itself, and refuses,
naming the key, when one is unset. On that refusal, say so and stop.

## Steps

**1. Read the digest once, as the compact view.** Spill it with
`python3 .claude/tools/digest_view.py <digest> --out <scratch>/digest-view.md`
and read that file once: it keeps the header, every ranked section, the flagged
CI lines, the ask shapes marked a lever and each session block with an account,
a hardening candidate, a private target directory or a live title, and rolls the
rest into counts, so the read is not replayed at full size on every later turn.
Slice the digest itself only for
a rolled-up line a candidate needs. This is the planned multi-region read the
context-economy convention licenses. Read the day header (its flagged list), the
`## CI` section (the merge queue's runs and jobs; a flagged CI line also joins
the header's list), the `## Wait` section (the day's ranked wait and its causes
"for the auditor"), the `## Flows` section (the day's repeated judgment-free
turn runs, ranked by the prefix replay one tool run would save), the
`## Permission denials` section (a day's denials by tool; an owed attended probe
goes to the curator), the `## Operator asks` section (integrity-ask shapes; a
lever is marked), the `## Instruction load` section (one row per verb against
its trailing median), then every block under `## Sessions`: its top sinks,
largest results, final prefix and output, a build's rebases and changed lines,
instruction load (the connected servers' share beside it), resident-prose share,
hardening candidates with their cost kind, and its **Session account** — the
session's own statement of what it would change, which says *why* where the
numbers say *where*. A block reading "no account" still has its numbers; a short
finished one with nothing the fold reads is one row of the closing
`## Trivial sessions` table instead.

**2. Judge across the whole day.** A candidate is a lever: a concrete
edit to a named skill, tool or convention rule. The bar is unchanged —
a lever is **turn-eliminating**, **prose-subtracting** or
**hardening**, worth roughly **3k per occurrence**; a lever derived
from a scheduler session must be **quality-preserving** (a narrower
echo or a removed re-read qualifies; a model downgrade or a thinned
bootstrap read does not). Weigh in this order:

- **Recurrence across sessions.** The same sink in three blocks is one
  lever with three occurrences, not three levers — this is what the
  per-session filing never saw.

- **Turns before payload.** A lever that collapses a judgment-free
  multi-turn flow into one tool run outranks one that shrinks a result
  (same doc → "Session length is itself a cost lever"). Rank by
  estimated dollars, not tokens. The `## Flows` rows are these
  candidates, measured: each carries its runs, turns saved and a
  `flow:` fingerprint, and a row recurring across sessions is one
  lever, not one per session.

- **A hardening candidate** with measured recurrence names `/harden`
  as its edit; state its cost kind, since a `wall-clock` or
  `prompt-churn` candidate is not a context saving.

- **A flagged CI line** is a candidate like any other: name the
  workflow or job it would change.

- **A flagged instruction-load line** is a candidate under these same
  rules: a verb's median over its trailing median names the verb's
  entry file or the pointer it follows, and a whole or cold read names
  the file read. The `## Instruction load` rows are the evidence
  (`docs/conventions/context-economy-digest.md` → "The instruction-load
  meter").

- **A ranked section is read one way, whichever currency it ranks.**
  The token blocks rank sinks, and the `## Wait` section ranks
  causes of waiting in hours. A **wait lever** is a change that
  subtracts a top-ranked wait cause: the lock's make target or step,
  the CI job on the critical path, or the skill point of an operator
  ask. It is the same currency once translated, since wall clock per
  PR is session length and an operator wait is attention. File it
  under the cause's `wait:<dimension>:<cause>` fingerprint, verbatim,
  and only for a cause that recurs (several sessions, or the prior
  digest's section too), never a one-day spike. A line marked "no
  nameable cause" is reported in the close-out, never filed.

- **A cap-flagged file** — a skill entry, description or `CLAUDE.md`
  past 95% of its byte cap — is a prose-subtracting lever without
  further evidence. Step 4's `trim_levers.py skill-size` lists them
  under `skill-size:<name>` fingerprints; file each into a batch like
  any other lever, naming its size and cap in the part.

An account's suggestion is evidence, not a verdict — reject one that
the numbers do not support. Drop below-bar noise silently.

**3. Verify each candidate against HEAD.** The digest is yesterday's;
a sibling PR may have landed the fix. Ask whether the **capability**
exists, never whether a path does (a rename is the usual miss). A few
cheap probes (a `--help`, an `ls`, one scoped search); a landed
candidate is dropped.

**4. Dedup every candidate twice.** Give each a fingerprint
`<domain-token>:<slug>` (dotless domain; a resident-prose lever keys on
the line it names, `claude-skills:resident-<slug>`). Append the
cap-flagged files' keys to the same file, then probe:

```sh
python3 .claude/tools/trim_levers.py skill-size \
  --append-to <scratch>/keys.txt
python3 .claude/tools/trim_levers.py probe \
  --fingerprints-file <scratch>/keys.txt
```

One key per line, every candidate in one call; the verdict lines name
their key.

- `NONE` — new; go on to the title check.
- A **`canceled`-type** match (the `[Name:type]` field reads
  `:canceled`, e.g. Canceled or Duplicate; an `ask:` key aside, below)
  — a recorded rejection. Drop
  the candidate unless today's evidence plainly defeats the recorded
  reason; then
  say so in the report and leave it to a human.
- An **open** match — the lever is already a part of a live batch;
  add nothing.
- A **Done** match — the earlier fix shipped and the sink recurred;
  treat it as new, naming the shipped issue in the part.
- **An `ask:` lever** (a digest `## Operator asks` shape marked
  **lever**) is filed as a **refactor-first** task: the change to the
  code that removes the shape, stating what the code stops doing, not
  what it stops spelling. With no such change, say so and put the
  alternative to the operator; never file "stop asking". A
  `CANCELED-ASK` line is no rejection: file again only on asks dated
  after `canceled=`; while one is open, fold new asks into it.

Then check the **open Backlog by title**, since a near-duplicate under
a different fingerprint is the likelier miss — **every candidate in one
call**, one query line each (two or three key words) in a file:

```sh
python3 .claude/tools/linear_issue.py find \
  --queries-file <scratch>/dedup-queries.txt --state Backlog
```

It prints a `## <query> — N match(es)` group per query (one query,
bare rows); repeat the
call with `--state Todo` when a candidate could already be approved.

A batch or part that is plainly the same work as an open issue is
**folded into it as a new part**, never filed as a sibling: compose
that one part continuing the issue's numbering, then append it
zero-echo —

```sh
python3 .claude/tools/trim_levers.py compose \
  --parts-file <scratch>/fold-<n>.md \
  --out <scratch>/fold-<n>-body.md --start <next part number>
```

```sh
python3 .claude/tools/linear_issue.py append --id <ENG-###> \
  --file <scratch>/fold-<n>-body.md
```

**5. Compose the batches — one call.** Write every remaining part to
one parts file, a `## <fingerprint> | <imperative title>` section each:
the lever in a sentence, the evidence (sessions, figures, the account
lines it rests on — summarize a sink by tool and target, never a raw
command or URL, which can carry a secret), the concrete edit, and its
`**Grows**:` line if it adds text to a size-limited file
(`linear-filing.md` → "The Grows field"). Group them into
themes of **about 4–5 parts** by the surface they change, in a groups
file:

```json
[{"title": "Claude: <theme>", "parts": ["<domain>:<slug>", "..."]}]
```

```sh
python3 .claude/tools/trim_levers.py compose \
  --parts-file <scratch>/parts.md \
  --groups-file <scratch>/groups.json --out-dir <scratch>/filing-<n>
```

It numbers each batch's parts from 1, demotes their headings, writes
each part's `**Fingerprint**:` exactly once, sums the `**Grows**:`
lines into one, ends the body in one `**Estimate**:` line summing the
parts' own, and refuses a part in no batch or in two. Every part of a
multi-part batch, a fold included, carries its own line, or `compose`
refuses it: `**Part estimate**: ~<n> changed lines, ~<t> in tests`. A
batch over five parts is an advisory, not a refusal. Order parts, and
batches, turns-eliminated first.

**6. Review the batches, then file each one.** The compose directory is the
pass's input.

<!-- render:begin review-filed-call -->

**Run one review pass over the whole directory** before anything is filed.
It asks the operator nothing. Invoke the `review-filed` skill over
`<scratch>/filing-<n>`, whose compose step for this site is, whole:

```sh
python3 .claude/tools/filed_review.py compose \
  --bodies <scratch>/filing-<n> --out <scratch>/review-<n>
```

Add `--grep-tool` only when this session has the Grep tool. `<n>` numbers
the pass in this session, so both directories are new and empty. This site
passes no `--spec` and no `--edges`, so no finding is about either. A
caller that passes one renders that text's findings on their own and sends
the block in its curator message, since no task body is theirs:

```sh
python3 .claude/tools/filed_review.py render --input <scratch>/review-<n> \
  --body edges.md --out <scratch>/edges-concerns.md
```

(`--body spec.md` for the spec.) Then, on what the skill hands back:

- **Apply an agreed change** to its body file: a mechanical one silently, a
  taste one named in the curator message with the road not taken.

- **Never apply a change over something the operator specified.** That
  finding travels in the concern block, agreed or not. No render shows a
  refuted or withdrawn one, so name any of those in the curator message.

- **Append each body's concern block**, once per file, and never edit it:

  ```sh
  python3 .claude/tools/filed_review.py render --input <scratch>/review-<n> \
    --body <file>.md --append
  ```

- **Leave a brief unfiled only when you and the reviewer agree** it should
  not exist: a duplicate of a board issue, named by number, or one the code
  already satisfies. Move its file out of the directory, file it nowhere, and
  give the curator the reason. A brief carrying a leftover the operator asked
  for is always filed, with this at the end of its body (only the bullet when
  a block is already there):

  ```markdown
  ## Reviewer concerns

  A reviewer's record, for the operator. The task agent does not act on it.

  - The session and the reviewer would both drop this brief: <reason>. It is
    filed because the operator asked for the leftover.
  ```

- **A failed pass** (the skill retried once): file every brief, each ending
  in this block, written by you since the render cannot:

  ```markdown
  ## Reviewer concerns

  A reviewer's record, for the operator. The task agent does not act on it.

  - The review pass did not complete, so no reviewer checked this brief.
  ```

The curator message names the pass record,
`<scratch>/filing-<n>/review-record.json`. **Record the pass's cost** in your
session account: the three sub-agents' token counts and their dollars.

<!-- render:end review-filed-call -->

A part folded into an existing issue (step 4) and step 7's rejections do
not run the pass. Then file exactly the paths the compose summary named,
less any you moved out, never a glob of the directory:

```sh
python3 .claude/tools/linear_issue.py create --title 'Claude: <theme>' \
  --body-file <scratch>/filing-<n>/01-<slug>.md --state Backlog --priority 1
```

**Backlog with no milestone**: the fold's output is already
deduped and folded, so it skips the park-then-promote hop; the
curator reviews it in the inbox. The `--title` is the whole title,
prefix included. No relations, ever.

**7. Record a rejection that should stick.** A candidate that clears
the bar on its face but is rejected on judgment — a standing decision,
a quality cost — is filed **Canceled**, its body the reason followed by
a `**Fingerprint**: <domain>:<slug>` line on its own (outside any
fence, which is what `probe` matches), so the next probe drops it
instead of re-litigating:

```sh
python3 .claude/tools/linear_issue.py create --title 'Claude: <lever>' \
  --body-file <scratch>/reject-<slug>.md --state Canceled
```

**8. Report**, at most thirty lines: the batches filed with their
ENG-###s and part counts, the parts folded into existing issues, the
rejections recorded and why, and the sessions and dollars the digest
covered. The auditor carries the same lists to the curator in its
hand-off, with what step 6's review says the curator message carries,
and the batches are reviewed from the curator's pool like any other
un-parked Backlog task.

## Notes

- **No source edits.** This skill writes only to Linear and never
  commits or pushes; the edits it proposes land later through a
  normal PR.
- **No blocking edges** (`CLAUDE.md` → "Blocking relations").
- **Shell discipline** (`docs/conventions/shell-commands.md` → "every
  Bash invocation should reduce"): every command is one bare call — no
  `&&`, pipes, `$(…)` or redirects.
