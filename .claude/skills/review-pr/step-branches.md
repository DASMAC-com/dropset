# `review-pr`: the cold branches of steps 9, 11 and 18

Read from step 9 when `regen_artifacts.py` reports anything but `fresh` or
`skipped`, or on a rebase-forced re-run; from step 11 before a mutation
verify, on a doctest-race failure, or on a missing toolchain or a failing
test; from step 18 when the CI wait reads `fail` or `timeout`, or names a
check outside the ruleset.

## Step 9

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

## Step 11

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

## Step 18

A `nonrequired_failing` or `nonrequired_pending` check (outside the ruleset)
never gates: name it in the summary. An `unregistered_required` context
never got a run on the head: it reads pending, then `timeout`, never a pass.
On `fail`, each `failing` entry is blocking; run each
`failed_steps[].next_command` (open an `external` link), never `gh api` a
log. When that leaves the cause unread (a failure above the tail, a step that
printed nothing), take
`python3 .claude/tools/ci_runs.py job <run-id> --job <name>`: the job's step
timings, the failing step's failure lines and its tail, in one read.
`fetch_failed` is not "nothing found"; a `lint_hook` reproduces via
`lint_paths.py`; file list:
`gh pr view <number> --json files --jq '.files[].path'`. Re-draft
(`mcp__github__update_pull_request`, `draft: true`), leave the issue where it
is, report, never call the run finished.
