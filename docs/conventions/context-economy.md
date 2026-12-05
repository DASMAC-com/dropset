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
  yesterday's spend by session verb under its line. Then it calls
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
`make skill-size ARGS=--report` ranks the skills with their siblings,
which are reported but never capped. **A size question at another ref
takes the narrow form**: `wc -c` on the worktree file, or
`show_at_ref.py <ref> <path> --count` for the base. Never
`git show <ref>:<path>`, which prints the whole blob whatever `--stat`
or `--no-patch` says.

**There are no exceptions.** No baseline, ceiling or admission path
exists, so the only remedies for an over-cap file are to split it into
siblings read at their trigger or to move its procedure into a tool.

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

- **Ask for the narrowest thing that answers the question.** Use the
  narrowest method / subcommand, field-select where the transport
  allows it (`gh … --json <fields>`, a GraphQL projection), paginate
  instead of dumping, and **never re-fetch what's already in context**.

  This binds the **main loop's own discovery greps**, not just the
  sweeps it hoists for sub-agents — the rule is usually read as being
  about material handed onward, so it gets skipped for a search you run
  for yourself. When the question is *which files* reference a symbol,
  ask `--files-only` (or `grep -l`) and stop: one consumer-discovery
  sweep returned 39 full match lines for a question that was one bit per
  file. Take full lines only once you need to read the surrounding code.

  **An inventory question takes a rollup, not the per-entry listing.**
  To answer "what is in the Actions cache, and how old is the oldest
  entry", take the totals from
  `gh api repos/DASMAC-com/dropset/actions/cache/usage`, and the
  breakdown from `gh cache list --json key,ref,sizeInBytes,createdAt`
  with a `--limit` covering every entry (a sample's oldest `createdAt`
  is wrong) and a `--jq` `group_by` rollup — ref family × kind from the
  key → count, MiB, oldest — at a few hundred tokens. Per-entry output
  only for a named key.

  **Match the search shape to the question type, in every phase** —
  the implement phase included. This is the most recurring lever across
  mined sessions:

  1. **Locate** with `--files-only` (or `--glob <file>`) — one line per
     file, no bodies — or `--locations` when you need the lines, which
     prints `path:line` per match.
  1. **Then read** the one region you actually want, sliced.

  Take context lines only when the question is genuinely *what does
  this code do*, never when it is *where is it* or *does it exist*.

  **Narrow by SCOPE as well as by output form — they are separate
  axes.** The rule above narrows *what each match prints*; it says
  nothing about *how much tree gets searched*. A repo-wide sweep for
  frontend-local identifiers returns generated vectors and wasm glue
  that a `--dir frontend` call never touches. When the claim is
  confined to one tree, pass `--dir <tree>` or `--glob <file>`; reserve
  the unscoped sweep for a claim that really is repo-wide.

  **`--context N` scales with match DENSITY, not match count.** Context
  windows around clustered matches overlap, so they approach buying the
  file outright. So `--context` is for **sparse** matches spread across
  files. When matches cluster in one file, take `--files-only` and then
  slice-read the region; when the target is a single named file, drop
  `--context` altogether and slice. `search_source.py` enforces both
  halves itself, as below: the discipline fails at the moment of
  typing, not the moment of reading this doc.

  **Once the scope is a single named file, the tool CLAMPS a wide
  `--context`.** A sweep over one file buys its matched regions at an
  N-line markup and, on clustered matches, at a *higher* price than
  reading the file. `search_source.py` detects a wildcard-free
  single-file scope from the *arguments* — and a `--dir` / `--glob`
  combination that only *resolves* to one file from the scanned count —
  and narrows the window, saying so on its summary line; take
  `--files-only` and slice-read the region it names. It clamps rather
  than refusing because a refusal keys on **scope** while the cost is a
  function of **match count**, and an unanswered question just costs a
  second one.

  **When the line is known, `--around LINE [--span N]` is the search and the
  slice in one call.** Valid only on a single-file `--glob` (or `--dir`), it
  prints that window (default ±15) with line numbers, marking the pattern's hits
  `path:N:` and the rest `path-N-`; the pattern is optional.

  **Past a size threshold, any `--context` sweep degrades to
  `--files-only` by itself**, whatever its scope, printing the file list
  plus a note saying that it degraded and how to override. This covers
  what the single-file clamp structurally cannot, since the clamp keys on
  scope: a context sweep over one crate *directory* can cost a large
  share of a session's Bash spend to answer a pure location question.
  `--force-context` is the escape hatch, for an adjudication read where
  the surrounding lines genuinely are the question.

  **`--force-context` lifts the degrades and NEVER the single-file
  clamp**, and the asymmetry is deliberate rather than an oversight. The
  degrades fire on the shape of the result — printed size, a spread
  across more than three files, or a dense cluster — where the
  surrounding lines may really be the question and nothing substitutes
  for them. The clamp fires only
  once the caller has *already named one file* — and for that case a
  slice `Read` answers the same question strictly better, so an override
  would buy nothing but a way to pay more.

  So **a clamp is information, not an obstacle.** When it fires, it has
  told you the scope is one file; slice-read the region it names.
  Reaching for `--force-context` there does not work and should not.

  **The clustering and spread advisories are enforced, too.** A
  `--context` sweep spread across more than three files degrades to
  `--files-only` **at any scope**, and ten-plus matches in at most three
  files drops the context and prints the match lines, which carry the
  offsets a slice-read needs. Neither is an exemption for adjudication:
  needing to compare wordings licenses context, never breadth, and two
  representative files saturate a "what shape is this written in"
  question.

  **Enumeration is a third case, beside existence and adjudication.**
  The split above is location (`--files-only` / `--locations`) versus
  reading what code does (`--context`), and a real third shape fits
  neither: *retrieving several known blocks from one file*. That is a
  slice-read — one read spanning them, or a bounded read per block —
  never a grep, however tempting the single call looks: the context
  width truncates the very blocks the sweep was meant to retrieve, so
  it buys overlapping windows *and* the reads that replace them. The
  tool's thresholds cannot save you here: they fire once the call is
  made, and the right move is not to make it.

  **If an earlier call this session already named the file, pass
  `--glob`.** Narrowing the SCOPE is a separate axis from narrowing the
  output, and this one has a concrete trigger: you already know where it
  is. The same tool scoped to one file costs a few hundred tokens per
  call.

  **When you already know where a symbol is DEFINED and are sweeping for
  its consumers, exclude the defining file.** The definition is the one
  match you are guaranteed not to need, and it is usually still in
  context from the read that raised the question — so a `--context`
  sweep re-buys it. This is a third axis, distinct from both the scope
  rule above and the output-width rule: no density heuristic can know
  that one **specific known file** is redundant.

  **A structure map matches TOP-LEVEL declarations only.** Anchor at column zero
  and never add a leading-space alternative (`^ *fn`, `^ *pub fn`): in Rust that
  turns the map into a dump of the `#[cfg(test)]` module, which is routinely
  more than half the file. On one measured file, `^pub enum|^pub struct|^impl`
  cost about a fifth of the leading-space form. The scope can be right and the
  output width wrong, which is why `--glob` does not save it.

  **Before the third slice of one file, sum what you have already
  read.** Past roughly half the file, take one bounded read covering the
  remaining regions instead of continuing to slice. The accumulating case
  looks compliant at every individual step, which is why it needs its own
  trigger: "a planned multi-region read is ONE bounded read" governs
  regions planned up front, and incremental discovery off a map is not
  that. The case is fewer round trips more than raw tokens.

  Three bounds on that tally, each of which has been missed on its own:

  **Count the ACT, not the tool.** The tally counts every mechanism
  together: `Read offset/limit`, `sed -n 'A,Bp'`, `head`,
  `read_result.py --slice`, `show_at_ref.py`, and `cat -n <file>` — that
  last one being a **whole-file read** subject to the four licensing
  conditions below, which it does not look like at the call site. Sixty
  small `sed` reads of one file are a whole-file read with extra steps
  and sixty round trips. Tool *results* are transport-agnostic, and so
  are the *read* rules.

  **The tally is per file, per SESSION — not per burst.** A file
  revisited in a later phase carries its earlier slices forward. This
  bites hardest in a review's fix phase, where a findings catalogue names
  a file the study phase already sliced several times, and each finding
  then looks like a fresh first slice.

  **A formatter autofix invalidates offsets but does NOT reset the
  budget.** Counting "since the last format" makes every autofix a
  laundering step; count the whole run.

  And the case that decides all three in advance: **when you already
  intend to rewrite a file, decide the whole-read license before the
  first slice, not after the third.** A rewrite is a planned multi-region
  read by definition, so it is licensed up front — reaching that
  conclusion after paying for slices means paying for both.

  **An identifier that names something on both sides of the chain
  boundary spans two domains.** At least `leader`, `market` and `vault`
  each name a host-side Rust binding *and* an on-chain account or field
  — `leader` worst of all, being a `Keypair` in the bot, a `Pubkey` on
  vault state, and a parameter name in the chain helpers. Anchor to the
  use (`ctx.leader`) or scope with `--dir` to the crate. This is pattern
  precision, a separate axis from output width.

  **A bare common integer is the numeric form of the same problem.** A
  `'\b200\b'` sweep returns HTTP statuses, durations and test constants.
  Search the assertion or call that uses the number (`len\(\), *200`,
  `size_of::<FillEvent>`), or let the suite find it.

  **Before grepping for a concept, say the widest branch of your pattern
  out loud.** If it is an ordinary English word — `age`, `time`, `state`,
  `value`, `elapsed`, `drain` — it matches prose and identifiers
  throughout, and the result is the file. Anchor it (`\.age`, `fn drain`,
  `age:`), or grep the distinctive branch alone and widen only if that
  comes back empty. The generalizable half: **an alternation's cost is set
  by its worst branch, not by its intent** — a pattern is only as narrow
  as the commonest word in it.

  **A short token that is a prefix or substring of common identifiers
  needs a word-boundary anchor.** Before sweeping for a token under about
  five characters, ask what common words contain it: `pip` returns
  `pipeline`, `piped`, `pip install`; `sig` returns `signature`,
  `signer`; `env` returns `environment`, `envelope`. Anchor with
  `\b…\b` — `\bpips?\b` for a plural — or accept that most of the result
  is noise you will pay to skim. This bounds **what matches at all**,
  which is a different axis from the width rules above.

  **A whole-issue read is for an issue's CONTENT; a decision that turns
  on a field is a field-selected `list_issues`** (for example
  `fields: ["title", "status", "statusType"]`). A whole read to learn
  one enum can **overflow the tool-result cap**, and the failure scales
  the wrong way: the longer an issue's decision history, the likelier a
  whole read overflows, and long-running issues are exactly the ones
  that reach a merged PR.

  **A pattern you have not searched before starts `--files-only`.** The
  tool's degrades catch only a sweep past their thresholds; a
  sub-threshold context sweep is still paid in full, with no notice — so
  the first call needs a rule of its own, and this is it: locate first,
  earn context on a narrowed second call. This does **not** override
  the location-vs-adjudication distinction: an adjudication sweep takes
  context and is right to.

  **Enumeration-for-edit is a THIRD case, and it takes
  `--files-only`.** A sweep whose purpose is to enumerate the sites of a
  rename or a removal produces a **work list** you will open one by one —
  so the context it buys is redundant by construction: every site
  returned is a file you are about to open and edit anyway.

  A rename genuinely *feels* like adjudication, so the distinction is
  **when** you need to see the code: for an enumeration you need each
  site *while editing it*, at which point the file is open; for a true
  adjudication you need it *to decide whether to act at all*, and you may
  never open the file. Only the second earns context in the sweep. This
  also removes the standing reason to pass `--force-context` past the
  spread degrade, which fires correctly on a rename sweep across
  four-plus files — and overriding it there trains the habit of
  overriding it everywhere.

  **Verify a list-producing flag with a count, not the list.** A
  `--print` that dumps hundreds of paths answers the yes/no question
  "did the flag work" at the price of the whole list. Pipe to a count,
  or check one line.

