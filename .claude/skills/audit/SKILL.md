---
name: audit
description: Run the auditor — the executor-tier session that runs the start-up work, opened by the `dev` pre-launch beside the curator's tab (or typed as `audit`), in the base repo with no worktree, branch or PR. Runs the trim-context lever fold in its own visible tab, filing the Claude: batches into Backlog and writing the fold stamp; gathers kill and merge candidates, filing nothing on them. Then prunes, unasked, every worktree (once the digest has read its session) and stray branch whose issue is Done or Canceled, reporting each tip. Hands the curator the fold's hand-off, and on the curator's `state of play written` opens the scheduler's tab. Daily, a read-only sub-agent judges every memory memorialize or drop. Then asks the one destructive question — the transcript purge, the startup report's other destructive items and the judged memories — applying only what is ticked. Ends with session metrics, its cost and a stand-down ask.
disable-model-invocation: false
user-invocable: true
---

# `audit`

**Deferred tools, loaded in one `ToolSearch` `select:` at entry:**
`SendMessage`.

The **auditor** runs the start-up work. The pre-launch (a
fresh-day `dev` in the typed tab) ran the AWS gate and the startup
pass, then opened two tabs in parallel: the curator's and this one
(`docs/conventions/session-helpers.md` → "The verb table"). The
curator bootstraps the board and writes the state of play while
this tab folds the levers; the scheduler opens last, from here, on
the curator's `state of play written`.

Three daily roles, three jobs:

- the **curator** (`curate`) bootstraps the day and owns review —
  Backlog to Todo, kills and merges, rebase rulings;
- the **scheduler** (`schedule`) warm-boots from the curator's write
  and owns the live day, writing only its in-session notes to the
  Planning document, which the curator owns start to close;
- the **auditor** files the levers, hands the curator its
  candidates, opens the scheduler's tab, and asks the destructive
  question.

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

## Where it runs

The **base repo**, never a worktree; no branch, no commits, no PR. Executor
tier, the **subscription** by default, for web search (`audit bedrock` is the
override). The `audit` helper pins the model and refuses an unresolved tier,
so there is no in-session model check. There is **no governing issue**: no state
write, no close tool. It does not cycle — one session a day, `audit-<day>`.

Flag a message turn that needs the operator, and lead a typed turn with
the message count: `docs/conventions/iterm-integration.md` → "Quiet
message turns".

**The curator first.** Run `ListAgents`. No `curate-<day>` listed
means its tab did not open (a pre-launch fallback, or an `audit`
typed by hand): dispatch it before anything else, so the bootstrap
is not waiting on the fold — on Bedrock unless the operator named
`anthropic` in this tab (then append it):

```sh
python3 .claude/tools/session_dispatch.py curate
```

A `held` line is the machine gate's refusal: say it loudly and name
`curate` for the operator to type; never pass `--over-budget` on
your own. A `present curate:` line means the dispatch itself found
`curate-<day>` already open and opened nothing: treat it as listed. A
`curate-<day>` already listed may have sent its
`state of play written` before this session existed: message it
`auditor up`, once, and it re-sends the line if its write has
landed.

**Then the scheduler verb**, with its own bare call:

```sh
printenv DROPSET_AUDIT_SCHEDULER
```

The `audit` helper sets it — the caller's value, else the day's
pre-launch marker, else `schedule` — and step 2 dispatches exactly it.

## 1. The lever fold

