---
name: review-pr
description: Adversarial pre-review — mark the Linear issue In Progress, verify its checklist, lint, fan out the review lenses and cross-check, fix what's mechanical, ready the PR (the gate moves the issue In Review at the local green), wait for green CI, print the summary; then re-check mergeability, enqueue (unasked for an in-band Todo task, else offered), watch the queue to merged or dequeued, and hand a merge to post-merge.
user-invocable: true
---

<!-- cspell:word retarget -->

# `review-pr`

Deferred tool, one `ToolSearch` `select:` at entry: `SendMessage`.

Review adversarially before the human does; mark ready only when clean. The
issue goes In Progress on invocation (even from In Review) and In Review at the
gate's local green. GitHub goes through `gh`
(`docs/conventions/github-mcp.md` → "The CI-wait and PR-state reads"). Each
rule's provenance is in [`history.md`](history.md), indexed by step; never read
it on invocation.

**A permission denial of `review_diff.py` (any step) or the enqueue is no
verdict**: ask once ("yes, retry the review diff" or "… the enqueue" first;
"stop here" or "skip, I'll merge by hand" second), then retry the same call
once. A stop, skip or second denial declines; a declined diff parks review with
step 20's resume brief (no PR awaited, gates owed from the diff). Never retry
unasked or route around it (no other command or permission edit).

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
   another base refuses, naming it: check that base for a merge
   (`gh pr view <baseRefName> --json number,state,mergedAt`), unmerged re-run
   with its `--base`. On `MERGED`, now or mid-review, retarget:
   `gh pr edit <number> --base main`,
   `git rebase --onto origin/main <old-base>`, `main` as `<base>` thereafter.