- **Read large known files by slice.** Grep to locate, then `Read`
  with `offset`/`limit`; don't pull a 1000-line file to use 80 lines
  of it. This is **main-loop** discipline during a study phase too, not
  just a sub-agent rule: when you only need a few symbols from a
  reference or generated file, Grep to them first and slice-read — and
  skip a file's trailing `#[cfg(test)]` / `mod tests` when you need its
  API, not its tests. Whole-file `Read` is consistently the single
  largest token sink across review/build sessions. Brief review
  sub-agents to do the same. Families this bites repeatedly:

  - **Codama-generated SDK instruction files** (`sdk/rs/src/generated/**`,
    e.g. `set_reference_price.rs`, `set_liquidity_profile.rs`). To wire
    a CPI you need only the `Accounts` struct and the `InstructionArgs`
    fields; the CPI-`Builder` bulk below them is ~80% of the file and
    usually unread. Grep to `InstructionArgs` (and the accounts struct),
    then `Read` that slice — don't pull the whole ~4k-line-equivalent
    file.
  - **A config / workflow file read for one narrow question.** Grep to
    the block that answers it and slice-read that, not the whole file —
    e.g. to check whether CI's path filter excludes a file, Grep
    `.github/workflows/test.yml` to the `code:` / `predicate-quantifier`
    block (~20 lines) rather than reading all ~4k of it.
  - **A large test-fixture file** (e.g. a 1600-line `fixture.rs`) opened
    for a few helpers. Grep to the helpers you need (the `poke_*`
    builders, a specific `fn`) and slice-read those, rather than
    paginating the whole fixture.
  - **A sibling skill or convention doc.** This rule reads as being about
    large *source* files, but the files a mid-session handoff actually
    reaches for are skill and convention docs — several of which run past
    1800 lines. Grep the doc's headings (`^#`), then slice-read the step
    you want.

  **Ask who else will use the content, not how big the file is.** The
  license below is about **amortization**, and stating it as a list of
  conditions makes it read as being about *large* files — so a small one
  passes an imagined size test and the license itself is never run. A
  192-line whole read for a two-line edit is proportionally worse than a
  600-line read that five lens briefs then reuse. So before reading
  whole, **name who else will use this content**; if the answer is
  "only this edit", slice, whatever the size. The operational corollary:
  **if a search has already named the line you are about to edit, slice
  from that line** — that sweep was a section map, and it counts as one
  even though it came from `search_source.py` rather than a deliberate
  structure grep.

  **Four sufficient conditions for reading a file whole.** Any one of
  them is enough on its own — they are alternatives, not a single
  conjunction.

  1. **You will BOTH edit the file and brief agents on it.** The whole
     file is cheaper *overall* here: excerpts of a crate you are about
     to modify, inlined into every review-lens brief, are paid once and
     amortized across the fan-out. Absent that second use, slice.

  1. **You have planned a multi-region read, and the regions add up to
     most of the file.** Slicing is only cheaper when you are reading
     *less*: several slices can total **more** than one whole read.
     Decide the regions first, then pick — but a planned multi-region
     read is ONE bounded read, never several.

  1. **The file is an exemplar you are about to imitate N times.**
     Reading one file whole to write three new files in its shape
     amortizes across the N outputs rather than across a fan-out, which
     is a different denominator the first condition does not cover. Two
     or more imitations is enough; for exactly one, slice.

  1. **You are proving an ABSENCE, and the absence is the answer.** A
     negative claim about a file cannot be established from a slice: a
     slice shows a thing missing from the lines you read, never from the
     file. Grepping for it only proves you guessed every spelling the
     absence could take — that a workflow job carries no paths-filter,
     no `needs:` gate and no `if:` condition, for instance, is not
     sliceable.

     Two guards ship with this one, because it is the easiest to
     over-claim. It licenses the read only when the absence **is the
     answer being reported**, not when it is a passing assumption; and
     only for a **bounded** file — a negative about a
     multi-thousand-line file wants a tool or a structured query, not a
     read. Say in the report that the read was for a negative, so the
     claim and its evidence travel together.

  And two clarifications that do *not* authorize reading whole:

  - **Citing a file is not a use.** Condition 1 asks for an edit **and**
    a brief; naming the file in prose satisfies neither, and it is the
    reading that keeps getting stretched to cover it. A grep to the
    signatures being cited does the whole job. This is deliberately
    distinct from the rejected argument that defended genuinely
    amortized whole reads (edited **and** quoted into five briefs); that
    rejection stands, and this tightens the same boundary from the other
    side.

  - **"Reading 3+ files to orient" is the trigger for slicing, not an
    exception to it.** Even a small crate gets sliced: a module that is
    ~40% `#[cfg(test)]` is read for two signatures. Grep for the
    structure first — the language's **top-level declaration** shape
    (`^pub enum|^pub struct|^impl`, or its equivalent), anchored at
    column zero and never with a leading-space alternative; the map
    tells you which slice you actually want.

    **Make the map a PRECONDITION, not a recommendation.** A purpose
    trigger is a judgement the reader makes about themselves, so state
    the mechanical form: a `Read` with no `offset`/`limit` on a file
    over ~300 lines should be **preceded by a map in the same turn**.
    That makes the omission visible in the transcript rather than being
    a private call, which is the only part of this a later pass can
    check.

    **Trigger that on the QUESTION you are asking, not the line
    count** — the two compose, and the precondition above does not
    reinstate the threshold as the *decision*. Read them as a floor and
    a rule: the ~300-line precondition is a **mechanical,
    transcript-visible** check that a map was taken, and it decides
    nothing about whether the read was warranted; the purpose trigger is
    what decides that, at any size. A read can satisfy the floor and
    still be wrong, and a 200-line read to learn a convention is still a
    slice.

    A size threshold *on its own* becomes a judgement call exactly at
    the boundary, and quietly exempts the files most often read to
    *learn a convention* — a module one line past it reads as a small
    file. **Reading to learn** — types, conventions, an exemplar you
    will not imitate N times — is always a slice, at any size. Keep ~300
    lines as a secondary backstop for edit-shaped reads.

    **Scope that structure-map grep to the file(s) you are about to
    read.** The instruction names a pattern but no scope, and aimed at
    the whole source set it *becomes* the sink. Pass
    `--glob <the file>`; the map you want is of the file you are
    opening, not of the repo.

    **Match the declaration shape only — and on a prose file, that means
    the heading marker alone.** A section map's whole value is that it is
    much smaller than the file, so an alternation whose widest branch
    matches ordinary content destroys the point: a `Makefile` map that
    adds `^#` returns every comment line, and a doc map that matches
    table rows buys the file's tabular content. For a Makefile match
    `^[a-zA-Z0-9_-]+:`; for a prose doc match the heading marker (`^#`)
    and nothing else; the committed `read_result.py --headings` already
    does exactly this. The general form, which is the part worth
    carrying: **ask what the widest branch of your alternation matches
    on its own.** If you genuinely want the prose headings *and* the
    declarations, ask for them as two narrow queries.

    **On a RECORDS-shaped data file, match one field, not an
    alternation — even when every branch is a legitimate
    declaration.** The rule above catches a branch that matches ordinary
    *content*; this is the case where none of them do and the map is
    still several times too big, because in a file of like objects each
    branch fires **once per record** rather than once per section. The
    branches do not partition the file, they multiply it: three branches
    over N records return 3N lines to answer what one branch answers.
    Pick the single field that **identifies** a record (`'"symbol"'`,
    not `'"symbol"\|"mint"\|"name"'`), and take everything else from the
    slice.

    **A CI workflow is both cases at once.** This repo's workflows carry
    long rationale comments, so a domain noun there (`cache`, `key`,
    `needs`) is prose, and a repeated guard (`needs.changes.outputs.code`)
    fires once per step like a records field. Match one distinctive
    token per question (`^'on':`, `uses: 'Swatinem`).

    **A SQL migration is a comment-heavy file, and reads as if it is
    not.** The comment-alternation rule above names a `Makefile` and a
    prose doc, so a `.sql` file looks like source and gets mapped with
    `--` included — but this repo's migrations carry the explanatory
    prose the house style asks for, so the comments routinely outweigh
    the statements. Map a migration on its **statement** shape
    (`^CREATE|^ALTER|^INSERT|^DROP|^COMMENT ON`) and never on `^--`.
    Committed `search_source.py` refuses the latter outright.

    **Merge ADJACENT regions off the map into one slice read.** Once the
    map has named the regions, two that sit a few lines apart are one
    read, not two: the gap between them is cheaper than a second round
    trip and a second result header. The map is what makes this visible —
    it gives you the line numbers before you spend anything, which is
    precisely when the merge is free to notice.

