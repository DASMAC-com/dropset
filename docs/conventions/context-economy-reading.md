# Context economy: searching and reading

The search and read levers of [`context-economy.md`](context-economy.md)
→ "The levers": how a search is shaped and scoped, and when a file is
read by slice or whole. The command and output levers live in
[`context-economy-commands.md`](context-economy-commands.md), the image
levers in [`context-economy-images.md`](context-economy-images.md).

## Search and read levers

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
