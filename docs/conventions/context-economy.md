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
into the transcript**:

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
any call got narrower, but because fewer turns replay each result.

Measured on one long implementation session (ENG-765): its prefix grew
from ~30K to about 900K tokens over 1,351 billed requests, and cache
reads were **\$371 of its \$455 total** — the dominant line by a wide
margin. Modeling the same request count as 3–5 shorter sessions prices
the whole session at **\$155–198**, a **2.3–2.9x** saving against that
\$455 total.

Quote that multiple **total-against-total**. Against the \$371 cache-read
line alone the saving is 1.9–2.4x, and mixing the two denominators is
how this figure was first written down as "2.5–3x on the dominant line",
which is true of neither.

The counterexample from the meta rhythm is the ENG-1194 batch — one
issue carrying the whole parked pool, worked in a **19-hour, \$409** run.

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

**The line band: target 300–800 changed lines per PR.** Measured across
the fleet on 2026-09-11 — per-session cost at verified Bedrock rates,
joined to merged-PR line counts. Read the table as **two separate
bounds**, not as one curve:

| changed lines | cost per line | session total |
| ------------- | ------------- | ------------- |
| 34            | 115 cents     | \$39          |
| 139–326       | ~30 cents     | —             |
| 472           | 15.0 cents    | \$71          |
| 505           | 13.5 cents    | \$68          |
| 571           | 24.5 cents    | \$140         |
| 688           | 14.2 cents    | \$98          |
| 2,408         | 15.2 cents †  | \$367         |
| 6,656         | 6.8 cents †   | \$450         |

† derived from the total, not measured per-line.

The rows are priced at the **Opus 5** Bedrock rates verified that day.
The fleet now runs Opus 5.5, whose rate (1.10x the first-party list
price) was **verified** on the 2026-10-13 fleet day by usage type in
Cost Explorer — see "Reconciling against the bill" below. Against Opus 5
that is about 0.8x on input, output and cache writes but **0.4x on cache
reads**, which dominate these sessions, so a session's blended ratio
sits well below 0.8x. Each model's rate and its verified-or-projected
standing live in one place, `session_metrics.py`'s `RATES_BY_MODEL`;
read the line band as a shape, not as current dollars.

**The LOWER bound is per-line, and it is what "smaller is not
monotonically cheaper" means.** There is a per-PR overhead floor of
roughly **\$40** — bootstrap, the review fan-out, CI, the closing
handoffs, none of which scale with diff size — and a 34-line PR pays it
in full, which is why that row lands near a dollar a line. Two honesty
notes: read the \$40 as an order-of-magnitude figure off the smallest
row rather than an independently measured constant, and read the
four-way split as an attribution rather than four measured components.

**The UPPER bound is not per-line — it is absolute.** Per-line cost
keeps *falling* all the way out (6.8 cents on the largest row), so there
is **no** per-line penalty for a big PR and this section does not claim
one. What makes the two largest rows bad is session **length** — three
days and nineteen hours — which costs absolute dollars and concentrates
a great deal of unmerged work behind a single point of failure. Those
are different quantities from cost per line, which is precisely why the
lower bound is expressed in cents and the upper in lines-as-a-proxy.

An earlier draft of this section called the shape a **U-curve**. The
data does not support a right-hand arm and that claim was withdrawn;
only the left arm is measured.

**The 571-line outlier is the best single argument here.** At 24.5 cents
a line it cost nearly double its band-mates (13.5–15.0) from inside the
same line band, because it was a verification-heavy walkthrough session
against a small diff. Same lines, double the rate, decided by **session
shape** rather than diff size — the lines-are-a-proxy point below,
measured rather than asserted.

The operative numbers:

- **Target 300–800** changed lines per PR.
- **Floor around 150**, unless the change is trivially mechanical.
  Below that the fixed overhead dominates.
- **1,000 changed lines is the split trigger** — a **chosen** threshold
  rather than a measured inflection: the data jumps 688 → 2,408, so
  1,000 is interpolation inside its largest gap.
- **The upper figures are ceilings, not targets.** Stage the smallest
  coherent PR that opens, builds, reviews and merges inside one
  two-to-three-hour session: PRs that waited over a weekend doubled or
  tripled in cost. An issue whose files sit in a live collision cluster
  is sized smaller still, so it lands before its neighbor moves.

**Lines are a PROXY, and it matters which way the proxy fails.** The
billed driver is **turns replaying the cached prefix**, not line count —
a 300-line change argued over for six hours costs more than an 800-line
mechanical one. So the 4-to-5-findings rule and the line band are two
views of a single limit rather than two independent rules, and when they
disagree the **cost report** (ENG-1364) is the ground truth that
supersedes both.

**Which one yields in the interim — because ENG-1364 does not exist
yet.** The two genuinely conflict on the commonest unit in this machine:
a coherent 4–5-part meta fold often lands **under** the 150-line floor,
and the floor's obvious remedy — batch it with something adjacent — is
exactly what the **coherence floor** forbids. So the resolution is not
symmetric. **Coherence and the findings count win; the line floor is a
diagnostic, not a gate.** A sub-150-line PR is a signal that you could
have folded more parts *of the same theme* in — never a license to add
an unrelated one, and never a reason to pad. Naming a tiebreak that is
not yet built would leave a session with nothing to consult, so until
the cost report lands, this paragraph is the tiebreak.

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
**estimated** at order tens of cents — a clean one is a few turns at the
measured per-turn prefix cost — while the serialization it replaces costs
the quadratic.

Flag that as an estimate deliberately, because it is the one
load-bearing figure in this section that is **not** measured, and it is
echoed as settled fact in four other files. A rebase that turns into a
conflict needing the file re-read costs materially more than a clean one,
so the estimate is a floor. The ENG-1364 cost report is what will
measure the first real ones.

The trade-off is operator-ratified for `Claude:` meta work specifically
(2026-09-11), where the strays all contend on the same skill files:
that contention was the original argument for one batch at a time, and
it is now explicitly outweighed. It changes nothing about blocking
edges themselves — no automated writer places one, as ever.

**Measure this in DOLLARS.** Cost is the headline number here — not
token counts, not turn counts. A token figure has to be converted before
it means anything, and the conversion is exactly where the argument gets
lost; every figure above is quoted as spend for that reason. (Reporting
prefix growth and turn counts *alongside* the dollar figure is staged
separately as ENG-1364 — cite it, don't build it here.)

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
curator's hand-over or split, the scheduler's two filings) stamps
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
- **The Bedrock auto-mode classifier's ~7% overhead is accepted burn.**
  It buys the substrate routing and is not a target for trimming. The
  ~7% was September's Sonnet spend as a share of Opus spend; on Opus 5.5
  the same overhead measures about 8% of the bill (see below), and the
  ruling covers it unchanged.
- **Lens agents are never a trim lever.** A lever that thins the review
  fan-out is rejected at filing, as a model downgrade is (2026-10-20).

### Reconciling against the bill

