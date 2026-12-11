---
name: analyze
description: Run the analyst — the executor-tier session that runs the start-up work, opened by the fresh-day `schedule` pre-launch beside the curator's tab (or typed as `analyze`), in the base repo with no worktree, branch or PR. Runs the trim-context lever fold in its own visible tab, filing the Claude: batches into Backlog and writing the fold stamp; gathers kill and merge candidates, filing nothing on them. Then prunes, unasked, every worktree (once the digest has read its session) and stray branch whose issue is Done or Canceled, reporting each tip. Hands the curator the fold's hand-off, and on the curator's `state of play written` opens the scheduler's tab. Daily, a read-only sub-agent judges every memory memorialize or drop. Then asks the one destructive question — the transcript purge, the upkeep report's other destructive items and the judged memories — applying only what is ticked. Ends with session metrics, its cost and a stand-down ask.
disable-model-invocation: false
user-invocable: true
---

# `analyze`

**Deferred tools, loaded in one `ToolSearch` `select:` at entry:**
`SendMessage`, `mcp__github__list_pull_requests`.

The **analyst** runs the start-up work. The pre-launch (a
fresh-day `schedule` in the typed tab) ran the AWS gate and the upkeep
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
- the **analyst** files the levers, hands the curator its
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
after its last write (the upkeep purge's `scratch` bucket, removed at
the analyst's purge ask).

<!-- render:end task-scratch -->

## Where it runs

The **base repo**, never a worktree; no branch, no commits, no PR.
Executor tier, **Bedrock** by default (`analyze anthropic` is the
escape). The `analyze` helper pins the model and refuses an
unresolved tier, so there is no in-session model check. There is
**no governing issue**: no state write, no close tool. It does not
cycle — one session a day, `analyze-<day>`.

Flag a message turn that needs the operator, and lead a typed turn with
the message count: `docs/conventions/iterm-integration.md` → "Quiet
message turns".

**The curator first.** Run `ListAgents`. No `curate-<day>` listed
means its tab did not open (a pre-launch fallback, or an `analyze`
typed by hand): dispatch it before anything else, so the bootstrap
is not waiting on the fold — on Bedrock unless the operator named
`anthropic` in this tab (then append it):

```sh
python3 .claude/tools/session_dispatch.py curate
```

A `held` line is the machine gate's refusal: say it loudly and name
`curate` for the operator to type; never pass `--over-budget` on
your own. A `curate-<day>` already listed may have sent its
`state of play written` before this session existed: message it
`analyst up`, once, and it re-sends the line if its write has
landed.

**Then the scheduler verb**, with its own bare call:

```sh
printenv DROPSET_ANALYZE_SCHEDULER
```

The `analyze` helper sets it — the caller's value, else the day's
pre-launch marker, else `schedule` — and step 2 dispatches exactly it.

## 1. The lever fold

Run the [`trim-context`](../trim-context/SKILL.md) method inline,
in this tab — never a sub-agent, since the point of this tab is
that the fold's narration is visible. Its input is the newest
digest (trim-context's "Input"); read the upkeep report section
alone, never the whole document:

```sh
python3 .claude/tools/planning_doc.py --section 'Upkeep report'
```

Keep the section in context: step 4's ask reads its destructive
items from it. A `failed` digest item means no fold: say so,
write no stamp, and go straight on to the prune below.

Follow trim-context steps 1–7 as written — batches **Backlog, no
milestone**, folds into open issues zero-echo, rejections filed
Canceled — then stamp the fold beside the upkeep stamp:

```sh
python3 .claude/tools/upkeep.py fold-stamp --batches <N> --folds <M>
```

It prints the line the scheduler's bootstrap will say. Stamp a fold
that filed nothing too (`--batches 0`): the stamp means the fold
**ran**.

**Print the digest's Gate tuning section whole**, in this tab, from
the fold's digest
(`read_result.py <digest> --section '^Gate tuning$'`): the operator's
evidence for the gate knobs (`docs/ci.md` → "Measuring it"). File
nothing from it.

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
python3 .claude/tools/upkeep.py prune --apply --no-notifications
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
refused stale list is one line, never a re-run of the upkeep pass.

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
Hand-off from analyze-<day>: lever fold done.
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
block, so nothing nudges the analyst unasked and nothing is lost.

**The scheduler, on `state of play written`.** The curator sends
it exactly once its bootstrap has rewritten the Planning document.
It may land **while the fold is still running**: dispatch at once
all the same — the scheduler warm-boots from the document, not the
fold. Dispatch the verb `DROPSET_ANALYZE_SCHEDULER` named:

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
line the fleet can see. The brief upkeep report carries no memory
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

The session's one destructive question, asked once, here. Worktrees and branches
are no longer in it: step 1 pruned them. Gather, each in as few calls as it
needs:

- **The transcript purge**, run from these commands, never by
  invoking `purge-conversations`: that skill's ~15k bytes would stay
  resident for the rest of the session, and it is reserved for a
  standalone run. `git worktree list --porcelain` (the
  `refs/heads/main` worktree is the `--dropset-repo`); per other
  branch, `mcp__github__list_pull_requests` with
  `head: "DASMAC-com:<branch>"`, `state: "open"` (an open PR, draft
  included, protects the branch; a failed lookup is said aloud, never
  a reason to drop `--protected-branch`); then the dry run,
  `prune_conversations.py --dropset-repo <path>`, one
  `--protected-branch` per open-PR branch and one `--completed-slug`
  per worktree step 1 pruned (its worktree gone, its issue Done or
  Canceled; a live worktree is never one), the slug being that
  worktree's path with every `/` and `.` turned into `-`. Read the
  kept breakout by reason, and check every named `- eng-#### (MB)`
  tag against the work you know is live: an unfinished one is a no.

- **The upkeep report's fixable items**: allowlist cruft and
  permission-refresh candidates from the section in context, then
  one `python3 .claude/tools/upkeep_fixes.py plan` for the rest —
  each missing inline-code deny rule (`inline_deny`), each guard
  that cannot fire (`guards`, its `file` named), and every
  over-broad rule under `allowlist` (the shared project-local file)
  or `allowlist-user` (the user-level `~/.claude/settings.json`),
  each its own item. **The order guard**: an over-broad rule is
  offered for removal only at `offer: remove`; at `add-narrow` the
  item is its `narrow` rules' add, and the removal waits for a later
  run. A `wire by hand` guard is said, never offered. The
  recommended answer is the fix.

- **Disk buckets**: each of the section's `disk` `fix` items, its
  own item with its bucket and size. A disk `operator` item (a
  snapshot, a report-only bucket) is said with its step, never
  offered: no tick runs it.

- **Memories**, from step 3: the whole store, each verdict with its
  fact beside the name.

Then **one `AskUserQuestion` call**, one question per category with something in
it (none for an empty one): the purge's total and its named tags; a
`multiSelect` over the report's items, each option's description naming its fix
(the rule, the guard's `file`, the `narrow` rules, a disk bucket's size), with
past four items a second `multiSelect` and, past the call's four questions, a
second ask; and the memories. The recommended answer first. **Memories**: one
question, **"delete all N"** first and recommended (the memorialize task already
filed), then "delete only the drops" and "keep all today"; a per-memory pick is
the free-text answer, naming the files to spare. Apply only what is ticked:

- **Purge**: the same dry-run command with `--apply` added, this yes
  its approval, then print its final line (dirs deleted, bytes
  freed).
- **Allowlist cruft and over-broad rules**: remove each approved
  entry from the file its step names, with the Edit tool —
  `<base>/.claude/settings.local.json` for `allowlist`,
  `~/.claude/settings.json` for `allowlist-user` — then an
  exit-code-only parse check of each file edited.
- **Permission-refresh candidates** and **`add-narrow` rules**:
  `allowlist.py add` per approved rule (it writes the shared
  project-local file, whichever file held the over-broad rule).
- **Disk buckets**: each ticked `fix` runs its own `command`,
  `upkeep_fixes.py disk <id>`, in the background (a prune can
  outlast the foreground cap), then say its one line (bytes freed,
  or the refusal).
- **Deny rules and guards**: one `upkeep_fixes.py deny <rule>...`
  and one `upkeep_fixes.py wire <script>...` over the ticked items;
  each parse-checks the file it wrote and re-scans, so a non-empty
  `refused`, `still_missing` or `still_inert` is said aloud.
- After any over-broad removal or `add-narrow` add, one more
  `upkeep_fixes.py plan`: a removed rule is gone from `over_broad`,
  and a held one now reads `offer: remove` (or says what still holds
  it).
- **Memories**: delete each chosen memory file **and** its
  `MEMORY.md` pointer, then say the index's new line count.

Nothing to ask in any category: say so in one line and skip the ask.

## 5. The tail

In order, unprompted:

1. Session metrics (`session-metrics`); the block states its own
   cost, so no separate cost line.

1. One line: the curator and the scheduler are up (or which one is
   not, and why — a scheduler still waiting on the curator's write
   says so), and the operator may paste anything from the
   pre-launch log here.

1. **The stand-down ask**, the ending: one `AskUserQuestion`, "The
   analyst's session is finished. Should I stand down now?", with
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
