<!-- cspell:word DOCKERHUB -->

# GitHub Actions: secrets, variables, and required checks

This file is deliberately **inventory-shaped**: the *next* secret or
required check gets added against a stated rule instead of extending
per-PR folklore.

## Repository secrets

Three are configured, and the whole set is worth naming because a
secret is invisible from the checkout:

| Secret                | Consumed by          | For                |
| --------------------- | -------------------- | ------------------ |
| `DOCKERHUB_USERNAME`  | `explorer-image.yml` | Docker Hub login   |
| `DOCKERHUB_TOKEN`     | `explorer-image.yml` | Docker Hub login   |
| `PLATFORM_FEE_WALLET` | `frontend.yml`       | the fee-vault gate |

Values never appear here. `secrets.GITHUB_TOKEN` (`semantic-pr.yml`) is
**not** one of these: Actions provides it per run, so it needs no
configuration.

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
`Tests (asm parity)`, `Tests (Postgres)`, `SDK`, `Frontend`.

`Lint (clippy)` and `Lint (rustdoc)` are the two legs of `lint.yml`'s
`lint-rust` matrix job, split out of `Lint` so the cargo-backed hooks
run beside the rest instead of after them. `Lint (tools-tests)` is its
`lint-tools` job, `make tools-tests` split out of `Lint` for the same
reason.

Note these are **job** names, not step names. A workflow can therefore
add or remove a *step* inside a required job with no ruleset change at
all, and adding a whole new **job** leaves the required set untouched
unless someone also adds its context **to the ruleset** (and mirrors it
here).

Keep the direction of authority straight: the **ruleset** is the gate and the
list above is a mirror of it. Editing the list changes no gating, and leaving
the list alone does not keep a job non-required.

**A trigger-level skip leaves a required check pending; a job-level skip
satisfies it.** A workflow that never starts (an event its `on:` block
does not name, a `paths` filter that excludes the change, a skip string
or `skip-checks: true` trailer on the head commit) reports nothing, so
its required contexts stay pending and the ruleset blocks the PR. A job
skipped by its own `if:` reports **success**, which passes a required
check. So a CI gate is **never** a job condition: a job-level `if:` on
a label, a trailer or a draft flag would let a PR go green with no run
at all. Gate the run at the trigger (`docs/ci.md` → "8. Local-first
remote runs"). Scope a job's work with **step** conditions inside a job
that still runs, which is the same green on purpose: `semantic-pr.yml`'s
merge-group skip, `test.yml`'s `code` filter, and the reach action's
change gates (`docs/ci.md` → "9. Step-level change gates").

**A concurrency key never spans a merge-group or main run.** A
`concurrency:` group that cancels on `pull_request` keys on the workflow
name plus the PR number, and sets `cancel-in-progress` true only for a
`pull_request` event, since two queue entries cancelling each other
would dequeue both. Every other event gets a group of its own (the run
id), not the ref: a group holds one running and one pending run, and a
third arrival evicts the pending one even with cancellation off, so a
ref key would let consecutive `push: main` runs (one shared ref) evict
a queued main run. `.claude/tools/tests/test_ci_concurrency.py` renders
every block for a `pull_request`, a `merge_group` and a `push` event
and holds this. `explorer-image.yml` is the deliberate exception: its
ref-keyed group lets a newer image publish supersede a pending one.

**`Token icon upstream audit` is deliberately absent** from the list
above. It checks the committed token icons against their issuer URLs,
advisory by three independent layers: it is not in the required set,
it does not trigger on `merge_group`, and its **audit path exits 0
whatever it finds** (only its `--write` mode, never run in CI, can
fail). Keep it out of the **ruleset**, which would recreate the
merge-queue exposure it was built to remove.

**`Explorer image` is non-required by construction.** It runs on
`pull_request` behind a trigger-level `paths` filter, so most PRs never
emit the context at all; made required, it would leave those PRs
pending forever and hang the queue (the hazard the `changes` job in
`test.yml` is designed around). Keep it out of the ruleset too.

**`Git sync branch move` is hand-run, never a check.**
`gitsync-branch-move.yml` triggers only on `workflow_dispatch`, moving a
branch CloudFormation Git sync watches to a named commit. It never runs
on a PR or in the queue, so it has no concurrency block
(`test_ci_concurrency.py` requires one only of a `pull_request`
workflow). Keep it out of the ruleset: a required context that only a
hand dispatch emits would leave every PR pending.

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
`main`. The second is `contents: write` on the hand-run
`Git sync branch move` job, which pushes the one branch it moves. A new
job adds its own block at the narrowest grant it uses.

## Forks get no secrets — so a secret-dependent required check is fork-hostile

A `pull_request` run from a fork receives **no secrets**, a GitHub
property, not a setting: any required check with a secret dependency
**cannot pass on a fork PR**, and the contributor cannot fix it.

`Frontend` is the first required check to acquire such a dependency, via
the fee-vault step, which a fork PR hits only when it reaches the
frontend (`docs/ci.md` → "9. Step-level change gates"). The failure is
**safe** — no secret, so nothing leaks, and the step fails closed — but
unfixable from the fork side, and its message will not say why.

**Dormant while the repo has no external contributors**, so recorded
rather than fixed. At the first fork PR, prefer splitting the fee-vault
gate into its own non-required check over guarding the step on
`github.event.pull_request.head.repo.fork` (which weakens the gate
exactly where review is least trusted).
