---
name: review-pr
description: Adversarial pre-review — mark the Linear issue In Progress, verify its checklist, lint, fan out the review lenses and cross-check, fix what's mechanical, ready the PR, wait for green CI, print the summary; then re-check mergeability, move the issue In Review, enqueue (unasked for an in-band Todo task, else offered), watch the queue to merged or dequeued, and hand a merge to post-merge.
user-invocable: true
---

<!-- cspell:word retarget -->

# `review-pr`

Deferred tools, one `ToolSearch` `select:` at entry: `SendMessage`,
`mcp__linear__get_issue`, `mcp__github__update_pull_request`,
`mcp__github__pull_request_read`.

Review adversarially before the human does; mark ready only when clean. The
issue goes In Progress on invocation (even from In Review) and In Review
only at the merge-queue handoff. GitHub goes through the MCP bar the `gh`
exceptions in `docs/conventions/github-mcp.md`. Each rule's provenance is in
[`history.md`](history.md), indexed by step; never read it on invocation.

**A permission denial of `review_diff.py` (any step) or the enqueue is no
verdict**: ask once ("yes, retry the review diff" or "… the enqueue" first;
"stop here" or "skip, I'll merge by hand" second), then retry the same call
once. A stop, skip or second denial declines; a declined diff parks review with
step 20's resume brief (no PR awaited, gates owed from the diff). Never retry
unasked or route around it (no other command or permission edit).

<!-- render:begin task-scratch -->

**Task scratch is `.claude/scratch/` in this worktree** — every
`<scratchpad>` path below means that directory. It is per-worktree,
git-ignored and durable across an overnight resume, which
`/private/tmp` and the harness scratchpad are not: a resumed session
finds its spec, facts, briefs, verdicts and body files where it left
them, rather than re-authoring each one. Never write a task artifact
to a shared temp root or the harness scratchpad. The directory goes
with the worktree when the upkeep prune removes it, so nothing there
outlives the issue.

<!-- render:end task-scratch -->

## The entry gate: one opt-down question

Step 0, the only interactive gate before the merge-queue handoff.
Invoking this skill pre-approves the regular fan-out; no spawn
question is asked, here or later.
The one `AskUserQuestion` exists only to opt down; reached through
`init-pr`'s handoff, that question is this gate.

- The tier comes from `review_diff.py`'s verdict. The regular tier
  is the default: offered first, recommended, never inline, never
  silently reduced; an unanswered gate proceeds at it.
- **Offer the abridged tier only when `abridged_eligible` is true**
  (threshold in `review_tier.py`), stating the signals; else ask
  nothing. It still runs at least one sub-agent; zero-agent inline is a
  stop (step 5), not a tier.
- Tier scoping trims lenses on a trivially small diff, never the
  cross-check's depth or turn cap.

## Steps

1. **Locate the PR**, in step 2's call: `--pr` prints its `pr` block (no PR →
   stop; tell the user to run `/init-pr`), `<base>` being `main`. A PR on
   another base refuses before the fetch, naming it: check that base for a
   merge (`gh pr view <baseRefName> --json number,state,mergedAt`), unmerged
   re-run with its `--base`. On `MERGED`, now or mid-review, retarget:
   `mcp__github__update_pull_request` with `base: "main"`,
   `git rebase --onto origin/main <old-base>`, `main` as `<base>` from then on.

