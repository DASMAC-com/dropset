<!-- cold-file: provenance only, never told to a session -->

# Context economy: evidence ledger

The measurements and incident narrative behind the rules in
[`context-economy.md`](context-economy.md), kept here so that file states
each rule once with the one figure a session needs to apply it.
Provenance only: nothing instructs a session to read this file, and no
rule lives here. Entries are filed under the heading of the section the
rule lives in. Dollar figures are priced at the rates of the day they were
measured; each model's current rate lives in the untracked dev config's
`models.rates`.

## Session length is itself a cost lever

**The quadratic, measured.** One long implementation session (ENG-765)
grew its prefix from ~30K to about 900K tokens over 1,351 billed
requests; cache reads were \$371 of its \$455 total. Modeling the same
request count as 3–5 shorter sessions prices the whole session at
\$155–198, a 2.3–2.9x saving total-against-total. Against the \$371
cache-read line alone the saving is 1.9–2.4x; mixing the two
denominators is how the figure was first written down as "2.5–3x on the
dominant line", which is true of neither.

**The counterexample.** The ENG-1194 batch carried the whole parked
pool in one issue and was worked in a 19-hour, \$409 run.

**The line-band table.** Measured across the fleet on 2026-09-11 —
per-session cost at verified Bedrock rates, joined to merged-PR line
counts:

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

The rows are priced at the Opus 5 Bedrock rates verified that day. The
Opus 5.5 rate (1.10x the first-party list price), verified on the
2026-10-13 fleet day by usage type in Cost Explorer, is about 0.8x Opus
5 on input, output and cache writes but 0.4x on cache reads, which
dominate these sessions, so a session's blended ratio sits well below
0.8x.

- **The \$40 floor** is an order-of-magnitude figure read off the
  smallest row, not an independently measured constant, and its
  four-way split (bootstrap, fan-out, CI, handoffs) is an attribution,
  not four measured components.
- **The two largest rows** ran three days and nineteen hours.
- **The U-curve, withdrawn.** An earlier draft called the shape a
  U-curve. The data does not support a right-hand arm; only the left arm
  is measured.
- **The 571-line outlier.** At 24.5 cents a line it cost nearly double
  its band-mates (13.5–15.0) from inside the same line band, because it
  was a verification-heavy walkthrough session against a small diff:
  same lines, double the rate, decided by session shape.
- **The former split trigger** (now the planning target) was interpolation
  inside the table's largest gap (688 → 2,408).
- **The weekend wait.** PRs that waited over a weekend doubled or
  tripled in cost.

**The rebase estimate** — order tens of cents for a clean rebase in a
short session — is the one load-bearing figure in that section that was
not measured, and it was echoed as settled fact in four other files at
the time it was written.

**The meta-work trade-off** was operator-ratified for `Claude:` work on
2026-09-11: the strays all contend on the same skill files, which was
the original argument for one batch at a time, and is now explicitly
outweighed.

## The ratified cost posture

The classifier's ~7% figure was September's Sonnet spend as a share of
Opus spend; on Opus 5.5 the same overhead measures about 8% of the bill.

## Reconciling against the bill

What `fleet_cost.py` encodes (the rule and its cadence:
`context-economy.md` → "Reconciling against the bill"):

- **The bill is one Marketplace service per model**, named
  `Claude <Family> <version> (Amazon Bedrock Edition)`, under record type
  `Usage`. The bare `Amazon Bedrock` service reads zero every day, a
  convincing false negative. Each model swap adds a service, so the tool
  takes every service with the edition suffix.
- **The Opus 5.5 rates are exact**: billed quantity per usage type times
  the then-committed rate table reproduced a day's bill to the cent.
- **Transcripts run about 8% under the bill**, and the gap is the
  classifier, mostly fresh input and output, while both cache tiers
  match within about 2%. It bills inside the session model's own
  service. The tool carries the measured share as `CLASSIFIER_OVERHEAD`
  and flags drift **after** it, past 15%.
