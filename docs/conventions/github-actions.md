# GitHub Actions: secrets, variables, and required checks

This file is deliberately **inventory-shaped**: the *next* secret or
required check gets added against a stated rule instead of extending
per-PR folklore.

## Repository secrets

Three are consumed, and the set is worth naming because a secret is
invisible from the checkout:

| Secret                 | Consumed by      | For                 |
| ---------------------- | ---------------- | ------------------- |
| `DOCKERHUB_TOKEN`      | the image builds | Docker Hub login    |
| `NODE_RELEASE_APP_KEY` | `node-image.yml` | the release-tag App |
| `PLATFORM_FEE_WALLET`  | `frontend.yml`   | the fee-vault gate  |

The image builds are `explorer-image.yml`, `program-image.yml` and
`node-image-build.yml` (token from `node-image.yml` and
`node-staging.yml`); the login username is the variable
`DOCKERHUB_USERNAME`. The App key is a secret of the `node-release-tag`
environment (set main-only), read by `tag`'s mint step; its client ID
is the variable `NODE_RELEASE_APP_CLIENT_ID`. Values never appear here.
`secrets.GITHUB_TOKEN` (in `semantic-pr.yml`) is **not** one of these:
Actions provides it per run, with no configuration.

The fee wallet is a secret **by operator direction** — the address stays
out of version control.

## Secret vs variable vs committed constant

The rule:

- **A secret** when the value must be **masked in logs**. This is the
  operative test, and it is about log exposure rather than
  confidentiality: the fee-vault step's script *echoes* the address, and
  **Actions masks only secrets**, so a repository *variable* would
  print it in plain text. A value that is merely non-public but never
  echoed does not need this.
- **A repository variable** for non-sensitive configuration that
  differs by environment and is never echoed.
- **A committed constant** for anything the repo can legitimately
  publish — the default, since it is reviewable in a diff and needs no
  out-of-band setup for a fresh clone or a fork.

Scope a secret to the **step** that needs it, not the job or the
workflow — the fee-vault step does exactly this, and it keeps the
credential out of every build step that has no business seeing it.

## Required status checks

These contexts gate `main`, via a repository **ruleset** (not classic
branch protection — the branch-protection REST endpoint returns 404, so
read them with `gh api repos/{owner}/{repo}/rulesets/{id}`):

`Semantic PR`, `Lint`, `Lint (clippy)`, `Lint (rustdoc)`,
`Lint (tools-tests)`, `Detect changes`, `Tests`, `Tests (no teardown)`,
`Tests (asm parity)`, `Tests (Postgres)`, `SDK`, `Frontend`,
`Dropset node version`.

`Lint (clippy)` and `Lint (rustdoc)` are the two legs of `lint.yml`'s
`lint-rust` matrix job, split out of `Lint` so the cargo-backed hooks
run beside the rest instead of after them. `Lint (tools-tests)` is its
`lint-tools` job, `make tools-tests` split out of `Lint` for the same
reason. Its suite runs as parallel shards inside that one job
(`TOOLS_JOBS` in `.claude/make/agent.mk`), not as a matrix, whose legs
would each report a check of their own name.

These are **job** names, not step names: a step added to or removed from
a required job needs no ruleset change, and a new **job** stays
non-required until its context is added **to the ruleset** (and
mirrored here). The **ruleset** is the gate and the list only its
mirror: editing the list changes no gating.