- **Sweep for call sites before compiling, not by compiling.** When a
  change alters a signature, a public type, or a field shape, name the
  consuming files in one call and fix them in one pass:

  ```sh
  python3 .claude/tools/search_source.py '<symbol>' --files-only
  ```

  That is a few hundred tokens; the compile then **verifies** rather than
  **discovers**. Same reasoning as hoisting a repeated sweep into one
  call — run it once, centrally, instead of letting a slow oracle dribble
  the answer out one error at a time.

  State the trigger precisely, because "let the compiler find it" is a
  genuinely good habit for *checking*: the anti-pattern is using it to
  **enumerate**. The tell is consecutive compiles returning the **same
  error class at different sites**. Each of those builds is wall-clock
  plus a result, and the sweep would have named all of them at once.

- **Don't read a file you are about to delete, or one you just
  authored.** Two cases adjacent to "never re-fetch what's already in
  context" — the existing rule warns against re-reading a file to
  *verify an edit*; these are the two neighbors it doesn't name:

  - **The file is being deleted.** A whole-file `Read` (≈2.8k) of a hook
    the diff removes outright bought a body no one would edit. What a
    deletion needs is the *exported symbol names* other modules import,
    so the callers can be found — Grep for those and skip the body.
  - **The file was just authored in this session.** Re-reading a file you
    wrote a few turns ago, to recover exact strings for `Edit` anchors,
    re-buys content already in context (one run spent two calls and ~110
    lines doing exactly that). Anchor from what you wrote; if the stored
    text is genuinely uncertain, slice the one region.