- **The spend-cap estimate runs at or above the bill.** Measured on
  the all-Opus 5.5 days 10-08 to 10-13 it sat about 1% above. Its
  `TokenRate*` parameters are a ceiling over every configured model,
  so a cheaper tier widens that gap by design, never flagged; only a
  bill above the estimate (a leak) or none at all is.
- **Substrate comes from the launch marker** — the session's own
  record (`sessions/<id>`, written at create) first, then its
  worktree's tag marker. A worktree session with neither is reported as
  `unattributed` and kept out of the total. A session launched before
  the record still classifies the old way. An issue-less `schedule`
  session in the base checkout is keyed `schedule`, so each Bedrock
  planning cycle is a priced line of the per-issue table.
- **The daily run.** The `startup` pass the `schedule` launcher runs
  leads its cost section with `fleet_cost.py local`, the last
  seven days and today by the machine's local midnight: billed from
  Cost Explorer's hourly buckets (it needs the payer account's hourly
  preference, and says so when it is off), beside the meter, then a
  Sessions table from the stored digests. A daily role's cycles count
  there as one session: each cycle's id is a hash of role, launch day
  and cycle number, so it maps back to its run. Then it calls
  `reconcile`, one line per UTC day (`10-28: $463 billed, drift +4.5%`),
  and the bootstrap says those lines out loud, so a rate change or a
  metering bug is flagged as soon as its day settles (D-2). Last,
  `guard` prints yesterday's gross before credits beside the estimate
  and the cap, and the rate-ceiling check: a short counter prints the
  four values to enter, an unpriced configured model is named, its
  billed rates offered as a tick. The day's friction goes to the
  digest, where the fold acts on it. Only the settled reconcile is
  judged; the local view is for reading.

These were measured 2026-10-14/15 over the Opus 5.5 fleet days 10-08 to 10-13
(`reconcile` on 10-08, 10-09 and 10-13; `spend-cap` adds 10-12):

- The old two-name service filter (Opus 5, Sonnet 5) would have missed
  every Opus 5.5 dollar.
- Billed quantity per usage type times the then-committed rate table
  reproduced the 10-13 bill to the cent.
- Transcripts ran 8.3, 8.1 and 8.3 percent under the bill; about 85% of
  the missing dollars were fresh input and output, while both cache
  tiers matched within about 2%. Since the Opus 5.5 swap the classifier
  bills inside the session model's own service, not as a separate
  Sonnet line, so the September "Sonnet at 7% of Opus" multiplier was
  retired.

## The prompt-cache TTL

Measured over 30 days of transcripts on 2026-11-23. Each gap between two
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
prefix.

## The levers

### Ask for the narrowest thing

- **Inventory listing.** One `gh cache list --json … --limit 100`
  returned ≈6.8k — its session's largest result by 5x, replayed ~80
  turns — to answer "what is on main, and how old is the oldest entry"
  over ~2,900 cache entries.
- **Search shape by question type** was the single most recurring lever
  across mined sessions: seven answered a location or existence question
  with a full `--context N` sweep, one paying ~3.6k to find a three-line
  function. The rule first lived in `review-pr`'s hoisted-grep step, so
  the implement phase read as exempt.
- **Scope.** One session's largest result (~3.6k) was a repo-wide sweep
  for frontend-local identifiers that returned generated conformance
  vectors, committed wasm glue and a Rust example generator; the next
  call with `--dir frontend` answered for a fraction. Another paid ~4.0k
  sweeping 11 frontend files for one function in one known area.
- **Density.** A 3-term alternation at `--context 3` over one ~100-line
  workflow returned 24 matches whose windows largely duplicated each
  other (~3.3k); a `--context 3` sweep hitting 21 matches inside a
  single file bought that file roughly twice (~3.1k) after
  `--files-only` had already identified it.