Run the [`trim-context`](../trim-context/SKILL.md) method inline,
in this tab — never a sub-agent, since the point of this tab is
that the fold's narration is visible. Its input is the newest
digest (trim-context's "Input"); read the startup report section
alone, never the whole document (the `Upkeep` alternative reads a
heading written before the rename; REMOVE-ALIAS(ENG-2989)):

```sh
python3 .claude/tools/planning_doc.py --section '(Startup|Upkeep) report'
```

Step 4's ask reads its items from the pass's item file, not this
section. A `failed` digest item means no fold: say so, write no
stamp, and go straight on to the prune below.

Follow trim-context steps 1–7 as written — batches **Backlog, no
milestone**, folds into open issues zero-echo, rejections filed
Canceled — then stamp the fold beside the startup stamp:

```sh
python3 .claude/tools/startup.py fold-stamp --batches <N> --folds <M>
```

It prints the line the scheduler's bootstrap will say. Stamp a fold
that filed nothing too (`--batches 0`): the stamp means the fold
**ran**.

**Print the digest's Gate tuning section whole**, in this tab, from
the fold's digest
(`read_result.py <digest> --section '^Gate tuning$'`): the operator's
evidence for the gate knobs (`docs/ci/remote-runs-and-gates.md` → "Measuring
it"). File nothing from it.

**Gather the kill and merge candidates** while folding, since the
fold already reads the evidence: a Backlog issue the title dedup
(`linear_issue.py find`) shows to be the same work as another (a
**merge** candidate, both ids), or one whose premise the HEAD check
shows already landed or retired (a **kill** candidate). Each carries
one line of evidence — the commit, the PR or the sibling issue. File
nothing and move nothing on them: canceling and merging are the
curator's, on its judgment and the operator's tick.

**Then prune, unasked** — the first act once the fold is done or
skipped (operator ruling, 2026-10-29: Done means prune):

```sh
python3 .claude/tools/startup.py prune --apply --no-notifications
```

`--no-notifications` skips the dismissal the pre-launch pass already ran
(re-walking every settled PR took minutes for a sub-second prune). Its names'
issues are completed or canceled with no PR open, so everything attached goes —
the checkout, its `.git/worktrees` registration and the local branch — dirty or
unpushed work included, since Done is the operator's own word. It runs after the
pre-launch pass's digest step, and a tree whose session the digest has not read
yet is held (`held: not yet digested`) until the next development session. Say
in one line per name what it removed, **with each tip** — the only restore
handle, via `git branch <name> <tip>` — then what it held: a live session's lock
(`skipped`) or the digest hold, reported, never asked and never retried. Linear
unreachable prunes nothing; say so.

**Then file the dependency bumps, unasked**, from the advisory list
the pre-launch pass wrote beside its stamp:

```sh
python3 .claude/tools/deps_bumps.py
```

It files one Backlog task per ecosystem (Rust, JavaScript, pinned
actions) for the live high and critical advisories with a fix, holds a
repeat (a `HELD` line), appends a new
advisory to the ecosystem's Backlog task by fingerprint, and bumps
nothing (`docs/conventions/linear-filing.md` → "Dependency bump
tasks"). Say its lines, and carry them into the hand-off below: a
filed task under `Batches filed:`; an append under `Folds made:`, one
line per fingerprint, the critical one suffixed
`critical: propose Urgent` when the tool printed a `CURATOR` line for
that task, since a priority on the board is the curator's write. A
refused stale list is one line, never a re-run of the startup pass.

**Then the database levers**, after the trim levers (a missing AWS login
or bucket is one printed line; go on):

```sh
python3 .claude/tools/db_levers.py --probe --out-dir <scratch>/db-levers
```

Judge its ranked candidates: file a `FILE` line worth a task with
`linear_issue.py create` (`--title` and `--body-file` the printed ones,
`--state Backlog`, `--priority 3`; no `Claude:`, no milestone), at most
three a day. `OPEN`, `CANCELED`, `WAIT` and report-only lines are never
filed, and an `operator` line goes to the curator in the hand-off. Name a
rule that filed noise or a figure not measured as a lever on the
telemetry itself.

## 2. The hand-off and the scheduler

Two events, each acted on once per day, in whichever order they
land: the fold finishing (the hand-off to the curator) and the
curator's `state of play written` (the scheduler's tab). **Never
poll** the board, the document or the listing; a message arriving
resumes this session.

**The hand-off, once the fold is done.** The curator is already
bootstrapping, so nothing waits on it: run `ListAgents` until
`curate-<day>` is listed (a tab dispatched above takes a few
seconds; re-list at most three times), then send it **one**
message, this shape exactly, with each list's lines or `none`:

```txt
Hand-off from audit-<day>: lever fold done.
Batches filed:
- ENG-### — <title> (<n> parts)
Folds made:
- <fingerprint> → ENG-###
Levers rejected:
- <fingerprint> — <one-line reason>
Kill candidates:
- ENG-### — <evidence>
Merge candidates:
- ENG-### + ENG-### — <evidence>
Review pass:
- <record path> — <taste changes made and briefs left unfiled, or none>
```

The curator's first ask shows the two candidate lists as
checkboxes. Its **fold protocol** — folding the operator's review
comments into a task body — is a different sense of fold and is
untouched; the lever fold is finished before it starts.

**A held or absent curator still gets its hand-off.** A curator
held at dispatch, or a tab that opened but whose session is not
listed after the three re-lists: say so, print the hand-off block
in this tab and tell the operator to type `curate` once a slot
frees, then `curator up` here: that message re-lists and sends the
block, so nothing nudges the auditor unasked and nothing is lost.

**The scheduler, on `state of play written`.** The curator sends
it exactly once its bootstrap has rewritten the Planning document.
It may land **while the fold is still running**: dispatch at once
all the same — the scheduler warm-boots from the document, not the
fold. Dispatch the verb `DROPSET_AUDIT_SCHEDULER` named:

```sh
python3 .claude/tools/session_dispatch.py schedule
```

(with `anthropic` appended when the variable carries it). If a
`schedule-<day>` is already listed (the operator typed `schedule`),
dispatch nothing and say so. A `held` line is the gate's refusal:
say it loudly and name the verb for the operator to type. Once the
scheduler is dispatched, a further `state of play written` is only
acknowledged — never a second dispatch; once the hand-off is sent, a
further `curator up` or a pasted line is only acknowledged — never a
second hand-off.

**No message by the time the fold is done** means idling at no
cost: go on to step 3, so a day whose curator is still
bootstrapping still gets its destructive ask, and dispatch the
scheduler when the message lands. The operator's
`launch the scheduler now` in this tab is the override: dispatch
it without the message — its boot then waits on the curator's
write itself.

## 3. The memory judge

The memory store is a **daily-expiring scratch store**
(`docs/conventions/session-verbs.md` → "The memory store expires
daily"): nothing in it is kept, `feedback` memories
included — a how-to-work rule that matters is a skill or convention
line the fleet can see. The brief startup report carries no memory
line, so the pre-filter below is read here, from `memory_audit.py`
itself. The judgment is daily, on its own gate, with the auto-memory
directory this session's system prompt names:

```sh
python3 .claude/tools/memory_scan_gate.py judge-check <memory-dir>
```

On `judge: false`, skip to step 4. Otherwise take the pre-filter
(`memory_audit.py <memory-dir> --repo-root . --json`, its output written with
the Write tool to `<scratch>/memory-audit.json`) and spawn **one** read-only
`Explore` sub-agent: the canonical brief by pointer (`lens_preamble.py` with
`--out` and `--no-facts`), the memory directory and the base checkout as its
named-path allowlist, the pre-filter's path, a budget (≤ 30 turns), and this
deliverable — one row per memory file, every one, `<file> — <verdict> — <fact>`,
after reading every file and checking each claim against HEAD:

- **memorialize** — the fact belongs in a committed doc, skill or
  convention and is not there yet; the fact names the target and the
  claim to land;
- **drop** — anything else: stale, superseded, already in the repo,
  or not worth landing.

A failed sub-agent is one report line, and step 4 carries no memory
section; the store grows one more day. Record the run whatever the
yield:

```sh
python3 .claude/tools/memory_scan_gate.py judge-record <memory-dir>
```

The verdicts join step 4's ask. **Memorialize** items are filed
first as **one** `Claude:` docs task per run (Backlog, no milestone,
Urgent; one part per memory with its target and the claim to land), so a
memorialized memory is deleted only once its fact is queued for a
committed doc.

## 4. The destructive ask

The session's one destructive question, asked once, here, built from the startup
pass's typed items. Worktrees and branches are not in it: step 1 pruned them.
Read the items from **`.claude/.startup-items.json`** (the Read tool): each has
an `id`, a `row`, a `kind`, a `text` and, for `fix` and `failed`, a `command`
argument list. **Take every command from that file, never from the Planning
document**, whose write rewrites `*` to a lookalike (`Bash(ls:*)` reads wrong
there). The terminal print carries no item block, so **your first line in this
tab** is `Read N items from the start-up run of MM-DD HH:MM.` (the file's
`ran_at`). **A file missing, or from an earlier day**, says so instead
(`No items from today's start-up run: <missing | the file's MM-DD HH:MM>.`) and
carries on with no items; the ask then carries one more `operator` item,
`file a task to find why the start-up items did not arrive`. Ticked, file one
`Claude:` task in Backlog through the filing skill (`linear-task`) with what you
saw (the file's path, its date, the start-up header line from the Planning
document's report) and message the curator; unticked, file nothing. Before the
ask:

- **The purge item, re-dried.** Its stored argv can go stale when a PR opens
  after the pass, so take the open-PR set again
  (`git worktree list --porcelain`, then per other branch
  `gh pr list --head <branch> --state open --json number`; a failed lookup is
  said aloud, never a reason to drop a `--protected-branch`) and re-run its dry
  run, `prune_conversations.py --summary --dropset-repo <path>` (the
  `refs/heads/main` worktree), one `--protected-branch` per open-PR branch and
  one `--completed-slug` per worktree step 1 pruned (its path with every `/` and
  `.` turned into `-`; a live worktree is never one). `--summary` prints the
  bucket totals, the kept breakout by reason and the named tags, never the
  per-entry manifest. Check every named `eng-####` tag against the work you know
  is live: an unfinished one makes the purge's recommended answer no. Never
  invoke `purge-conversations` (~15k resident bytes).
- **Over-broad allowlist rules**, no item yet: one
  `python3 .claude/tools/startup_fixes.py plan` reads them under its **order
  guard**. A rule under `allowlist` (the shared project-local file) or
  `allowlist-user` (`~/.claude/settings.json`) is offered for removal only at
  `offer: remove`; at `add-narrow` the offer is its `narrow` rules' add (to the
  shared project-local file, whichever file held the rule), the removal waiting
  for a later run. Each joins the `fix` question labelled by its rule.
- **Dead dev config keys**, no item yet: after step 1's prune, one
  `python3 .claude/tools/dev_config.py compare --json`. Each `dead` key joins
  the `fix` question as `config: delete KEY (no backup)`, its command
  `python3 .claude/tools/dev_config.py drop KEY`; a `held` key is said with its
  worktrees and not offered. Each `aliased` entry (a key the file sets only
  under a retired name) joins it as `config: rename OLD to NEW`, its commands
  `dev_config.py set NEW '<value>'` (single-quoted) then
  `dev_config.py drop OLD`; a null `value` is said, not offered; no `aliased`
  key (an unreadable file) offers none.
- **Audit ignores**, no item yet: one
  `python3 .claude/tools/deps_audit.py --json` (never `--install`). Each joins
  the `fix` question as its own tick, its command a `deps_audit.py` write,
  nothing written unticked: a live advisory with no fix (`fixed` null),
  `ignore ID until DATE: REASON` (`add`, the date and reason proposed from its
  package and title; `--ecosystem` is `rust` to cargo, `javascript` to pnpm,
  `actions` to actions); an id in `due_ignores`, `renew ID to DATE`
  (`add --dry-run` first, then `remove`, then `add`) or `remove ID`; an id in
  `stale_ignores`, `remove ID` (its advisory is no longer reported). A
  `store_absent` of true is said and offers none.
- **Memories**, from step 3: the whole store, each verdict with its fact beside
  the name.
- **Knob suggestions**: each `suggest <knob>: <current> -> <value> (...)` line
  of the digest's `## Daily questions` section
  (`read_result.py <digest> --section '^Daily questions$'`), and any value for
  a dev config key you have data or a reason for on your own judgment, is one
  `knob` item (no startup id: its label is the knob name), in a `knob` question
  of its own, one tick each. Its text carries the key, its current value, the
  suggested value, the evidence (the figure and its sample) and what the change
  is expected to do, never a bare line. A Planning size suggestion always
  carries "the cost of a shorter document is not measured: with too little in
  it, sessions spend turns searching tasks instead". A count with no proposed
  change (cold runs, flakes) is no item. `recheck` skips it. No suggestion, no
  item.
- **Model updates**: the `models` row's items (`startup.py` runs
  `models_check.py`), one `fix` tick each: "update this tier from A to B", a
  global-profile move, and the enable walk-through for a model a session cannot
  call (it replaces that tier's update). A ticked walk-through shows the
  operator the price and license; run `--accept` only on their yes to those
  terms. Write a tier's key with `models_check.py set <tier> <id>`, which
  refuses an uncallable model. Never batched, never written unticked. Read the
  release notes only once the check has found a newly released model the dev
  stack can take up, and say in the item what it changes; where that needs the
  AWS docs or another MCP server outside the set, tell the operator to restart
  the session with it. Details: `docs/conventions/session-helpers.md` → "Model
  updates".
- **The planning brief**: a finding that wants a new config key, or two keys
  moved together, is never a tick. It is one proposal line with its evidence in
  the day's planning brief, filed as an `[Architect/Bedrock] Claude:` issue in
  Backlog through `linear-task`: at most one a day, none on a day with no
  proposal; while an earlier brief is still unstarted, append the day's lines
  to it (`linear_issue.py append`). A failed filing is said in the ask's
  report, and nothing else is filed. Few are expected.

Then **one `AskUserQuestion` call**: one `multiSelect` question per kind with
an item in it (none for an empty kind), one option per item, its label the
one `python3 .claude/tools/startup.py tick-labels` prints for the item's `id`
(the row name alone: the report's item number never shows in a label or
description; keep that output and map each ticked label back to its `id`),
its description the `text` and what a tick does (the rule,
the guard, a disk bucket's size, the fresh purge total and its named tags), the
recommended tick first. A kind past four items takes a further question; past
the call's four questions, a second ask. **Memories** keep their own question:
**"delete all N"** first and recommended (the memorialize task already filed),
then "delete only the drops" and "keep all today"; a per-memory pick is the
free-text answer, naming the files to spare. Nothing in any kind and no memory:
say so in one line and skip the ask.

A tick does what its kind says; an unticked item is not remembered, and
returns with the next pass if it still holds:

- **`fix`**: run the item's `command` as stored, in the background for a `disk`
  item (a prune can outlast the foreground cap), and say its one line (free
  space before and after, a `refused`, `still_missing` or `still_inert`). Group
  `startup_fixes.py deny` and `wire` items into one call each; `wire` refuses a
  guard with no settings entry to write, which is said with its file as a wire
  by hand. **The purge** runs the dry run above, minus `--summary`, with
  `--apply` added, then says its final line. An over-broad tick is
  `allowlist.py [--settings P] remove RULE` or the `narrow` rules'
  `allowlist.py add`, then one more `plan`: a removed rule is gone from
  `over_broad`, and a held one now reads `offer: remove` or says what still
  holds it. A dead key's tick runs `drop KEY` and **nothing else** (never
  `--force`, never a hand edit of the file) and says its one line, a refusal
  included.
- **`operator`**: a step only the operator can do. Show the item's exact step;
  the tick means the operator has done it. A step this session can run is never
  left here: offer it as a tick you apply, asking for any value in the option.
- **`knob`**: first read the key's value now (`dev_config.py get KEY`, whose
  printed text is the form the item's current value is recorded in, a toggle as
  `1` or `0`); when it differs (it moved since the digest), print both and
  write nothing. A refusal from `get` (an unset key) stops the item the same
  way. Otherwise run `dev_config.py set KEY VALUE` (the tool's
  `.claude/tools/` path) and print its one line. A refusal (a wrong type
  included) is printed and the item stops: never edit the file another way,
  never retry with another value. An unticked knob is never written: there is
  no self-tuning.
- **`hand`**: one `SendMessage` to the curator, one line per ticked item to file
  as a task or chore. The auditor files nothing for it.
- **`failed`**, last: run its `command`, `startup.py step NAME`, unarmed in this
  shell, so `step prune` is a dry run. The document write's is `startup.py run`,
  a whole pass that rewrites the item file and renumbers it: run it after the
  re-check below, its fresh list being its own check.
- **Memories**: delete each chosen file **and** its `MEMORY.md` pointer, then
  say the index's new line count.

**Then re-check, once**, after every background disk fix has ended and before
the document write's `run`: `python3 .claude/tools/startup.py recheck <id>...`
over the ticked `fix`, `operator` and `failed` ids (a `hand` item holds until
its task lands) re-runs, unarmed, the steps behind them and prints each as
`open`, `cleared` or `unchecked` (no step records its row healthy: a sign-in,
the document write, a crashed or gated step). The over-broad rules' check is
the second `plan`. Say what is still open in one short list.

## 5. The tail

In order, unprompted:

1. Session metrics (`session-metrics`); the block states its own
   cost, so no separate cost line.

1. One line: the curator and the scheduler are up (or which one is
   not, and why — a scheduler still waiting on the curator's write
   says so), and the operator may paste anything from the
   pre-launch log here.

1. **The stand-down ask**, the ending: one `AskUserQuestion`, "The
   auditor's session is finished. Should I stand down now?", with
   **"Stand down (Recommended)"** first and **"Keep it open"**
   second. Print no `CLEAR TO CLOSE` line beside it. Put it only once
   both of step 2's events are done; while the scheduler's tab still
   waits on the curator's `state of play written`, say so and hold
   the ask until that message (or `launch the scheduler now`)
   arrives and the scheduler is opened; a `schedule-<day>` already
   listed counts as opened, a held dispatch does not.
   On a yes the last tool call **ends the session** (the close
   tool's no-worktree end; no state, the cost line and session
   account already printed):

   ```sh
   python3 .claude/tools/close_session.py --end
   ```

**"Keep it open"** leaves the session running, with no second ask. A
message after the tail — a pasted log line, a late
`state of play written`, `launch the scheduler now`, `curator up` —
is answered like any other, under step 2's once-per-day rule.

## Notes

- **Writes to Linear** only the fold's batches, folds and
  rejections and the memory judge's docs task. No state write on any
  other issue, no edges, no priorities, no Planning-document write —
  the curator writes the bootstrap, the scheduler everything after.
  Locally, unasked, it prunes
  finished worktrees and writes the fold and judge stamps; every
  other deletion — memories, the purge, allowlist entries — and every
  settings write (a deny rule, a guard's wiring) waits on the
  operator's tick.
- **Shell discipline** (`docs/conventions/shell-commands.md` → "every
  Bash invocation should reduce"): every command is one bare call.