`.claude/tools/fleet_cost.py` closes the loop between what sessions
report and what AWS charges, over **complete UTC days** on both sides
(D-2 settled, D-1 provisional — Cost Explorer lags up to a day).
`reconcile` prices every transcript, sub-agents included, once per
message id, against the billed gross; `spend-cap` checks the daily
spend cap's CloudWatch estimate against the same bill. What it encodes,
all measured 2026-10-14/15 over the Opus 5.5 fleet days 10-08 to 10-13
(`reconcile` on 10-08, 10-09 and 10-13; `spend-cap` adds 10-12):

- **The bill is one Marketplace service per model**, named
  `Claude <Family> <version> (Amazon Bedrock Edition)`, under record type
  `Usage`. The bare `Amazon Bedrock` service reads zero every day, a
  convincing false negative. Each model swap adds a service — the old
  two-name filter (Opus 5, Sonnet 5) would have missed every Opus 5.5
  dollar — so the tool takes every service with the edition suffix.
- **The Opus 5.5 rates are exact**: billed quantity per usage type times
  `RATES_BY_MODEL` reproduced the 10-13 bill to the cent.
- **Transcripts run about 8% under the bill** (8.3, 8.1, 8.3 percent),
  and the gap is the classifier: mostly fresh input and output (about
  85% of the missing dollars), while both cache tiers match within about
  2%. Since the Opus 5.5 swap
  it bills inside the session model's own service, not as a separate
  Sonnet line, so the September "Sonnet at 7% of Opus" multiplier is
  retired. The tool carries the measured share as `CLASSIFIER_OVERHEAD`
  and flags drift **after** it, past 15%.
- **The spend-cap estimate tracks the bill within about 1%**, slightly
  above it (it prices every model at Opus rates), so on an Opus 5.5
  fleet the cap never leaks and trips at most about 1% early. Its
  `TokenRate*` stack parameters mirror the Opus 5.5 row of
  `RATES_BY_MODEL` and must move with it.
- **Substrate comes from the launch marker** — the session's own
  record (`sessions/<id>`, written at create) first, then its
  worktree's tag marker. A worktree session with neither is reported as
  `unattributed` and kept out of the total; an older worktree of the
  retired explore verb lands there, since it once wrote none. A session launched
  before the record still classifies the old way. An issue-less `schedule`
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
of transcripts on 2026-11-23 rather than assumed. Each gap between two
billed main-loop requests was bucketed, and the next request counted
cold when it wrote at least half its prefix to the cache:

| gap         | Bedrock pairs | cold | subscription pairs | cold |
| ----------- | ------------: | ---: | -----------------: | ---: |
| under 5.5m  |         4,866 |    0 |                362 |    1 |
| 5.5m to 55m |           157 |    1 |                 20 |    0 |
| 65m to 3h   |             8 |    8 |                  2 |    2 |
| over 3h     |            21 |   21 |                  1 |    1 |

The edge is sharp: no gap fell between 55 and 65 minutes, and only two
writes inside the hour were cold (not inspected; a context change, such
as a compaction, re-writes the same way). A five-minute TTL would have
made the 5.5m-to-55m row cold; it is not. The test does not check for an
intervening tool result: the half-prefix share stands in for it, since a
warm turn after even a large tool result writes a small fraction of its
prefix. So `session_metrics.py` prices every write at the one-hour rate
and sets `CACHE_TTL_SECONDS` to an hour: a **cold reload** is a request
after a gap past it whose cache write is at least half its prefix,
counted in every session's headline and, wherever the line carries
dollars, priced at the write rate (never on the subscription's cost
line, nor when a model has no rate). A gap under the hour costs nothing
in re-writes, so the digest needs no gap histogram. Re-measure when a
substrate or the harness's cache settings change.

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
- **One block per session.** Each block gives the session's per-UTC-day
  slices and its cumulative cost, the exit-time estimate when the session
  left one, its sinks and hardening candidates, and its own
  `Session account` block (or "no account"). A session still running is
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

Files already over a cap are **frozen** in `cfg/skill-size-baseline.json`
at their size on admission, each naming the issue that retires it. A
frozen file may not grow past its ceiling; `--write` only lowers a
ceiling or drops a retired entry, and admitting a new exception
(`--admit`) must name an issue. **A lowered ceiling carries 10 percent
headroom** — `--write` sets it to `ceil(size × 1.10)`, never above the
old one — so a compressed file does not land at 100 percent and leave
the next writer on it nothing; growth within that headroom is paid from
it, never by a raise. **A raised ceiling is a blocking review finding**
— `--write` cannot raise one, so a raise was hand-edited. A newly
admitted ceiling is a warning the review surfaces with its retiring
issue, so the operator sees every new exception.