- **The single-file clamp.** The three largest single results of one
  session were a `--context 6` constants probe over one file (39
  matches, overflowed the result cap, spilled 32KB to disk, three
  constants wanted), a `--context 12` struct probe, and a `--context 40`
  single-symbol probe — ~11.9k together, roughly 60% of that session's
  Bash cost. The clamp replaced a refusal, which keyed on scope while the
  cost is a function of match count, and so rejected genuinely cheap
  calls.
- **`--around`** replaced the search-then-`Read` pair one session paid
  on five code questions.
- **The size degrade.** The worst measured run was a `--context 2` sweep
  over one crate directory — 71 matches across 9 files, ~5.6k, roughly
  40% of that session's Bash cost — fired to answer a pure location
  question.
- **`--force-context` on the clamp.** One careful session with the rule
  available fired two `--force-context --context 3` single-file sweeps
  in one run (≈2.6k and ≈2.1k, ~15% of its Bash cost), both carrying the
  clustering advisory in the result it consumed, both asking a pure
  location question — which is why the clamp is enforced in the tool.
- **The advisories, enforced.** They were correct and consumed anyway:
  one session got them on its top two sinks (~3.1k, 39% of its Bash
  cost), and the same failure recurred in at least seven more.
- **Enumeration of known blocks.** A `--context 3` sweep for several
  known blocks answered at ~2.0k, the run's largest result, and still
  needed four slice reads, because the context width truncated the
  bullets it was meant to retrieve.
- **Known file, unscoped sweep.** Two of one session's three largest
  Bash results were unscoped sweeps fired when the target was known:
  ~3.7k for a context sweep over four alternated identifiers settling a
  one-bit question (31 matches across 4 files, mostly test assertions),
  and ~1.8k sweeping a crate for one config field a section map had
  already named. The same tool scoped to one file cost ~200–500 tokens
  per call in that run.
- **The defining file.** A session that had just read a constant's
  definition swept the identifier with `--context 12` (~1.5k), and about
  half the payload was the definition site; the degrades correctly did
  not fire on four matches across two files.
- **Top-level maps.** One `--glob`-scoped map over a ~2140-line file
  returned 97 matches at ~1.9k — about 80 of them test-module functions
  from a block spanning lines ~810–2140 — to choose regions of a
  ~17-line type surface. `^pub enum|^pub struct|^impl` alone would have
  cost about a fifth.
- **The slice tally.** One session mapped a ~650-line `Makefile` and
  sliced it five times off the map — 225, 98, 50, 26 and 14 lines, about
  413 in total, the first slice its largest result at ~3.3k. A whole
  read is ~6k, so the slices were not obviously worse in raw tokens; the
  stronger case is fewer round trips.
- **Count the act.** A `cat -n` bought a 99-line file whole for a
  one-region edit. This was the second measured instance of a rule
  missing because it named a transport.
- **Cross-domain identifiers.** A host-side sweep for the maker bot's
  leader keypair returned 92 matches across 36 files, mostly on-chain
  state; the next call, anchored to the host-side use, answered in one
  file.
- **A bare integer.** Hunting the old 200-byte `FillEvent` size pin, a
  `'\b200\b'` sweep returned 87 matches across 40 files (≈2.1k); the
  real pin was found by `make test` failing.
- **Short tokens.** An unanchored short-token sweep cost ~2.1k for a
  ~10-line answer where the anchored form was a few hundred tokens.
- **Whole-issue reads.** Reading an issue whole to learn one enum cost
  ~6.0k in one case, and a second overflowed the tool-result cap
  (64.3KB, spilled) so the field was not readable; a recovery
  `list_issues` with `fields: ["title", "status", "statusType"]`
  answered for ~2.5k — ~8.5k plus a disk spill to classify two issues.