- **The narrowest-form rule covers listing and blob commands too, not
  just greps.** An existence, location, or single-field question
  answered with a full listing or a whole blob slips past a rule that
  reads as being about search:

  - **`git show <ref>:<path>` prints the whole blob** for what is meant
    as a metadata peek. Neither `--no-patch` nor `--stat` helps — each
    suppresses a *diff*, never a blob dump. Take a size from
    `show_at_ref.py --count` (or `wc -c` on the worktree file), and a
    region from its `--grep` / `--section` / `--slice`.
  - **`git diff` on a generated artifact** asks a content question its
    generator already owns: a conformance vector file is bare digits,
    and any header relayout moves all of them. For the families
    `review_diff.py`'s `DIFF_EXCLUDES` names (the lock files,
    `sdk/*/src/generated`, the IDL, `sdk/conformance`, the Grafana SQL
    mirror) the only question is "did it change, and by how much": take
    `git diff --stat` and stop. Where the content has a gate, the gate
    owns it (`make check-conformance-vectors` and `sdk.yml` for the
    vectors and clients, `make dashboard-sql-check` for the SQL mirror);
    a lock file has none and wants only the stat.
  - **`git ls-files '*.json' -- sdk idl target`** to locate one known
    file: `git ls-files sdk/idl` was the question.
  - **`gh cache list --limit 30`** answers nothing a by-key query
    does not, and lacks a field the key query returns. When the
    question names a key, query by key — a listing is for when you do
    not know the key.
  - **`mcp__github__get_latest_release`** overflows the tool-result
    cap: release payloads embed every asset object. For a version or tag
    lookup use the field-selected `gh api` form — see
    `docs/conventions/github-mcp.md`, which names single-scalar
    lookups as a documented exception to the all-through-MCP rule.

- **When a change renumbers or renames a referenced identifier, write
  the annotate script first — don't open with a pattern sweep.** A
  line-oriented grep cannot see a reference that wraps a line break, and
  it silently misses a stale number that is the *second* entry in a
  list; a script that joins the file and annotates each reference with
  its target's title catches both. The lever is **ordering**, not
  volume: the failure mode is a reference that still matches the pattern
  while pointing at the wrong thing, which no pattern sweep can detect,
  so the exploratory grep round buys nothing you can trust.

- **When the question is "what top-level things exist", list one level.**
  `ls -1R sdk/` returns every generated client file to settle a
  question the top level alone answers. Reach for `ls -1` (or a
  depth-bounded Glob) and recurse only into the one subtree that turns
  out to matter.

