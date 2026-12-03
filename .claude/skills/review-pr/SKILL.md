---
name: review-pr
description: Adversarial pre-review — mark the Linear issue In Progress on invocation, verify its checklist is fully addressed, lint, catalogue issues, fix what's mechanical, ready the PR, wait for GitHub CI to pass, print the review summary, then at the merge-queue handoff re-check the PR still merges cleanly before moving the issue In Review and enqueuing the PR (unasked for an in-band Todo task, else offered), then watch the queue itself through to merged or dequeued and, on a merge, hand straight to post-merge for the close.
user-invocable: true
---

<!-- cspell:word retarget -->

# `review-pr`

Deferred tools, one `ToolSearch` `select:` at entry: `SendMessage`,
`mcp__linear__get_issue`, `mcp__github__update_pull_request`,
`mcp__github__pull_request_read`.

Review adversarially before the human does: lint, audit the diff,
catalogue every issue, fix what is mechanical, mark ready only when
clean, wait for green CI, print the summary. The issue goes **In
Progress** on invocation (even from In Review) and **In Review** only
at the merge-queue handoff. GitHub goes through the MCP bar the `gh`
exceptions in `docs/conventions/github-mcp.md`. Each rule's provenance
is in [`history.md`](history.md), indexed by step; never read it on
invocation.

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
**Invoking this skill pre-approves the regular fan-out**, as invoking
`audit-scope` does its own; no spawn question is asked, here or later.
The one `AskUserQuestion` exists only to opt **down**; reached through
`init-pr`'s handoff, that question is this gate.

- The tier comes from `review_diff.py`'s verdict. **The regular tier
  is the default**: offered first, recommended, never inline, never
  silently reduced; an unanswered gate proceeds at it.
- **Offer the abridged tier only when `abridged_eligible` is true**
  (threshold in `review_tier.py`), stating the signals; else ask
  nothing. It still runs at least one sub-agent; zero-agent inline is a
  stop (step 5), not a tier.
- Tier scoping trims lenses on a trivially small diff, never the
  cross-check's depth or turn cap.

## Steps

1. **Locate the PR.**

   ```sh
   gh pr view --json number,title,state,isDraft,baseRefName
   ```

   No PR → stop; tell the user to run `/init-pr`. `baseRefName` is `<base>`
   below. **Check a non-`main` base for a merge before anything expensive**
   (`gh pr view <baseRefName> --json number,state,mergedAt`). On `MERGED`, now
   or mid-review, retarget: `mcp__github__update_pull_request` with
   `base: "main"`, `git rebase --onto origin/main <old-base>`, `main` as
   `<base>` from then on. Steps 2 and 5 miss this: the base itself is stale.