**A trigger-level skip leaves a required check pending; a job-level skip
satisfies it.** A workflow that never starts (an event its `on:` block
does not name, a `paths` filter that excludes the change, a skip string
or `skip-checks: true` trailer on the head commit) reports nothing, so
its required contexts stay pending and the ruleset blocks the PR. A job
skipped by its own `if:` reports **success**, which passes a required
check. So a CI gate is **never** a job condition: a job-level `if:` on
a label, a trailer or a draft flag would let a PR go green with no run
at all. Gate the run at the trigger (`docs/ci/remote-runs-and-gates.md` → "8.
Local-first remote runs"). Scope a job's work with **step** conditions inside a
job that still runs, which is the same green on purpose: `semantic-pr.yml`'s
merge-group skip, `test.yml`'s `code` filter, and the reach action's change
gates (`docs/ci/remote-runs-and-gates.md` → "9. Step-level change gates").

**A concurrency key never spans a merge-group or main run.** A `concurrency:`
group that cancels on `pull_request` keys on the workflow name plus the PR
number, and sets `cancel-in-progress` true only for a `pull_request` event,
since two queue entries cancelling each other would dequeue both. Every other
event gets a group of its own (the run id), not the ref: a group holds one
running and one pending run, so a third arrival evicts the pending one even with
cancellation off. `.claude/tools/tests/test_ci_concurrency.py` holds this for a
`pull_request`, a `merge_group` and a `push` event. The deliberate exceptions:
`explorer-image.yml`'s ref-keyed group lets a newer publish supersede a pending
one, and `node-image-build.yml`'s tag-keyed job group serializes one tag's push.

**`Token icon upstream audit` is deliberately absent** from the list
above. It checks the committed token icons against their issuer URLs,
advisory by three independent layers: it is not in the required set,
it does not trigger on `merge_group`, and its **audit path exits 0
whatever it finds** (only its `--write` mode, never run in CI, can
fail). Keep it out of the **ruleset**, which would recreate the
merge-queue exposure it was built to remove.

**`Explorer image`, `Admin localnet tests` and `Node image` are
non-required by construction.** The first two run on `pull_request`
behind a `paths` filter, the third only on a push to main or by hand, so
most PRs, or every PR, never emit the context; made required, any of
them would hang the queue (the hazard `test.yml`'s `changes` job is
designed around). Keep all three out of the
ruleset.

**`Node image`'s `prod` move is never a check.** Its `point` job waits
for approval in the `node-prod` environment, then moves `prod` (refusing
`main` and any other branch). It never runs on a PR or in the queue, so
it has no concurrency block (`test_ci_concurrency.py` requires one only
of a `pull_request` workflow; `docs/ci/node-and-releases.md`, "11. The node
image").

## Token permissions

Every job names a `permissions:` block (`semantic-pr.yml` at workflow
level), so no job inherits the repository's default `GITHUB_TOKEN`
grant (which a session token cannot read:
`actions/permissions/workflow` returns 403). The grants are
`contents: read` and `pull-requests: read` (`Semantic PR`, and every
job that runs a change filter to list a PR's files), with **two non-read
grants**. The first is
`actions: write` on the three toolchain jobs (`Tests`,
`Tests (no teardown)`, `Tests (asm parity)`). It lets the
`install-toolchain` action delete a cache entry that restored
incomplete, so the run that reinstalls republishes a good entry rather
than leaving a poisoned one; the probe spends it only on a push to
`main`. The second is `contents: write` on `Node image`'s `point`
job, which pushes the one branch it moves. A new
job adds its own block at the narrowest grant it uses.

## Forks get no secrets — so a secret-dependent required check is fork-hostile

A `pull_request` run from a fork receives **no secrets**, a GitHub
property, not a setting: any required check with a secret dependency
**cannot pass on a fork PR**, and the contributor cannot fix it.

`Frontend` is the first required check to acquire such a dependency, via
the fee-vault step, which a fork PR hits only when it reaches the
frontend (`docs/ci/remote-runs-and-gates.md` → "9. Step-level change gates").
The failure is **safe** — no secret, so nothing leaks, and the step fails closed
— but unfixable from the fork side, and its message will not say why.

**Dormant while the repo has no external contributors**, so recorded
rather than fixed. At the first fork PR, prefer splitting the fee-vault
gate into its own non-required check over guarding the step on
`github.event.pull_request.head.repo.fork` (which weakens the gate
exactly where review is least trusted).

A `pull_request_target` run, unlike `pull_request`, does receive secrets
and a write token, so the trigger's limits on a public repository
belong in the CI doc beside its one user: `docs/ci/node-and-releases.md` → "12.
Node staging" describes that workflow.

## Reading a slow day

Detail: `docs/ci/toolchain-and-caches.md` → "3. What the caches are expected to
do".

- **The program cache key** is owned by one script,
  `.github/scripts/program_cache_key.py`. It hashes the program and
  math-core sources and manifests, the workspace manifest, the anchor
  config, the toolchain file, the build wrapper, the program makefile, the
  program's dependency closure from the lockfile, and the Solana, anchor,
  SBF builder and platform-tools versions. **Not** the rest of the root
  Makefile (the Tests entry hashes only its `idl` rule, since that entry
  also holds the IDL), the tests or the whole lockfile.
- **Only main's save reaches the merge queue.** An entry is readable from the
  ref that saved it and from main, so a key move costs every queued entry a
  build until main's own run has saved.
- **The slow-runner signature** is every step slower than its sibling
  jobs', toolchain setup included. Nothing in the workflow causes it. By the
  operator's decision of 2026-12-15 there are no larger runners and no job
  timeout (a timeout fails a required check and removes the PR from the
  queue).
- **Decided, not to be re-proposed without new evidence:** no cache warming
  at worktree creation (a PR-saved entry is unreadable in the queue, and it
  costs a full run per PR); no scheduled warm on main (the key moves by
  merge, not by time); no container for the test jobs' program build (a hit
  already restores the built program); no job of its own for the program
  build or the IDL check.
- **The reads:** `make ci-metrics` with `--program-cache` gives the hit and
  miss split per test job, and with `--miss-classes` each landed miss's merge
  class (`docs/ci/toolchain-and-caches.md` → "4. Re-measuring the merge queue").