- **Reach for the Grep tool first, and hoist a repeated sweep into one
  call.** `grep` has been the most-repeated Bash shape across sessions,
  almost all one-off single-symbol lookups issued in the shell while the
  Grep tool was available. Grep is the cheaper transport (it honors
  gitignore, so it never hands back a match from build output), and it
  is the default even for a lookup you only make once. When a reference
  sweep genuinely does recur — the same symbol across a subsystem, the
  same rule across the convention docs — run it **once** and reuse the
  result set instead of re-issuing a variant per question; that hoisted
  result is also what a sub-agent brief should carry rather than the
  instruction to sweep. The bare-`grep` fallback, for when the Grep tool
  isn't present, and the scope it must be held to are in
  `docs/conventions/shell-commands.md`.

  **Scope a hoisted sweep to non-generated paths.** Hoisting is correct
  and *unscoped* hoisting is expensive: the right sweep can return a
  whole regenerated SDK surface no reader needs. Use the committed
  wrapper, which prunes the generated families and the never-search
  trees (`grep -r` does not honor gitignore, and `target/` alone is
  multi-GB) and reduces to one stable allow-rule however the pattern
  varies:

  ```sh
  python3 .claude/tools/search_source.py '<pattern>' --context 2
  ```

  It shares its exclude lists with `review_diff.py`, so there is one
  owner rather than a set re-derived per run;
  `review_diff.py --print-grep-excludes` prints them as `grep` flags for
  the bare-`grep` fallback. The wrapper also **states its truncation**
  when a cap trims the output — a silent cap reads as "searched
  everything", which is worse than no search.

  **Ask for a sweep's narrowest form, too.** Scoping bounds *where* a
  search looks; narrowness bounds *what it hands back*. "Are each of
  these moved symbols still referenced?" is one bit per symbol. Use
  `-l` (files) when the question is existence, and full `-n` lines only
  when the surrounding code actually has to be read. Hoisting a
  *verbose* sweep merely relocates the sink from a sub-agent into the
  main loop, where it is replayed on every later turn.

  **Recursive existence takes `-l`, never `-c`.** `-c` is per-file and
  prints a `:0` line for every file it walks, so a recursive `grep -rc`
  returns the tree listing. `-c` is for counting matches in a named
  file; `grep -rl` or `search_source.py --files-only` answers "which
  files".

- **Query an indexing MCP before grepping a vendored dependency
  checkout — and never with a wide `-A` window.** Where an MCP indexes
  the dependency (`search_code_advanced`), it is the cheaper transport
  than a context-padded sweep of `~/.cargo/git/checkouts` by an order of
  magnitude.

- **Once you know the page, read it rather than searching for it.** The
  same principle inside an MCP: one broad documentation `search` can
  return tens of thousands of characters for facts that amount to two
  table rows. A `search` is for *locating* a page; a targeted read
  (`query_docs_filesystem`, `read_documentation`, `read_sections`) is
  for taking what is on it.

- **A `list_issues`-style call is a titles-only call, and you will pay
  twice.** It returns every description **truncated anyway**, after
  which the one body actually needed still takes its own `get_issue`.
  When the target id is already known, skip the list entirely; when
  genuinely scanning, budget for the follow-up fetch rather than hoping
  the rows will suffice. Each Linear echo is a fixed cost per call, and
  the budget it belongs to is stated in
  `docs/conventions/linear-automation.md`.

  **Field-select it, always — the `fields` argument exists.** For a
  dedup scan or a board read, `identifier`, `title` and `priority`
  suffice; nothing else is looked at. An unfiltered `list_issues`
  measured **~11k per call** against **~600 tokens** for the same
  Backlog listed compactly. Better still, for a whole-board read use the
  tool that does this by construction:

  ```sh
  python3 .claude/tools/board_batch.py list
  ```

  **For the dedup question specifically, probe the fingerprint — don't
  read bodies.** A fingerprint search answers "does an issue already
  cover this?" at roughly **2% of the cost** of reading the body (~200
  tokens against 8.4k) and answers it *more* reliably than skimming a
  long issue. Cap `limit` at what a human would actually scan (~5),
  request the narrowest field set, and reserve the body read for a
  decision that genuinely turns on surrounding text.

- **Never `Read` a harness-persisted tool result whole — extract the one
  field.** When a result exceeds the inline cap the harness writes it to
  disk and shows a preview, which is a *saving*; reading that file back
  whole re-buys everything the spill saved, envelope and metadata
  included. This is the same "never re-fetch what's already in context"
  rule as above, applied to a payload the *session itself* produced —
  which is why it gets missed.

  **Use the committed slice-reader rather than re-authoring one:**

  ```sh
  # Navigate first — a 40-part body becomes a few hundred bytes of map.
  python3 .claude/tools/read_result.py <file> --field description --headings
  # Then take only the part you want.
  python3 .claude/tools/read_result.py <file> --field description \
      --section 'Part 24'
  ```

  `--field` walks the MCP envelope for you, and `--grep` / `--slice` /
  `--count` cover the rest. `--diff <older-file>` answers "what changed
  since I last read this" against a previous spill of the same object —
  worth knowing because re-reading an amended body otherwise costs as
  much as the first read did.

- **Take a file's structure map once, then keep it.** A section map
  (`grep -n '^fn \|^impl '`, or `^#` for a doc) is cheap, but re-deriving
  it on every edit is not. When a file will be edited in more than two
  places, map it once up front and work from that map.

- **Route verbose build logs away from context.** Prefer `-q` /
  `--quiet` so a `cargo` / `make` "Compiling …" cascade doesn't land
  inline. For a noisy target with no quiet flag, run it through the
  quiet runner, `python3 .claude/tools/run_quiet.py -- CMD ARGS…`
  (with optional `--tail N` / `--label L`): it captures the output to a
  temp log and prints only a one-line summary on success, or — on
  failure — an index of every `…Failed` hook-result line found anywhere
  in the log, then the failing tail plus the exit code and log path (so
  you can `Read` more by slice). A green build is then paid once, not
  replayed every later turn. (Do this within the shell rules — the
  runner captures inside Python, so the command line carries no
  redirect.)

  **The rule is about any repeated command that is verbose on success —
  not about build cascades, and not only about `cargo` and `make`.**
  `pnpm test` / `pnpm exec` / `pnpm install` / `pnpm build` route
  through the runner exactly as `cargo` and `make` do, as does any other
  tool you are about to invoke repeatedly.

  The runner also **surfaces the failing hook's spelling offenders**
  (`Unknown word (…)`, with the file each was found in) above the tail.
  That is worth knowing because cspell runs the tree in *chunks*, so the
  tail window can show a later, *passing* chunk — reporting
  `Issues found: 0 in 0 files` directly beside a `Failed` hook — while
  the real failure sits in an earlier one.

  **Nothing is printed until the command exits.** Output is captured, so
  polling the log while a *backgrounded* run is still in flight returns
  nothing. Wait for the completion notification instead.