1. **Clean tree, then rebase onto the base.** Uncommitted changes → stop; ask
   for a commit. One call triages the base delta, probes the signer, rebases and
   pushes a landed rebase with the lease (`--no-push` opts out):
   `rebase_overlap.py --base <base> --pr --rebase --opening --verify`
   `--gate-out <scratch>/gate.json`, backgrounded (the dev config's
   `review.opening_rebase` off skips the rebase unless it conflicts, the summary
   saying so; the lint gate of step 4 starts in this call, so step 3's tick runs
   while it is in flight); a re-rebase (steps 5, 6, 11, 20) is the stale
   `review_diff.py` re-run with `--rebase --verify`, backgrounded, which passes
   `--verify` through: on the base it re-captures the fingerprint and runs
   `verify_head.py` (skipped, saying so, when `may_enqueue_unverified` holds and
   the fingerprint equals the gate file's), pushing only on green, so none is a
   turn of its own. Exit 0 needs no read (`read_result.py` on its output is a
   wasted turn before step 4's capture or step 17's gate, both of which refuse
   an unready or unpushed head); only a non-zero exit is read. A `LOCKED` signer
   never stops it: it rebases `--no-gpg-sign` and step 17 signs once
   (`docs/conventions/commits-and-prs.md` → "Signing defers to the merge gate").
   A non-zero exit: `rebase.md` → "Exit codes". "Commit signed" below is
   `commit_push.py --fresh --recapture` (step 12's form: no `review_diff.py`
   capture follows; a `STALE` line there is the judgment-bearing re-rebase,
   never a plain re-diff). State the unsigned count at every gate (here, step
   12, CI wait, handoff): `resign_branch.py count --base <base>`.

   **While a scheduler-named stand-still stands** (a build freeze, a release's
   staging turn, a red main; not the gate's `hold` verdict or a `LOCKED` hold),
   stop before the call above and run no gate, nor any re-rebase of steps 5, 6,
   11 and 20, unless the operator asks: the base moves again before the go, so
   a gate run now is redone. The lift is the one trigger: run step 2 as
   written, then go on.

   **A conflict or `rerun` block: read [`rebase.md`](rebase.md)**; a clean
   rebase can still hide a semantic conflict (flag it for steps 5 and 11). Key a
   skip to content, not a SHA: `tree_fingerprint.py record --check lint` after
   green, `check` before a re-run (`fresh` skips); tree-content-only checks
   only, never CI or the queue.

1. **Check the Linear task, mark it In Progress, tick what's done.**
   The tag is the title scope, else the branch; with none, skip and
   say so. Hold the body once per session (`init-pr`'s copy and
   `comments.md`, else `linear_issue.py read --out <path>` plus
   `linear_issue.py comments --out <path> ENG-<n>`).

   - **Grade every requirement** (boxes, an `[x]` being a claim, and
     requirement-phrased bullets) from the diff and commits as
     addressed, partial or missing; the last two are
     blocking, quoted with `file:line` or the absence. An
     unsatisfied part is addressed only when filed (`/linear-task`,
     named in the summary, its box ticked `deferred to ENG-###`) or
     dropped on the live `curate` session's ruling, with summary and
     body saying why. A note alone is blocking.

   - **One write** for the ticks and the In Progress move (never from
     Done; only the explicit `--state` reclaims In Review; a refusal writes
     nothing — quote more of the box; never invent one):

     ```sh
     python3 .claude/tools/linear_issue.py tick --id <ENG-###> \
       --state "In Progress" --box "<box text>" --box "<box text>"
     ```

   - Ticks awaiting the fan-out go in one `tick --keep-state` at step 20; a body
     addition uses `linear_issue.py append` (`CLAUDE.md` → "Partial edits").

   - **"Will not fit" is never a second PR**: message the curator the
     rest, the scheduler copied, and record each number it files
     (`commits-and-prs.md` → "its own task").

1. **Run lint** — one backgrounded call per lint point, acted on only
   when its `sha` is HEAD's (`docs/ci/remote-runs-and-gates.md` → "8.
   Local-first remote runs"); the opening rebase's `--verify` already wrote this
   gate file, so read it instead of starting a run, and run this only for a
   later lint point or when that file is absent, stale (`head=` not HEAD) or not
   green; the opening call's non-zero exit is read first (`rebase.md` → "Exit
   codes"):

   ```sh
   python3 .claude/tools/verify_head.py \
     --gate-out <scratch>/gate.json --base <base>
   ```

   - Narrow with `lint_paths.py --changed -- <hook-id>` or
     `--files <paths> -- <hook-id>`, backgrounded for a cargo-backed hook; no
     full sweep between unless a hook is repo-global. Never edit the tree while
     a backgrounded run is in flight.
   - It absorbs rewrites, absent `node_modules` and broken hook
     environments; never gate on `UNVERIFIABLE locally`. SDK types are
     `tsc-sdk`. Commit any rewrite `git status --short` shows
     (`--fresh --recapture`).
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
     `make tools-tests` whole before pushing, started with
     `run_in_background` (macOS-only tests take `unittest.skipUnless`).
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
     --out <scratch>/review-diff.txt --overlap --after-output <step 2's output>
   ```

   `--after-output` heads the capture with step 2's verdict (the triage line,
   or the rebase outcome and `verify_head`), never a `read_result.py` turn
   first; a non-zero exit is still read per `rebase.md` → "Exit codes", and
   a `NOT READY` gist is a blocker whatever the exit. Omit the flag when
   step 2 left no output file (a foreground run).

   - **`ready` is the gate**: a stale base → re-run with `--rebase --verify`,
     read by `rebase.outcome` (step 2's exits); a disjoint drift needs none. The
     tool owns every path list; an unlisted generated family joins
     `DIFF_EXCLUDES` in this PR, the material naming its paths until then.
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

   Compose every brief in one call, a `--lens` per lens (`--grep-tool`
   with Grep); it writes `brief-<lens>.md` for each:

   ```sh
   python3 .claude/tools/lens_preamble.py --out-dir <scratch> \
     --lens <lens-a> --lens <lens-b> --facts-file <scratch>/facts.md
   ```

   `facts.md` is the highest-leverage input: what this run verified, one claim a
   line, negatives included. A formula states width, rounding and
   saturate-or-wrap; quote expressions whole; hoist both ends of a wire format;
   a cross-lens risk once; a guard-fires claim needs a run. Each
   `rendered_regions` entry goes in as a fact that the hunk is a shared copy of
   its `source`: a fix lands there, then `make render-skills`. Each `integrity`
   hit (past 20 listed, name the count) goes in the facts; `integrity.asks` go
   to the operator verbatim, one `AskUserQuestion` each (your read never
   filters). A recurring integrity flag is fixed by restructuring the code
   first: no accepted-shapes list, no ignore registry. A `deleted_with_subject`
   entry may quote its directing issue line in `justifications`
   (`review_summary.py --issue-body --verdict`).

   Material is **one file every lens shares**
   (`<scratch>/lens-material.md`, shaped by the lenses' "What you are
   handed"), never a per-lens copy; each lens's scope is one line in its
   prompt. What the main loop read goes in as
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
   any that could not run. Run each lens's "checks to run" and read
   each capped lens's "left unread" regions (one sliced read each,
   never a re-review) before step 7.

   The spawn gate is one call, alone, just before spawning:

   ```sh
   python3 .claude/tools/review_diff.py --base <base> \
     --out <scratch>/review-diff.txt --spawn-check \
     --brief <scratch>/brief-<lens>.md --facts <scratch>/facts.md
   ```

   Pass every brief (`--brief` repeats); on a refusal, re-emit and
   re-check. Commit, push, spawn the lenses in parallel in one message,
   each prompt three lines:

   ```txt
   Read <scratch>/brief-<name>.md first — it is your brief.
   Then read <scratch>/lens-material.md and the diff <diff path>.
   Then: <scope line, and at most three sub-questions>
   ```

   In flight, re-read no git, CI or agent state (`ListAgents` for a peer
   excepted); do genuinely independent work, or say once you are waiting and
   stop calling tools. Auto-skip a lens at zero findings over ten-plus
   dispatches, named; insurance lenses are exempt, the cross-check never gated.
   A resume is a report-now order; repeated 529s back off once and probe with
   one lens, then relaunch or park, never inline or looped. A trim proposal here
   argues against the Exemplars entry in `history.md`. Two-plus lenses reporting
   → `review_summary.py --dedup <result> …`: each persisted report's path, and
   the inline reports' `findings <lens>` blocks pasted verbatim into one file,
   never a `read_result.py` turn first.

1. **Adversarial cross-check**, every tier. Re-check freshness
   first; `--base` is bare, `--gate-only`, every freshness probe's form,
   writes no diff, and `--rebase` makes a stale verdict's triaged rebase
   and re-check the same call, never a `rebase_overlap.py` turn after it:

   ```sh
   python3 .claude/tools/review_diff.py --base <base> --gate-only --rebase \
     --verify
   ```

   A rebase that changes the diff re-runs the affected lenses, then a
   full capture. Spawn `--lens cross-check` on the full diff, the
   deduplicated findings, the hoisted results and, when fixes span
   artifact types, the fix commits (order, cap: its brief). Keep the
   checks-to-run list from any trim. A material disagreement re-spawns
   the topic agent to defend or retract, two rounds at most. Write
   the catalogue to `<scratch>/review-findings.md` (file, line,
   severity, claim); re-read it, never re-derive.

1. **Fix blocking issues** that are mechanical, staged by path and committed
   (`commit_push.py --fresh --recapture`: the push, the freshness and the
   re-captured diff in one call; `STALE` there → step 6's re-rebase); a
   background run's output goes to `review_diff.py --after-output <file>`, never
   a `read_result.py` turn before the re-diff; a design decision stays a
   warning.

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

   Record each family's `status` (`failed` blocks; `unverifiable` is
   never green); re-run it after a fix touching an input, and a seeming
   hang is the cargo lock (`⏳`): wait. Anything but all `fresh` /
   `skipped`, or a rebase-forced re-run: read
   [`step-branches.md`](step-branches.md) → "Step 9".

1. **Land every named gate as a file.** A named gate with no committed
   artifact is blocking: a spec's re-runnable acceptance check lands as
   a file (a `psql -v` query, a tested tool).

1. **Run the test suite (mirror CI)** after its own awaited
   `review_diff.py --base <base> --gate-only`, before any push or suite; step
   4's green `--gate-out` run is that check when its gate line's `head=` is HEAD
   (the JSON at the path). `targets` is `null` while a rebase is due: re-check
   with `--rebase --verify`. Otherwise run each `run: true` entry through
   `run_quiet.py` (`make test` is step 17's `verify_head.py --full`) and record
   each skip's `reason`; never re-derive the list (rules: the tool's docstring).
   `merge_group` runs everything.

   - Outside the list: run a check reachable from a changed path its
     trigger misses; a `.github/`-only diff green on head takes CI as
     the mirror.

   - `file:line` citations are a final pass
     (`docs-and-style.md` → "`file:line`").

   - Mutation-verify every test added as a fix, batching independent
     mutations into one build. One cargo target per worktree at a time,
     suites only once fixes land. An absent toolchain is unverified, never
     green; a failing test is fixed when mechanical, else blocking. The
     procedures, and the E0463 doctest-race retry:
     [`step-branches.md`](step-branches.md) → "Step 11".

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
   "Commits and PRs"), title and body written to `<scratch>/body.md` — the
   guard never sees MCP writes. Step 17's gate takes it as `--body-file`: the
   `no_ai_attribution.py --scan`, then `rehearse_revert_check.py`, then the
   PR body write, each refusing (exit 2) before the next and before the
   signing. `body scan exit 1` → strip, re-run `/pr-title-description`, re-run
   the gate; a rehearsal `absent` is a finding, `skipped` needs the body to
   say it merges under the skip, `hold` is unanswered, never clean.

1. **Verify the title passes `Semantic PR`**: a Conventional-Commits
   type, an `^ENG-[0-9]+$` scope, an `^[A-Z]` subject; a lone commit's
   message must match it. A failing title re-runs
   `/pr-title-description`; a failing lone commit is squashed or
   reworded.

1. **The PR must still merge cleanly**: step 17's gate reads it
   (`--mergeable-out`, the `wait_for_checks.py --mergeable` verdict) before
   anything moves, so no call sits between the body write and the gate.
   Step 20 repeats it.

1. **Gate.** Enter only on zero blockers; artifacts fresh, committed, skipped or
   honestly `unverifiable`; each step-11 target and the `sdk/ts` suite passing
   or honestly unverified; the title valid; every disposition committed. One
   backgrounded call takes the `--gate-only` capture (its line opens with the
   reviewed fingerprint, step 20's) and the mergeability read, then signs,
   triggers, races `verify_head.py --full` against the remote run, marks ready
   on its green and waits (the order: `docs/ci/local-versus-ci.md` → "The merge
   gate's race"); never a standalone `--full` run or capture before it. Say once
   CI is in flight:

   ```sh
   python3 .claude/tools/ci_runs.py gate --pr <number> --base <base> --ready \
     --body-file <scratch>/body.md \
     --mergeable-out <scratch>/mergeable.json \
     --snapshot <scratch>/pre-wait.diff --verdict-out <scratch>/ci.json
   ```

   A wind-down terminal session adds `--terminal` (step 20's freshness
   bullet).

   The line carries the verdict's fields and, on green, step 20's `fresh:`; no
   `read_result.py` or re-diff follows (the gate leaves its line beside
   `ci.json`, which step 19's summary heads itself with; the completion notice's
   exit code is all the branch needs). Print `review_summary.py --schema` in the
   turn that backgrounds the gate, since it needs nothing from the run, so the
   summary's facts write follows the notice directly. Exit 0: the summary.
   1: step 18 from the line (`ci.json` for links; `no verdict written` → its
   wait). 2: a refusal, blocking (`capture not ready` or `mergeable … blocking`
   → step 2's rebase, re-run from there; `local HEAD … is not the PR head` →
   push (or pull) per step 12, re-run; `unverified` → re-run). 3 (`LOCKED`):
   trigger held; summary, then step 20's ask. 4: race not `GREEN`: fix or
   re-trigger. The gate writes In Review at the local green (`CLAUDE.md` → "The
   Linear state tracks the session, not the PR"); a red, a refusal or a `LOCKED`
   hold leaves it In Progress and the PR a draft.

1. **Wait for GitHub CI to pass**; a later commit goes back through
   step 17. The standalone re-wait
   snapshots uncommitted work first (recovery: one `git apply` of
   `snapshot.path` on `snapshot.merge_base`; a `snapshot.error` is
   said):

   ```sh
   python3 .claude/tools/wait_for_checks.py --pr <number> \
     --snapshot <scratch>/pre-wait.diff --base <base> \
     --verdict-out <scratch>/ci.json --then-mergeable
   ```

   On green, `--then-mergeable` carries the `mergeability` verdict (exit 1 on a
   green `hint` means read that block: conflicting, unknown or a failed probe)
   for the handoff's re-read.

   Never poll, in any wait here: no `sleep` loop, no `jq`, no bare
   `--watch`. Say once, then silent; an interrupted wait reads
   `--no-watch`, then resumes plain. Act on `hint`: `green` →
   summary; `blocking`: `conflicting` → step 2's rebase from
   `base_gained`, `fail` below, a `none` over a failed Actions suite
   → its `do`; `unverified` is never a pass (a `none` with no Actions
   suite is an undelivered event: close and reopen the PR, re-run);
   `retry` re-runs plain.

   A check outside the ruleset never gates (name it in the summary); an
   `unregistered_required` context's `timeout` is never a pass. On `fail`,
   each `failing` entry is blocking: re-draft, leave the issue where it is,
   report, never call the run finished; reading the failure or the timeout:
   [`step-branches.md`](step-branches.md) → "Step 18".

1. **Print the review summary**, before the merge-queue prompt: write
   the session-only facts (`review_summary.py --schema`), then render;
   CI and merge lines come from the verdict files:

   ```sh
   python3 .claude/tools/review_summary.py \
     --facts <scratch>/summary-facts.json \
     --ci <scratch>/ci.json --mergeable <scratch>/mergeable.json
   ```

   The facts: each requirement's grade; tier run and proposed; lenses
   run, each skip with its reason (never a silent yield skip); the
   cross-check; overlap decisions; lint, artifacts and each target as
   pass / fail / unverified, a by-rule skip as `skipped: <reason>`
   (never run for a value; `tests` never `{}`); freshness verdicts;
   findings found / fixed / open, fix cycles, each warning at
   `file:line`; and the findings paragraph. `Converged: NO` (exit 1)
   stops before step 20; a non-required red is a note on a `yes`, never
   a `NO` to override by hand.

1. **Offer to add the PR to the merge
   queue** — only on the all-checks-green path (or step 17's `LOCKED`
   hold), summary printed. An in-band Todo task (the bootstrap read
   `[Todo]`; exceptions: `docs/conventions/commits-and-prs.md` → "The
   PR workflow and skill handoffs") enqueues unasked: run every
   check below, say one line naming both identifiers, take On
   approve. Otherwise one `AskUserQuestion` authorizes the enqueue;
   never without one, never plain text.

   - **Re-read mergeability**: the wait's `mergeability` block on an unasked
     in-band handoff with HEAD unmoved since it; after an ask, or a base move
     during the wait, re-read:
     `wait_for_checks.py --mergeable <number>`: `blocking` → neither; resolve by
     step 2 and re-run from there. Only `green` proceeds.
   - **Re-grade step 3**: a part neither filed nor dropped blocks.
   - **Re-read each overlap PR step 5 named**
     (`gh api graphql -F n=<N> -F query=@.claude/tools/queue_state.graphql`):
     `MERGED` → step 2's re-rebase; a `mergeQueueEntry` → park, or
     enqueue saying a dequeue is likely.
   - **A new migration checks number collisions**
     (`migration_collisions.py --others-from-gh`): `collision` and
     `hold` stop; confirm a probable self-match. The number the shared
     dev DB applied keeps it; a wrong renumber wedges that database.
   - **Freshness is the gate line's `fresh:`**, never a re-diff. A wind-down
     terminal session runs the gate with `--terminal`: a stale base that
     interacts but leaves the PR conflict-free reads `terminal: enqueue`
     (once the mergeability re-read above is green), and the merge queue is
     the check (`fleet-winddown.md` → "Linear-path
     rule"). A live session keeps the stricter reading.
   - **A rebase-only re-run may enqueue unverified** when `--verify`
     printed `verify-head: skipped` (it checks the verdict and the
     unchanged diff itself): step 17, enqueue, saying so.
   - **`rerun.skill_size`** → `lint_paths.py --changed -- skill-size`
     on the rebased tree first.

   A green PR held behind another is parked, not watched
   (`queue-verdicts.md` → "Parking a held PR"). A wind-down finishes only a
   path needing no local work (`fleet-winddown.md` → "Linear-path rule"); a
   finish-on-green verdict during the CI wait waits once (`--timeout 1800`),
   then gates or parks (`fleet-winddown.md` → "The stand-down").

   Nothing is enqueued unsigned: after a `LOCKED` hold the ask is
   "unlock 1Password and I sign, trigger CI, wait for it and enqueue",
   its yes re-running step 17's `gate` first (a re-sign keeps the
   fingerprint).

   The issue is already In Review (step 17's gate, its `terminal:`
   segment) unless the hold was `LOCKED`: the unlock re-run writes it.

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

     Once it reaches the watch, its result is step 22's verdict, read
     there without a second command; a `mode: enqueue` verdict never
     reached it (`queue-verdicts.md` → "Enqueue verdicts that never
     reached the watch"). A
     denial takes the top's rule (both identifiers in the ask, after an
     asked handoff too; no MCP merge).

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
   commands, take `queue-verdicts.md` → "The cron fallback". Your own `MERGED`
   read beats any older verdict; never re-read the merge ref.

   - **`merged`** → the issue stays In Review; enter `/post-merge`
     unasked with the merged line.
   - **Any other verdict** (`closed`, `not_queued`,
     `auto_merge_waiting`, `queued_no_group`, `conflicting`,
     `dequeued`, `timeout`, `probe_failed`, `stopped`) → read
     [`queue-verdicts.md`](queue-verdicts.md) and act on its branch
     (the re-enqueue decision is yours); never report "queued and
     fine".