1. **Clean tree, then rebase onto the base.** Uncommitted changes → stop; tell
   the user to commit. One call triages the base delta, probes the signer and
   rebases: `rebase_overlap.py --base <base> --pr --rebase`, at a re-rebase
   (steps 5, 6, 11) without `--pr`, or a stale `review_diff.py` re-run with
   `--rebase`, which also re-checks. A `LOCKED` signer never stops it:
   it rebases `--no-gpg-sign` and step 17 signs once
   (`docs/conventions/commits-and-prs.md` → "Signing defers to the merge gate").
   Exit 1 is git failing or refusing (nothing in progress); exit 3 is **held**,
   a conflict `git merge-tree` predicts, nothing moved: run its `next` command
   into the conflicts below; exit 4 stopped mid-rebase; exit 5 rebased, but an
   overlap file's merge lost a line one side added (`completeness`): read it.
   "Commit signed" below is `commit_push.py`. State the unsigned count at every
   gate (here, step 12, the CI wait, the handoff):
   `resign_branch.py count --base <base>`.

   - **Resolve conflicts here; the operator never rebases.**
     Mechanical (generated, lock, formatting, union-merge files,
     the sorted dictionary): silently. Semantic: toward both
     intents, from the sibling's commit and issue; step 5's lenses
     re-run over those hunks, the summary reporting it. Irreconcilable:
     `SendMessage` the live `curate` session both intents and a
     proposal; with none or no reply within a turn, append the question
     to the issue and park. List the conflicted files
     (`git diff --name-only --diff-filter=U`), sizing each one's hunks
     before reading (`merge_completeness.py --path <file> --inspect`; an empty
     side prints the surviving diff to carry, never read the block)
     and audit every resolution, sorted lists above all, without
     `--inspect`. Format each resolution before
     `git rebase --continue` (`lint_paths.py --files <files>`,
     quietly), re-staging rewrites; a checker red stops.
   - **Never hand-resolve the WASM binary**
     (`sdk/ts/src/wasm/dropset_interface_bg.wasm`), which has its own
     `Rebuild WASM bindings` commit: on a base move drop it
     (`git rebase --onto <wasm-commit>~1 <wasm-commit>`, any stopped
     rebase aborted first), rebase, and step 9 rebuilds — never a
     `reset --soft`. In a source commit,
     take either side.
   - **A clean rebase can hide a semantic conflict**: flag it for
     steps 5 and 11. Step 12 force-pushes with lease after any
     rebase-forced fix commit lands.

   Act on the triage's `rerun` block (its docstring): `lint: false`
   asserts "base moved to `<sha>`; overlap empty; results from `<sha>`
   still stand", `true` re-runs `review_diff.py` too; a `warning` on a
   rebase not triaged first re-runs the triage with its `--from` (after
   one triaged here it is noise); `program` and
   `frontend_install` run `make program` and
   `pnpm --dir frontend install` quietly first (pnpm off PATH:
   `npx --yes pnpm@<pin>`, the version in `frontend/package.json`'s
   `packageManager`). A hot surface advises a narrower next PR. Key a
   skip to content, not a SHA: `tree_fingerprint.py record --check lint`
   after green, `check` before a re-run (`fresh` skips); the fingerprint
   serves any tree-content-only check (`tools-tests`, the artifact
   gates), never CI or the queue.

1. **Check the Linear task, mark it In Progress, tick what's done.**
   The tag is the title scope, else the branch; with none, skip and
   say so. Hold the body once per session (`init-pr`'s copy and
   `comments.md`, else `get_issue` plus
   `linear_issue.py comments --out <path> ENG-<n>`).

   - **Grade every requirement** (boxes, an `[x]` being a claim, and
     requirement-phrased bullets) from the diff and commits as
     addressed, partial or missing; the last two are
     blocking, quoted with `file:line` or the absence. An
     unsatisfied part is addressed only when filed (`/linear-task`,
     named in the summary, its box ticked `deferred to ENG-###`) or
     dropped on the live `curate` session's ruling, with summary and
     body saying why. A note alone is blocking.

   - **One write** for the ticks and the In Progress move (it never
     regresses Done; a refusal writes nothing — quote more of the box;
     never invent one):

     ```sh
     python3 .claude/tools/linear_issue.py tick --id <ENG-###> \
       --box "<box text>" --box "<box text>"
     ```

   - Ticks awaiting the fan-out ride step 20's write; a body addition
     uses `linear_issue.py append` (`CLAUDE.md` → "Partial edits").

   - **"Will not fit" is never a second PR**: message the curator the
     remainder, the scheduler copied, and record each number it files
     (`docs/conventions/commits-and-prs.md`).