- **Verify at checkpoints, not after every edit — whatever the runner
  is.** A fix-verify loop after single-file edits is what `review-pr`
  already forbids, and the rule's Rust-suite wording does not put a
  frontend test script out of scope. Batch a logical change, then verify
  once.

- **When a suite is fast enough to run whole, run it whole — through the
  wrapper.** This is a **granularity** rule, and it is a different axis
  from the two above it: they cover how *verbose* a command is (wrap it)
  and how *often* to run it (at checkpoints). Neither says anything about
  how much of a suite to run, which is why the narrow form keeps getting
  reached for on the reasonable-sounding grounds that it gives a faster
  signal on the one module being edited.

  The reasoning does not survive measurement: a per-module
  `python3 -m unittest discover … -p test_X.py` call costs about 6× a
  wrapped `make tools-tests` call *per call* for a **narrower** answer,
  because it is not wrapped by default while the `make` target is — and
  it misses a sibling test the edit just broke.

  So for anything under `.claude/tools/`, the post-edit check is:

  ```sh
  make tools-tests
  ```

  Both `tools-tests` and `tools-test` route each unittest run through
  `run_quiet.py` in the recipe itself, so a green tree prints one line
  and a red one its failing `FAIL:` / `ERROR:` headers and the log's
  tail. Never wrap the target by hand (a doubled wrapper hides the inner
  summary behind the outer one); `VERBOSE=1` prints the raw output, as
  CI always does.

  Reserve a `-p test_X.py` discover run for a suite that is genuinely
  slow — this one runs in well under a second. The rule generalizes to
  any test target whose whole-suite runtime is a fraction of a round
  trip: the narrow form only pays when the suite is slow enough that the
  *wall-clock* saving exceeds the context it costs, and a sub-second
  suite never clears that bar.

- **Match the build to the iteration, not to CI.** A production-build
  target exists to *mirror CI* — a full dependency install, a wiped
  output directory, an optimizing compile — which makes it a
  **pre-commit / pre-push check, not an inner-loop tool**. Running
  `make decks-build` after every micro-edit pays for what the running
  dev server (`make decks`) hot-reloads instantly and for free. Iterate
  against the dev target; run the production build **once**, before
  committing.

- **Inspect a run_quiet log by its printed path, not a glob.** When you
  need more than the summary, filter the **specific log path the runner
  printed** for that run — never a `*.log` / `make-*.log` wildcard,
  which matches every historical run in the temp dir and balloons the
  result with cross-run noise. (The runner's `inspect` subcommand
  refuses a second positional for exactly this reason, and offers no
  `--latest`.) And when the run is a **background** quiet-runner task,
  wait for its completion notification, then read the summary **once**
  — don't poll the interim log (it suppresses output mid-run, so
  repeated reads just return "(no output)").

  **Filter in a process, not into the result.** Either
  `run_quiet.py inspect <log> --grep <re>` or the Grep tool; both return
  the answer rather than the matched region. Never a shell `grep` /
  `tail` / `head` on a log — those print the matched region into the
  tool result, where it is then replayed on every later turn. To read a
  *region* rather than search for one, use the Read tool's `offset` /
  `limit`.

  **The reason is context cost, and only that.** Do not argue it from
  permission churn: `firm_core.NO_BARE_WILDCARD` is a deny-list of
  *hazardous programs* and `grep` / `tail` / `head` were never members,
  so the permission floor does **not** refuse them — `Bash(grep:*)` is
  already granted here and prompts for nothing. A lever argued from
  "unfirmable churn" is arguing from something that was measured and
  found false.

  **A compiler or test log is a cascade, so cap the matches.** One
  root cause (a private module) prints seventy identical error
  blocks, and the first three answer the question. Grep it with
  `run_quiet.py inspect <log> --grep <re> --max 3`, then slice-read
  one region — never a shell `grep`, least of all `-A` / `-B`, which
  prints every block. A summary-line grep (`test result`, `Running`)
  that wants only the failures takes `--grep 'FAILED|panicked'`, not
  every per-binary line. A lint log is **not** a cascade: its `Failed`
  lines are one per hook, so that grep stays uncapped.

- **Scope a sub-agent fan-out.** Inlining the same large diff into N
  reviewers pays for N resident copies; scope each agent to its files,
  or have them read one shared file, rather than inlining N times.

- **Polls multiply payload.** A read issued once is cheap; the same
  read polled across a CI / merge wait is paid per poll *and* per
  later turn — that's why `review-pr`'s waits use the compact `gh`
  reads above rather than the full-object MCP calls.

- **When the question is "does property P hold across N sites",
  write the checker — do not dump the sites.** This is the one lever
  here that improves **correctness**, not merely cost, which is why
  it is worth stating separately from the narrowness rules above.

  The failure is structural, not a lapse of attention: an eyeball
  sweep over a long list **silently self-limits** — it degrades into
  spot-checking exactly when the list is long enough to matter, and
  reports the same confident verdict either way. A checker does not.
  So report the checker's verdict, not the list it read; and if the
  property is worth verifying more than once, the script belongs
  under `.claude/tools/` with a test (see
  [skill tooling](skill-tooling.md)).

