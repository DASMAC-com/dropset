# Context economy

**Request less; you usually can't trim more.** An LLM is stateless, so
every turn re-sends the whole conversation as *input*. A tool result
is fetched **once** but **replayed as input on every later turn** for
the rest of the session — the MCP server (or shell, or file) is not
re-queried; it's the transcript replay that recurs. The prompt cache
discounts the replay (~10%) but the tokens are still counted and still
occupy the finite window. So a fat payload early in a long session is
paid many times over. **This is transport-agnostic** — a large
`git diff`, a whole-file `Read`, or a verbose build log behaves
exactly like a fat MCP result; `gh` vs. the MCP is token-neutral for
the same data. The only durable lever is **how much each call returns
into the transcript**.

The measurements behind the rules below are filed in
[`context-economy-evidence.md`](context-economy-evidence.md), as
provenance.

## Total spend and main-loop pressure are different costs

Before the levers: "cheaper" is ambiguous, and conflating the two
readings has produced a wrong call at least once.

**Total spend** is every token the turn burns, wherever it burns.
**Main-loop pressure** is only what lands in *this* transcript — and
that is what gets replayed on every later turn, occupies the finite
window, and eventually forces a compaction.

A sub-agent fan-out spends heavily in **throwaway contexts that
evaporate on completion**: the main loop sees only the findings. Doing
the same work inline spends *less in total* — no fan-out appears in the
rollup at all — while every byte of it lands in the main loop and is
replayed forever. So the inline version is cheaper in one sense and
strictly more exposed in the other, and the exposure compounds in
exactly the sessions that run long.