1. **Clean tree, then rebase onto the base.** Uncommitted changes →
   stop; tell the user to commit. One call, **before** the rebase,
   captures the merge-base, fetches and triages the base delta:

   ```sh
   python3 .claude/tools/rebase_overlap.py --base <base>
   ```

   **Probe signing after any idle**, here and before every re-rebase (steps 5,
   6, 11) — a locked signer strands a rebase midway (`signing_probe.py`; exit 2
   is git failing). `signed` → `git rebase origin/<base>`. **`LOCKED` never
   stops**: `git rebase --no-gpg-sign origin/<base>` and carry on; step 17 signs
   once (`docs/conventions/commits-and-prs.md` → "Signing defers to the merge
   gate"). "Commit signed" below is
   `commit_push.py --message <file> <path> ...`. **State the unsigned count at
   every gate** (here, step 12, the CI wait, the handoff):
   `resign_branch.py count --base <base>`.

   - **Resolve conflicts here; the operator never rebases.** **Mechanical**
     (generated families, lock files, formatting, union-merge files, the sorted
     dictionary): silently. **Semantic**: toward both intents, read from the
     sibling's commit and issue; step 5's lenses re-run over those hunks.
     **Irreconcilable**: `SendMessage` the live `curate` session both intents
     and a proposal and act on its reply; with none, or no reply within a turn,
     append the question to the issue and park In Progress. List the files
     (`git diff --name-only --diff-filter=U`), size each one's hunks before
     reading any (`merge_completeness.py --path <file> --inspect`), and audit
     every resolution, a sorted list above all, with the same call less
     `--inspect`. An **empty side** is delete/modify: carry the printed
     surviving diff forward, never read the block. **Format every resolution
     before `git rebase --continue`** and re-stage the rewrites; a checker red
     is a stop:

     ```sh
     python3 .claude/tools/run_quiet.py -- \
       python3 .claude/tools/lint_paths.py --files <resolved files>
     ```

   - **Never hand-resolve the WASM binary**
     (`sdk/ts/src/wasm/dropset_interface_bg.wasm`); it lives in its own
     `Rebuild WASM bindings` commit. On a base move drop each in place
     (`git rebase --onto <wasm-commit>~1 <wasm-commit>`, a stopped
     rebase aborted first), rebase, and let step 9 rebuild — never
     skipped, never a `reset --soft`. Inside a source commit: take
     either side.

   - **A clean rebase can hide a semantic conflict**: flag it for
     steps 5 and 11. Step 12 force-pushes with lease; a fix the rebase
     forces is committed first, never batched with the push.

   **Act on the triage's `rerun` block**, each key a `run` boolean
   with its `reason` (the tool's docstring). `lint: false` → assert
   "base moved to `<sha>`; overlap empty; results from `<sha>` still
   stand"; `lint: true` re-runs `review_diff.py` too. A `warning` means
   the rebase was not triaged first: re-run with its `--from`.
   `program` → `make program`, `frontend_install` →
   `pnpm --dir frontend install` (`npx` pin off PATH), each through
   `run_quiet.py` first; `skill_size` → step 20; `runs_artifact_gates`
   → step 9. A **hot surface** is advice for a narrower next PR.

   **Key a skip to content, not a SHA**, for a check of tree content
   alone: `tree_fingerprint.py record --check lint` after green,
   `check` before a re-run (`fresh` skips, `stale` re-runs, `missing`
   runs and records).

1. **Check the Linear task, mark it In Progress, tick what's done.**
   The tag is the title scope, else the branch; with none, skip and
   say so. Hold the body once per session (`init-pr`'s copy and
   `comments.md`, else `get_issue` plus
   `linear_issue.py comments --out <path> ENG-<n>`).

   - **Grade every requirement** (boxes, an `[x]` being a claim, and
     requirement-phrased bullets) from the diff and commits as
     **addressed**, **partial** or **missing**; the last two are
     **blocking**, quoted with `file:line` or the absence. **An
     unsatisfied part is addressed only when filed** (`/linear-task`,
     named in the summary, its box ticked `deferred to ENG-###`) **or
     dropped** on the live `curate` session's ruling, with summary and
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

   - **"Will not fit" is never a second PR**: message the scheduler the
     remainder and record each number it files
     (`docs/conventions/commits-and-prs.md`).

1. **Run lint** — one backgrounded call per lint point, acted on only
   when its `sha` is HEAD's (`docs/ci.md` → "8. Local-first remote
   runs"):

   ```sh
   python3 .claude/tools/verify_head.py
   ```

   - Narrow with `lint_paths.py --changed -- <hook-id>`; no full sweep
     between unless a hook is repo-global. **Never edit the tree while
     a backgrounded run is in flight.**
   - The tool absorbs rewrites, absent `node_modules` and broken hook
     environments; never gate on `UNVERIFIABLE locally`. SDK types are
     `tsc-sdk`, not `tsc`. Commit any rewrite `git status --short`
     shows after a run.
   - **Spelling pre-flight first** when the diff *adds* comments, doc
     comments or markdown, any extension (`lint_paths.py --prose`); fix
     the list in one pass (`CLAUDE.md` → "Docs and skills prose").
   - **A formatter invalidates the lines you hold**; read its change
     from the captured diff.
   - **`Lint` also runs `make tools-tests` and `make decks-build`**: a
     `.claude/tools/**` or `market-data/grafana/**` diff runs
     `make tools-tests` whole before pushing (macOS-only tests take
     `unittest.skipUnless`).
   - Logs through `run_quiet.py inspect --grep` (`--max 3` on a
     cascade), configs by grep (`docs/conventions/context-economy.md`
     → "The levers"). Match checks to the edit: an unchanged tree
     asserts, copy-only needs lint alone, `tsc --noEmit` runs once
     after the TypeScript edits; never hand-verify the gate's work.
   - A reported failure is real: fix the mechanical, commit, confirm
     scoped; the rest is **blocking**.

1. **Adversarial diff review.** **Finish your own edits first**, with
   one read-through for self-inflicted staleness. One call fetches,
   range-checks, writes the diff and proposes tier, lenses and gates
   (its docstring):

   ```sh
   python3 .claude/tools/review_diff.py --base <base> \
     --out <scratchpad>/review-diff.txt --overlap
   ```

   - **`ready` is the gate.** A stale base → rebase (step 2) and
     re-run; a disjoint drift needs none. The tool owns every path
     list; an unlisted generated family joins `DIFF_EXCLUDES` in this
     PR, named in the material meanwhile.
   - **Echo `tier`, or override it naming the field**, upward freely;
     the summary names tier, override and gate-added lenses.
     `reduced-move` hands `move-fidelity` the straggler list, plus a
     lens only for new logic; `reduced-rewiring` is judged on shape
     (`mirrored_literal`). A meta-tier helper with real logic keeps
     correctness and completeness, plus security on untrusted input.
     A reduced tier holds *because* of the excerpt rule.
   - **Gates only add**; never drop a listed lens. **The cross-check is
     required at every tier**; only `ask_to_skip` (trivial) offers an
     opt-out question, run first.
   - One diff for every lens; only past `subdivide` does a one-tree
     lens take an `--only '<glob>'` diff (own `--out`); a cross-file
     lens keeps the whole, its `--cap` lifted. Never `git diff`; a
     per-file question takes `--only '<path>'`.
   - **The spawn is authorized; with no `Agent` tool, stop** — never
     skip, never inline.
   - **Overlap**: decide on a substantial in-flight PR before spawning
     (wait, or proceed, cost recorded); it gates a consolidation's
     straggler fixes. Read its change once (`show_at_ref.py`); answer
     a peer's "do we collide?" from the captured diff. Ask peers
     (`ListAgents`) for a pending amendment: fold it in, or spawn and
     say a re-spawn is coming; a late one gets a scoped re-review.

   **Compose each brief with the tool**, cross-check included
   (`--no-grep-tool` without Grep):

   ```sh
   python3 .claude/tools/lens_preamble.py \
     --out <scratchpad>/brief-<lens>.md --lens <lens> \
     --facts-file <scratchpad>/facts.md
   ```

   **`facts.md` is the highest-leverage input**: what this run
   verified, one claim a line, **negatives included**. A formula states
   width, rounding and saturate-or-wrap; quote expressions whole; hoist
   both ends of a wire format; a cross-lens risk once; a guard-fires
   claim needs a run. **Each `integrity` hit goes in the facts, then to
   the operator**: one `AskUserQuestion` per kind (restore / keep as
   justified / keep for another reason / leave open), the session's
   read as context, never a filter; recorded, never auto-fixed.

   **Material by file** (`<scratchpad>/lens-<name>.md`, shaped by the
   lens's "What you are handed"). **What the main loop read goes in as
   an excerpt with line numbers**, with any file → symbol map; name a
   region before a whole read. At most three sub-questions (answer
   what you can), a cap the ask fits. Hoist into the main loop every
   repo-wide grep (`--files-only`), the convention probe (empty skips
   the lens), `convention_refs.py`, the freshness lens's two sections,
   known negatives, a credential sweep before security, a straggler
   sweep for each new or consolidated identifier, and the dead-code
   grep; the facts name the hook covering each language. Run each
   lens's "checks to run" before step 7.

   **The spawn gate is one call, alone, just before spawning** (every
   `--brief`):

   ```sh
   python3 .claude/tools/review_diff.py --base <base> \
     --out <scratchpad>/review-diff.txt --spawn-check \
     --brief <scratchpad>/brief-<lens>.md --facts <scratchpad>/facts.md
   ```

   Commit, push, then spawn the lenses as parallel `Agent` calls in one
   message, each prompt three lines:

   ```txt
   Read <scratchpad>/brief-<name>.md first — it is your brief.
   Then read <scratchpad>/lens-<name>.md, the material for your lens.
   Then: <scope line, and at most three sub-questions>
   ```

   - In flight, re-read no git, CI or agent state.
   - Auto-skip a lens at zero findings over ten-plus dispatches,
     named; insurance lenses are exempt, the cross-check never gated.
   - A resume is a report-now order. Repeated 529s: back off once,
     probe with one lens; never inline, never loop the batch.
   - A trim proposal here argues against `history.md` → "Exemplars".
   - Two-plus lenses reporting → `review_summary.py --dedup <file>`.

1. **Adversarial cross-check**, every tier. **Re-check freshness
   first** (probe signing before a forced re-rebase); `--base` is bare,
   and `--gate-only`, every freshness probe's form, writes no diff:

   ```sh
   python3 .claude/tools/review_diff.py --base <base> --gate-only
   ```

   A rebase that changes the diff re-runs the affected lenses, then a
   full capture. Spawn `--lens cross-check` on the **full** diff, the
   deduplicated findings, the hoisted results and, when fixes span
   artifact types, the fix commits (order, cap: its brief). Keep the
   checks-to-run list from any trim. A material disagreement re-spawns
   the topic agent to defend or retract, two rounds at most. **Write
   the catalogue** to `<scratchpad>/review-findings.md` (file, line,
   severity, claim); re-read it, never re-derive.

1. **Fix blocking issues** that are mechanical, staged by path and
   committed; a design decision stays a warning.

   - **A doc fix is a new claim**: verify it; a CLI default against
     `--help`.
   - **Group findings by file**: three or more take one section-map
     read and slice off it, tallied per file per session.
   - A changed signature sweeps its call sites before compiling.
   - Line length is one `rewrap.py <path> --line N` per block
     (`docs/conventions/docs-and-style.md` → "Line length"); quick
     checks (a negative test included) go through `run_quiet.py`;
     edits through `Edit` / `Write`
     (`docs/conventions/shell-commands.md`).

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
   rule), `failed` (blocking; read `log`) or **`unverifiable`** (named,
   never green). All four run when any input moved, whatever the author
   says, and **again after a fix touching one**. A seeming hang is the
   cargo lock (`⏳`): wait, or ask the user to stop that build.

   - Vectors `committed` → `vector_diff.py --ref <commit>~1`, never a
     byte `git diff`. `lint_rerun: true` → step 4.
   - **A rebase-forced re-run** skips the rebuild, noted, when
     `rebase_overlap.py`'s `runs_artifact_gates` is false, or
     `review_diff.py`'s is and `--full`'s `base_files` holds the
     regenerated artifacts beside their inputs.
   - CI gates per workflow: `make idl` in `test.yml`'s filtered job;
     `sdk.yml` unfiltered.
   - **The WASM glue has two gates** (`sdk.yml`'s rebuild compare; the
     committed binary in `wasm.conformance.test.ts`): never fold its
     rebuild commit into another.

1. **Refresh the audit registry** (`docs/conventions/audit-registry.md`)
   when the diff adds a **subsystem** (top-level tree or build
   manifest: `name (kind, risk): roots`), an **interface**
   (`A <-> B: contract`) or a **generated or data-only family** (a
   skip-glob). Append only, lint-clean; else a no-op. **A named gate
   with no committed artifact is blocking**: a spec's re-runnable
   acceptance check lands as a file (a `psql -v` query, a tested tool).

1. **Run the test suite (mirror CI)** after its own awaited
   `review_diff.py --base <base> --gate-only`, before any push or
   suite. `targets` is `null` while a rebase is due: rebase and
   re-check. Otherwise run each `run: true` entry through
   `run_quiet.py` (`make test` is step 17's `verify_head.py --full`)
   and record each skip's `reason`; never re-derive the list (rules:
   the tool's docstring). `merge_group` runs everything.

   - Outside the list: run a check reachable from a changed path its
     trigger misses; a `.github/**`-only diff green on head takes CI as
     the mirror.

   - Batch independent program mutations into one sBPF build.

   - **Mutation-verify a test added as a fix**: with the defect
     restored it fails on its behavioral assertion, read by count
     (`run_quiet.py inspect <mutated> --compare <baseline>`: `caught` /
     `not-caught` / `inconclusive`). Use CI's invocation, features
     included, narrowing files, never packages; `passed` moves by the
     number added; budget one fixture rewrite; a pass means the test is
     wrong, not the fix. Its cost is deliberate (two runs per mutation,
     said).

   - **`file:line` citations are a final pass**
     (`docs/conventions/docs-and-style.md`).

   - **One cargo target per worktree at a time**, waited on, never
     raced; suites only once fixes land, backgrounded beside
     `verify_head.py`, which recovers the E0463 doctest race. After a
     plain `make test` failing only that way, run this retry once,
     quietly:

     ```sh
     python3 -c "import sys; sys.path[:0] = ['.claude/tools']; \
     import verify_head as v; \
     print(*v.doctest_retry_cmd(v.Path(sys.argv[1])))" <log>
     ```

   - An absent toolchain is **unverified**, said, never green. Only
     the `sdk/ts` suite catches a `market.test.ts` layout break (deps:
     `pnpm --filter @dropset/sdk install`). Fix a failing test when
     mechanical, else blocking; never ready with one open.

1. **Push the branch** once every fix commit succeeded:
   `git push --force-with-lease`, then
   `ci_runs.py cancel-stale --pr <number>`. **With unsigned commits and
   an answering signer, sign instead** (\`resign_branch.py resign --base

   <base>`, which pushes); `LOCKED` moved nothing, so push as above. On
   exit 2 only "never held" holds; a merge commit or dirty tree pushes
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
   message must match it.

1. **Confirm the PR still merges cleanly** (step 20 repeats it):

   ```sh
   python3 .claude/tools/wait_for_checks.py --mergeable <number> \
     --verdict-out <scratchpad>/mergeable.json
   ```

   `hint.gate`: `green` proceeds; `blocking` → rebase, resolve by step
   2, re-run from step 2; `unverified` holds.

1. **Gate.** Mark ready only when **every** check is green: zero
   blocking issues; `verify_head.py --full` `GREEN` for HEAD
   (`UNVERIFIABLE` noted); artifacts fresh, committed, skipped or
   honestly `unverifiable`; each step-11 target passing or honestly
   unverified, the `sdk/ts` suite passing; the title valid; step 16
   `green`. Then `mcp__github__update_pull_request` with
   `draft: false`.

   **Record the reviewed fingerprint** (`fingerprint`, `head` of a
   `--gate-only` run) once every disposition is committed. **Then
   sign, trigger and wait in one backgrounded call**, saying once CI
   is in flight:

   ```sh
   python3 .claude/tools/ci_runs.py gate --pr <number> --base <base> \
     --snapshot <scratchpad>/pre-wait.diff --verdict-out <scratchpad>/ci.json
   ```

   Exit **0**: the summary. **1**: act on `ci.json` per step 18
   (`no verdict written` → step 18's wait). **2**: a re-sign or trigger
   refusal, blocking. **3** (`LOCKED`): trigger held; summary, then
   step 20's ask. Ready never ends the run; the issue stays In
   Progress until step 20 (`CLAUDE.md` → "The Linear state tracks the
   session, not the PR"). On a blocker, stay draft, skip the wait,
   report.

1. **Wait for GitHub CI to pass**, authoritative over every mirror; a
   later commit goes back through step 17. The standalone re-wait
   snapshots uncommitted work first (a `snapshot.error` is said):

   ```sh
   python3 .claude/tools/wait_for_checks.py --pr <number> \
     --snapshot <scratchpad>/pre-wait.diff --base <base> \
     --verdict-out <scratchpad>/ci.json
   ```

   **Never poll, in any wait here**: no `sleep` loop, no `jq`, no bare
   `--watch`. Say once, then silent; an interrupted wait reads
   `--no-watch`, then resumes plain. **Act on `hint`**: `green` →
   summary; `blocking` (`conflicting`, `fail`); `unverified` is never a
   pass; `retry` re-runs plain.

   **On `fail`**, catalogue each `failing` entry as blocking and run
   each `failed_steps[].next_command` (open an `external` link); never
   `gh api` a log; `fetch_failed` is not "nothing found"; a `lint_hook`
   reproduces via `lint_paths.py`; a file list is
   `gh pr view <number> --json files --jq '.files[].path'`. Re-draft
   (`draft: true`), report, and never call the run finished.

1. **Print the review summary**, before the merge-queue prompt: write
   the session-only facts (`review_summary.py --schema`), then render;
   CI and merge lines come from the verdict files:

   ```sh
   python3 .claude/tools/review_summary.py \
     --facts <scratchpad>/summary-facts.json \
     --ci <scratchpad>/ci.json --mergeable <scratchpad>/mergeable.json
   ```

   The facts: each requirement's grade; tier run and proposed; lenses
   run, each skip with its reason (**never a silent yield skip**); the
   cross-check; overlap decisions; lint, artifacts and each target as
   pass / fail / **unverified**, a by-rule skip as `skipped: <reason>`
   (never run for a value; `tests` never `{}`); freshness verdicts;
   findings found / fixed / open, fix cycles, each warning at
   `file:line`; and the findings paragraph. `Converged: NO` (exit 1)
   stops before step 20.

1. **Move the issue to In Review and offer to add the PR to the merge
   queue.** Only when the CI wait took the **all-checks-green** path
   (or step 17 held the trigger on `LOCKED`) and the summary is
   printed; otherwise skip this entirely.

   **For an in-band Todo task the enqueue is unasked**
   (`docs/conventions/commits-and-prs.md` → "The PR workflow and
   skill handoffs"): the issue was dispatched from Todo (the
   bootstrap's `linear_state` step read `[Todo]`), the diff is over
   the reduced-tier threshold and at most 1,000 changed lines, no
   design question is open and the signer answers. That ratification
   authorizes both the In Review move and the enqueue: run every check
   below as usual, and where the ask would be, say one line naming
   both identifiers instead and take the **On approve** path.
   **Otherwise — a session with no bootstrap `[Todo]` line in context
   included — the handoff is one `AskUserQuestion`**: it authorizes
   both. Never advance the issue and enqueue without either, and never
   substitute a plain-text "shall I enqueue?". The only paths that
   skip both are the non-happy ones below.

   **First, re-read mergeability** — a PR `MERGEABLE` at the gate can
   turn `CONFLICTING` while CI ran:

   ```sh
   python3 .claude/tools/wait_for_checks.py --mergeable <number>
   ```

   With the stakes raised: on `blocking` neither enqueue nor advance
   the issue — rebase and resolve by step 2's tiers, then re-run from
   step 2. On `unverified`, say so and hold. Only `green` proceeds.

   **Re-grade step 3's unsatisfied parts**: one neither filed nor
   dropped on the curator's ruling blocks the handoff.

   **Then re-read each PR step 5's overlap probe named** — one that
   lands while this PR is queued dequeues it with `merge_conflict`
   (`history.md` → "Overlap PR landed in the queue"). One read each;
   free when it named none:

   ```sh
   gh api graphql -F n=<N> -F query=@.claude/tools/queue_state.graphql
   ```

   **`MERGED`** → rebase (step 2) and re-verify before enqueueing. **A
   non-null `mergeQueueEntry`** → park (below) until it lands, or
   enqueue and say a dequeue is likely. Otherwise proceed.

   **If this branch adds a migration, check for a cross-branch number
   collision before enqueueing.** The ascend guard and the schema-fence
   tests see one tree from an empty database, so a duplicate number is
   invisible until both files meet on the merge-group branch — and an
   applied migration is **immutable**, so renumbering the **wrong**
   branch wedges the shared dev Postgres, fixable only by manual
   surgery or a wipe that destroys collected market data
   (`history.md` → "Migration collisions"). One call; the tool does
   the open-PR read itself:

   ```sh
   python3 .claude/tools/migration_collisions.py --others-from-gh
   ```

   Its stderr line leads with the verdict: **`clear` proceeds;
   `collision` and `hold` (it could not answer) stop**, the rest of the
   line saying why — including how this branch's own PR was excluded,
   so a collision it flags as a probable self-match is confirmed before
   anything renumbers. **On a collision, coordinate the renumber: the
   branch whose number is already applied to the shared dev DB keeps
   it; the other renumbers.**

   **A rebase-forced re-run may enqueue BEFORE re-verifying.** `main` lands
   about as often as a full local re-verify takes, so re-running locally after
   every rebase invites the next one (`history.md` → "Rebase race"). When the
   **only** reason for a re-run is a rebase, push, sign and trigger (step 17),
   enqueue, and let the queue verify — it re-runs the whole Rust suite against
   the merged result, fail-closed. Both required: `rebase_overlap.py`'s
   `rerun.may_enqueue_unverified` is `true` (no overlap, or a **prose-only**
   one, either auto-merged cleanly or hand-resolved with a `merge_completeness`
   audit that read `COMPLETE`; the queue's full run covers any delta), and the
   branch's own diff is **unchanged** since the last green local pass. Otherwise
   verify locally. Say in the summary that the re-verify was skipped and why.

   **A capped file in the overlap is re-checked before any enqueue**,
   skipped re-verify or not. On `rerun.skill_size: true`, run this on
   the rebased tree:

   ```sh
   python3 .claude/tools/run_quiet.py -- \
     python3 .claude/tools/lint_paths.py --changed -- skill-size
   ```

   Two edits that each fit the cap can merge over it, and the queue's
   Lint then dequeues (`history.md` → "Capped file over the cap after a
   rebase").

   **A green PR held behind another PR is parked, not watched.** On a
   hold (the operator, planning, or the re-check above), leave the
   issue In Progress with the PR pushed and green, append a resume
   brief (`linear_issue.py append`, one paragraph opening
   `**Resume brief**: PR #<N>` — then the PR waited on, gates still
   owed) and end the session — a
   resident tail replays the whole review's prefix per rebase
   (`history.md` → "Held-PR tails"). The ending is one call, the
   session's last:

   ```sh
   python3 .claude/tools/close_session.py --park [--no-exit]
   ```

   It writes no state, keeps the worktree and branch, appends the cost line,
   then **ends this client** (SIGTERM, last of all, after the result prints) so
   the fleet slot frees; `--no-exit` keeps the tab for a human-driven park. With
   no session lock (a resumed session) the client is the nearest `claude`
   ancestor running in this worktree; `--no-exit` is the re-run only when
   there is none. A stale lock
   (its pid not running) is released, said, and ends no client. It refuses —
   naming what is missing — on a dirty or unpushed tree, no brief naming the
   open PR, or a live worktree lock that does not name this session's `claude`
   client; a failed cost-line append exits 1 and leaves the client running,
   since a killed client never reads the result. Its tab is marked green and
   moved leftmost before the kill. A fresh session resumes from the brief alone
   at step 2, re-running no lens unless the rebase overlaps.

   **A fleet wind-down message** replaces the queue watch with the
   linear-path rule: finish only while the path to merge needs no
   local work, else stand down at once by this park
   (`docs/conventions/fleet-winddown.md`).

   **Nothing is enqueued unsigned**: step 17 signed before its
   trigger, so CI verified the commits that merge. When it held on
   `LOCKED`, the question below is the one operator turn the deferral
   costs, "unlock 1Password and I sign, trigger CI, wait for it and
   enqueue": one yes re-runs step 17's `gate` call (sign, trigger and
   wait), then the enqueue. A re-sign keeps the reviewed fingerprint.

   Then move the issue (the step-3 tag) to **In Review**, with or just
   before the prompt (or the in-band line) — skip only if no tag
   resolved. A state-only write
   takes the zero-echo path
   (`docs/conventions/linear-automation.md` → "Field-only writes go
   through `board_batch.py`, not the MCP"); the session has held the
   body since step 3:

   ```sh
   python3 .claude/tools/board_batch.py state \
     --id <ENG-###> --state "In Review"
   ```

   With step-3 ticks deferred to here, the same move carries them in
   one write instead:
   `linear_issue.py tick --id <ENG-###> --state "In Review" --box …`
   (or `--box-file`, as in step 3).

   **One write, no retry loop**: if it disagrees, verify once, report
   the discrepancy and move on (`history.md` → "State-write echo").

   When asking, ask with `AskUserQuestion`, printing **both
   identifiers** — the Linear tag (`ENG-536`) and the PR number
   (`#138`) — with "yes, add it to the merge queue" **first** and
   "skip, I'll merge by hand" second. With the signer locked, the
   first option reads "unlocked — sign, trigger, wait and enqueue",
   and the unsigned count is in the question.

   - **On approve**, enqueue with one call — the skill's one `gh`
     **write**, made inside the tool (the MCP's `merge_pull_request`
     merges immediately, bypassing the queue):

     ```sh
     python3 .claude/tools/wait_for_checks.py --enqueue <number> \
       --reviewed-fingerprint <step-17 fingerprint>
     ```

     It refuses before any write when the local HEAD is not the PR's
     head, or the diff moved since review (`refused`, `error` naming
     which): run a **scoped re-review of the delta**
     (`git range-diff <base> <step-17 head> HEAD`), then pass its
     fingerprint. Otherwise it enqueues the way the base's rules want
     and probes the queue entry, since `--auto` can exit 0 and never
     queue (`history.md` → "Exit 0, never queued"). **`queued`,
     `merged`, `auto_merge_pending` and `probe_failed` (it may have
     queued) proceed to step 22's watch; `not_queued` re-runs it once;
     `enqueue_failed` reports `attempts` and holds, as does exit 2
     (`error:` on stderr, no verdict).**

   - **On decline**, leave the PR ready and the issue In Review, and
     note they can merge it (or enable "Merge when ready") themselves.

1. **The close is `/post-merge`'s**: metrics, cost, leftovers and the
   Done question, after a confirmed merge. A path ending unmerged says
   session metrics were **not** captured.

1. **Surface the merge-queue outcome** (enqueue approved). **Watch the
   queue yourself; the wait is never handed to the human.** One
   backgrounded command, whose exit is the wake-up:

   ```sh
   python3 .claude/tools/wait_for_checks.py --queue <number>
   ```

   It owns the merged-versus-dequeued reasoning
   (`docs/conventions/github-mcp.md` → "The merge-queue handoff"),
   dismisses notifications and writes the verdict beside its log. Say
   once that it is queued, then silent. Exit 0 is `merged`: take the
   merged line with `read_result.py <output> --tail 3` (its first
   line); a non-zero exit reads `--field conclusion`, never a grep.
   Without background commands, a session cron runs it every ~12
   minutes with `--timeout 660` (its result holds the stdout); a denied
   cron is put to the operator, never the wait. **Your own `MERGED`
   read beats any older verdict**; never re-read the merge ref.

   - **`merged`** → the issue stays In Review; enter `/post-merge`
     unasked with the merged line. **`closed`** → its closed-not-merged
     branch.
   - **`not_queued`**, once (a second holds) → with a `classification`,
     branch on its `cause` as `dequeued` does unless already fixed;
     else re-run step 20's `--enqueue`, then the watch.
   - **`auto_merge_waiting`** → re-enqueue once; with `pending_checks`
     empty and `merge_state_status` `BLOCKED`, report the hold and stop.
   - **`queued_no_group`** → report and restart the watch.
   - **`conflicting`** (or `merge_conflict`) → step 2's rebase from
     `dequeue.base_gained`, then re-run; on `dequeue.error`, read by
     hand only what is `null`.
   - **`dequeued`** → `classification.cause`: **`transient`**
     re-enqueue, saying why; **`integration`** never — blocking,
     re-draft, rebase, fix, re-run from step 2; **`unknown`** read
     `next_command` first. Name the job.
   - **`timeout`** / **`probe_failed`** → report `last` and `error`,
     restart; never "queued and fine". **`stopped`** → act on it.