- **Never read a verbose-by-refresh log whole — tail it.** This is a
  distinct class from a build cascade, and it bites hardest because the
  output *looks* like a normal log. A `--watch`-style command re-prints
  its whole table on **every refresh**, so the file grows per poll
  rather than per fact, and only the **last** state informs anything.

  So: for CI waiting use `python3 .claude/tools/wait_for_checks.py`,
  which reports the terminal state and nothing else; for anything else
  in this class — container logs, a progress-bar installer, a
  re-rendering status table — tail it, don't read it. The same shape
  covers a cold `pnpm install`, whose output is nearly all registry
  retries and peer-dependency trees: route it through the quiet runner
  (`python3 .claude/tools/run_quiet.py -- pnpm --dir frontend install`).

  **A log tail's depth follows the log's HOMOGENEITY, not its length.** A
  crash-loop, a retry backoff or a poll loop repeats one line, so
  `--tail 5` is the whole signal; widen only when the tail is
  heterogeneous — a startup sequence, a stack trace, interleaved
  services. Start narrow and widen: re-reading a log is cheap, un-reading
  one is impossible. This is the same shape as taking `--files-only`
  before context on a search, applied to a transport the rules above do
  not reach — a container log is verbose by **repetition** rather than by
  cascade. It covers `docker logs --tail`, a systemd journal read,
  `kubectl logs --tail`, and `tail -n` on any service log alike.

