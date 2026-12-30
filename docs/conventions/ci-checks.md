# CI checks: the inventory and the rule for a non-required check

This file records the CI check hygiene design. The ruleset is the gate and
`github-actions.md` → "Required status checks" its mirror; this file says
what each check is for and how a new one is judged.

## The inventory

Twenty checks. Each line is the check, its verdict and one reason.

Required, all kept as they are (13):

- `Semantic PR`: kept; it guards the PR title's form.
- `Lint`: kept; it runs the hooks.
- `Lint (clippy)`, `Lint (rustdoc)`: kept; the two cargo-backed hooks.
- `Lint (tools-tests)`: kept; it runs the tool tests.
- `Detect changes`, `Tests`, `Tests (no teardown)`, `Tests (asm parity)`,
  `Tests (Postgres)`: kept; their shape belongs to the CI critical path
  design.
- `SDK`: kept; it builds and tests the SDKs.
- `Dropset node version`: kept; it guards the node's version.
- `Frontend`: kept, with its two network steps (the wallet-icon URLs and the
  fee-vault check) known and accepted.

Not required, all kept not required (7):

- `Admin localnet tests`: starts only for PRs that touch its paths (the admin
  tool, the program, the SDK and `util` crates and their toolchain); it runs
  the admin tests on a local validator at CI's Agave pin.
- `Token icon upstream audit`: advisory by three layers (not in the ruleset,
  no `merge_group` trigger, and its audit path exits 0).
- `Explorer image`: starts only for PRs that touch it; the explorer is used
  locally, so it stays.
- `Node image`: runs on a push to main that touches its paths or by hand,
  never on a PR.
- `Program build image`: starts only for PRs that touch the build image's
  inputs, building without credentials; it pushes only from main.
- `Program artifact image`: runs only by hand, never on a PR.
- `Node staging`: runs on `pull_request` for a PR carrying the `staging`
  label (or the event that removed it) and on a hand `workflow_dispatch`
  (`docs/ci/node-and-releases.md` section 12). A PR head carrying the
  `skip-checks: true` trailer, or a conflicted PR, starts no staging run.

## The rule for a non-required check

A workflow that starts on a PR and is not required is green by construction
(its report path exits 0 and findings are annotations, as the token icon
audit does) or it starts only for the PRs it concerns. The reason: a red
that gates nothing teaches everyone to ignore red. The rule is prose and
nothing enforces it; the inventory is where a new workflow is judged against
it.

## Two recorded decisions

- **No advisory audit runs in CI**, blocking or advisory. The daily startup
  report is the surfacing. Accepted gap: a day with no startup pass surfaces
  nothing. Rejected: a blocking job (a third party's advisory would stop
  every merge); an advisory-only PR job (a non-required check that goes
  red); a scheduled audit workflow (it duplicates the startup pass, and its
  red lands where nobody looks).
- **The fee-vault check stays fail-closed.** The `Frontend` job's
  "Platform-fee vaults exist" step fails on an inconclusive RPC read (exit
  2), and its two dropped hardenings stay dropped. The first merge-queue
  dequeue whose fee-vault step exits 2 reopens this. Rejected:
  inconclusive-as-green (the false green the gate closes); moving the check
  out of the queue (a vault missing after a merge is the case it exists
  for).

## What each place proves about Postgres

Where a node test goes is decided by what each place can prove:

- **CI** proves, on the one shared instance (`Tests (Postgres)`), that the
  node's migrations apply and that its queries and types match the schema they
  produce.
- **Staging** verifies data volume, timing, retention jobs and AWS behavior.
- **Test time** is watched through the daily digest and trimmed as a lever.

A Postgres test is kept light: it verifies input and output only, that what is
written through the sink is read back with every column and its types intact.
It is simple IO, not end-to-end testing, and no logic runs in the Postgres
job. Any logic over stored data is tested outside the database, in a unit test
on the same values.

## A `startup_failure` reason is on the run's web page

The CLI and the API return only "likely failed because of a workflow file
issue"; the reason is read from the run's web page. The case that taught
it: `Node staging` failed at start-up on every run from 2026-12-09 because
GitHub restricts `pull_request_target` on public repositories by default,
and the workflow linter passed the file.

## The order of a required-context change

- **A new context**: the job lands and reports on main first, then the
  ruleset requires it, then the mirror is edited.
- **A rename**: the new name is added to the ruleset only after it reports,
  and the old name is removed from the ruleset before the job that emits it
  is deleted, never after.
- **The failure it guards**: a ruleset that names a context no run emits
  hangs every open PR and the merge queue.

The ruleset edit is always the operator's. The rest, including that a
trigger-level skip leaves a required check pending, is in `github-actions.md`
→ "Required status checks".