Say which one you mean. "It's cheaper inline" is true of total spend
and false of context pressure, and a decision resting on the
unqualified claim is resting on nothing. (`review-pr` step 5 is the
concrete case: its inline-lens fallback was removed, and the cost
argument was *not* the reason — see its ledger entry, "Why the inline
path was removed".)

## Session length is itself a cost lever

The levers below all bound what a single call returns. This one bounds
how many turns replay it, and it is the largest of them: because every
turn re-sends the whole cached prefix, **session cost is roughly
quadratic in session length**. A payload's price is its size times the
number of turns that follow it, so the same work split across several
short sessions is materially cheaper than one long one — not because
any call got narrower, but because fewer turns replay each result. On
one long session, modeling the same request count as 3–5 shorter
sessions saved **2.3–2.9x**, total against total.

So **stage work so that a session stays short** — on the order of
**4–5 levers or findings per PR**. This binds at *breakdown* time,
which is the only place it can: a session cannot retroactively shorten
itself, so the decision belongs to whoever splits the work. The fold
rules in `docs/conventions/linear-filing.md` → "Fold coupled findings
into one issue" and the `schedule`,
`merge-tasks` and `trim-context` skills are where it is implemented.

**Turns are the quantity to minimize; lines and result sizes are
proxies for them.** So a lever that **deletes turns** outranks a lever
that shrinks a result: converting a multi-turn flow with no judgment in
it into one deterministic tool run removes every replay those turns
would have paid, where a narrower result only lowers one term of the
sum. Deterministic over conversational is the default wherever a flow
holds no judgment — the one-run `init-pr` bootstrap and the queue watch
that dismisses a merged PR's notifications itself are the worked
instances. The fold analyst asks the question of every digested
session: **which of its turns could have been eliminated entirely?**
The digest's `## Flows` section answers it by measurement
(`.claude/tools/flow_shapes.py`): repeated runs of judgment-free turns
across the day's sessions, ranked by the prefix replay one tool run in
their place would save.

**The line band: the planned PR size, the dev config's
`breakdown.pr_target_lines`** (read it with
`python3 .claude/tools/dev_config.py get breakdown.pr_target_lines`), set from
the fleet's merged PRs measured against per-session cost. Read it as a shape,
not as current dollars — each model's rate lives in the untracked dev config's
`models.rates` — and as **two separate bounds**, not one curve:

**The LOWER bound is per-line, and it is what "smaller is not
monotonically cheaper" means.** There is a per-PR overhead floor of
roughly **\$40** — bootstrap, the review fan-out, CI, the closing
handoffs, none of which scale with diff size — and a 34-line PR pays it
in full, landing near a dollar a line. Read the \$40 as an
order-of-magnitude figure.

**The UPPER bound is not per-line — it is absolute.** Per-line cost
keeps *falling* all the way out, so there is **no** per-line penalty
for a big PR and this section does not claim one. What makes a big PR
bad is session **length**, which costs absolute dollars and
concentrates a great deal of unmerged work behind a single point of
failure — which is why the lower bound is expressed in cents and the
upper in lines-as-a-proxy. Session **shape** moves the rate too: a
verification-heavy session against a small diff ran at nearly double
its band-mates' per-line cost.

The operative numbers:

- **Plan each PR at or under `breakdown.pr_target_lines`.** It is a
  planning input, read when work is broken into tasks, never a limit on
  a PR in flight: a PR past it goes into the regular review, which asks
  nothing about size. The figure is a **chosen** value rather than a
  measured inflection.
- **Floor around 150**, unless the change is trivially mechanical.
  Below that the fixed overhead dominates.
- **The target is a ceiling, not a goal.** Stage the smallest
  coherent PR that opens, builds, reviews and merges inside one
  two-to-three-hour session: PRs that waited over a weekend doubled or
  tripled in cost. An issue whose files sit in a live collision
  cluster is sized smaller still, so it lands before its neighbor moves.

**Lines are a PROXY, and it matters which way the proxy fails.** The
billed driver is **turns replaying the cached prefix**, not line count —
a 300-line change argued over for six hours costs more than an 800-line
mechanical one. So the 4-to-5-findings rule and the line band are two
views of a single limit rather than two independent rules, and when they
disagree the session's **cost report** (`session_metrics.py`) is the
ground truth that supersedes both.

**Which one yields at breakdown time**, when no cost report exists
yet — the report judges a session only after its close. The two
genuinely conflict on the commonest unit
in this machine: a coherent 4–5-part meta fold often lands **under** the
150-line floor, and the floor's obvious remedy — batch it with something
adjacent — is exactly what the **coherence floor** forbids. So the
resolution is not symmetric. **Coherence and the findings count win;
the line floor is a diagnostic, not a gate.** A sub-150-line PR is a
signal that you could have folded more parts *of the same theme* in —
never a license to add an unrelated one, and never a reason to pad.

**That resolves the FLOOR case only — at the ceiling the priority
inverts, and saying so is the whole point of splitting them.** A
coherent **3-part fold at 1,100 changed lines splits**: the findings
count does *not* license it. The count is only a proxy for session
length, and 1,100 lines is more direct evidence about that same session
than "three parts" is, so the more direct measure wins. Coherence
governs **what may be separated** — it never licenses a single unbounded
unit, which is the distinction the coherence floor has always drawn.

Stated as one rule: **at the floor, coherence and the findings count
win; at the ceiling, the line band wins.** Both halves point the same
way — toward the shorter session.

**Coherence still binds; it just no longer implies one issue.** The
fewest-coherent-PRs rule still keeps a set that must land together from
being scattered — but a coherent set larger than a short session
**splits into sequential PRs** rather than growing the session.
Coherence is a floor on what may be *separated*, never a license to let
one unit grow without bound.

**Prefer a rebase to a serial chain.** Splitting means several PRs touch
adjacent files, and the answer to that is a rebase — not a blocking
edge, and not a one-in-flight gate. A rebase inside a short session is
**estimated**, not measured, at order tens of cents — a clean one is a
few turns at the per-turn prefix cost — while the serialization it
replaces costs the quadratic. A rebase that turns into a conflict
needing the file re-read costs materially more, so the estimate is a
floor.

The trade-off is operator-ratified for `Claude:` meta work
specifically, where the strays all contend on the same skill files. It
changes nothing about blocking edges themselves — no automated writer
places one, save the scheduler's overlap edge (`linear-filing.md` →
"Blocking relations").