1. **Run lint** — one backgrounded call per lint point, acted on only
   when its `sha` is HEAD's (`docs/ci.md` → "8. Local-first remote
   runs"):

   ```sh
   python3 .claude/tools/verify_head.py
   ```

   - Narrow with `lint_paths.py --changed -- <hook-id>` or
     `--files <paths> -- <hook-id>`, backgrounded for a cargo-backed hook; no
     full sweep between unless a hook is repo-global. Never edit the tree while
     a backgrounded run is in flight.
   - It absorbs rewrites, absent `node_modules` and broken hook
     environments; never gate on `UNVERIFIABLE locally`. SDK types are
     `tsc-sdk`. Commit any rewrite `git status --short` shows.
   - **Spelling pre-flight first** when the diff *adds* comments, doc
     comments or markdown, any extension (`lint_paths.py --prose`); fix
     the list in one pass — the US form of a variant, a coined word
     reworded to plain English, a real term placed per `CLAUDE.md` →
     "Docs and skills prose".
   - **A formatter invalidates the lines you hold**; read its change
     from the captured diff.
   - **`Lint` also runs `make decks-build`, and `Lint (tools-tests)`
     runs `make tools-tests`**: a
     `.claude/tools/` or `market-data/grafana/` diff runs
     `make tools-tests` whole before pushing (macOS-only tests take
     `unittest.skipUnless`).
   - Logs through `run_quiet.py inspect <log> --grep 'Failed|error\['` (a hook
     log at the default ceiling, `--max 3` on a cascade);
     `cfg/pre-commit-lint.yml` and the workflow are grepped as indexes
     (`docs/conventions/context-economy.md` → "The levers"). Match checks to the
     edit: an unchanged tree asserts, copy-only needs lint alone, `tsc --noEmit`
     runs once after the TypeScript edits; never hand-verify the gate's work.
   - A reported failure is real: fix the mechanical, commit, confirm
     scoped; the rest is blocking.