- **First sweep.** Five of one session's seven largest results were
  context-bearing sweeps (~7.4k of a ~25k session), the instructive one
  purely locational; its adjudication sweeps took context rightly and
  found three real stale-comment defects.
- **Enumeration for edit.** A removal sweep with `--context 4` returned
  8 matches across 7 files at ~1.7k, the session's fourth-largest
  result; the advisory recommending `--files-only` was consumed anyway,
  and all seven files were then opened and edited. A rename feels like
  adjudication, so the rule read as licensing context and the advisory
  as a false positive.
- **List-producing flags.** A new tool's `--print` dumping ~600 repo
  paths (~5.8k, ~35% of its session's Bash cost) answered "did the flag
  work".

### Read large known files by slice

- **Sibling docs.** One two-line copy PR spent ~93% of its Read cost on
  two `SKILL.md` files, one read whole, when it needed one format
  section.
- **Amortization.** A 192-line module read whole (~2.3k) for one call
  site plus one import, never briefed to an agent, after a sweep had
  already named the line.
- **The four conditions' origin.** They once read as one condition
  ("only when you will BOTH edit the file and brief agents on it")
  beside a sibling rule favoring what it forbade. Four sessions landed
  in that gap: one whole-read a workflow touching six regions with no
  fan-out, another read two substantially rewritten files whole, a third
  read one exemplar whole to write three files in its shape — all right,
  all violations under the old wording.
- **Condition 1.** One session's top five main-loop results were
  whole-file reads (~23k) of the crate it was modifying, then inlined
  into all five lens briefs, which held every lens under its turn cap.
- **Condition 2.** One run read `swap.rs` across four slices totalling
  more than a whole read; another spent a whole read (~4.4k) on a
  dispatcher to find one append point.
- **Condition 4.** One session read a 118-line workflow whole (~1.6k)
  to establish that a job carries no paths-filter, no `needs:` gate and
  no `if:` condition.
- **Citing is not a use.** A 230-line module read whole (~2.6k) under
  the edit-plus-brief license when the file was only cited by name;
  about forty percent of it is test code.
- **Orientation reads.** Survey-time whole reads were one session's
  largest sink (top five, ~15k); `model.rs` is ~40% `#[cfg(test)]` and
  only two signatures were needed.
- **The map precondition.** The session that landed the purpose
  reframing violated it on its own second-largest result. The search
  rules act (the tool clamps and degrades) while the read rules only
  advise; a read tool that degrades a whole-file request is the honest
  fix, and the precondition is the cheap step available without one.
- **The 310-line read.** A 310-line module — one line past the
  threshold — was read whole at ~3.4k, its session's largest result,
  when three regions totalling ~60 lines were needed. The same session
  sliced correctly whenever the purpose was editing, which identified
  the purpose framing as the culprit.
- **Unscoped structure map.** An `^export|^function|^const` probe
  returned 747 matches across 75 files (~4.5k), one session's largest
  result, fired to map two files already identified.
- **Widest branch.** A `Makefile` map spelled `^[a-zA-Z0-9_-]*:|^# |^##`
  returned every comment line (~5.4k, its session's largest result);
  a map over a 1,275-line doc matching headings and every table row
  returned ~2.6k for a question two headings answered.
- **Records files.** A 394-line JSON array mapped with
  `'"symbol"\|"mint"\|"name"'` returned ~88 lines at ~1.0k, its
  session's largest Bash result, where `'"symbol"'` alone returns ~25.
- **CI workflows.** On `test.yml`, a map alternating trigger branches
  with `cache|save-if|key:` returned ≈1.4k to locate the `on:` block and
  ~5 cache steps, and an `event_name|paths-filter|needs\.|outputs:|if:`
  map hit 50+ copies of one guard (≈700).

### Narrow listing and blob commands

Four instances across three sessions:

- `git show <ref>:<path>` printed a whole blob (~3.8k) for a metadata
  peek.
- `git diff -U0` on `sdk/conformance/simulate_swap_vectors.json`, a
  one-number-per-line byte array: ~6.8k tokens of digits, the session's
  largest result, replayed on ~380 later turns, to learn what a stat
  said (the vectors embed raw market bytes, so any header relayout moves
  all of them).
- `git ls-files '*.json' -- sdk idl target` returned ~2.2k to locate one
  known file.
- `gh cache list --limit 30` cost ~1.1k and answered nothing; querying
  by exact key cost ~200 tokens and returned a field the listing lacks.
- `mcp__github__get_latest_release` returned 60,413 characters and
  overflowed the tool-result cap.

### Sweeps and reference data

- **Renumbering.** One session put 38 greps (~8.2k) into sweeping page
  cross-references during a slide renumber; a reference wrapping a line
  break and a stale number second in a list both escaped, caught only
  by an annotating script.
- **Recursive listing.** `ls -1R sdk/` returned every generated client
  file (≈1.4k) to settle a question the top level answered.
- **Shell `grep`.** `grep` was the most-repeated Bash shape in four
  consecutive sessions (×26, ×29, ×63, ×54), almost all one-off
  single-symbol lookups while the Grep tool was available.
- **Unscoped hoisting.** One session's largest main-loop result was the
  right sweep returning a 658-line generated instruction file.
- **A verbose hoisted sweep.** "Are each of these 7 moved symbols still
  referenced?" came back as ~130 full match lines (≈4.2k, the session's
  largest result), most of them one file repeating one constant 40
  times.
- **`grep -rc`.** One `grep -rn -c '"tags"'` over a dashboards directory
  returned ~60 lines (≈1.0k), nearly all zeros, to learn that three
  files held the key.
- **Vendored checkouts.** "Does this framework support optional
  accounts" cost ≈6.2k + ≈2.9k across two context-padded sweeps of
  `~/.cargo/git/checkouts`; four `search_code_advanced` calls against
  the dependency's MCP answered adjacent questions for 1.3k total.
- **Doc search.** One broad documentation `search` returned ~89k
  characters (persisted to disk) and another ≈5.6k, for two table rows.
- **`list_issues`.** Listing 9 children cost 3.3k and returned every
  description truncated; the needed body still took a `get_issue`. An
  unfiltered `list_issues` measured ~11k per call, twice in one session,
  against ~600 tokens for the same Backlog listed compactly. Two
  sessions paid ~5.6k and ~3.0k for dedup searches returning full
  objects.
- **Spilled results.** One session's largest result (≈13.7k) was a
  `Read` of a spilled Linear JSON when only `description` was wanted out
  of a 53KB envelope. Two sessions hand-wrote slice-reader scripts
  before `read_result.py` existed; one `--diff` use reported an
  amendment in 11 diff lines instead of a second 52KB read.

### Logs and runners

- **`pnpm` unwrapped.** One session ran the frontend test script 12
  times and a frontend `exec` 9 times, all unwrapped, for ~5.2k on
  output that is one line when it passes; every entry in its hardening
  table was a `pnpm` shape. The 12 runs were a fix-verify loop after
  single-file edits.
- **cspell chunks.** Three sessions paid a follow-up grep over the
  captured log to find the unknown word, one of them four times.
- **Background polling.** One session made seven `tail` calls on a
  backgrounded run's log, all empty.
- **Per-module unittest.** One session made 32
  `python3 -m unittest discover … -p test_X.py` calls costing ≈7.1k —
  its largest hardening candidate — against 15 `make tools-tests` calls
  costing 516 tokens in total, and missed a sibling test the edit had
  broken, twice (a named-tuple refactor and a changed error string).
- **Production builds.** One layout session ran `make decks-build` ×27,
  once after nearly every micro-edit.
- **Cascades.** Two `grep -nE -A4 '^error…'` calls were one session's
  largest results, at ≈6.8k each, over a 70-error E0603 cascade; a
  per-binary summary grep cost ≈4.0k in the same session.
- **Watch logs.** One session's largest result (~13.1k) was a background
  `gh pr checks --watch` log read whole.
- **Dry runs.** `make -n demo` run four times, the two unwrapped calls
  landing the whole recipe cascade (~972 tokens, the session's
  sixth-largest result; ~1.1k across the shape); the wrapped form plus a
  two-pattern grep cost ~50 tokens. That run's first `make -n demo`
  really did tear down the keyless collectors.
- **Width checks.** One session ran five byte-length width checks
  against a gate it was already running, then spent calls refuting the
  false signal.
- **`json.tool`.** The pretty-print echo of a large
  `settings.local.json` landed twice in one pass.

### Checkers and scripts

- **TSDoc links.** Listing all 74 link sites (≈1.8k) and adjudicating a
  subset by eye missed a real site a review lens caught; a 15-line
  stdlib script answered definitively and found it.
- **Post-format re-reads.** One file slice-read five times (offsets 210,
  160, 418, 226, 486) and a second twice: the run's five largest results
  and its whole Read cost (5.8k).
- **Probes.** A bare `curl` of an FX feed catalogue cost ~5.3k for seven
  ids, where a filtering script cost ~200 tokens per probe; a CSS
  extraction with loose anchors returned ~6.0k, ~90% unrelated, for two
  selectors.
- **Script output.** An ad-hoc probe printed per-pool tables for 19 tokens
  (~4.6k, plus 2.3k on a re-run) when per-token totals were needed, after
  keeping 300KB of JSON out of context; a throwaway analysis script dumped a
  ~200-line series three times as it was corrected (~8.7k, the session's top
  three Bash results).
- **Binary assets.** One run paid ~8.8k re-reading an old committed
  capture, where `file` dimensions answered for ~337 tokens.

### Images

- **Full-viewport captures.** Five full-viewport PNGs cost ≈105k of one
  session's ≈115k Read cost (91%) and took its top five results (≈37.0k,
  ≈20.8k, ≈17.7k, ≈15.2k, ≈14.4k); every other Read came to under 11k.
  Two clipped screenshots in the same session cost ≈1.4k each, and a
  programmatic rectangle-intersection test had already proven the
  overlay collided with nothing.