`make skill-size ARGS=--utilization` prints size, limit and percent per
subject and exits nonzero naming every one above the **95 percent watch
threshold** — above the 90.9 percent a file reads just after the
ratchet lowers its ceiling, so it flags once about half that headroom is
spent. No hook runs it yet; once a pass does, a flagged file becomes a
compression task through the normal meta filing flow.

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
  The Actions cache holds ~2,900 entries, and one
  `gh cache list --json … --limit 100` returned ≈6.8k — its session's
  largest result by 5x, replayed ~80 turns — to answer "what is on main,
  and how old is the oldest entry". Take the totals from
  `gh api repos/DASMAC-com/dropset/actions/cache/usage`, and the
  breakdown from `gh cache list --json key,ref,sizeInBytes,createdAt`
  with a `--limit` covering every entry (a sample's oldest `createdAt`
  is wrong) and a `--jq` `group_by` rollup — ref family × kind from the
  key → count, MiB, oldest — at a few hundred tokens. Per-entry output
  only for a named key.

  **Match the search shape to the question type, in every phase.** This
  is the single most recurring lever across mined sessions — seven of
  them answered a *location* or *existence* question with a full
  `--context N` sweep, one paying ~3.6k to find a three-line function.
  The rule already existed but was written into `review-pr`'s
  hoisted-grep step, so the implement phase read as exempt. It is not:

  1. **Locate** with `--files-only` (or `--glob <file>`) — one line per
     file, no bodies — or `--locations` when you need the lines, which
     prints `path:line` per match.
  1. **Then read** the one region you actually want, sliced.

  Take context lines only when the question is genuinely *what does
  this code do*, never when it is *where is it* or *does it exist*.

  **Narrow by SCOPE as well as by output form — they are separate
  axes.** The rule above narrows *what each match prints*; it says
  nothing about *how much tree gets searched*, and three sessions paid
  for the gap. One session's single largest result (~3.6k) was a
  repo-wide sweep for identifiers that were entirely frontend-local: it
  returned generated conformance vectors, committed wasm glue and a Rust
  example generator, and the very next call with `--dir frontend`
  answered the real question for a fraction. Another paid ~4.0k
  sweeping 11 frontend files for one function in one known area. When
  the claim is confined to one tree, pass `--dir <tree>` or
  `--glob <file>`; reserve the unscoped sweep for a claim that really is
  repo-wide.

  **`--context N` scales with match DENSITY, not match count.** Context
  windows around clustered matches overlap, so they approach buying the
  file outright. A 3-term alternation at `--context 3` over one
  ~100-line workflow returned 24 matches whose windows largely
  duplicated each other (~3.3k); a `--context 3` sweep hitting 21
  matches inside a single file bought that file roughly twice (~3.1k)
  *after* `--files-only` had already identified it. So `--context` is
  for **sparse** matches spread across files. When matches cluster in
  one file, take `--files-only` and then slice-read the region; when the
  target is a single named file, drop `--context` altogether and slice.
  `search_source.py` enforces both halves itself, as below: the
  discipline fails at the moment of typing, not the moment of reading
  this doc.

  **Once the scope is a single named file, the tool CLAMPS a wide
  `--context`.** A sweep over one file buys its matched regions at an
  N-line markup and, on clustered matches, at a *higher* price than
  reading the file. Measured: the three largest single results of one
  session were exactly this shape — a `--context 6` constants probe over
  one file (39 matches, overflowed the result cap, spilled 32KB to disk,
  three constants actually wanted), a `--context 12` struct probe, and a
  `--context 40` single-symbol probe that is a whole-file read with extra
  steps — ~11.9k together, roughly **60% of that session's entire Bash
  cost**. `search_source.py` detects a wildcard-free single-file scope
  from the *arguments* — and a `--dir` / `--glob` combination that only
  *resolves* to one file from the scanned count — and narrows the
  window, saying so on its summary line; take `--files-only` and
  slice-read the region it names. It clamps rather than refusing
  because a refusal keys on **scope** while the cost is a function of
  **match count** — it rejected genuinely cheap calls, and an unanswered
  question just costs a second one.

  **When the line is known, `--around LINE [--span N]` is the search and the
  slice in one call.** Valid only on a single-file `--glob` (or `--dir`), it
  prints that window (default ±15) with line numbers, marking the pattern's hits
  `path:N:` and the rest `path-N-`; the pattern is optional. It replaces the
  search-then-`Read` pair one session paid on five code questions.

  **Past a size threshold, any `--context` sweep degrades to
  `--files-only` by itself**, whatever its scope, printing the file list
  plus a note saying that it degraded and how to override. This covers
  what the single-file clamp structurally cannot, since the clamp keys on
  scope: the worst measured run was a `--context 2` sweep over one crate
  *directory* — 71 matches across 9 files, ~5.6k, roughly **40% of that
  session's entire Bash cost** — fired to answer a pure location
  question, and no scope rule would have caught it. `--force-context` is
  the escape hatch, for an adjudication read where the surrounding lines
  genuinely are the question.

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
  told you the scope is one file; slice-read the region it names. Reaching
  for `--force-context` there does not work and should not: one session
  with the rule available, operating carefully, still fired two
  `--force-context --context 3` single-file sweeps in one run (≈2.6k and
  ≈2.1k, ~15% of its entire Bash cost) — both carrying the clustering
  advisory in the very result it then consumed, and both asked a pure
  *location* question. That signature — right rule, careful session,
  twice in one run — is why this one is enforced in the tool rather than
  restated here.

  **The clustering and spread advisories are enforced now, too.** They
  were correct and consumed anyway — one session got them on its top two
  sinks (~3.1k, 39% of its Bash cost), and the same failure recurred in
  at least seven more. So a `--context` sweep spread across more than
  three files degrades to `--files-only` **at any scope**, and ten-plus
  matches in at most three files drops the context and prints the match
  lines, which carry the offsets a slice-read needs. Neither is an
  exemption for adjudication: needing to compare wordings licenses
  context, never breadth, and two representative files saturate a "what
  shape is this written in" question.

  **Enumeration is a third case, beside existence and adjudication.**
  The split above is location (`--files-only` / `--locations`) versus
  reading what code does (`--context`), and a real third shape fits
  neither: *retrieving several known blocks from one file*. That is a
  slice-read — one read spanning them, or a bounded read per block —
  never a grep, however tempting the single call looks. Measured: a
  `--context 3` sweep for this answered at ~2.0k, the run's largest
  single result, and **still** needed four separate slice reads
  afterwards, because the context width truncated the very bullets the
  sweep was meant to retrieve. It bought overlapping windows *and* the
  reads that replaced them. This is also the case the tool's own
  thresholds cannot save you from: they fire once the call is made, and
  here the right move is not to make it.

  **If an earlier call this session already named the file, pass
  `--glob`.** Narrowing the SCOPE is a separate axis from narrowing the
  output, and this one has a concrete trigger: you already know where it
  is. Measured in one session, two of its three largest Bash results were
  unscoped sweeps fired when the target was already known — ~3.7k for a
  context sweep over four alternated identifiers to settle a *one-bit*
  question, returning 31 matches across 4 files that were mostly test
  assertions when two regions were wanted; and ~1.8k sweeping a whole
  crate for one config field, when a section map earlier in the same
  session had already named the file. The same tool scoped to one file
  cost ~200–500 tokens per call elsewhere in that run.

  **When you already know where a symbol is DEFINED and are sweeping for
  its consumers, exclude the defining file.** The definition is the one
  match you are guaranteed not to need, and it is usually still in
  context from the read that raised the question — so a `--context`
  sweep re-buys it. Measured: a session that had just read a constant's
  definition swept the identifier with `--context 12`, its largest
  `search_source` call at ~1.5k, and roughly half the payload was the
  definition site it had read moments earlier. The question was solely
  how the caller passes the value.

  This is a third axis, distinct from both the scope rule above and the
  output-width rule: the sweep here was *already* narrow — two files,
  both genuine hits — and the tool's degrades correctly did not fire,
  since four matches across two files is neither clustered nor spread.
  What was wasteful was one **specific known file**, which no
  density heuristic can know is redundant.

  **A structure map matches TOP-LEVEL declarations only.** Anchor at
  column zero and never add a leading-space alternative (`^ *fn`,
  `^ *pub fn`): in Rust that turns the map into a dump of the
  `#[cfg(test)]` module, which is routinely more than half the file. One
  correctly-`--glob`-scoped map over a ~2140-line file returned **97
  matches at ~1.9k** — roughly 80 of them test-module functions from a
  block spanning lines ~810–2140 — to choose which regions of a ~17-line
  type surface to read. `^pub enum|^pub struct|^impl` alone would have
  cost about a fifth. The scope was right and the output width was wrong,
  which is exactly why `--glob` did not save it. This is the same failure
  as the comment-alternation case below, but that one names comment lines
  specifically, so it does not fire here.

  **Before the third slice of one file, sum what you have already
  read.** Past roughly half the file, take one bounded read covering the
  remaining regions instead of continuing to slice. The accumulating case
  looks compliant at every individual step, which is why it needs its own
  trigger: one session ran the prescribed declaration map over a ~650-line
  `Makefile` and then sliced it **five** times off that map — 225 lines,
  98, 50, 26, 14, about 413 lines in total, the first slice alone its
  largest single result at ~3.3k. Both adjacent rules were followed and
  neither applies: "a planned multi-region read is ONE bounded read"
  governs regions planned up front, and these were discovered
  incrementally; "if you already ran the map, slice from it" fires when a
  map is followed by a *whole-file* read, not by many slices. Be honest
  about the size of the win — a whole read of that file is ~6k, so five
  slices at ~413 lines were not obviously worse in raw tokens. The
  stronger case is fewer round trips.

  Three bounds on that tally, each of which has been missed on its own:

  **Count the ACT, not the tool.** This rule is phrased around `Read`
  with `offset`/`limit`, so it does not fire when the slicing is done some
  other way — and the rule's purpose is bounding the accumulation, not
  the mechanism. A shell slice costs the same as a tool slice. So the
  tally counts every mechanism together: `Read offset/limit`,
  `sed -n 'A,Bp'`, `head`, `read_result.py --slice`, `show_at_ref.py`,
  and `cat -n <file>` — that last one being a **whole-file read** subject
  to the four licensing conditions below, which it does not look like at
  the call site, and which is how a 99-line file got bought whole for a
  one-region edit. Sixty small `sed` reads of one file are a whole-file
  read with extra steps and sixty round trips.

  This is the second measured instance of a rule missing because it named
  a transport. The general principle is worth stating: this document opens
  by saying tool *results* are transport-agnostic, and that framing was
  never carried into the *read* rules. It applies to both.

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
  vault state, and a parameter name in the chain helpers. A host-side
  sweep for the maker bot's leader keypair returned **92 matches across
  36 files**, mostly on-chain state unrelated to the signing key; the
  next call, anchored to the host-side use, answered it in one file.
  Anchor to the use (`ctx.leader`) or scope with `--dir` to the crate.
  This is pattern precision, a separate axis from output width.

  **A bare common integer is the numeric form of the same problem.**
  Hunting the old 200-byte `FillEvent` size pin, a `'\b200\b'` sweep over
  Rust and TypeScript returned 87 matches across 40 files (≈2.1k) — HTTP
  statuses, durations, test constants — and the real pin, an
  `assert_eq!(body.len(), 200)`, was found by `make test` failing. Search
  the assertion or call that uses the number (`len\(\), *200`,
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
  is noise you will pay to skim. Measured at ~2.1k for a ~10-line answer
  where the anchored form was a few hundred tokens. This bounds **what
  matches at all**, which is a different axis from the width rules above.

  **A whole-issue read is for an issue's CONTENT; a decision that turns
  on a field is a field-selected `list_issues`.** Reading an issue whole
  to learn one enum cost ~6.0k in one measured case, and a second
  **overflowed the tool-result cap** (64.3KB, spilled to disk) so the
  field was not even readable — then a recovery `list_issues` with
  `fields: ["title", "status", "statusType"]` answered it for ~2.5k. That
  is ~8.5k plus a disk spill to classify two issues, and the failure
  scales the wrong way: the longer an issue's decision history, the
  likelier a whole read overflows, and long-running issues are exactly
  the ones that reach a merged PR.

  **A pattern you have not searched before starts `--files-only`.** The
  tool's degrades catch only a sweep past their thresholds; a
  sub-threshold context sweep is still paid in full, with no notice — so
  the first call needs a rule of its own, and this is it: locate first,
  earn context on a narrowed second call. Five of one session's seven
  largest results were context-bearing sweeps (~7.4k of a ~25k
  session), and the instructive one was purely locational. This does
  **not** override the location-vs-adjudication distinction: the same
  session's adjudication sweeps took context and were right to, finding
  three real stale-comment defects.

  **Enumeration-for-edit is a THIRD case, and it takes
  `--files-only`.** A sweep whose purpose is to enumerate the sites of a
  rename or a removal produces a **work list** you will open one by one —
  so the context it buys is redundant by construction: every site
  returned is a file you are about to open and edit anyway. Measured: a
  removal sweep with `--context 4` returned 8 matches across 7 files at
  ~1.7k, the session's fourth-largest result; the tool printed its own
  advisory recommending `--files-only`, the result was consumed anyway,
  and all seven files were then opened and edited — so the payload was
  bought twice.

  The reason the two-case split kept missing this is that a rename
  genuinely *feels* like adjudication, so the rule read as licensing
  context and the advisory read as a false positive. The distinction is
  **when** you need to see the code: for an enumeration you need each
  site *while editing it*, at which point the file is open; for a true
  adjudication you need it *to decide whether to act at all*, and you may
  never open the file. Only the second earns context in the sweep. This
  also removes the standing reason to pass `--force-context` past the
  spread degrade, which fires correctly on a rename sweep across
  four-plus files — and overriding it there trains the habit of
  overriding it everywhere.

  **Verify a list-producing flag with a count, not the list.** One
  session's largest single result (~5.8k, ~35% of its Bash cost) was a
  new tool's `--print` dumping ~600 repo paths to answer the yes/no
  question "did the flag work". Pipe to a count, or check one line.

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
    1800 lines. One two-line copy PR spent ~93% of its whole Read cost on
    two `SKILL.md` files, one of them read whole, when all it needed was
    the title/description format section. Grep the doc's headings
    (`^#`), then slice-read the step you want.

  **Ask who else will use the content, not how big the file is.** The
  license below is about **amortization**, and stating it as a list of
  conditions makes it read as being about *large* files — so a small one
  passes an imagined size test and the license itself is never run. A
  192-line whole read for a two-line edit is proportionally worse than a
  600-line read that five lens briefs then reuse. Measured in one
  session beside two correctly-licensed reads: a 192-line module read
  whole (~2.3k) for one call site plus one import, never briefed to any
  agent — and a sweep minutes earlier had already named the exact line.
  So before reading whole, **name who else will use this content**; if
  the answer is "only this edit", slice, whatever the size. The
  operational corollary: **if a search has already named the line you
  are about to edit, slice from that line** — that sweep was a section
  map, and it counts as one even though it came from
  `search_source.py` rather than a deliberate structure grep.

  **Four sufficient conditions for reading a file whole.** Any one of
  them is enough on its own — they are alternatives, not a single
  conjunction. This used to read as one condition ("only when you will
  BOTH edit the file and brief agents on it") sitting beside a sibling
  rule that favoured exactly what it forbade, and neither cited the
  other. Four sessions landed in that gap and each resolved it by
  guessing: one whole-read of a workflow touched six separate regions
  with no fan-out at all, another read two substantially-rewritten files
  whole where slicing would have cost four separate reads, a third read
  one exemplar whole in order to write three new files in its shape.
  All three were right, and the doc said all three were violations.

  1. **You will BOTH edit the file and brief agents on it.** The whole
     file is cheaper *overall* here. One session's top five main-loop
     results were whole-file `Read`s (~23k) of the crate it was about to
     modify — and those same excerpts then went inline into all five
     review-lens briefs, which is what held every lens under its turn
     cap. Paid once, amortized five times. Absent that second use,
     slice.

  1. **You have planned a multi-region read, and the regions add up to
     most of the file.** Slicing is only cheaper when you are reading
     *less*. One run read `swap.rs` across four separate slices
     totalling **more** than a single whole-file read; another spent a
     whole-file `Read` (~4.4k) on a dispatcher to find one append point.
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
     absence could take. One session read a 118-line workflow whole
     (~1.6k) to establish that a job carries no paths-filter, no
     `needs:` gate and no `if:` condition, and therefore that a new hook
     in it reaches the merge queue — not sliceable, and the read was the
     cheapest sound way to it.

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
    reading that keeps getting stretched to cover it. One session read a
    230-line module whole (~2.6k) under the edit-plus-brief license when
    neither happened — the file was only *cited by name*, and roughly
    forty percent of it is test code. A grep to the signatures being
    cited does the whole job. This is deliberately distinct from the
    rejected argument that defended genuinely amortized whole reads
    (edited **and** quoted into five briefs); that rejection stands, and
    this tightens the same boundary from the other side.

  - **"Reading 3+ files to orient" is the trigger for slicing, not an
    exception to it.** Survey-time whole-file reads were the single
    largest sink of one session (top five, ~15k). The crate was small,
    so no per-file budget felt warranted — yet `model.rs` is ~40%
    `#[cfg(test)]` and only two signatures were needed. Grep for the
    structure first — the language's **top-level declaration** shape
    (`^pub enum|^pub struct|^impl`, or its equivalent), anchored at
    column zero and never with a leading-space alternative; the map
    tells you which slice you actually want.

    **Make the map a PRECONDITION, not a recommendation.** A purpose
    trigger is a judgement the reader makes about themselves, which is
    exactly what the line-count trigger was replaced for being — and the
    session that landed the purpose reframing violated it on its own
    second-largest result. So state the mechanical form: a `Read` with no
    `offset`/`limit` on a file over ~300 lines should be **preceded by a
    map in the same turn**. That makes the omission visible in the
    transcript rather than being a private call, which is the only part of
    this a later pass can check.

    Note the asymmetry that motivates it: the search rules **act** —
    `search_source.py` clamps a wide `--context` on a single named file,
    degrades past a size threshold, and refuses a comment-marker section
    map — while the read rules only advise. That gap is the finding, and
    the honest fix is a read tool that degrades a whole-file request the
    way the search tool does; the precondition above is the cheap step
    available without one.

    **Trigger that on the QUESTION you are asking, not the line
    count** — the two compose, and the precondition above does not
    reinstate the threshold as the *decision*. Read them as a floor and
    a rule: the ~300-line precondition is a **mechanical,
    transcript-visible** check that a map was taken, and it decides
    nothing about whether the read was warranted; the purpose trigger is
    what decides that, at any size. A read can satisfy the floor and
    still be wrong, and a 200-line read to learn a convention is still a
    slice.

    Written as a size threshold *on its own* ("any `Read` over ~300
    lines") it becomes a judgement call exactly at the boundary, and it
    quietly exempts the files most often read to *learn a convention*. Measured:
    a **310-line** module — one line past the threshold, and reading as
    a small file — was read whole at **~3.4k**, that session's single
    largest result of any kind, when what was needed was three regions
    totalling ~60 lines and none of the whole-read conditions applied.
    The same session sliced correctly whenever the purpose *was*
    editing, which is what identifies the culprit: the size trigger is
    not what failed, the purpose framing is. **Reading to learn** —
    types, conventions, an exemplar you will not imitate N times — is
    always a slice, at any size. Keep ~300 lines as a secondary
    backstop for edit-shaped reads.

    **Scope that structure-map grep to the file(s) you are about to
    read.** The instruction names a pattern but no scope, and aimed at
    the whole source set it *becomes* the sink: an
    `^export|^function|^const` probe returned 747 matches across 75
    files, and that sweep was one session's single largest result
    (~4.5k) — fired to map the structure of two files it had already
    identified, and answering nothing the run went on to use. Pass
    `--glob <the file>`; the map you want is of the file you are opening,
    not of the repo.

    **Match the declaration shape only — and on a prose file, that means
    the heading marker alone.** A section map's whole value is that it is
    much smaller than the file, so an alternation whose widest branch
    matches ordinary content destroys the point. Two measured shapes:
    a `Makefile` map spelled `^[a-zA-Z0-9_-]*:|^# |^##` returned every
    comment line in a file that is mostly prose comments (**~5.4k**, that
    session's single largest result, to answer "where are the rules");
    and a map over a 1,275-line doc that matched headings **and every
    table row** returned ~2.6k for a where-question two headings
    answered — the widest branch bought the file's entire tabular
    content. For a Makefile match `^[a-zA-Z0-9_-]+:`; for a prose doc
    match the heading marker (`^#`) and nothing else; the committed
    `read_result.py --headings` already does exactly this. The general
    form, which is the part worth carrying: **ask what the widest branch
    of your alternation matches on its own.** If you genuinely want the
    prose headings *and* the declarations, ask for them as two narrow
    queries.

    **On a RECORDS-shaped data file, match one field, not an
    alternation — even when every branch is a legitimate
    declaration.** The rule above catches a branch that matches ordinary
    *content*; this is the case where none of them do and the map is
    still several times too big, because in a file of like objects each
    branch fires **once per record** rather than once per section. The
    branches do not partition the file, they multiply it: three branches
    over N records return 3N lines to answer what one branch answers.
    Measured: a 394-line JSON array of stablecoins mapped with
    `'"symbol"\|"mint"\|"name"'` returned ~88 lines at **~1.0k**, that
    session's largest Bash result, where `'"symbol"'` alone returns ~25
    and answers the same navigational question — the mint and name
    values were never used from the map and both came from the slice
    that followed. Pick the single field that **identifies** a record,
    and take everything else from the slice.

    **A CI workflow is both cases at once.** This repo's workflows carry
    long rationale comments, so a domain noun there (`cache`, `key`,
    `needs`) is prose, and a repeated guard (`needs.changes.outputs.code`)
    fires once per step like a records field. Measured on `test.yml`: a
    map alternating trigger branches with `cache|save-if|key:` returned
    ≈1.4k to locate the `on:` block and ~5 cache steps, and an
    `event_name|paths-filter|needs\.|outputs:|if:` map hit 50+ copies of
    that guard (≈700). Match one distinctive token per question
    (`^'on':`, `uses: 'Swatinem`).

    **A SQL migration is a comment-heavy file, and reads as if it is
    not.** The comment-alternation rule above names a `Makefile` and a
    prose doc, so a `.sql` file looks like source and gets mapped with
    `--` included — but this repo's migrations carry the explanatory
    prose the house style asks for, so the comments routinely outweigh
    the statements. Map a migration on its **statement** shape
    (`^CREATE|^ALTER|^INSERT|^DROP|^COMMENT ON`) and never on `^--`.
    Committed `search_source.py` now refuses the latter outright.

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
  just greps.** Four instances across three sessions, all the same
  shape: an existence, location, or single-field question answered with
  a full listing or a whole blob. The rule reads as being about search,
  so these slipped past it.

  - **`git show <ref>:<path>` prints the whole blob** (~3.8k) for what
    was meant as a metadata peek. Neither `--no-patch` nor `--stat`
    helps — each suppresses a *diff*, never a blob dump. Take a size
    from `show_at_ref.py --count` (or `wc -c` on the worktree file),
    and a region from its `--grep` / `--section` / `--slice`.
  - **`git diff` on a generated artifact** asks a content question its
    generator already owns. One session ran `git diff -U0` on
    `sdk/conformance/simulate_swap_vectors.json`, a one-number-per-line
    byte array: ~6.8k tokens of bare digits, the largest result of the
    session, replayed on ~380 later turns, to learn what a stat already
    said (the vectors embed raw market bytes, so any header relayout
    moves all of them). For the families `review_diff.py`'s
    `DIFF_EXCLUDES` names (the lock files, `sdk/*/src/generated`, the
    IDL, `sdk/conformance`, the Grafana SQL mirror) the only question
    is "did it change, and by how much": take `git diff --stat` and
    stop. Where the content has a gate, the gate owns it
    (`make check-conformance-vectors` and `sdk.yml` for the vectors and
    clients, `make dashboard-sql-check` for the SQL mirror); a lock
    file has none and wants only the stat.
  - **`git ls-files '*.json' -- sdk idl target`** returned ~2.2k to
    locate one known file. `git ls-files sdk/idl` was the question.
  - **`gh cache list --limit 30`** cost ~1.1k and answered nothing;
    querying by exact key cost ~200 tokens **and** returned a field the
    listing does not carry. When the question names a key, query by key
    — a listing is for when you do not know the key.
  - **`mcp__github__get_latest_release`** returned 60,413 characters,
    overflowed the tool-result cap and had to be redone: release
    payloads embed every asset object. For a version or tag lookup use
    the field-selected `gh api` form — see
    `docs/conventions/github-mcp.md`, which now names single-scalar
    lookups as a documented exception to the all-through-MCP rule.

- **When a change renumbers or renames a referenced identifier, write
  the annotate script first — don't open with a pattern sweep.** One
  session put 38 greps (~8.2k) into sweeping page cross-references
  during a slide renumber, and the sweep was structurally wrong-shaped
  twice over: a line-oriented grep cannot see a reference that wraps a
  line break, and it silently misses a stale number that is the *second*
  entry in a list. Both classes escaped the manual sweep and were caught
  only by a scratchpad script that joined the file and annotated each
  reference with its target's title. The lever is **ordering**, not
  volume: the failure mode is a reference that still matches the pattern
  while pointing at the wrong thing, which no pattern sweep can detect,
  so the exploratory grep round buys nothing you can trust.

- **When the question is "what top-level things exist", list one level.**
  `ls -1R sdk/` returned every generated client file (≈1.4k) to settle
  whether `sdk/rs` was a plausible home for one function — a question the
  top level alone answered. Reach for `ls -1` (or a depth-bounded Glob)
  and recurse only into the one subtree that turns out to matter.

- **Reach for the Grep tool first, and hoist a repeated sweep into one
  call.** `grep` has been the single most-repeated Bash shape in four
  consecutive sessions (×26, ×29, ×63, ×54) — almost all of them
  one-off single-symbol lookups issued in the shell while the Grep tool
  was available, and almost none of them reused. Grep is the cheaper
  transport (it honors gitignore, so it never hands back a match from
  build output), and it is the default even for a lookup you only make
  once. When a reference sweep genuinely does recur — the same symbol
  across a subsystem, the same rule across the convention docs — run it
  **once** and reuse the result set instead of re-issuing a variant per
  question; that hoisted result is also what a sub-agent brief should
  carry rather than the instruction to sweep. The bare-`grep` fallback,
  for when the Grep tool isn't present, and the scope it must be held
  to are in `docs/conventions/shell-commands.md`.

  **Scope a hoisted sweep to non-generated paths.** Hoisting is correct
  and *unscoped* hoisting is expensive: one session's largest single
  main-loop result was exactly the right sweep, returning the whole
  regenerated SDK surface (a 658-line generated instruction file) no
  reader needed. Use the committed wrapper, which prunes the generated
  families and the never-search trees (`grep -r` does not honor
  gitignore, and `target/` alone is multi-GB) and reduces to one stable
  allow-rule however the pattern varies:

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
  search looks; narrowness bounds *what it hands back*. A correctly
  hoisted "are each of these 7 moved symbols still referenced?" sweep
  came back as ~130 full match lines (≈4.2k, that session's single
  largest result), most of them one file repeating one constant 40 times
  — for a question that is one bit per symbol. Use `-l` (files) when the
  question is existence, and full `-n` lines only when
  the surrounding code actually has to be read. Hoisting a *verbose*
  sweep merely relocates the sink from a sub-agent into the main loop,
  where it is replayed on every later turn.

  **Recursive existence takes `-l`, never `-c`.** `-c` is per-file and
  prints a `:0` line for every file it walks, so a recursive `grep -rc`
  returns the tree listing: one `grep -rn -c '"tags"'` over a dashboards
  directory came back as ~60 lines (≈1.0k), nearly all zeros, to learn
  that three files held the key. `-c` is for counting matches in a named
  file; `grep -rl` or `search_source.py --files-only` answers "which
  files".

- **Query an indexing MCP before grepping a vendored dependency
  checkout — and never with a wide `-A` window.** Answering "does this
  framework support optional accounts, and how is `None` encoded" cost
  ≈6.2k + ≈2.9k across two context-padded sweeps of
  `~/.cargo/git/checkouts`, the larger being that session's single
  biggest result — while four `search_code_advanced` calls against the
  same dependency's MCP answered adjacent questions for **1.3k total**.
  Where an MCP indexes the dependency, it is the cheaper transport by an
  order of magnitude.

- **Once you know the page, read it rather than searching for it.** The
  same principle inside an MCP: one broad documentation `search` returned
  ~89k characters (large enough to be persisted to disk) and another
  ≈5.6k, for facts that amounted to two table rows. A `search` is for
  *locating* a page; a targeted read (`query_docs_filesystem`,
  `read_documentation`, `read_sections`) is for taking what is on it.

- **A `list_issues`-style call is a titles-only call, and you will pay
  twice.** Listing 9 children of a parent cost 3.3k and returned every
  description **truncated anyway**, after which the one body actually
  needed still took its own `get_issue`. When the target id is already
  known, skip the list entirely; when genuinely scanning, budget for the
  follow-up fetch rather than hoping the rows will suffice. Each Linear
  echo is a fixed cost per call, and the budget it belongs to is stated
  in `docs/conventions/linear-automation.md`.

  **Field-select it, always — the `fields` argument exists.** For a
  dedup scan or a board read, `identifier`, `title` and `priority`
  suffice; nothing else is looked at. An unfiltered `list_issues`
  measured **~11k per call**, twice in one session, against **~600
  tokens** for the same Backlog listed compactly — an 18-fold difference
  on a call the planning and filing skills make every pass. Better
  still, for a whole-board read use the tool that does this by
  construction:

  ```sh
  python3 .claude/tools/board_batch.py list
  ```

  **For the dedup question specifically, probe the fingerprint — don't
  read bodies.** A fingerprint search answers "does an issue already
  cover this?" at roughly **2% of the cost** of reading the body (~200
  tokens against 8.4k) and answers it *more* reliably than skimming a
  long issue. Two sessions instead paid ~5.6k and ~3.0k for dedup
  searches that returned full issue objects — truncated descriptions,
  project / team / assignee ids, timestamps — to settle a yes/no. Cap
  `limit` at what a human would actually scan (~5), request the
  narrowest field set, and reserve the body read for a decision that
  genuinely turns on surrounding text.

- **Never `Read` a harness-persisted tool result whole — extract the one
  field.** When a result exceeds the inline cap the harness writes it to
  disk and shows a preview, which is a *saving*; reading that file back
  whole re-buys everything the spill saved, envelope and metadata
  included. One session's single largest result (≈13.7k) was exactly
  this: a `Read` of the JSON the Linear MCP had spilled, when only the
  `description` field was wanted out of a 53KB envelope. This is the same
  "never re-fetch what's already in context" rule as above, applied to a
  payload the *session itself* produced — which is why it gets missed.

  **Use the committed slice-reader rather than re-authoring one.** Two
  sessions mined an oversized spill with hand-written grep-and-slice
  scratchpad scripts before the shape was extracted; the second wrote
  essentially the same script from scratch. It now exists:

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
  much as the first read did. One live use of it reported an amendment in
  **11 diff lines** instead of a second 52KB read.

- **Take a file's structure map once, then keep it.** A section map
  (`grep -n '^fn \|^impl '`, or `^#` for a doc) is cheap, but re-deriving
  it on every edit is not: one session re-grepped the same file's map
  several times as editing moved through it. When a file will be edited
  in more than two places, map it once up front and work from that map.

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
  Framing it around "Compiling …" is what let a whole runner slip
  through: one session ran the frontend test script **12 times** and a
  frontend `exec` **9 times**, all unwrapped, for ~5.2k combined on
  output that is one summary line when it passes. Every entry in that
  session's hardening table was a `pnpm` shape. So `pnpm test` /
  `pnpm exec` / `pnpm install` / `pnpm build` route through the runner
  exactly as `cargo` and `make` do, as does any other tool you are about
  to invoke repeatedly.

  The runner also **surfaces the failing hook's spelling offenders**
  (`Unknown word (…)`, with the file each was found in) above the tail.
  That is worth knowing because cspell runs the tree in *chunks*, so the
  tail window routinely showed a later, *passing* chunk — reporting
  `Issues found: 0 in 0 files` directly beside a `Failed` hook — while
  the real failure sat in an earlier one. Three sessions paid a
  follow-up grep over the captured log to find the word, one of them
  four separate times.

  **Nothing is printed until the command exits.** Output is captured, so
  polling the log while a *backgrounded* run is still in flight returns
  nothing — one session made seven such `tail` calls, all empty. Wait
  for the completion notification instead.

- **Verify at checkpoints, not after every edit — whatever the runner
  is.** The 12 test runs above were a fix-verify loop after single-file
  edits, which `review-pr` already forbids; it slipped because that rule
  is written in terms of the Rust suites, so a frontend test script read
  as out of scope. It is not. Batch a logical change, then verify once.

- **When a suite is fast enough to run whole, run it whole — through the
  wrapper.** This is a **granularity** rule, and it is a different axis
  from the two above it: they cover how *verbose* a command is (wrap it)
  and how *often* to run it (at checkpoints). Neither says anything about
  how much of a suite to run, which is why the narrow form keeps getting
  reached for on the reasonable-sounding grounds that it gives a faster
  signal on the one module being edited.

  Measured, and the reasoning does not survive it: one session made **32**
  `python3 -m unittest discover … -p test_X.py` calls costing **≈7.1k** —
  its single largest hardening candidate — against **15**
  `make tools-tests` calls costing **516 tokens in total**. The per-module
  form is ~14× the cost *per call* for a **narrower** answer, because it
  is not wrapped by default while the `make` target is. It also missed a
  sibling test the edit had just broken, twice in that one session (a
  named-tuple refactor and a changed error string each broke tests in a
  file other than the one being edited).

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
  **pre-commit / pre-push check, not an inner-loop tool**. One layout
  session ran `make decks-build` **×27**, once after nearly every
  micro-edit, where the running dev server (`make decks`) hot-reloads
  the same change instantly and for free. Iterate against the dev
  target; run the production build **once**, before committing.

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
  prints every block. Measured: two such `grep -nE -A4 '^error…'`
  calls were one session's largest results, at ≈6.8k each, over a
  70-error E0603 cascade. A summary-line grep (`test result`,
  `Running`) that wants only the failures takes
  `--grep 'FAILED|panicked'`, not every per-binary line (≈4.0k in the
  same session). A lint log is **not** a cascade: its `Failed` lines
  are one per hook, so that grep stays uncapped.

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

  Measured: verifying that no TSDoc link target was unresolvable was
  first attempted by listing all **74** link sites (≈1.8k) and
  adjudicating a bounded subset by eye. That **missed a real site**,
  which a review lens then caught. A 15-line stdlib script comparing
  each link target against its file's scope answered the question
  definitively for ~0 context and found the miss.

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
  One session's single largest result (~13.1k) was a background
  `gh pr checks --watch` log read whole, for a status that is one line.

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

- **Verifying a UI change: assert programmatically, screenshot
  CLIPPED.** A screenshot read back is a top-tier context sink and
  nothing here said so. Measured: five full-viewport PNGs cost **≈105k
  of one session's ≈115k total Read cost — 91%** — and took the top five
  places in its largest-results table (≈37.0k, ≈20.8k, ≈17.7k, ≈15.2k,
  ≈14.4k), while every other Read in that session combined came to under
  11k. A 1280×800 capture read back at ≈37k is worth about twenty-five
  whole-file source reads.

  The same session demonstrates the fix, which is what makes this
  concrete rather than speculative: two **clipped** screenshots, taken
  with puppeteer's `clip` against an element's measured bounding box,
  cost **≈1.4k each** — ~15× cheaper — and answered "does this control
  look right" completely. So:

  - **Assert first.** A bounding-box query plus an
    intersection/geometry check is a few hundred bytes and is *stronger*
    evidence than an image, because it is exact. In that session a
    programmatic rectangle-intersection test had already proven the
    overlay did not collide with anything, which is what made the
    full-frame shots confirmatory. Where the app has its own API, read
    that before any pixel: a Grafana landing-page change took three
    screenshots (≈30k, the session's top three results, against ≈11.2k
    for all 85 Bash calls), and two of them confirmed what
    `/api/search` and the Grafana log already said. Screenshot only what
    no API answers, **once, against the final tree** rather than after
    each edit.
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

  The lever is *not* "don't screenshot" — those full-frame images were
  shown to the operator and drove real design decisions. It is that the
  default should be clipped and the count deliberate.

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
  rather than a third slice.

  Measured: one source file slice-read **five times** in a session
  (offsets 210, 160, 418, 226, 486) and a second file twice, together
  that run's five largest single results and the whole of its Read cost
  (5.8k) — a round trip per edit. Cheaper still where possible: order
  the edits **before** the formatter runs, then let the hook reformat
  once at the end.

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
  worst precisely when the target is most recursive. Measured:
  `make -n demo` run four times, the two unwrapped calls landing the
  entire expanded recipe cascade — one the session's 6th-largest single
  result at ~972 tokens, ~1.1k across the shape — to learn whether one
  recipe line still carried a teardown. The same question asked later
  through the wrapper plus a two-pattern grep of the log cost ~50
  tokens.

  Two things specific to a dry run, both counterintuitive: `make -n`
  still **executes** `$(MAKE)` sub-make lines, so it is not
  side-effect-free either (that run's first `make -n demo` really did
  tear down the keyless collectors), and the cascade scales with the
  target's recursion depth rather than with the question — so the
  cheapest-looking target produced the fattest result.

- **Bound a probe or extraction script's output at both ends.** When
  probing an unfamiliar external API, go **through a filtering script**
  rather than a bare fetch: one bare `curl` of an FX feed catalogue cost
  ~5.3k returning ~60 currencies with full attribute blocks, to extract
  seven ids — the same session then filtered in Python for ~200 tokens
  per probe and answered more. The mirror-image failure is a script
  whose anchors are too loose: a CSS extraction slicing from a start
  marker to a far-off end marker returned ~6.0k, ~90% unrelated
  stylesheet, for a question about two selectors. Print what you need,
  not the region it lives in.

- **A script you write is a tool-result generator, so give it the same
  narrowest-form discipline you give a search.** The rules above are
  written as if every payload arrives from someone else's command; the
  expensive ones increasingly arrive from a script authored moments
  earlier, and that authoring step is where the blind spot lives. The
  shape is always the same: the script correctly keeps a huge input out
  of context, then **dumps its own intermediate** instead of the answer.

  Two measured instances. An ad-hoc probe printed full per-pool tables
  for 19 tokens (**~4.6k**, plus 2.3k on a re-run) when the decision
  needed per-token totals plus the busiest pool — it had already kept
  300KB of JSON out of context and then spent the saving on its own
  output. And a throwaway analysis script dumped a ~200-line
  chronological series **three times** as it was corrected — the top
  three Bash results of that session, ~8.7k combined, to answer three
  sentences.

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
  costs a full binary Read — one run paid ~8.8k re-reading an old
  committed capture, where `file` dimensions on both answered the actual
  question for ~337 tokens. Ask what you are really comparing:
  dimensions, byte size, and format usually settle it, and looking is
  only warranted once the metadata says they match and you still
  disagree.

- **Treat a screenshot as a 25–60k-token result class.** An image is
  not a cheap glance: a full-viewport (2560×1440) screenshot `Read`s at
  ~30–50k tokens, and on a visual-iteration run image Reads have been
  the top sink outright (~180k, ~88% of all Read in one session — three
  separate captures ≈94k of it answering a single question).

  **The price is raw bytes ÷ 4, and that arithmetic is what makes it
  predictable — so do it before the call, not after.** Pixel dimensions
  are the wrong intuition: a *250px* PNG icon at 75–85KB is
  **~20–28k tokens each**, which is why one session spent ~60k reading
  three icons (out of 64.4k of total Read cost), and another spent
  ~40.4k — 72% of all its Read — on one 3840×2160 slide capture to
  answer "does the tagline fit on one line". Small on screen does not
  mean small in context; check the file size.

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

  Two sessions rest on this: eight supplied screenshots were ≈693k of
  one session's ≈934.7k total `Read`, and two more were ≈104k of
  ≈132.3k (79%) in another. Both were design-iteration loops where
  every read was single-use, so repetition wasn't the problem —
  **resolution** was, and downscaling is roughly a 4× saving on the
  dominant sink of such a session. Keep full resolution only when the
  question really is about pixels (anti-aliasing, a hairline, an exact
  color).

- **When a supplied screenshot carries on-chain data, decode the source
  instead of reading the picture.** Distinct from the rule above: this
  one is about the transport of *evidence*, not resolution. An 88.8k
  screenshot of an explorer token-balance table was one session's
  single largest `Read`; the same numbers were then established
  **exactly** by a ~40-line probe that decoded the transaction's fill
  legs and reconciled them against its token deltas. The image was the
  *prompt*; the probe was the *evidence*. So when a screenshot shows
  on-chain state — balances, a transaction, an account — ask for the
  signature or address and decode that: cheaper, and strictly more
  precise. Downscaling remains the rule for layout screenshots, except
  where the next rule finds a cheaper source of truth.

- **When the question is geometry, measure the screenshot — don't read
  it.** The rules above govern *resolution* and *evidence*; this one
  governs **repetition across rounds**, which "never re-`Read` an image
  already in context" does not catch: each round of a debugging loop
  supplies a **fresh** capture, so that rule never fires. One centring
  bug ran four such rounds, and their Reads (≈36.5k / 34.8k / 29.4k /
  21.8k ≈ 122k) were ~73% of the entire session's Read cost. The first
  Read earned its keep — orienting, and catching a vertical-misalignment
  regression that only reads visually. Rounds 2–4 were pure geometry, and
  paid in pixels for an answer that is a number.

  **So: orient once, then measure.** Re-reading pixels is warranted only
  when the *content* is in doubt. For "did the crop land where I meant",
  image dimensions settle it outright — a one-line `file` call, against
  the ≈247k one run spent re-`Read`ing the same scratchpad crop twice for
  exactly that question. For "is this centred" or "did the layout shift",
  the answer is an ink-band measurement: find the horizontal bands of
  non-background pixels and compare the element's ink centre against a
  known block-centred reference to recover the midline. One session
  rebuilt that measurement three separate times from scratch; a committed
  helper for it is filed separately.

- **Inspecting rendered output — contact-sheet first, and never at
  native resolution.** The rules above cover screenshots you *take* and
  screenshots you are *handed*. A third class is output your own build
  renders — deck pages, exported frames, generated diagrams — and it is
  the most expensive of the three, because it arrives many-at-once and at
  print resolution. Two measured sessions were **882.7k of `Read` (≈98%
  of all tool-result cost)** and **≈1.1M (≈97%)**, every top result a
  5760×3240 deck page, one of them re-read four times for ≈321k combined.
  Both followed every other rule on this page.

  Capture resolution is a *product* decision — 3× is right for the
  deliverable. The copy you **look at** is the thing to shrink. So:

  - **Contact-sheet the recurring question.** "Did any page clip?" is one
    thumbnail-grid read, not N full-page reads — collapsing a 12-read
    sweep to 1.
  - **Read a single page downscaled**, never the native render. Every
    judgment these sessions actually made — does the page overflow,
    does the headline wrap, is the footer crowded — is identical at
    ~1200px and costs roughly a tenth.
  - **Re-read only the page a change can touch.** After editing one
    slide, re-render and re-read *that* slide; a fresh full-deck sweep
    per round is what turned one page into ≈321k.
  - **Measure before you look.** If the question can be stated as a
    number — content bounding box, footer clearance, distinct-image
    count, whether two exports are byte-identical — a measurement
    answers it for a few hundred tokens. In one session
    the cheap checks did the real work and *disproved* two hypotheses
    eyeballing had suggested; that same session then paid ≈284k
    re-reading a frame to confirm a spacing change the bounding-box
    measurement had already reported. **Never re-`Read` a frame to
    confirm an effect you have already measured.**

- **Route Docker image operations away from context too.** A
  `docker compose pull` / `up` / `build` dumps a per-layer
  "Downloading / Extracting / Waiting" progress cascade — the same
  noise class as an unwrapped `cargo` build log, and on one run the
  single largest result of the session purely from progress lines.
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
  em-dash-heavy prose is flagged LONG. One session ran five such checks
  against a gate it was already running, then had to spend further calls
  *refuting* the false signal they produced. The gate owns line width;
  if you ever genuinely want a width probe outside it, it must be
  character-aware — never a byte-length tool.

  Same
  for validating edited JSON: an exit-code-only check
  (`python3 -m json.tool … >/dev/null`, or the check routed through
  `run_quiet`) confirms the file still parses without a full pretty-print
  echo — `json.tool` re-emits the **whole file** into context, and on
  a large `settings.local.json` that dump has landed twice in one
  pass.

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