1. **Adversarial diff review.** Finish your own edits first (one
   read-through for your own stale prose), then capture; the verdict
   proposes tier, lenses and gates (its docstring):

   ```sh
   python3 .claude/tools/review_diff.py --base <base> \
     --out <scratchpad>/review-diff.txt --overlap
   ```

   - **`ready` is the gate**: a stale base → re-run with `--rebase`, read by
     `rebase.outcome` (step 2's exits); a disjoint drift needs none. The tool
     owns every path list; an unlisted generated family joins `DIFF_EXCLUDES` in
     this PR, the material naming its paths until then.
   - **Echo `tier`, or override it naming the field and a reason**,
     upward freely; the summary names tier, override with its reason,
     and gate-added lenses.
     `reduced-move` gives `move-fidelity` the straggler list, plus a
     lens only for new logic; `reduced-rewiring` is judged on shape
     (`mirrored_literal`); a meta-tier helper with real logic keeps
     correctness and completeness, security on untrusted input. A
     reduced tier holds *because* of the excerpt rule.
   - **Gates only add; never drop a listed lens. The cross-check is
     required at every tier**, `ask_to_skip` (trivial) offering one
     opt-out question, "run it" first, recommended. With no `Agent`
     tool, stop — never skip, never inline.
   - One diff for every lens; past `subdivide`, a one-tree lens takes
     an `--only '<glob>'` diff (own `--out`), a cross-file or prose
     lens keeps the whole with its `--cap` lifted. Never `git diff` for a
     lens diff; a per-file
     question takes `--only '<path>'`.
   - **Overlap**: decide on a substantial in-flight PR before spawning (wait, or
     proceed with the cost recorded); it gates a consolidation's straggler
     fixes. Read its change once (`show_at_ref.py`; a generated family
     `git diff --stat` only); answer "do we collide?" from the diff. Ask peers
     (`ListAgents`) for a pending amendment: fold it in, or say a re-spawn is
     coming; a late one gets a scoped re-review.

   Compose each brief with the tool (`--grep-tool` with Grep):

   ```sh
   python3 .claude/tools/lens_preamble.py \
     --out <scratchpad>/brief-<lens>.md --lens <lens> \
     --facts-file <scratchpad>/facts.md
   ```

   `facts.md` is the highest-leverage input: what this run
   verified, one claim a line, negatives included. A formula states
   width, rounding and saturate-or-wrap; quote expressions whole; hoist
   both ends of a wire format; a cross-lens risk once; a guard-fires
   claim needs a run. Each `rendered_regions` entry goes in as a fact
   that the hunk is a shared copy of its `source`: a fix lands there,
   then `make render-skills`. Every `integrity` hit (`by_kind` counts
   all; past the 20 listed, name the count) goes in the facts, then to
   the operator: one `AskUserQuestion` per kind (restore / keep as
   justified / keep for another reason / leave open), the session's
   read as context, never a filter; recorded, never auto-fixed, never
   dismissed on a commit message's say-so.

   Material by file (`<scratchpad>/lens-<name>.md`, shaped by the
   lens's "What you are handed"). What the main loop read goes in as
   an excerpt with line numbers, with any file → symbol map; name a
   region before a whole read. At most three sub-questions (answer
   what you can), a cap the ask fits; completeness gets `test_shape`.
   Hoist into the main loop every repo-wide grep (`--files-only`,
   `--ext md` for prose, the identifier's consumers included), the
   convention probe (`search_source.py --files-only` over
   `docs/conventions/` and `CLAUDE.md`; empty is a catalogue line and
   skips the lens), `convention_refs.py`, the freshness lens's two
   sections, known negatives, a credential sweep before security, a
   straggler sweep for each new or consolidated identifier, and the
   dead-code grep; the facts name the hook covering each language and
   any that could not run. Run each lens's "checks to run" before
   step 7.

   The spawn gate is one call, alone, just before spawning:

   ```sh
   python3 .claude/tools/review_diff.py --base <base> \
     --out <scratchpad>/review-diff.txt --spawn-check \
     --brief <scratchpad>/brief-<lens>.md --facts <scratchpad>/facts.md
   ```

   Pass every brief (`--brief` repeats); on a refusal, re-emit and
   re-check. Commit, push, spawn the lenses in parallel in one message,
   each prompt three lines:

   ```txt
   Read <scratchpad>/brief-<name>.md first — it is your brief.
   Then read <scratchpad>/lens-<name>.md and the diff <diff path>.
   Then: <scope line, and at most three sub-questions>
   ```

   In flight, re-read no git, CI or agent state (`ListAgents` for a peer
   excepted); do genuinely independent work, or say once you are waiting and
   stop calling tools. Auto-skip a lens at zero findings over ten-plus
   dispatches, named; insurance lenses are exempt, the cross-check never gated.
   A resume is a report-now order; repeated 529s back off once and probe with
   one lens, then relaunch or park, never inline or looped. A trim proposal here
   argues against the Exemplars entry in `history.md`. Two-plus lenses reporting
   → `review_summary.py --dedup <file>`.

1. **Adversarial cross-check**, every tier. Re-check freshness
   first (probe signing before a forced re-rebase); `--base` is bare,
   and `--gate-only`, every freshness probe's form, writes no diff:

   ```sh
   python3 .claude/tools/review_diff.py --base <base> --gate-only
   ```

   A rebase that changes the diff re-runs the affected lenses, then a
   full capture. Spawn `--lens cross-check` on the full diff, the
   deduplicated findings, the hoisted results and, when fixes span
   artifact types, the fix commits (order, cap: its brief). Keep the
   checks-to-run list from any trim. A material disagreement re-spawns
   the topic agent to defend or retract, two rounds at most. Write
   the catalogue to `<scratchpad>/review-findings.md` (file, line,
   severity, claim); re-read it, never re-derive.

1. **Fix blocking issues** that are mechanical, staged by path and
   committed; a design decision stays a warning.

   - **A doc fix is a new claim**: verify it; a CLI default against
     `--help`.
   - **Group findings by file**: three or more take one section-map
     read (`read_result.py --headings` for markdown, a declaration grep
     for source)
     and slice off it, tallied per file per session.
   - A changed signature, public type or field shape sweeps its call
     sites (`search_source.py '<symbol>' --files-only`) before
     compiling.
   - Line length is one `rewrap.py <path> --line N` per block
     (`docs/conventions/docs-and-style.md` → "Line length"); quick
     checks (a negative test included) go through `run_quiet.py`;
     edits through `Edit` / `Write`, never an inline `python3 -c` (a
     rename's count from `replace_all: true`, a revert the inverse
     `Edit`).

1. **Re-lint after fixes**: push and re-run step 4's call; a fast suite
   runs whole, wrapped, at checkpoints.

1. **Regenerate committed generated artifacts** (the IDL in
   `test.yml`; SDK clients, vectors and WASM glue in `sdk.yml`). One
   backgrounded call gates on paths, runs all four in order and commits
   any diff:

   ```sh
   python3 .claude/tools/regen_artifacts.py --base <base>
   ```

   Record each family's `status`: `fresh`, `committed`, `skipped` (by
   rule), `failed` (blocking; read `log`) or `unverifiable` (named,
   never green). All four run when any input moved, whatever the author
   says, and again after a fix touching one. A seeming hang is the
   cargo lock (`⏳`): wait, or ask the user to stop that build.

   - Vectors `committed` → `vector_diff.py --ref <commit>~1`, never a
     byte `git diff`. `lint_rerun: true` → step 4.
   - **A rebase-forced re-run** skips the rebuild, noted, when
     `rebase_overlap.py`'s `runs_artifact_gates` is false, or
     `review_diff.py`'s is false and `rebase_overlap.py --full`'s
     `base_files` holds the regenerated artifacts beside their inputs.
   - CI gates per workflow: `make idl` in `test.yml`'s filtered job;
     `sdk.yml`'s reach-gated one.
   - **The WASM glue has two gates** (`sdk.yml`'s rebuild compare; the
     committed binary in `wasm.conformance.test.ts`): never fold its
     rebuild commit into another.

1. **Refresh the audit registry** (`docs/conventions/audit-registry.md`)
   when the diff adds a subsystem (top-level tree or build
   manifest: `name (kind, risk): roots`), an interface
   (`A <-> B: contract`) or a generated or data-only family (a
   skip-glob). Append only, lint-clean; else a no-op. A named gate
   with no committed artifact is blocking: a spec's re-runnable
   acceptance check lands as a file (a `psql -v` query, a tested tool).

1. **Run the test suite (mirror CI)** after its own awaited
   `review_diff.py --base <base> --gate-only`, before any push or
   suite. `targets` is `null` while a rebase is due: re-check with
   `--rebase`. Otherwise run each `run: true` entry through
   `run_quiet.py` (`make test` is step 17's `verify_head.py --full`)
   and record each skip's `reason`; never re-derive the list (rules:
   the tool's docstring). `merge_group` runs everything.

   - Outside the list: run a check reachable from a changed path its
     trigger misses; a `.github/`-only diff green on head takes CI as
     the mirror.

   - Batch independent mutations, test ones as program ones, into one
     build (sBPF for program ones), run and revert; only a mutation
     another would mask takes its own cycle.

   - Mutation-verify a test added as a fix: with the defect
     restored it fails on its behavioral assertion, read by count
     (`run_quiet.py inspect <mutated> --compare <baseline>`: `caught` /
     `not-caught` / `inconclusive`). Use CI's invocation, features
     included, narrowing files, never packages; `passed` moves by the
     number added; budget one fixture rewrite; a pass means the test is
     wrong, not the fix. Its cost is deliberate (two runs per mutation,
     said).

   - `file:line` citations are a final pass
     (`docs/conventions/docs-and-style.md`).

   - One cargo target per worktree at a time, waited on, never
     raced; suites only once fixes land, backgrounded beside
     `verify_head.py`, which recovers the E0463 doctest race. After a
     plain `make test` failing only that way, this prints the retry:

     ```sh
     python3 .claude/tools/verify_head.py --print-doctest-retry <log>
     ```

     Run the command it prints once, quietly; the pair reads as the
     green `make test`, never a second `make test`.

   - An absent toolchain is unverified, said, never green. Only
     the `sdk/ts` suite catches a `market.test.ts` layout break (deps:
     `pnpm --filter @dropset/sdk install`). Fix a failing test when
     mechanical, else blocking; never ready with one open.

1. **Push the branch** once every fix commit succeeded:
   `git push --force-with-lease`, then
   `ci_runs.py cancel-stale --pr <number>`. With unsigned commits and
   an answering signer, sign instead
   (`resign_branch.py resign --base <base>`, which pushes); `LOCKED`
   moved nothing, so push as above. On exit 2 only "never held" holds:
   report it and reconcile; a merge commit or dirty tree pushes
   unsigned.

1. **Update the PR title and description** via `/pr-title-description`,
   no Linear tags in the body or any comment (`CLAUDE.md` → "Keep
   Linear tags out of PR bodies and comments").

1. **Scan the final PR body for AI attribution** (`CLAUDE.md` →
   "Commits and PRs"), title and body written to a file — the guard
   never sees MCP writes:

   ```sh
   python3 .claude/hooks/no_ai_attribution.py --scan <scratchpad>/body.md
   ```

   Exit 1 → strip, re-run `/pr-title-description`, re-scan; exit 2 is
   a usage error, never clean.

1. **Verify the title passes `Semantic PR`**: a Conventional-Commits
   type, an `^ENG-[0-9]+$` scope, an `^[A-Z]` subject; a lone commit's
   message must match it. A failing title re-runs
   `/pr-title-description`; a failing lone commit is squashed or
   reworded.

1. **Confirm the PR still merges cleanly** (step 20 repeats it):

   ```sh
   python3 .claude/tools/wait_for_checks.py --mergeable <number> \
     --verdict-out <scratchpad>/mergeable.json
   ```

   `hint.gate`: `green` proceeds; `blocking` → rebase, resolve by step
   2, re-run from step 2; `unverified` holds.

1. **Gate.** Mark ready only when every check is green: zero
   blocking issues; `verify_head.py --full` `GREEN` for HEAD
   (`UNVERIFIABLE` noted); artifacts fresh, committed, skipped or
   honestly `unverifiable`; each step-11 target passing or honestly
   unverified, the `sdk/ts` suite passing; the title valid; step 16
   `green`.

   Record the reviewed fingerprint (`fingerprint`, `head` of a
   `--gate-only` run) once every disposition is committed. Then
   sign, trigger, mark ready and wait in one backgrounded call
   (`--ready` flips the draft after the trigger), saying once CI is
   in flight:

   ```sh
   python3 .claude/tools/ci_runs.py gate --pr <number> --base <base> --ready \
     --snapshot <scratchpad>/pre-wait.diff --verdict-out <scratchpad>/ci.json
   ```

   Exit 0: the summary. 1: `ci.json` per step 18 (`no verdict written` →
   step 18's wait). 2: a re-sign, trigger or ready-flip refusal, blocking. 3
   (`LOCKED`): trigger held; summary, then step 20's ask. The issue stays In
   Progress to step 20 (`CLAUDE.md` → "The Linear state tracks the session, not
   the PR"). On a blocker, stay draft, skip the wait, report.

1. **Wait for GitHub CI to pass**; a later commit goes back through
   step 17. The standalone re-wait
   snapshots uncommitted work first (recovery: one `git apply` of
   `snapshot.path` on `snapshot.merge_base`; a `snapshot.error` is
   said):

   ```sh
   python3 .claude/tools/wait_for_checks.py --pr <number> \
     --snapshot <scratchpad>/pre-wait.diff --base <base> \
     --verdict-out <scratchpad>/ci.json
   ```

   Never poll, in any wait here: no `sleep` loop, no `jq`, no bare
   `--watch`. Say once, then silent; an interrupted wait reads
   `--no-watch`, then resumes plain. Act on `hint`: `green` →
   summary; `blocking`: `conflicting` → step 2's rebase from
   `base_gained`, `fail` below, a `none` over a failed Actions suite
   → its `do`; `unverified` is never a pass (a `none` with no Actions
   suite is an undelivered event: close and reopen the PR, re-run);
   `retry` re-runs plain.

   On `fail`, each `failing` entry is blocking; run each
   `failed_steps[].next_command` (open an `external` link), never
   `gh api` a log. When that leaves the cause unread (a failure above
   the tail, a step that printed nothing), take
   `python3 .claude/tools/ci_runs.py job <run-id> --job <name>`: the
   job's step timings, the failing step's failure lines and its tail,
   in one read. `fetch_failed` is not "nothing found"; a `lint_hook`
   reproduces via `lint_paths.py`; file list:
   `gh pr view <number> --json files --jq '.files[].path'`. Re-draft
   (`mcp__github__update_pull_request`, `draft: true`), leave the issue
   where it is, report, never call the run finished.

1. **Print the review summary**, before the merge-queue prompt: write
   the session-only facts (`review_summary.py --schema`), then render;
   CI and merge lines come from the verdict files:

   ```sh
   python3 .claude/tools/review_summary.py \
     --facts <scratchpad>/summary-facts.json \
     --ci <scratchpad>/ci.json --mergeable <scratchpad>/mergeable.json
   ```

   The facts: each requirement's grade; tier run and proposed; lenses
   run, each skip with its reason (never a silent yield skip); the
   cross-check; overlap decisions; lint, artifacts and each target as
   pass / fail / unverified, a by-rule skip as `skipped: <reason>`
   (never run for a value; `tests` never `{}`); freshness verdicts;
   findings found / fixed / open, fix cycles, each warning at
   `file:line`; and the findings paragraph. `Converged: NO` (exit 1)
   stops before step 20.

1. **Move the issue to In Review and offer to add the PR to the merge
   queue** — only on the all-checks-green path (or step 17's `LOCKED`
   hold), summary printed. An in-band Todo task (the bootstrap read
   `[Todo]`; exceptions: `docs/conventions/commits-and-prs.md` → "The
   PR workflow and skill handoffs") enqueues unasked: run every
   check below, say one line naming both identifiers, take On
   approve. Otherwise one `AskUserQuestion` authorizes both the
   move and the enqueue; never either without one, never plain text.

   - **Re-read mergeability** (`wait_for_checks.py --mergeable <number>`):
     `blocking` → neither; resolve by step 2 and re-run from there. Only `green`
     proceeds.
   - **Re-grade step 3**: a part neither filed nor dropped blocks.
   - **Re-read each overlap PR step 5 named**
     (`gh api graphql -F n=<N> -F query=@.claude/tools/queue_state.graphql`):
     `MERGED` → rebase, re-verify; a `mergeQueueEntry` → park, or
     enqueue saying a dequeue is likely.
   - **A new migration checks number collisions**
     (`migration_collisions.py --others-from-gh`): `collision` and
     `hold` stop; confirm a probable self-match. The number the shared
     dev DB applied keeps it; a wrong renumber wedges that database.
   - **A rebase-only re-run may enqueue unverified** when
     `rerun.may_enqueue_unverified` holds and the own diff is unchanged
     since its last green pass: step 17, enqueue, the summary saying
     the re-verify was skipped and why.
   - **`rerun.skill_size`** → `lint_paths.py --changed -- skill-size`
     on the rebased tree first.

   A green PR held behind another is parked, not watched: issue In Progress,
   PR pushed and green, a brief appended (`linear_issue.py append`:
   `Resume brief: PR #<N>`, the PR awaited, gates owed), then the last call,
   `close_session.py --park [--no-exit]`. Resume runs from step 2, re-running no
   lens unless the rebase overlaps. A fleet wind-down finishes only a path
   needing no local work (`docs/conventions/fleet-winddown.md`).

   Nothing is enqueued unsigned: after a `LOCKED` hold the ask is
   "unlock 1Password and I sign, trigger CI, wait for it and enqueue",
   its yes re-running step 17's `gate` first (a re-sign keeps the
   fingerprint).

   With the ask (or in-band line), move the tag to In Review (skipped only if no
   tag resolved) in one write, no retry loop (if its result disagrees, verify
   once, report it; `docs/conventions/linear-automation.md` → "Field-only writes
   go through `board_batch.py`, not the MCP"), deferred ticks riding
   `linear_issue.py tick --state "In Review"`:

   ```sh
   python3 .claude/tools/board_batch.py state \
     --id <ENG-###> --state "In Review"
   ```

   The ask names both identifiers (`ENG-536`, `#138`): "yes, add it to
   the merge queue" first, "skip, I'll merge by hand" second; locked,
   the first reads "unlocked — sign, trigger, wait and enqueue", with
   the unsigned count.

   - **On approve**, the skill's one `gh` write (the MCP's merge
     bypasses the queue), backgrounded, since `--then-watch` carries
     a confirmed entry straight into step 22's queue watch:

     ```sh
     python3 .claude/tools/wait_for_checks.py --enqueue <number> \
       --reviewed-fingerprint <step-17 fingerprint> --then-watch
     ```

     A verdict with `mode: enqueue` never reached the watch:
     `refused` → re-review `git range-diff <base> <step-17 head> HEAD`
     and pass its fingerprint; `not_queued` re-runs once;
     `enqueue_failed` (report `attempts`) and exit 2 hold. `queued`,
     `merged`, `auto_merge_pending` and `probe_failed` go on into the
     watch, so the result is step 22's verdict (the enqueue's nested
     under `enqueue`), read there without a second command. A denial
     takes the top's rule (both identifiers in the ask, after an asked
     handoff too; no MCP merge).

   - **On decline**, the PR stays ready, the issue In Review.

1. **The close is `/post-merge`'s**: metrics, cost, leftovers and the
   Done question, after a confirmed merge. A path ending unmerged says
   session metrics were not captured.

1. **Surface the merge-queue outcome** (enqueue approved). Watch the
   queue yourself; the wait is never handed to the human. Step 20's
   `--then-watch` run is the watch; a fresh one (a re-run, a resumed
   session) is one `run_in_background` command, whose exit is the
   wake-up:

   ```sh
   python3 .claude/tools/wait_for_checks.py --queue <number>
   ```

   It owns merged-versus-dequeued (`docs/conventions/github-mcp.md` → "The
   merge-queue handoff"). Say once it is queued, then silent. Exit 0 is
   `merged`: its line is the first of `read_result.py <output> --tail 3`; a
   non-zero exit reads `--field conclusion`, never a grep. Without background
   commands a session cron runs it every ~12 minutes with `--timeout 540`
   (`--since` left to its default), deleting itself on a terminal verdict,
   silent on a `timeout`; its firing's result holds the stdout, so neither read
   applies. A denied cron goes to the operator, never the wait. Your own
   `MERGED` read beats any older verdict; never re-read the merge ref.

   - **`merged`** → the issue stays In Review; enter `/post-merge`
     unasked with the merged line.
   - **Any other verdict** (`closed`, `not_queued`,
     `auto_merge_waiting`, `queued_no_group`, `conflicting`,
     `dequeued`, `timeout`, `probe_failed`, `stopped`) → read
     [`queue-verdicts.md`](queue-verdicts.md) and act on its branch
     (the re-enqueue decision is yours); never report "queued and
     fine".
