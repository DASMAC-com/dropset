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
rules in `docs/conventions/linear-automation.md` and the `schedule`,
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

**The line band: target 300–800 changed lines per PR**, measured
across the fleet's merged PRs against per-session cost. Read it as a
shape, not as current dollars — each model's rate lives in
`session_metrics.py`'s `RATES_BY_MODEL` — and as **two separate
bounds**, not one curve:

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

- **Target 300–800** changed lines per PR.
- **Floor around 150**, unless the change is trivially mechanical.
  Below that the fixed overhead dominates.
- **1,000 changed lines is the split trigger** — a **chosen** threshold
  rather than a measured inflection.
- **The upper figures are ceilings, not targets.** Stage the smallest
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
places one, as ever.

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

### Cost bands

The loop has two durable, machine-parsed legs per issue: a
**prediction** at staging and a **measured report** at close
(ratified 2026-10-05).

**At staging** whoever files the issue (a filing skill, the
curator's hand-over or split, the scheduler's one filing) stamps
one line beside the fingerprint, from the band its declared size
falls in:

```text
**Cost band**: $50–100, 300–800 lines, Bedrock
```

| Line band              | Dollar band | Why                           |
| ---------------------- | ----------- | ----------------------------- |
| under 150              | \$35–50     | the roughly \$40 per-PR floor |
| 300–800                | \$50–100    | the target band               |
| split-at-1,000 or more | \$100–160   | over the ceiling; split       |

A declared size between two rows (150–300, 800–1,000) takes the
nearer band, the higher on a tie, and says so. Past 1,000 the issue
splits at staging, unless it is an accepted test-heavy or
prose-deletion overage that a split would leave inert; that takes
the last row.
**The rate basis is Opus 5.5 on Bedrock**, and the bands re-seed at
the next rate swap. A band, never a point: the measured spread inside
one line band ran $39 to $140. Bands bind **Bedrock workers only**. An
issue bound to the Claude subscription (`[Architect/Anthropic]`,
`schedule anthropic`) states its substrate and token
profile instead, because the subscription's internal pricing is opaque
and a subscription dollar figure would be invented.
A default `schedule` runs on Bedrock and is priced like a worker.

**At close** the close tool (`close_session.py`, its session id
defaulting to `CLAUDE_SESSION_ID`, as `session_metrics.py`'s does)
appends one line, marked estimate, in the same zero-echo pass as the
state write; a chore appends `session_metrics.py --cost-line` output
itself, and a scheduler session, with no issue, carries it under the
Planning document's `Session-metrics state` heading. An unresolvable
session id skips the line and says so. For a Bedrock session:

<!-- markdownlint-disable MD013 -->

```text
**Cost actual**: $72 estimate · 140 turns · cache-hit 96% · 2 cold reloads ($9.10), 2026-10-15
```

and for a subscription session, whose cold reloads are counted but not
priced:

```text
**Token profile**: 41M cache-read · 119 turns · cache-hit 95% · 1 cold reload, 2026-10-14
```

<!-- markdownlint-enable MD013 -->

The headline follows the money: cache-hit rate and cold reloads (see
"The prompt-cache TTL" below), not peak prefix, which is right only
while the cache is warm and stays in the full report.

**Only Bedrock bands verify in dollars**: deduplicated transcript
pricing tracks the Bedrock bill, about 8% under it — the classifier's
share — per "Reconciling against the bill" below. A subscription session's
check is the self-consistency of its token profile. Two sessions on
one issue append two lines; a consumer sums them and says so.
`fleet_cost.py reconcile` is the bill-side check on the measured lines.

### The ratified cost posture

Three rulings, recorded here so they are not re-litigated per session:

- **Sonnet-tier task workers are rejected** (operator, 2026-09-11).
  The ~60% token saving does not pay for the redo risk on a PR. Compact
  PRs and the levers below are the ratified levers instead. It scopes to
  implementers whose output lands in a PR: a read-only mechanical
  findings lane, whose error mode is a false positive a skeptic kills
  downstream, may run on the helper tier (operator, 2026-10-22; the
  worked instance is `audit-scope` step 1).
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
spend cap's CloudWatch estimate against the same bill. What it encodes,
all measured over the Opus 5.5 fleet days:

- **The bill is one Marketplace service per model**, named
  `Claude <Family> <version> (Amazon Bedrock Edition)`, under record type
  `Usage`. The bare `Amazon Bedrock` service reads zero every day, a
  convincing false negative. Each model swap adds a service, so the tool
  takes every service with the edition suffix.
- **The Opus 5.5 rates are exact**: billed quantity per usage type times
  `RATES_BY_MODEL` reproduced a day's bill to the cent.
- **Transcripts run about 8% under the bill**, and the gap is the
  classifier, mostly fresh input and output, while both cache tiers
  match within about 2%. It bills inside the session model's own
  service. The tool carries the measured share as `CLASSIFIER_OVERHEAD`
  and flags drift **after** it, past 15%.
- **The spend-cap estimate tracks the bill within about 1%**, slightly
  above it (it prices every model at Opus rates), so on an Opus 5.5
  fleet the cap never leaks and trips at most about 1% early. Its
  `TokenRate*` stack parameters mirror the Opus 5.5 row of
  `RATES_BY_MODEL` and must move with it.
- **Substrate comes from the launch marker** — the session's own
  record (`sessions/<id>`, written at create) first, then its
  worktree's tag marker. A worktree session with neither is reported as
  `unattributed` and kept out of the total. A session launched before
  the record still classifies the old way. An issue-less `schedule`
  session in the base checkout is keyed `schedule`, so each Bedrock
  planning cycle is a priced line of the per-issue table.
- **It runs daily, unprompted.** The `upkeep` pass the `schedule` launcher
  runs leads its cost section with `fleet_cost.py local --by verb`, the
  last seven days and today by the machine's local midnight: billed from
  Cost Explorer's hourly buckets (it needs the payer account's hourly
  preference, and says so when it is off), beside the meter, with
  spend by verb group under yesterday and the week. Then it calls
  `reconcile`, one line per UTC day (`10-28: $463 billed, drift +4.5%`),
  and the bootstrap says those lines out loud, so a rate change or a
  metering bug is flagged as soon as its day settles (D-2). The day's
  friction goes to the digest, where the fold acts on it. Only the
  settled reconcile is judged; the local view is for reading.