- **Verifying a UI change: assert programmatically, screenshot CLIPPED.** A
  screenshot read back is a top-tier context sink: a 1280×800 capture read back
  at ≈37k is worth about twenty-five whole-file source reads, while a
  **clipped** screenshot, taken with puppeteer's `clip` against an element's
  measured bounding box, costs ~15× less than the average full capture and
  answers "does this control look right" completely. So:

  - **Assert first.** A bounding-box query plus an
    intersection/geometry check is a few hundred bytes and is *stronger*
    evidence than an image, because it is exact. Where the app has its
    own API (Grafana's `/api/search` and its log, for instance), read
    that before any pixel. Screenshot only what no API answers, **once,
    against the final tree** rather than after each edit.
  - **Clip by default.** `clip` takes the rect you just measured, so it
    costs nothing extra to author.
  - **Reserve a full viewport** for when the composition itself is the
    question, take **at most one**, and consider a smaller viewport or a
    reduced `deviceScaleFactor`.
  - **Capture at `deviceScaleFactor: 1`.** This is the second dimension,
    and the rule above bounded only the *extent* — which reads as
    complete, because clipping is the salient waste and gets followed
    while the resolution goes unexamined. A 2x capture is **four times the
    bytes** for a judgement 1x already answers. Reserve 2x for a question
    genuinely about rendering fidelity — hinting, sub-pixel spacing, a
    hairline border — and say so when you take one.

  The lever is *not* "don't screenshot" — full-frame images shown to
  the operator drive real design decisions. It is that the default
  should be clipped and the count deliberate.

  **And one case where the image IS the cheaper reliable evidence.**
  Verifying a `:hover` / `:focus` / `:active` style, do **not** read it
  back with `getComputedStyle`, page-side or over CDP: a forced
  pseudo-state does not surface in any computed-style read, and
  `page.hover()` does not produce `:hover` in headless at all. Both return
  the **resting** value with no error, which looks exactly like a broken
  CSS rule — so the cheap assertion is not merely weaker here, it is
  actively misleading. Force the state with CDP `CSS.forcePseudoState` and
  **compare rendered captures**, or read `CSS.getMatchedStylesForNode`.
  The assert-don't-screenshot rule above is right for layout and wrong for
  state styling, and this is the exception that says which is which.

- **After a formatter rewrites a file you are still editing, take ONE
  bounded read covering all the remaining edits' regions.** A formatter
  invalidates every line the session holds for that file, so the next
  anchored `Edit` needs its exact text again — and the
  "before the third slice, sum what you have read" rule does not fire,
  because each re-read *feels* individually licensed: something just
  invalidated the previous one, so it reads as a fresh **first** read
  rather than a third slice. Cheaper still where possible: order the
  edits **before** the formatter runs, then let the hook reformat once
  at the end.

- **A DRY RUN or expansion is verbose-on-success too.** The rule above
  is stated by naming runners, and a reader checking `make -n` against
  that list sees `make` and then reasons that `-n` exempts it. It does
  not. The class by **shape** is *any command whose output is a
  program's own text rather than its result* — `make -n`, `make -p`,
  `git config --list`, `docker compose config` — and the follow-up is a
  grep of the captured log for the one line in question, never a read of
  the result.

  Why it sticks: you are asking a **targeted** question of a
  **whole-program** dump, so the ratio of wanted to bought lines is
  worst precisely when the target is most recursive. Through the
  wrapper plus a two-pattern grep of the log, the same question costs a
  few dozen tokens.

  Two things specific to a dry run, both counterintuitive: `make -n`
  still **executes** `$(MAKE)` sub-make lines, so it is not
  side-effect-free either (one measured `make -n demo` really did tear
  down the keyless collectors), and the cascade scales with the target's
  recursion depth rather than with the question — so the
  cheapest-looking target produces the fattest result.

- **Bound a probe or extraction script's output at both ends.** When
  probing an unfamiliar external API, go **through a filtering script**
  rather than a bare fetch: a bare `curl` of a catalogue returns every
  attribute block to extract a handful of ids. The mirror-image failure
  is a script whose anchors are too loose: an extraction slicing from a
  start marker to a far-off end marker returns mostly unrelated text.
  Print what you need, not the region it lives in.

- **A script you write is a tool-result generator, so give it the same
  narrowest-form discipline you give a search.** The rules above are
  written as if every payload arrives from someone else's command; the
  expensive ones increasingly arrive from a script authored moments
  earlier, and that authoring step is where the blind spot lives. The
  shape is always the same: the script correctly keeps a huge input out
  of context, then **dumps its own intermediate** instead of the answer.

  So, when you write one:

  - **Default to a ranked one-line-per-item summary**, and make detail
    an explicit flag. Not the reverse: a flag that must be remembered to
    *suppress* output is one that will be forgotten.
  - **Emit the answer shape, not the series.** If the question is "when
    did this change", print the change-point and its neighbors; if it is
    "what values occur", print the distinct values with counts.
  - **Park the full series in a scratchpad file** and slice it if the
    summary turns out to be wrong. That keeps the second look cheap
    instead of making the first one expensive.

- **When replacing a binary asset, compare metadata before content.**
  Reading the outgoing artifact to compare it against the incoming one
  costs a full binary Read, where `file` dimensions on both answer the
  actual question for a few hundred tokens. Ask what you are really
  comparing: dimensions, byte size, and format usually settle it, and
  looking is only warranted once the metadata says they match and you
  still disagree.

- **Treat a screenshot as a 25–60k-token result class.** An image is
  not a cheap glance: a full-viewport (2560×1440) screenshot `Read`s at
  ~30–50k tokens, and on a visual-iteration run image Reads are the top
  sink outright.

  **The price is raw bytes ÷ 4, and that arithmetic is what makes it
  predictable — so do it before the call, not after.** Pixel dimensions
  are the wrong intuition: a *250px* PNG icon at 75–85KB is
  **~20–28k tokens each**. Small on screen does not mean small in
  context; check the file size.

  Request one deliberately, and:

  - **Never re-`Read` an image already in context.** Like every tool
    result it is replayed each turn; a second Read buys the same
    ~40k twice.
  - **Prefer ONE composite capture per round** over several separate
    ones — a single frame showing the whole state beats a gallery of
    partial views at the same total question answered.
  - **Capture only the frames that prove the claim** — the
    broken→fixed pair, not a gallery — at a **reduced resolution**
    (≤1280-wide, or JPEG), so each costs a few k rather than ~45k.

  This is the live-verification discipline (the `/verify` and `/run`
  flows); a proof needs two frames, not four full-res ones.

- **Downscale a *supplied* screenshot before reading it, when the
  question is layout.** The rule above governs captures you take; a
  screenshot the user hands over arrives at full resolution, and cost
  scales with pixel count. A misaligned caption, an overflowing panel,
  or a chart standing on a divider is all legible at half resolution —
  so copy it down first and read the copy. One bare, globbable command:

  ```sh
  sips -Z 1200 <in> --out <copy>
  ```

  In a design-iteration loop every read is single-use, so repetition is
  not the problem — **resolution** is, and downscaling is roughly a 4×
  saving on the dominant sink of such a session. Keep full resolution
  only when the question really is about pixels (anti-aliasing, a
  hairline, an exact color).

- **When a supplied screenshot carries on-chain data, decode the source
  instead of reading the picture.** Distinct from the rule above: this
  one is about the transport of *evidence*, not resolution. The image is
  the *prompt*; a probe that decodes the transaction is the *evidence*.
  So when a screenshot shows on-chain state — balances, a transaction,
  an account — ask for the signature or address and decode that:
  cheaper, and strictly more precise. Downscaling remains the rule for
  layout screenshots, except where the next rule finds a cheaper source
  of truth.

- **When the question is geometry, measure the screenshot — don't read
  it.** The rules above govern *resolution* and *evidence*; this one
  governs **repetition across rounds**, which "never re-`Read` an image
  already in context" does not catch: each round of a debugging loop
  supplies a **fresh** capture, so that rule never fires. The first
  Read earns its keep — orienting, and catching a regression that only
  reads visually. Later rounds of pure geometry pay in pixels for an
  answer that is a number.

  **So: orient once, then measure.** Re-reading pixels is warranted only
  when the *content* is in doubt. For "did the crop land where I meant",
  image dimensions settle it outright — a one-line `file` call. For "is
  this centred" or "did the layout shift", the answer is an ink-band
  measurement: find the horizontal bands of non-background pixels and
  compare the element's ink centre against a known block-centred
  reference to recover the midline.

- **Inspecting rendered output — contact-sheet first, and never at
  native resolution.** The rules above cover screenshots you *take* and
  screenshots you are *handed*. A third class is output your own build
  renders — deck pages, exported frames, generated diagrams — and it is
  the most expensive of the three, because it arrives many-at-once and at
  print resolution: such a session's reads can be nearly all of its
  tool-result cost while following every other rule on this page.

  Capture resolution is a *product* decision — 3× is right for the
  deliverable. The copy you **look at** is the thing to shrink. So:

  - **Contact-sheet the recurring question.** "Did any page clip?" is one
    thumbnail-grid read, not N full-page reads — collapsing a 12-read
    sweep to 1.
  - **Read a single page downscaled**, never the native render. Every
    judgment such a session makes — does the page overflow, does the
    headline wrap, is the footer crowded — is identical at ~1200px and
    costs roughly a tenth.
  - **Re-read only the page a change can touch.** After editing one
    slide, re-render and re-read *that* slide, not a fresh full-deck
    sweep per round.
  - **Measure before you look.** If the question can be stated as a
    number — content bounding box, footer clearance, distinct-image
    count, whether two exports are byte-identical — a measurement
    answers it for a few hundred tokens, and can disprove what
    eyeballing suggests. **Never re-`Read` a frame to confirm an effect
    you have already measured.**

- **Route Docker image operations away from context too.** A
  `docker compose pull` / `up` / `build` dumps a per-layer
  "Downloading / Extracting / Waiting" progress cascade — the same
  noise class as an unwrapped `cargo` build log.
  Pass **`--quiet-pull`** to `docker compose up` / `create` (it keeps
  the final per-image line and drops the layer churn); a bare
  `docker compose pull` takes plain **`--quiet`** instead. Note
  `--quiet-pull` silences only the *pull* — a target that falls back
  to **building** the image still emits a full BuildKit log, so route
  that one through `python3 .claude/tools/run_quiet.py -- …` (or add
  `--quiet-build`) when you're the one invoking it. This applies to
  shell you author in **skills and Makefile targets**, not just
  ad-hoc calls — though a Makefile recipe a human watches is the one
  place to leave a slow build's output visible, since a silent
  multi-minute build reads as a hang.

- **Don't hand-run a check a hook already owns.** `make lint`
  enforces line length (MD013 for Markdown, the "Lines over 80
  columns" hook for code); a manual `grep -nE '^.{81,}$'` pre-check
  over a doc / Markdown diff just re-buys that result into context.
  Trust the lint hook's output instead of a manual over-80 grep.

  **And a hand-rolled width check is not merely redundant — on this
  repo it is wrong.** `awk 'length($0)>80'` counts **bytes**, and an
  em-dash is three of them, so a compliant line of this repo's
  em-dash-heavy prose is flagged LONG, and refuting the false signal
  costs further calls. The gate owns line width; if you ever genuinely
  want a width probe outside it, it must be character-aware — never a
  byte-length tool.

  Same
  for validating edited JSON: an exit-code-only check
  (`python3 -m json.tool … >/dev/null`, or the check routed through
  `run_quiet`) confirms the file still parses without a full pretty-print
  echo — `json.tool` re-emits the **whole file** into context.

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
  when you do, it counts against the slice tally above like any other
  slice.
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