- **Grafana.** A landing-page change took three screenshots (≈30k, the
  session's top three results, against ≈11.2k for all 85 Bash calls);
  two confirmed what `/api/search` and the Grafana log already said.
- **Visual iteration.** Image reads were one session's top sink (~180k,
  ~88% of its Read; three captures ≈94k answering one question). Three
  250px icons at 75–85KB cost ~60k of another's 64.4k Read; one
  3840×2160 slide capture cost ~40.4k (72% of a third's Read) to answer
  whether a tagline fit.
- **Supplied screenshots.** Eight were ≈693k of one session's ≈934.7k
  Read, and two were ≈104k of another's ≈132.3k (79%).
- **On-chain screenshot.** An 88.8k explorer token-balance screenshot
  was one session's largest Read; a ~40-line probe decoding the
  transaction's fill legs established the same numbers exactly.
- **Geometry rounds.** One centring bug ran four rounds of reads
  (≈36.5k / 34.8k / 29.4k / 21.8k ≈ 122k, ~73% of the session's Read);
  another run spent ≈247k re-reading one scratchpad crop twice for its
  dimensions; one session rebuilt an ink-band measurement three times.
- **Rendered output.** Two sessions were 882.7k of Read (≈98% of all
  tool-result cost) and ≈1.1M (≈97%), every top result a 5760×3240 deck
  page, one re-read four times for ≈321k; one paid ≈284k re-reading a
  frame to confirm a spacing change a bounding-box measurement had
  already reported, and its cheap checks disproved two hypotheses
  eyeballing had suggested.
- **Docker.** A `docker compose` progress cascade was one run's single
  largest result.