### The prompt-cache TTL

**Both substrates hold the one-hour cache tier**, measured over 30 days
of transcripts rather than assumed: every gap past the hour came back
cold, and almost none under it. So `session_metrics.py` prices every
write at the one-hour rate and sets `CACHE_TTL_SECONDS` to an hour: a
**cold reload** is a request after a gap past it whose cache write is
at least half its prefix, counted in every session's headline and,
wherever the line carries dollars, priced at the write rate (never on
the subscription's cost line, nor when a model has no rate). A gap
under the hour costs nothing in re-writes, so the digest needs no gap
histogram. Re-measure when a substrate or the harness's cache settings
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

- **It opens with rate calibration**: the last settled day's reconcile
  drift, then each `RATES_BY_MODEL` row priced against that day's
  `fleet_cost.py rates` read, shown next to the date the row was last
  verified. A row past tolerance is flagged.
- **The window's figures follow, each next to its rolling median**:
  dollars per substrate and per model, the sub-agent share, and the cost
  of re-warming caches across days. A figure over twice its median is
  flagged.
- **A `## Wait` section follows the CI section.** It ranks the day's
  waiting in hours from every session's wait ledger: the pool lock by
  step (the make target or cargo verb), CI checks and the merge queue,
  the verify race, the operator, and idle. Beside that it shows the
  fleet log's build-queue profile by hour and the launch records'
  figures. Then come the ranked
  causes for the analyst, each with a `wait:<dimension>:<cause>`
  fingerprint. Wall clock is the same currency as tokens once
  translated: time per PR is session length.
- **A `## Flows` section follows the wait section.** It ranks the
  day's sessions together for repeated runs of judgment-free turns, by
  the prefix replay one tool run in their place would save — the top
  five (`--flows-full` lists every one), each with a
  `flow:<first>-to-<last>-<n>-<hash>` fingerprint (`flow_shapes.py`).
- **A `## Instruction load` section follows the flows section** (when
  present): one row per verb (see "The instruction-load meter" below).
- **One block per session.** Each block gives the session's per-UTC-day
  slices and its cumulative cost, the exit-time estimate when the session
  left one, its sinks, instruction load and hardening candidates, and
  its own `Session account` block (or "no account"). A session still running is
  marked `live` and digested again the next day. A session resumed
  across days shows up in each day's digest with only that window's
  slice, so no message is counted twice. The first request of each later
  day re-writes the cached prefix, and that cost gets its own line.
- **The allowlist-refresh mining reads the digests** instead of
  re-running the metrics tool once per session. The purge ages the
  `digest-*` files out with the transcripts. The medians' `history.jsonl`
  is never pruned.

**Subscription sessions are quoted at Bedrock rates, labelled "at Bedrock rates,
not billed"**, on every surface: the session report, the digest and
`fleet_cost.py`. The subscription is effectively Bedrock-rate usage at a
heavy subsidy, so the figure says what the work would have cost, and the
label stops anyone reading it as a charge. Only the reconciliation keeps
subscription figures out of its total, because that total is compared against a
bill that subscription usage never appears on.

### The instruction-load meter

File size is a proxy. What a session pays is what its verb loads at
entry and what each pointer leads it to read, so each session gets one
measured figure, the **instruction load**, in bytes, from its main
transcript (`instruction_load.py`; sub-agent transcripts are not
counted in this version). It sums three terms:

- **Resident prose**: every resident line the session report already
  records (the project file, each invoked skill's entry file, the
  skills listing).
- **Reads of a bounded file**: the result bytes of every `Read` of a
  `docs/conventions/*.md`, any markdown file under `.claude/skills/*/`
  other than `SKILL.md`, or a `.claude/shared/*.md`.
- **The Planning document**: the result bytes of every
  `planning_doc.py` run, and of every `Read` of the file a run's
  `--out` spilled the document to. A command that only names the tool
  (a diff of it, its tests) is not a run. The document has no bound,
  on read or write; its bytes are counted only so its growth shows in
  the trend.

Two side counts ride beside it, each naming the files behind it. A
**whole read** is a `Read` of a bounded file with no offset or limit
whose result is over 8,000 bytes. A **cold read** is any `Read` of a
**cold file**: a markdown file no session is told to read, declared
by a `<!-- cold-file -->` comment in its first five lines.

**Where it shows.** `session_metrics.py --brief` prints the figure,
with any nonzero side count and its files, in its closing paragraph;
the JSON report carries the figure, its terms and both counts. The
daily digest prints one row per verb per day: sessions, median,
maximum, and the trailing median over the last seven digests that
recorded the verb (n/a below three). It writes the per-verb medians to
`history.jsonl`. A session resumed across days is counted in each
day's row with its figure so far.

**Who acts.** The digest flags a verb whose median is more than 20%
over its trailing median, and every session with a nonzero side count;
a day with no change flags nothing. The analyst's morning fold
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

`.claude/tools/skill_size.py` caps the committed members of A, and B, in
bytes as `wc -c` reports
them: **32,000** per entry file (frontmatter and rendered regions
included), **1,024** per description, **32,000** for `CLAUDE.md`. It runs
as the `skill-size` lint hook, so CI enforces it. **The caps are byte
budgets, not token budgets at an assumed ratio**: a session's measured
bytes per token feeds `session_metrics.py`'s token figures and is never
grounds for moving a cap.
`make skill-size ARGS=--report` ranks the skills with their siblings'
total, then lists the bounded files below. **A size question at another
ref takes the narrow form**: `wc -c` on the worktree file, or
`show_at_ref.py <ref> <path> --count` for the base. Never
`git show <ref>:<path>`, which prints the whole blob whatever `--stat`
or `--no-patch` says.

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
  cap skips it. `review-pr`'s `history.md` is the example. A file
  listed in `cfg/closed-files.json` is skipped too, since its own
  ceiling already governs it.
- **Out of scope:** product docs under `docs/` outside `conventions/`.

**The doc baseline was seeded once and is closed.**
`cfg/doc-size-baseline.json` froze every bounded file already over the
cap when the bound arrived, each at its size then, naming the task that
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

**The 95 percent watch** flags a file before it hits its cap: the
`skill-size` hook notes, without failing, every subject above 95
percent, on every lint run. `make skill-size ARGS=--utilization` prints
size, cap and percent per subject and exits nonzero naming each one
above the watch; the upkeep pass parses its rows, `trim_levers.py`
calls the same `utilization()`, and a flagged file becomes a
compression task through the normal meta filing flow. The watch is a
warning, never a lowered cap.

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

- [`context-economy-reading.md`](context-economy-reading.md) — searching
  and reading files: the narrowest form, search scope, `--context`
  density, slice reads, the four whole-read licenses and section maps.
- [`context-economy-commands.md`](context-economy-commands.md) —
  commands and their output: call-site sweeps, listing and blob
  commands, the Grep tool, Linear and MCP reads, persisted results,
  `run_quiet.py` and its logs, suites, builds, dry runs, fan-outs,
  polls, checkers and the scripts you write.
- [`context-economy-images.md`](context-economy-images.md) — screenshots
  and rendered output: assert first, clip, downscale, measure.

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
  ([`context-economy-reading.md`](context-economy-reading.md)) like any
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