**Measure this in DOLLARS.** Cost is the headline number here — not
token counts, not turn counts. A token figure has to be converted before
it means anything, and the conversion is exactly where the argument gets
lost; every figure above is quoted as spend for that reason. Prefix
growth and turn counts are reported *alongside* the dollar figure, never
instead of it.

**The enforcement loop is that every session states its own cost at
close.** A ceiling nobody measures is a preference. A session that
reports its own spend makes the ceiling checkable, and makes a long
session visible while it is still running rather than in a mining pass
weeks later.

## Measuring the cost

How a session's spend is stated, reconciled and watched.

### Cost at close

No cost is forecast before a session runs, and nothing is stamped at staging
(operator, 2026-12-06): the planned PR size is applied when work is broken down,
the issue carrying only its `**Estimate**` line. The one cost statement on an
issue is the block its session writes at close.

The close tool (`close_session.py`, its session id defaulting to
`CLAUDE_SESSION_ID`, as `session_metrics.py`'s does) appends it in the
same zero-echo pass as the state write; a chore appends
`session_metrics.py --cost-line` output itself, and a scheduler
session, with no issue, carries it under the Planning document's
`Session-metrics state` heading. An unresolvable session id skips the
block and says so. A headline, a blank line, then one fact per row:

```text
**Cost actual**: $58 estimate, 2026-12-06

- at Bedrock rates, not billed (claude-opus-5-5 reproduced 2026-12-04)
- 119 turns, cache-hit 95%
- 1 cold reload ($4.20)
- 412 changed lines
```

The first row reads `at Bedrock rates` on Bedrock and adds `not billed` on the
subscription, then each priced model's standing in the true-up record
(`reproduced <day>`, `missed on <day>`, or `unchecked`). An unrated model is
left out of the sum and named (`excluding <model>, no rate`); with no rated
model the headline reads `withheld, no rate for <model>`. The last row is the
branch's lines changed against main, left off for a base-repo session or when
git cannot answer. The rows follow the money: cache-hit rate and cold reloads
(see "The prompt-cache TTL" below), not peak prefix, right only while the cache
is warm. Pricing, the true-up record and its digest lines:
[`session-costing.md`](session-costing.md).

**Only a Bedrock figure verifies against a bill**: deduplicated
transcript pricing tracks it, about 8% under — the classifier's share —
per "Reconciling against the bill" below. Two sessions on one issue
append two blocks; a consumer sums the dollars and takes the last
changed-lines row, a running total. `fleet_cost.py reconcile` is the
bill-side check.

### The ratified cost posture

Three rulings, recorded here so they are not re-litigated per session:

- **Sonnet-tier task workers are rejected** (operator, 2026-09-11).
  The ~60% token saving does not pay for the redo risk on a PR. Compact
  PRs and the levers below are the ratified levers instead. It scopes to
  implementers whose output lands in a PR: a read-only mechanical
  findings lane, whose error mode is a false positive a skeptic kills
  downstream, may run on the helper tier (operator, 2026-10-22). A
  `Claude:` build's tier is the operator's runtime knob
  (`models.claude_task_tier`, 2026-12-09): meta work is verified by use,
  so a sloppy stretch is answered by a flip back. Review agents stay on
  the executor, and no session proposes a downgrade as a lever.
- **The Bedrock auto-mode classifier's overhead is accepted burn** —
  about 8% of the bill on Opus 5.5. It buys the substrate routing and
  is not a target for trimming.
- **Lens agents are never a trim lever.** A lever that thins the review
  fan-out is rejected at filing, as a model downgrade is (2026-10-20).

### Reconciling against the bill

`.claude/tools/fleet_cost.py` closes the loop between what sessions
report and what AWS charges, over **complete UTC days** on both sides
(D-2 settled, D-1 provisional — Cost Explorer lags up to a day).
`reconcile` prices every transcript, sub-agents included, once per
message id, against the billed gross; `spend-cap` checks the daily
spend cap's CloudWatch estimate against the same bill. **It runs daily,
unprompted**: the `upkeep` pass leads its cost section with it, the
bootstrap reads its per-day `reconcile` lines out loud, and only the
settled reconcile is judged. Two rules bind beyond the tool: the bare
`Amazon Bedrock` service reads zero every day, a convincing false
negative (the bill is one Marketplace service per model), and the spend
cap's `TokenRate*` stack parameters are a ceiling, per counter at least
the dearest configured model's rate, checked daily by `guard`. The rest —
the exact rates, the classifier's ~8% gap, the cap's all-Opus margin,
substrate attribution and the local daily view — is in the same-named
section of the [evidence ledger](context-economy-evidence.md).

### The prompt-cache TTL

**Both substrates hold the one-hour cache tier**, measured over 30 days of
transcripts rather than assumed: every gap past the hour came back cold, and
almost none under it. So `session_metrics.py` prices every write at the one-hour
rate and sets `CACHE_TTL_SECONDS` to an hour: a **cold reload** is a request
after a gap past it whose cache write is at least half its prefix, counted in
every session's block and priced at the write rate unless a model has no
rate. A gap under the hour costs nothing in re-writes, so the digest needs no
gap histogram. Re-measure when a substrate or the harness's cache settings
change.

### The daily digest: the telemetry check-in

The same `upkeep` pass then runs `session_metrics.py digest`, after the
cost step and before the purge. It runs one deterministic digest over
every transcript the base checkout and its worktrees wrote since the
last digest closed its window, every verb and substrate, with no model
involved. The previous stamped pass seeds only the first window.
It writes an untracked
`.claude/session-metrics/digest-<YYYY-MM-DD>.md` in the base checkout,
with a JSON twin beside it, and puts one line in the report: sessions,
dollars, flagged lines, and the path.

It opens with rate calibration, then the window's figures beside their rolling
medians, the ranked `## Wait` and `## Flows`, `## Permission denials`,
`## Operator asks` and `## Instruction load` sections, and one block per
session (a trivial one is a table row). Each section's contents:
[`context-economy-digest.md`](context-economy-digest.md) → "The digest's
sections". The allowlist-refresh mining reads the digests; the purge ages them
out with the transcripts, never `history.jsonl`.

**Subscription sessions are quoted at Bedrock rates, labelled "at Bedrock rates,
not billed"**, on the session report, the issue's cost block, the digest and
`fleet_cost.py`; the metrics block is unlabelled. The subscription is
effectively Bedrock-rate usage at a heavy subsidy, so the figure says what the
work would have cost, and the label stops anyone reading it as a charge. Only
the reconciliation keeps subscription figures out of its total, because that
total is compared against a bill that subscription usage never appears on.

### The session metrics block

`session_metrics.py --brief` (`to_brief`) prints one **pure table**: a label
and a value per row, nothing after the value, so no row joins unrelated
figures. The in-session print (the closing message, the close tool's `brief`)
and the launcher's exit print are the same function's output, the exit print
adding only the `After close` row. A row whose figure does not apply is left
out. A build session, with made-up numbers:

```text
Session 461a5a52
  Role            Claude task
  Model           claude-sonnet-5-5
  Cost            $6.93
  Main loop       $5.19
  Sub-agents      $1.74
  Turns           101
  Cold reloads    0
  Cache hit       99%
  Final prefix    412K tokens
  Output          58K tokens
  Instructions    171.4 KB
  Changed lines   1,348
  Over PR target  1,000
  Opening rebase  yes

                  Count  Turns  Time  Cost   Share
  Opening rebase      1      2    1m  $0.09     1%
  Forced rebases      2     11    9m  $0.84    12%
  Re-enqueues         1      4    6m  $0.31     4%
  After close                3    1m  $0.12     2%
```

`Over PR target` prints only when the changed lines pass
`breakdown.pr_target_lines` (1,000 when unset), with the target as its value.
`Opening rebase` in the first table prints for a build session that reached
review: `yes`, `no, switched off` (`review.opening_rebase`) or
`no, main had not moved`. The second table comes from the rebase episode record:
an opening rebase is a moved rebase before the session's first gate run, a
forced one any later rebase; it is left out when it has no row. `After close` is
the turns and dollars spent after the in-session print, read from the figures
that print kept (the `.closed` record beside the changed-lines one); without
them the row is left out. A daily role has no build rows and adds `Cost today`
and `Cycles today` after `Cost`; an architect's record adds `Rounds`,
`Questions`, `Ticks`, `Spec lines` and `Tasks filed` once it holds them. The
full report opens with the same block, then lists each episode on its own row.

### The instruction-load meter

File size is a proxy. What a session pays is what its verb loads at
entry and what each pointer leads it to read, so each session gets one
measured figure, the **instruction load**, in bytes, from its main
transcript (`instruction_load.py`; sub-agent transcripts are not
counted). It sums four terms:

- **Resident prose**: every resident line the session report
  records (the project file, each invoked skill's entry file, the
  skills listing).
- **Reads of a bounded file**: the result bytes of the first `Read` of
  each `docs/conventions/*.md`, markdown file under `.claude/skills/*/`
  other than `SKILL.md`, or `.claude/shared/*.md`.
- **The connected servers**: each server tool's deferred-listing line
  and each server's instructions block.
- **The Planning document**: the result bytes of every
  `planning_doc.py` run, and of every `Read` of the file a run's
  `--out` spilled the document to. A command that only names the tool
  (a diff of it, its tests) is not a run. The document has no bound,
  on read or write; its bytes are counted only so its growth shows in
  the trend.

Two side counts ride beside it, each naming the files behind it. A
**whole read** is a `Read` of a bounded file with no offset or limit
whose result is over 8,000 bytes (the architect `closeout.md` is
exempt). A **cold read** is any `Read` of a **cold file**: a markdown
file no session is told to read, declared by a `<!-- cold-file -->`
comment in its first five lines.

**Where it shows.** `session_metrics.py --brief` prints the figure in
KB; the digest's session row adds the servers' share and count and
the side counts; the JSON carries every term. The
daily digest prints one row per verb per day: sessions, median,
maximum, and the trailing median over the last seven digests that
recorded the verb (n/a below three). It writes the per-verb medians to
`history.jsonl`. A session resumed across days is counted in each
day's row with its figure so far.

**Who acts.** The digest flags a verb whose median is more than 20%
over its trailing median, and every session with a nonzero side count;
a day with no change flags nothing. The analyst's daily fold
(`trim-context`) reads each flag as a candidate under its existing
rules. The meter is reported and trended, **never a gate**: no session
files a trim from it, and it adds no ask.

**The two constants are lowered only by a ratified task.** The
32,000-byte resident cap (below) and the 8,000-byte whole-read
threshold come down only through a task the operator ratifies, with
the trend as its evidence.

## Resident size has a hard cap

Some text is paid for before any tool runs. Three residency classes:

- **A — every turn of every session:** `CLAUDE.md`, every skill's
  `description`, and the auto-memory `MEMORY.md` index.
- **B — invocation to session end:** a skill's entry file,
  `.claude/skills/<name>/SKILL.md`.
- **C — read at a trigger:** sibling files, convention docs, tool
  results. `session_metrics.py` already ranks these.

`.claude/tools/skill_size.py` caps the committed members of A, and B, in bytes
as `wc -c` reports them: **32,000** per entry file (frontmatter and rendered
regions included), **1,024** per description, **32,000** for `CLAUDE.md`. It
runs as the `skill-size` lint hook, so CI enforces it. **The caps are byte
budgets, not token budgets at an assumed ratio**: a session's measured bytes per
token feeds `session_metrics.py`'s token figures and is never grounds for moving
a cap. `make skill-size ARGS=--report` ranks the skills with their siblings'
total, then lists the bounded files below. **A size question at another ref
takes the narrow form**: `wc -c` on the worktree file, or
`show_at_ref.py <ref> <path> --count` for the base. Never
`git show <ref>:<path>`, which prints the whole blob whatever `--stat` or
`--no-patch` says. **Editing a capped file, read its room in one call**:
`skill_size.py --changed` (base `origin/main`) prints each touched subject's
size, delta against the merge base, limit and room, and `--path <file>` one
file's line, plus its pointer-budget room when cited (the optional
`skill_size_headroom.py` hook prints it after each edit), never a `wc -c` after
each edit; `convention_refs.py --extents <path>` maps one file's sections.

**There are no exceptions for A and B.** No baseline, ceiling or
admission path exists for them, so the only remedies for an over-cap
entry file are to split it into siblings read at their trigger or to
move its procedure into a tool.

**Bounded docs.** Class C splits three ways, and the same hook caps
the first:

- **Bounded:** every `docs/conventions/*.md`, every markdown file under
  `.claude/skills/<name>/` except `SKILL.md`, and every
  `.claude/shared/*.md` — the text a session is told to read by
  pointer. Each is capped at **32,000 bytes**, as an entry file is.
- **Cold:** a file no session is told to read. It says so with a
  `<!-- cold-file: <why> -->` comment in its first five lines, and the
  cap skips it. `review-pr`'s `history.md` is the example.
- **Out of scope:** product docs under `docs/` outside `conventions/`.

**The doc baseline was seeded once and is closed.**
`cfg/doc-size-baseline.json` froze every bounded file already over the
cap when it arrived, each at its size then, naming the task that
brings it under. No flag adds an entry or raises a ceiling. A
hand-added entry or a raised ceiling is a blocking review finding.

**Ceilings only move down.** The hook fails an entry's file over its
ceiling. It also fails a ceiling more than 10 percent above its file's
size, an entry whose file is now under the cap, and an entry naming no
bounded file, and each failure names the fix:
`python3 .claude/tools/skill_size.py --write`, which lowers each
ceiling to the file's size plus 10 percent (never above the old one)
and drops the entries that no longer need one. So the PR that shrinks a
file lowers its ceiling in the same PR, and a file once under the cap
stays under it.

**At the bound, make room in the same PR.** A bounded file that would
cross its cap or ceiling makes room for the addition: move evidence or
history to a cold sibling, compress, or split a section into a new
bounded file. A new exception is not an option.

**A pointer is bounded too.** A pointer (a citation in `CLAUDE.md`, a
skill file, a shared fragment or a convention doc) to a bounded file
costs its target extent when followed: a heading's block down to the
next heading of the same or a shallower level; a bold lead-in's
paragraph down to the next bold lead-in or heading; for a file named
with no anchor, the whole file. The `pointer-budget` lint hook
(`convention_refs.py --budget`) fails an extent over **8,000 bytes**,
so cite the section, not the file. It fails a path-arrow-anchor pointer
to a cold file too (naming one in plain prose passes); citation drift is
not gated there. The pointers over budget on arrival are frozen per
target in `cfg/pointer-budget-baseline.json`, closed as the doc
baseline is, each seeded at its extent plus 10 percent (the stale
rule's bound): a frozen extent may not pass its ceiling, and a ceiling
more than 10 percent above its extent fails until
`convention_refs.py --write` lowers it. A frozen whole file regains its
room once its citers name sections.

**The 95 percent watch** flags a file before it hits its cap: the `skill-size`
hook notes, without failing, every subject above 95 percent but a frozen one, on
every lint run. `make skill-size ARGS=--utilization` prints size, cap and
percent per subject and exits nonzero naming each unfrozen one above the watch;
the upkeep pass parses its rows, `trim_levers.py` calls the same
`utilization()`, and a flagged file becomes a compression task through the
normal meta filing flow. The watch is a warning, never a lowered cap.

The memory index lives under the home directory, which CI does not
have, so its cap runs in the **local tier**: `.claude/tools/memory_audit.py`
reports the whole index past **12,000 bytes** and any line past 160
characters; the upkeep pass runs it, and the analyst's one ask acts on
what it reports. **An index
line is a pointer** — name plus a few-word hook, one line, never
content; the content lives in the memory file it points at.

Two rules keep the cap from turning into deletion:

- **Siblings are read at their trigger, never at invocation.** Moving
  text out of an entry file is a saving only if the entry file names the
  moment the sibling is needed. A sibling read on invocation is class B
  again.
- **Compress, don't erase.** Compression means **less text**, not
  denser text. Keep the rule once. The measurements and incident
  narrative move to the skill's `history.md` ledger beside its
  `SKILL.md` (create it if the skill has none), filed under the heading
  of the step or section the rule lives in, and the ledger opens with an
  index by step; for `CLAUDE.md` they move to the convention doc the
  section indexes. The index's listing for the rule's step,
  cross-filed entries included, is the provenance line, so a
  **kept** rule carries no inline pointer; a **removed** rule points to
  its ledger entry or its new home, as provenance — never as an
  instruction to read the ledger.

## The levers

Session length bounds how many turns replay a result; the levers bound
what a single call returns. They live in three bounded siblings, each
read at its trigger:

- Searching: `context-economy-reading.md` → "Ask for the narrowest
  thing"; search scope, `context-economy-reading.md` → "Narrow by
  SCOPE"; `--context` density, `context-economy-reading.md` → "scales
  with match DENSITY".
- Reading files: `context-economy-reading.md` → "Read large known files
  by slice"; the whole-read licenses, `context-economy-reading.md` →
  "Four sufficient conditions"; section maps,
  `context-economy-reading.md` → "Make the map a PRECONDITION".
- Sweeps: `context-economy-commands.md` → "Sweeps, listings and
  searches" — call-site sweeps, listing and blob commands, the Grep tool.
- MCP reads: `context-economy-commands.md` → "MCP reads and persisted
  results" — Linear and MCP reads, persisted results, structure maps.
- Builds: `context-economy-commands.md` → "Logs, suites and builds" —
  `run_quiet.py` and its logs, suites, builds.
- Polls: `context-economy-commands.md` → "Fan-outs, polls and log
  tails".
- Scripts: `context-economy-commands.md` → "Dry runs, scripts and
  checkers" — dry runs, the scripts you write, checkers.
- Screenshots: `context-economy-images.md` → "Screenshots you take" —
  assert first, clip.
- Images handed over: `context-economy-images.md` → "Supplied
  screenshots and rendered output" — downscale, measure.

## When the harness prefers Bash

A harness may nudge toward doing things in the shell, and in general that
is fine — but three of this repo's conventions **win** wherever the two
disagree, because each is either a hard guard or a capability Bash lacks.
This is a precedence note, not a new rule; it is written from the
context-economy side because that is where the reader actually is when the
nudge arrives.

- **File mutation goes through `Edit` / `Write` regardless.** A `sed -i`
  or a heredoc redirect is blocked or refused here, so "Bash can do the
  job" is simply false in this repo. Implied by the shell-commands guard
  docs; it needs saying here too.
- **A first read of an unknown region uses `Read` with
  `offset`/`limit`.** `cat` cannot slice, and the slice is the whole rule.
  Reach for `sed -n 'A,Bp'` only once a map has given you the range — and
  when you do, it counts against the slice tally
  (`context-economy-reading.md` → "Before the third slice") like any
  other slice.
- **A section map still comes first**, whichever tool draws it.

One occurrence of each is enough to justify writing this down, because the
two blocked calls can never be firmed into an allow-rule: every
repetition is a fresh prompt or a fresh refusal.

**Track consumption ideas as you go.** When something reads as
wasteful mid-session — a payload you only needed a slice of, a call
that repeated, an avoidable fan-out — keep a running note of it.
What you track as you go is what your `Session account` says at the
tail (`/session-metrics`): three to six lines naming the thing, not
the fix, filed nowhere. The daily digest lifts the block beside the
tool's ranked sinks, and `trim-context`, the fold analyst, judges
and files across every session.
