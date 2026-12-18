# CI build hygiene

How the Rust toolchain is pinned, how it gets bumped, and what the build
caches are expected to do. The companion to `rust-toolchain.toml` and the
three Rust-touching workflows (`lint.yml`, `sdk.yml`, `test.yml`).

## 1. The toolchain is pinned, in exactly one place

`rust-toolchain.toml` at the repo root is the single authority for the
compiler version. No workflow names a version, and each Dockerfile that
builds Rust takes `FROM rust:1-bookworm` — a major-version base image whose
rustup then resolves this file, so the exact compiler still comes from here.
(The node image pins that same tag by digest.)

**Where** an image resolves it is load-bearing, not incidental. The base
image's compiler need not match the pin — the localnet images' tag floats, and
the node image's digest is fixed but no closer — so rustup has to download the
pinned toolchain — five components, and roughly five minutes of them when
measured on an Apple-silicon laptop — and the layer that download lands in
decides how often it is paid. Each Rust image
therefore copies `rust-toolchain.toml` **alone** into its `chef` stage and runs
`rustup toolchain install` there, before any source `COPY`: the layer is then
keyed only on the pin file, so it survives every source change, and
invalidates only on a pin bump or a new base-image digest. Both later stages
descend from it, so `cargo chef cook` and `cargo build` share one compiler.
Before this, the cook stage held only `recipe.json` — no pin file — so it built
on the image's own compiler while the build stage used the pinned one, and much
of the cooked dependency set was invalid at build time: measured at 144 crates
recompiled against 71 afterwards. On this workspace that costs well under a
second, so treat it as a correctness tidy-up rather than a saving; the download
above is where the time went.

`.claude/tools/dockerfile_stages.py` asserts that structure (the
`dockerfile-stages` pre-commit hook, or `make dockerfile-stages ARGS=--show`
to see the graph). It fails:

- a Rust stage that does not inherit the pin layer;
- a pin layer sitting behind a copy from the build context — in that stage or
  in any ancestor, and the test is where the content comes *from*, not how
  broad the source looks;
- a cargo call ahead of the resolve, whether in an earlier instruction or
  earlier in the same `RUN`;
- a resolve that runs somewhere the pin file did not land (rustup searches the
  working directory and its parents, so at-or-below is fine and a parent is
  not);
- any stage naming a second compiler version instead of inheriting one — an
  `x.y` base tag, a version or channel handed to rustup, `cargo +tok`, or
  `ENV RUSTUP_TOOLCHAIN`;
- and a file that builds `FROM` a Rust image in which no stage runs cargo,
  which means the guard checked nothing there.

Before it existed, the pin file reached the images only via `COPY . .`, so
every rebuild-after-commit re-paid the download **twice** — the planner and the
builder are sibling stages, so neither could reuse the other's. Those two
stages took 349.2s and 216.2s in one measured rebuild on 2026-09-15; each is a
whole-step total, roughly 10s of which is cargo and the rest the download.

CI reads it by using `actions-rust-lang/setup-rust-toolchain` with **no**
`toolchain` input, which installs whatever the file specifies. The more
common `dtolnay/rust-toolchain` cannot do this: its `toolchain` input
defaults to matching its own `@rev`, so the version would have to be
repeated at all six call sites.

Two of that action's defaults are neutralized at every call site, and both
matter:

- `cache: false` — the action bundles `Swatinem/rust-cache`. Each job
  already has an explicit rust-cache step that owns its `shared-key`;
  letting the action add a second one would fight it.
- `rustflags: ''` — the action otherwise sets `RUSTFLAGS=-D warnings` for
  the whole job. The clippy hook passes its own flags, and a stray
  `RUSTFLAGS` also perturbs the rust-cache key.

The file sets `channel` and `components`. Listing clippy and rustfmt is
belt-and-braces — rustup's default profile installs both anyway — but it
keeps the one job that runs `-D warnings` from depending on an installer
default.

It is **not** what makes the shared cache key below work. rust-cache's
documented key inputs are the rustc version, this file's hash,
`Cargo.lock` / `Cargo.toml`, and environment variables matching `CARGO`,
`CC`, `CFLAGS`, `CXX`, `CMAKE` or `RUST` — not the installed component set.
The lint job's key diverged because `lint.yml` alone defined `RUST_VERSION`,
which matched that `RUST` prefix; deleting that dead variable is what let it
share.

Targets are **not** listed. Installed targets do not enter the rust-cache key
— measured: the SDK job installs the `wasm32` target and still hashed
identically to the jobs that do not — so the target stays declared in the SDK
workflow instead of being downloaded by all six jobs.

### Why it is pinned

On 2026-08-20 clippy 1.98 shipped a new lint (`chunks_exact_to_as_chunks`).
CI resolved the floating `@stable` channel and the clippy hook runs with
`-D warnings`, so main went red with **no code change**, and the merge queue
was blocked for every open PR at once. A floating channel makes that a
recurring, unscheduled event. Pinning converts it into a reviewed diff.

## 2. The bump cadence

Bumping the compiler is a deliberate PR, never a surprise:

1. Edit `channel` in `rust-toolchain.toml`.
1. Run the full-workspace gate locally **before** pushing:
   `cargo clippy --all-targets -- -D warnings`. This is the same command
   the pre-commit clippy hook runs in the full sweep (`make lint` and CI),
   so a clean local run means the gate is clean. `make lint-abridged`
   scopes it to the changed crates (§5), so it is not this check.
1. Fix any new-lint churn in the same PR. New lints are the expected cost
   of a bump and belong with it, not spread across unrelated PRs.
1. Expect the first CI runs after the bump to be slow. The rust-cache key
   embeds a compiler-version component, so a bump invalidates every Rust
   cache at once and the next run of each job builds from scratch.

Worth knowing before you touch this file for any reason: the cache key also
embeds **the file's own hash**, so editing even a comment in
`rust-toolchain.toml` invalidates every Rust cache and costs one cold run
across all five jobs. That is not a reason to leave the comments wrong — it is
a reason not to reformat the file idly.

Do the bump on its own PR when convenient rather than under deadline: it is
the one change guaranteed to cost a full cold rebuild across every job.

## 3. What the caches are expected to do

Rust work is cached in up to four layers, each expected to hit in the jobs
that use it. `test-postgres` uses only the first, restoring the `test` job's
entry:

- **`Swatinem/rust-cache`**, scoped per `shared-key` — the registry plus
  dependency build artifacts. Workspace crates are deliberately pruned.
- **sccache**, whole-workspace — content-addressed rustc objects, wired only
  onto the nextest steps. This is what covers the workspace crates and test
  binaries that rust-cache prunes.
- **The SBF `.so` cache**, one entry per feature set (`default`,
  `no-teardown`, `parity`). Its key comes from
  `.github/scripts/program_cache_key.py`, which hashes only what can change
  the binary. The inputs are the program and math-core sources and
  manifests, the program's build script, the workspace `Cargo.toml`,
  `Anchor.toml`, `rust-toolchain.toml`, `keys/AAAA.json` (which
  `anchor keys sync` writes into `declare_id!`), the build wrapper, the
  recipes in `programs/dropset/program.mk` and the script itself. The
  `default` entry adds `programs/cpi-caller/` and the root Makefile's `idl`
  rule, because it also holds the IDL. Instead of the whole `Cargo.lock`,
  the key takes the program's dependency closure out of it. The rest of the
  root Makefile, the program's tests and the wrapper's test are left out,
  so editing them restores the entry. No recipe pins the sBPF version; the
  toolchain default picks it, and the runner OS, `SOLANA_VERSION`,
  `ANCHOR_VERSION`, `SBF_VERSION` and `PLATFORM_TOOLS_VERSION` are literal
  components of every `sbf-*` key. The tools tests fail when those versions
  drift from the Makefile's anchor pin and its SBF and Solana floors. An
  exact hit skips `cargo build-sbf` entirely. A miss saves straight after
  the build and IDL steps, so a job whose tests then fail keeps the
  artifact.
- **The IDL copy**, in the Tests job's `default` entry beside the `.so`. On a
  miss, `make idl IDL_OUT=target/deploy/dropset.idl.json` runs after the build
  and before the save. "Verify IDL is up to date" diffs that copy against the
  checked-in `sdk/idl/dropset.json`, so a hit compiles nothing for it. The IDL
  is a pure product of the key's inputs, so a restored copy cannot be stale. An
  entry saved before the copy was cached restores none, and the step then
  generates it as a miss does. A hand edit to the checked-in IDL fails the step
  either way.
- **The Solana toolchain cache**, one entry — keyed on the pinned Solana,
  anchor-cli, platform-tools and crates.io cargo-build-sbf versions.

Cache entries are readable from the ref that saved them and from the default
branch. `test.yml` runs on `push: main`, so the shared entry exists on the
default branch and merge-queue runs restore it. `lint.yml` runs on
`push: main` only to warm the pre-commit hook cache (see below), skipping the
Rust toolchain and cache, and `sdk.yml` no longer saves a Rust cache at all —
which is the second reason both read the test jobs' key instead of keeping
their own.

### Only a push to main saves

The rust-cache steps in `test.yml` and the toolchain save in
`install-toolchain` save only on a push to main. Every other run restores
those layers and never writes them. The reason is the scoping rule above. A
merge-queue run's ref (`gh-readonly-queue/main/pr-N-<sha>`) is used once, so
nothing reads what it saves again. A PR ref's entries are read only by that
same PR's re-runs. Both kinds still count against the 10 GB repo limit.

Before this rule, every off-main run saved whenever it missed. A miss is
exactly what follows main's entry being evicted, so the misses fed the
eviction. Measured on 2026-10-06 at about 01:07 UTC: 11.4 GB across 2,908
entries, the oldest surviving entry about 90 minutes old. The one queue ref
inspected (an entry for PR 452) carried roughly 2 GB of rust-cache and
toolchain copies, and its toolchain save shows its lookup had missed main.
With saves confined to main:

- the rust-cache and toolchain layers are saved only on the default branch;
- every merge-queue run, and every PR run that touches code, restores main's
  entry on the same key. A restore advances the entry's last-accessed time.
  Observed on two PR-scoped entries, whose immutable keys were touched
  again by a later run's restore. That activity keeps main's entries inside
  GitHub's 7-day idle window.

What it does not cover:

- **A week with no CI runs at all.** Main's entries still expire. The next
  queue entry pays a cold build, and the push after it republishes the
  entries. A scheduled warm-up job would close this gap and is deliberately
  not used.
- **A PR that changes the lockfile or toolchain pins.** It misses main's
  exact entry on its own re-runs until it merges. Before this rule, its first
  run seeded a PR-scoped copy for those re-runs. Queue runs that land before
  the post-merge push has saved the new key miss too.
- **sccache, the SBF caches, and other workflows' caches.** They still save
  from every ref. The SBF entries are about 135 KB each. sccache writes
  per-object entries as it compiles, so these steps cannot gate it. The
  `pnpm`, `pre-commit` and `pip` caches belong to workflows this rule does
  not touch. They can still crowd main's entries under the limit.

The `pre-commit` hook cache is lint-only, and its default-branch copy comes
from a dedicated `push: main` run of `lint.yml`. PR and queue runs still save
it on a miss, as before. That run executes only checkout, the Node and Python
setup, the pip install, the runner-image probe that qualifies the cache key,
the reach step (its filters skip off `pull_request`), the hook-cache
restore, `install-hooks` and the save; every other step carries
`if: github.event_name != 'push'`, and setup-node's pnpm cache is off
there, since nothing installs into the store. Without it the cache was cold
on every merge-queue run and on the first run of each new PR, costing the
`install-hooks` step: a median of 1.6 minutes across 86
queue Lint jobs in 2026-10-12 to 2026-10-21, about a fifth of the queue's
critical path, which Lint set on 77 of 88 entries. The warm-up costs up to
about two runner-minutes per merge, after the merge and so off the critical
path, and saves only when the key moves. A `schedule:` warm-up would also reach
the default branch, but a config change would then stay cold in the queue
until the next scheduled run, so it is not used.

### One shared key for the Rust caches

The `lint-rust` and `sdk` jobs and the three test jobs all name one cache key,
the test jobs' `rust-test` one. That input **replaces** rust-cache's
automatic job-id component, so jobs naming the same key resolve to the same
entry instead of each storing a near-identical copy. The key names no runner
image, so it is safe only while every job sharing it lands on the same image:
a reader on an older Ubuntu release than the writer's would restore
build-script and proc-macro binaries linked against a newer glibc, which fail
to load. Keep every sharer on one `runs-on` label, and know that even one
label can span two images while GitHub rolls `ubuntu-latest` forward.

Only the three test jobs **write** that entry, and only on a push to main
(see above). `lint-rust` and `sdk` set
`save-if: false` and are restore-only, which is load-bearing rather than
tidy: rust-cache skips its save whenever the restore was an exact key match,
so the first job to finish on a fresh key decides that entry's contents for
the whole lockfile-plus-toolchain generation. `sdk` is both the fastest job
and the one with the thinnest dependency set, so letting it win that race
would freeze a thin entry the program-building jobs then restore on every
later run — slowing the critical path, which is the opposite of the point.

The race is narrowed rather than removed: the three writers still contend,
but their dependency builds are near-identical, so whichever wins, the
stored entry is representative. Measured after the change, before the
`lint-rust` split: all five jobs restore one `v0-rust-rust-test-…` entry
with `full match: true`.

This was worth doing because the duplication was measured, not suspected: on
a single PR ref there were four entries with identical dependency hashes —
`rust-test` 1.19 GB, `rust-postgres` 0.81 GB, `rust-lint` 0.60 GB, `rust-sdk`
0.44 GB. Repo-wide the cache stood at ~10.8 GB against GitHub's 10 GB
per-repo limit, so entries were being evicted continuously, which is the real
explanation for the `pre-commit` cache's roughly even hit/miss split.

`test-postgres` keeps no cache of its own. It shares the `rust-test` key
(section 6, "Tests (Postgres)"), and its old `rust-postgres` entry is no
longer saved.

### The visibility guard

Every Rust test job that compiles ends with a `Cache effectiveness summary`
step writing `sccache --show-stats` into the run summary, fenced so the
column-aligned table survives Markdown rendering. All three also report their
SBF cache hit flag and key, so a wrong restore can be read from the run.
`test-postgres` runs without sccache, so it has no such step.
The step runs on failure but not on cancellation, and it is
`continue-on-error` — a visibility guard must never be the thing that reds
an otherwise-green job. The point is that a regression to cold compiles
shows up in the run that suffers it, instead of being reconstructed weeks
later from a complaint that CI feels slow.

## 4. Re-measuring the merge queue

`make ci-metrics` (`.claude/tools/ci_metrics.py`) is the way to re-measure.
It groups the last `--days` of `merge_group` runs by queue entry and reports
each entry's critical path (earliest job start to latest job completion
across every workflow), per-job duration percentiles, each job's marginal
saving, which job was slowest per entry, and the entries that were not
all-green with their failed jobs.
A job's marginal saving is the figure to cite for a skip; the slowest-job
count is not a saving (section 9, "The queue's Rust legs stay unscoped").
An entry with a run still going is in flight: it is left out of the
per-entry statistics and named on a line of its own, though its completed
jobs still count toward the per-job durations.
`--steps JOB` breaks one job down by step, `--failed-log JOB_ID` classifies
a dequeue from its log's failure-shaped lines, and `--hook-timing JOB_ID`
ranks the pre-commit hooks inside one Lint job. The first fetch of a week
takes minutes of `gh api` reads, so pass `--cache FILE` and re-run from it.
`--pr-runs` measures PR-head runner load instead (section 8).

Two reads answer why a day was slow, both from a cached payload with no
network call:

```sh
make ci-metrics ARGS='--days 14 --cache /tmp/ci.json \
  --program-cache --miss-classes'
```

`--program-cache` splits each test job (Tests, Tests (no teardown), Tests (asm
parity)) into program-cache hits and misses, a miss being a run whose build step
ran, with the job's total and its build, test and IDL step durations at median
and p90. `--miss-classes` attributes each miss on an entry that landed on main
to the class of the most recent main commit at or before it that touched a key
input: program source, makefile, lockfile only, build wrapper or tests only. The
classes the narrowed key no longer hashes (the root Makefile save its `idl`
rule, which keys the Tests entry, the tests, the lockfile outside the program's
closure) should read zero for entries after the narrowing. The Tests job's IDL
duration sums the miss-only "Generate IDL" step and the verify step. `--full`
adds each run or miss.

## 5. Local lint versus CI

What the local full suite runs is not listed here. It is the CI-mirror
manifest, `cfg/ci-mirror.json`: one row per required context, naming the
`make` targets its CI job runs (`ci`) and the targets that mirror it on a
workstation (`local`). `verify_head.py --full` runs the rows' local targets
in manifest order, so a CI job gains a local mirror by gaining a row, never
by an edit to this page or to the tool. The `ci-mirror-check` lint hook
(`.claude/tools/ci_mirror_check.py`) keeps the manifest honest. It fails
when a queue workflow (one with a `merge_group` trigger) runs a target no
row lists or a `make` argument it cannot read, when a row lists a target
its workflow no longer runs, when the ruleset mirror
(`docs/conventions/github-actions.md`) and the rows disagree on a context, when
a row names a workflow that does not gate the queue, when a row names a
target the Makefile lacks, when a row's local target carries no reach
class or an unknown one (section 7, "The merge gate's reach classes"), or
when the step-level change gates drift from their tables (section 9).

Lint has two local forms of one hook set (`cfg/pre-commit-lint.yml`), and
CI runs only the first:

- **The full sweep** is the manifest's local target for the lint contexts:
  every tracked and untracked file, with `clippy` and `rustdoc` over the
  whole workspace, the commands `lint.yml` runs under
  `pre-commit run --all-files`. Together with CI it is the source of truth.
  Locally it runs at the merge gate only, and there its `clippy`, `rustdoc` and
  frontend hooks run only when the branch reaches their class; the
  file-level hooks always run.
- **`make lint-abridged`** is the iteration form: only this branch's files
  (the merge-base diff with `origin/main`, plus untracked), with `clippy`
  and `rustdoc` scoped to the crates those files belong to. A session
  iterates on it, and a pass on it is enough to take the next step.

The scoping is `.claude/tools/cargo_scope.py`, which both hooks run
through. It maps each file to its owning package (the nearest `Cargo.toml`
with a `[package]`) and runs `cargo clippy -p <crate>…` or
`cargo doc -p <crate>…`, passing each crate the features the whole
workspace enables on it. Cargo unifies features only across the selected
packages, so without that a bare `-p dropset-feeds` would build with no
features and skip its feature-gated modules. The set comes from
`cargo metadata`, which counts dev-dependencies: it matches clippy's
`--all-targets` build exactly and is a superset for `cargo doc`, so the
abridged rustdoc can fail on a dev-only feature the full sweep never
documents. When the files cover every tracked `.rs` file it
runs the workspace commands unchanged, which is how the full sweep and a
queue run stay identical (a PR run may skip both, section 9). A Rust file
outside any member package maps to the whole
workspace, so a gap in the mapping costs a full sweep and never skips a
check.

The trade: the abridged form does not see a change to one crate's public
API that breaks a **dependent** crate's build or doc links, nor a change
that touches only `Cargo.toml` or deletes a `.rs` file (neither hook is
selected). The merge queue's full run catches all of these, and that is the
trade the `--changed` mode was built to make.

A hook that reads anything beyond the tree breaks the parity between the
two sides, and `cfn-lint` did. It reads CloudFormation resource schemas,
and the git-tag install it used to have bundled none, so every CI run
downloaded them from an upstream release that is rewritten daily. When
that download failed, every resource in every template reported E3006,
turning Lint red on files nobody had touched. A workstation had
downloaded once and never again, so it stayed green. The hook now
installs the PyPI release, whose wheel bundles a dated schema set, and
its entry (`.claude/tools/cfn_lint_bundled.py`) pins the run to that set
even over a newer per-user cache. Both sides read the same schemas, with
no network, and the schemas move only when the hook's pin does.

## 6. Local tests versus CI

Tests have the same two forms, and CI again runs only the first:

- **The full suite** is the manifest's local targets for the test contexts
  (section 5), each mirroring the job its row names. It is the source of
  truth together with CI. The merge gate runs a target only when the
  branch reaches its class: `program` for the four test targets, `rust`
  or `frontend` for `sdk-test`, `tools` for `tools-tests` (section 7).
- **`make test-abridged`** is the iteration form: `cargo test` over the
  **affected set** of this branch's files (the same `--changed` resolution
  as `make lint-abridged`, with deleted files kept).

The affected set is wider than the lint scope, because a test run has to
cover the crates that use a change, not just the crate that holds it.
`cargo_scope.py test` takes the crates that own the changed files and adds
every workspace crate that depends on them, transitively, over normal, dev
and build edges, read from the `cargo metadata` resolve graph. A changed
file that a Rust test reads seeds that test's crate, using the fixture scan
`review_diff.py` already runs. This holds for a data file and for another
crate's `.rs` source alike: `market-data`'s roster tests read the maker-bot
config this way. A Rust-reachable path that no member
owns, such as `Cargo.lock` or `rust-toolchain.toml`, gives the whole
workspace. Two refinements sit in the tool's `ARTIFACT_CONSUMERS` table,
since the graph cannot see them: the program crate in the set runs
`make program` first and brings in every crate whose tests load the `.so`,
and a change to that build's own inputs (the root `Makefile`,
`Anchor.toml`) puts the program crate in the set. The test-only calling
program (`programs/cpi-caller`) brings in the program crate, whose
`make program` builds its `.so` too.
A branch with no Rust-reachable change and no fixture hit makes no cargo
call at all, so a docs-only branch never waits on the cargo pool's lock.
Each scoped call carries the workspace's resolved features, as the lint does, so
feature-gated tests still run. A set that covers every member runs
`make program` and `cargo test`, the full suite exactly.

The trade: the abridged form misses a test whose result moves through a
path neither the graph nor the fixture scan can see. A test reading a file
by a path built at runtime is one example; a crate that starts loading the
`.so` without joining the table is another. The full run catches both.
`review-pr` iterates on the abridged form through the race below.

### Tests (Postgres)

The `Tests (Postgres)` job runs the tests that need a running Postgres. Those
tests are `#[ignore]`d with the Docker gate, so the default suite skips them.
The job runs `make test-postgres`, which runs only the crates its
`POSTGRES_TEST_CRATES` variable names: today the node (`dropset-node`), whose
database tests each start their own PostgreSQL 18 container. The node's process
tests (`node/tests/`) that run the binary past setup share one: the target
starts it before the run, hands its port on in `DROPSET_NODE_TEST_DB_PORT` and
removes it at the end. Each test makes an empty database of its own there, which
the node migrates at its start. On a pull request and in the merge queue, the
job's steps run only when a change reaches the node's migrations, its database
module, its process tests or the few build inputs the `postgres` class lists
(section 9, "The Postgres tests are gated in the queue too"); otherwise the job
passes without running them. A push to main always runs them.
`postgres_ci_wiring.py`, the `postgres-ci-wiring` lint hook, fails when a crate
gains such a test without being named there. `.config/nextest.toml` shows the
node's seeded migration test's output when it passes, so its line per migration
(rows compared, or schema only) reaches the job log (`docs/node/records.md`,
"The database").

The Postgres-backed tests in feeds, market-data and the schema crate were
deleted; their code stays, so a change that breaks that database code shows up
only on `make demo`. The job installs the Rust toolchain and nextest and
restores the `rust-test` cache entry; it needs no Solana toolchain and no
sccache. An empty variable makes the target print a line and succeed, without
calling nextest. The target runs with `--run-ignored all`, so it also runs every
`#[ignore]`d test a listed crate has. A crate with an ignored test that needs a
network or a credential, such as market-data's `oanda_direction` or feeds'
`tls_distrust`, needs that binary filtered out with `-E 'not binary_id(...)'`. A
required check must not depend on a live third-party host. Feeds also needs its
transport features named, since a `-p` selection enables none. The target's
`POSTGRES_TEST_FILTER` leaves out the node's full load run, an ignored minute
of timed load that `make node-load-test` runs on a quiet machine and no CI job
runs; its 2-second pass is an ordinary test in the `Tests` job.

## 7. Racing local against CI

A verification point is one call, `.claude/tools/verify_head.py`. It
records HEAD and runs `make lint-abridged` and then `make test-abridged`,
each as a process group it owns. **Before the trigger commit the race is
local-only**: every session commit carries the skip trailer (section 8),
so no remote run exists for the head, and the local side alone decides
the verdict. A remote side joins only once the trigger commit is the
head: then, when HEAD is pushed and the tree is clean, the call polls CI
for the same SHA, and each check settles on whichever side finishes
first. The four `Lint*` checks all green (`Lint`, `Lint (clippy)`,
`Lint (rustdoc)`, `Lint (tools-tests)`) kill the local lint. The
`Tests*` checks all green kill or skip the local test; the `code` filter
reports an excluded PR's Tests jobs as passing, while a `skipping` one
(its `Detect changes` failed) verified nothing and never settles the
check. A reach-gated `Lint*` job that skipped its steps (section 9)
reports green the same way and settles its check likewise. A red on
either side ends the race. The result is one verdict
line naming the settling side of each check and the SHA, and the call
also appends a `machine_load.py --sample` line to the fleet log.

A local pass is enough to take the next step, never to merge: CI runs
once at the trigger, scoped to what the PR reaches (section 9), and the
merge queue runs everything but its queue classes (the decks build and the
Postgres tests). CI is
skipped when it cannot speak for the tree: when the head carries the
skip trailer, when HEAD is unpushed, when the tree is dirty, or after
three failed reads in a row. The verdict then says `not-consulted`. An
unpushed or dirty tree heals by committing and pushing; only an
unreachable CI makes a local `make lint` and `make test` stand in for
the full sweep. A new commit mid-race ends it
`HEAD-MOVED` and `--timeout` ends it `TIMEOUT`; either way the caller
acts on a verdict only when its `sha` is HEAD's. The kill signals the
whole process group, SIGTERM and then SIGKILL, so no orphaned `rustc`
holds the cargo pool lock. That lock is a file lock, released when its
process dies.

Two modes ride on the same race. On a trailer-headed HEAD the verdict
reads `ci=not-consulted(skipped-by-trailer)` and the race settles
locally instead of waiting out the timeout. It reads the trailer with
git's own parser, which also accepts the one-blank-line form GitHub
ignores (section 8), so such a commit settles locally while CI still
runs: local-only, never a false green. `--full` is the merge
gate's run. Its stages are the distinct local targets of the CI-mirror
manifest, `cfg/ci-mirror.json`, which maps each required context to
the `make` targets its job runs and the local targets that mirror it,
in manifest order: `make lint` first, then `decks-build`,
`tools-tests`, `test` and the rest, each run only when the branch
reaches it (below). CI settles a stage only when every context
that target mirrors is green, and the verdict carries `mode=full`. A
reach-skipped green (section 9) can settle a stage the local side would
have run unscoped; that is sound only as far as the remote classes are,
and the queue is the backstop. A
context with no local mirror (`Frontend`, `Detect changes`,
`Semantic PR`) is never read by the race; the CI wait gates it. A new CI
job gets a local mirror by gaining a manifest row, never by an edit to
the tool.

### The merge gate's race

At the merge gate, `ci_runs.py gate` starts the remote run first and races
the local gate (`verify_head.py --full --remote-started`) against it on
the trigger commit, so the gate pays the longer of the two sides, not
their sum (section 8 has the order and its flag). With `--body-file`, it
first scans the PR body for AI attribution, checks the revert rehearsal and
writes the body, each refusing before the next. Before anything is signed,
it takes the reviewed fingerprint (`review_diff.py --gate-only`) and, with
`--mergeable-out`, the mergeability read; either one short of green, or a
read of a PR head other than the local HEAD (a head not yet pushed), refuses
the gate with nothing signed or triggered. After the wait, its line carries
the verdict's decisive fields (counts, failing checks, each failed step's
next command) and, on a green, a second `--gate-only` read's base freshness
and fingerprint against the reviewed one, so no verdict-file read or re-diff
follows. The race's rules there:

- **Any red stops both sides.** A local red returns to the session once
  the gate has cancelled every unfinished run on the head, across all
  workflows. A remote red in any job kills the local stages by process
  group and cancels every unfinished run on the head, the failed job's own
  run included, so its sibling jobs stop too. This head cancel is the one
  cancel that touches the head; the push's stale-run cancel never does. A
  failed cancel is reported on the gate's line and never fails the gate:
  the run finishes, bounded by the next push's stale cancel and the per-PR
  concurrency group.
- **A cancel is pending, never red.** The gate makes its head cancel only
  once the race has ended, so a cancelled check the race reads is never
  that race's own (a stale-commit re-run in the PR's concurrency group,
  below, or an earlier gate run on the same commit).
  It verified nothing, so the race leaves that stage to the local side.
- **Only a required check counts.** The race reads only the CI-mirror manifest's
  contexts, the required set, so a red check the ruleset does not require never
  stops it. The wait that follows reads the PR's required set
  (`gh pr checks --required`) when a check is red or pending, and leaves a red
  or pending check outside both that set and the manifest out of its
  conclusion: the gate stays green and its line names the check
  (`red, non-required: <name>`, or `pending, non-required: <name>`). A manifest
  context the required read leaves out still gates. Its watch returns once every
  required run has completed, never held by a non-required one once every
  required context has a run. A failed required read, or one naming no listed
  check, counts every check as required. Neither read sees a required check that
  has not registered, so a manifest context absent from a non-empty read is
  pending (`unregistered_required`), never a pass.
- **A remote green settles its local twin only**, as above. When the
  remote has settled every raced check, the race ends whatever the local
  side is doing, and a stage killed that way records no remembered pass.
  A local green with the remote still running waits for the remote; it
  never enqueues by itself.
- **The slot.** The local side takes a gate slot as any `--full` run does,
  waiting asleep when none is free. The trigger comes before that wait, so
  the remote run is already going, and the wait reads CI every interval: a
  raced check red, or every one green, gives the wait up with nothing run
  locally. A check the remote settles meanwhile is never run locally.
- **The first seconds after the push.** The trigger commit has no check
  runs at first. The race reads that, and a PR still on the old head, as
  not started, never green or red. A head that still has none after the
  CI wait's own no-checks bound (`MAX_NONE_ROUNDS` reads in a row) ends
  the race `NO-CHECKS`, and the gate refuses it rather than passing it.

A local flake that cancels a remote run that would have passed costs one
more gate round, accepted. A remote red that is a runner fault is the
session's to re-trigger; nothing retries by itself.

### The merge gate's reach classes

CI runs what a change reaches, and so does `--full`. Each manifest row
tags each of its local targets with a reach class (`reach`), and a
target's classes are the union over its rows. `.claude/tools/ci_reach.py`
resolves the branch's files (the merge-base diff plus the uncommitted
tree) to classes, and the gate runs a target only when one of its
classes is reached:

| Class      | Reached by                                                                                                                                                                                                                                                                                         | Targets                                                    |
| ---------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| `rust`     | the affected set `cargo_scope.py` computes (section 6)                                                                                                                                                                                                                                             | `clippy`, `rustdoc`, `sdk-test`                            |
| `program`  | a path the test workflow's `code` filter passes, as CI gates it (CI gates `test-postgres` by the narrower `postgres` class, section 9)                                                                                                                                                             | `test`, `test-no-teardown`, `test-parity`, `test-postgres` |
| `frontend` | frontend, SDK TypeScript, decks, brand-asset sources and the pnpm manifests                                                                                                                                                                                                                        | `biome`, `tsc`, `tsc-sdk`, `decks-build`, `sdk-test`       |
| `tools`    | CI's remote `tools` class (all of `.claude/`, `.github/scripts/`, every doc and markdown file, the dictionary, `frontend/package.json`), plus `keys/`, the Grafana mirror, the release scripts, the reach action, `.gitignore` and any path no remote class claims (`infra/aws/`, `.dockerignore`) | `tools-tests`                                              |
| `always`   | every branch                                                                                                                                                                                                                                                                                       | `lint`'s file-level hooks                                  |

`lint` always runs; the hooks the manifest's top-level `hooks` object
names (`clippy` and `rustdoc` under `rust`, the frontend checks under
`frontend`) reach it as pre-commit's `SKIP` when their class is not
reached. Three rules keep a gap from skipping a check: a path no class
claims (prose, the dictionary and `infra/aws/` are claimed by `always`)
reaches every class, so does a change to the manifest, the `Makefile`,
`verify_head.py`, `gate_memory.py`, `cargo_scope.py`, `ci_mirror.py` or
`ci_reach.py`, and so does an empty diff or a git failure. The gate prints
one line per
skipped target or hook with its class and the branch's, and the verdict
carries `skipped=<targets>,lint:<hook>`. The `tools` class is one rule,
`review_diff.reaches_tools_tests`, which the review's target list reads
too, so the two never disagree on `make tools-tests`: a path in
`review_diff.TOOLS_TESTS_REACH`, which holds every glob of CI's remote
`tools` and `every` classes (the mirror check enforces it, section 9), or
a path no remote class claims, which the reach action's `unclaimed` filter
sends to every class. So a docs-only or template-only diff runs the tools
tests locally whenever `Lint (tools-tests)` will. A tools test also reads
the reach action, `.gitignore` and `frontend/package.json` from the tree,
so they claim `tools` beside their own class.

The trade, accepted: the merge queue still runs everything in full (the
decks build excepted, section 9), so a wrong local skip costs one dequeue
and a rerun, never a red main. This changes nothing the merge queue or a
remote run executes.

The trigger tool and the stale-run cancel of section 8 are
`.claude/tools/ci_runs.py`. `trigger --pr N`
makes the one empty commit without the trailer
(`ci: Run the remote checks`) and signs it. With the signer locked it
refuses with the `LOCKED` line and makes no commit, as it does when the
remote holds commits this checkout lacks or the index is not empty.
Otherwise it pushes as a plain fast-forward (a failed push drops the
commit again) and runs `cancel-stale`. `cancel-stale --pr N` lists the
branch's `pull_request` runs, then reads the PR's head, and cancels
every unfinished run on any other SHA. The head is read after the runs,
so a run on the current head is never cancelled; after a push the
pushed SHA is kept too, since the PR's head can trail it for a moment.
`resign_branch.py resign` calls it after its force-push. `gate --pr N`
is `review-pr`'s merge gate in one call: the re-sign, then `trigger`,
then `wait_for_checks.py --pr`, reported on one line. It exits 0 on a
green verdict, 1 on any other verdict, 2 on a re-sign or trigger
refusal, and 3 when the signer is locked, which holds the trigger.

### Gate slots

Sessions do not know about each other, so gates that finish together would
fight for the same cores, each run several times slower, and the
dispatcher's load limit would refuse every launch meanwhile. The cargo
lanes bound compilation only; `.claude/tools/gate_slots.py` bounds the rest
(rustdoc, the test binaries, the frontend checks, the file hooks, the tools
tests). At most N heavy runs are in progress on the machine at once:

- **What takes a slot.** `verify_head.py --full`, for its whole run, and a
  bare `make tools-tests` (`gate_slots.py run --`, CI excepted). The
  abridged forms and `make tools-test T=…` take none.
- **The mechanism.** A slot is `slot-<i>.lock` under `gate-slots/` in the
  base checkout's `.claude/session-substrate/`, held with `flock` for the
  life of the holding process, so a killed session frees its slot with no
  cleanup. The holder writes its worktree name and pid into the file.
- **Waiting.** A run finding every slot taken sleeps between attempts and
  prints `gate-slots: waiting <s>s for one of N slot(s); held by …` on the
  first miss and once a minute after. The wait precedes the race's clock,
  so it counts toward no `--timeout`. Locks are not granted in arrival
  order, so a run can wait through several others; a holder that hangs
  keeps its slot while it lives, and the line names it to kill.
- **Nesting.** The holder exports `DROPSET_GATE_SLOT_HELD` to its children, and
  a run that finds it set takes no slot, so the gate's own `tools-tests`
  stage never waits on the gate's slot.
- **The number.** `gate.slots` (the dev config, read at each run, so a change
  needs no relaunch): default `4`, also taken with a note when the file cannot
  be read; `"off"` for no slots; anything but a whole number of at least 1 is
  refused by name, exit 2 before any stage. `gate_slots.py status` prints the
  count and the holders, and `gate_slots.py run --measure -- <cmd>` prints a
  run's mean cores (the reaped descendants' CPU time over wall, the sampler's
  own `ps` runs included) and peak cores (the highest per-second `ps` sample of
  the command's tree), the figure to set N from.

Measured on the 18-core machine, 2026-12-06, with other sessions live: a
docs-only gate (`make lint`, the reach-gated hooks skipped) ran 56 s at a
mean of 3.6 cores, peak 8.9; a full Rust gate (every target, a warm lane)
ran 1,177 s at a mean of 1.5 cores, peak 7.4. The Rust gate's stages run in
sequence and its compiles share the lane lock, so its mean is low and its
length is the cost. The default of 4 is a starting guess against those
peaks.

### Remembered passes

A branch moves after a gate run (a rebase onto main, one more commit), and
most of its files are the bytes they were a minute before. So `--full`
remembers each target's local pass (`.claude/tools/gate_memory.py`) and
skips a target whose inputs are unchanged since then:

- **A target's inputs** are the files whose reach classes meet its own:
  the tracked and untracked-not-ignored files `ci_reach.py` claims for one
  of the target's classes, every path no class claims, and, for a `rust`
  or `program` target, every Rust test fixture. `lint` is `always`, so it
  takes the whole tree; after a docs-only commit no cargo target runs, and
  after a Rust edit the Rust targets do. A target's key is
  `tree_fingerprint.py`'s content fingerprint of those files (each file
  read once across all the sets) together with the command it runs, so
  `lint` under another `SKIP` set is another key.
- **A remembered target** prints one line, `verify-head: remembered <target>`
  followed by `(inputs unchanged since it passed on <sha12>)`, and the
  verdict carries `remembered=<target>@<sha12>`. The rest race as
  usual. The keys are read inside the gate slot, and again after the race:
  a remembered target whose inputs moved meanwhile is forgotten and the
  verdict reads `HEAD-MOVED`, not `GREEN`.
- **The record** is `gate-memory.json` in the worktree's git-ignored
  `.claude/scratch/`, never read from another worktree. Only a local green whose
  key held across the race is recorded, and a local red forgets the target. A
  pass on a dirty tree names HEAD as its commit; only the content key decides a
  match. The whole record is dropped when the manifest, `verify_head.py`,
  `gate_memory.py`, `tree_fingerprint.py`, `rust-toolchain.toml` or a lockfile
  changes; the gate prints one line saying so.
- **`--force`** runs every manifest target, ignoring both the reach classes
  and the record (and still records what passes).
- **CI is untouched.** A CI green is never recorded, and a remembered pass
  never settles a remote check: only CI marks a required context.

The failure path: a target whose result depends on a file outside its
inputs would be remembered wrongly. The merge queue runs everything but its
queue classes, so the bound is one dequeue (for `test-postgres`, a red push
to main); the guard is the reach rule that an unclaimed path belongs to
every class.

## 8. Local-first remote runs

A PR's branch runs **no** remote CI while a session iterates. Remote CI
runs once per readiness: at the merge gate, once the session judges the
PR ready, beside the full local suite. GitHub stays the gate of record,
and every required check stays required. Only CI ever marks a required
context; the local suite settles checks for the session and, on a red,
stops the remote run early, nothing more.

- **The skip trailer on every commit.** Each commit a session makes
  ends its message with two empty lines and then `skip-checks: true`,
  GitHub's documented alternative to `[skip ci]`. The two empty lines
  are load-bearing: a standard git trailer, one blank line before it,
  was measured live not to skip. GitHub reads the skip from a PR's head
  commit, so a push whose tip carries it starts no `pull_request`
  workflow, and the head's required checks stay **pending**, which the
  ruleset reads as blocked, never as passed. Skip strings apply only to
  `push` and `pull_request` events, so merge-group runs are untouched;
  the squash merge composes its message from the PR title and body, so
  the trailer never reaches main and the `push: main` runs are
  untouched too.
- **One trailer-free trigger commit.** Once the session judges the PR ready, the
  trigger tool makes one empty commit without the trailer, signed when the
  signer answers, and pushes it. That push is the only one that runs CI. A fix
  after it is an ordinary trailer commit, so the head goes back to pending until
  the session triggers again. At the merge gate the order is sign, trigger, then
  the local gate racing the remote run (section 7, "The merge gate's race"),
  then the wait and the enqueue, so the commit CI verifies is the commit that
  merges.
- **The start flag.** `gate.start_together`, read from the dev config at each
  gate (a change needs no relaunch): `true` or unset takes the order above;
  `false` takes the local-first order, local full green, sign, trigger, wait. An
  unreadable dev config refuses the gate before anything moves. A locked signer
  takes the local-first order for that gate whatever the flag says: the local
  gate runs, so local work is never held on the signer, and the trigger holds
  for the unlock.
- **The busy-GitHub fallback.** `gate.max_queued_remote_runs` (a whole number,
  default 12, `0` never falls back), read from the dev config at each gate like
  the flag. Under a flag of `true`, the gate makes one `gh api` read as it
  starts, before anything moves: how many of this repository's workflow runs
  have been queued for a runner for 30 seconds or more (`QUEUED_MIN_AGE_S`, a
  constant, so a neighbor's just-created runs are not counted). At or above the
  threshold, this one gate runs local first: the remote run is triggered only
  after a local green. The threshold picks an order and never holds a gate; the
  choice is made once per gate and never changes mid-gate; a failed read counts
  as zero queued. Under a flag of `false` no count is read. One gate starts
  about six workflow runs, so the default means two whole gates' runs have
  waited: it starts loose and is tuned down from the digest's gate tuning block
  ("Measuring it" below). A run counts as queued only until its first job
  starts, so a run with some jobs still waiting is missed, and the count is this
  repository's runs only.
- **The cancel at the push.** A run is tied to the commit it started
  on, and a stale one holds a runner to the end for a result nobody
  reads. Every push path calls the tool's stale-run cancel, which
  cancels each queued or running run of the PR whose commit is not the
  head it read in the same call, never a run on the current head.
- **The concurrency backstop.** Each `pull_request` workflow carries a
  `concurrency:` block for a push that reaches GitHub without the tool
  (a hand push, a tool that died between the push and the cancel). On
  a `pull_request` event the group is the workflow name plus the PR
  number, and a newer run cancels the older. Every other event takes a
  group of its own, keyed on the run id rather than the ref, with
  `cancel-in-progress` off. A merge-queue run must never be cancelled,
  since two entries cancelling each other would dequeue both; and a
  shared group evicts its **pending** run even with cancellation off,
  so a ref key would let consecutive `push: main` runs, which all share
  `refs/heads/main`, evict a queued main run. The group fires only
  when a new run starts, so on its own it is too late; it backs up the
  cancel, never replaces it. A **re-run** of a stale commit's run is a new
  run in the same group, so it cancels the head's run in progress: on PR
  1027 a re-run of an older commit's passed Lint run cancelled the four
  Lint jobs on the gate's trigger commit. Re-run only a run on the
  current head. `test_ci_concurrency.py` renders each
  block for the three events and holds the key and the flag. The
  exceptions are deliberate. `explorer-image.yml`'s group is
  ref-keyed: its main run publishes the image tag and `latest`, so a
  newer publish supersedes a pending one. `node-image-build.yml`'s
  build job's group is tag-keyed, so one tag's pushes are serialized,
  and `node-image.yml` has no group at all: each run waits for its own
  approval, and the move's lease refuses a stale one (section 11).

Why the skip sits at the trigger and never in a job: a job skipped by an
`if:` reports success and satisfies a required check, so a job-level
gate would let a PR go green with no remote run at all
(`docs/conventions/github-actions.md` → "Required status checks"). The
PR-head run cannot be dropped outright either: the queue
admits a PR only once its head has passed the required checks.

### Measuring it

Two readings answer whether the change paid. The first is runner load:
`make ci-metrics ARGS='--pr-runs --days 14'` groups every
`pull_request` run in the window by PR and reports runs per PR, the
**superseded** share (a run on a head that was not the PR's latest),
the cancelled share and the runner wait, median and p90. The wait is
per job, a job's start minus its creation, over a sample of runs spread
across the window (`--wait-sample`), because a run's own start stamp is
its creation and reads zero. The baseline, a fortnight that ends as the
trailer lands, is a dated comment on the parent design issue.

The second is whether a local green predicts a remote one. A race that
settled a check locally and a checks wait that settled pass or fail
each append one record to the base checkout's `ci-verdicts.jsonl`
(`.claude/tools/ci_verdicts.py`), keyed by the **tree** verified, since
the gate's re-sign and its empty trigger commit move the commit between
the two verdicts and never the tree. The digest pairs each checks record
with the latest local race on its tree and writes, in its Wait section,
the day's count of a local green the remote run failed, with the
failing jobs, as `ci:local-green-remote-red`, every day and beside the
day's pairs, so pairing that stopped matching reads as zero of zero
rather than as a clean record. More than one gated PR in ten paying that
loop over a week re-opens what the local suite runs. The reverse, a
local red the remote passed, is no longer printed: a local red cancels
the run that could have contradicted it, so the flake count below
stands in for it.

The third reading tunes the gate's two knobs. Each gate that ran
anything appends a `gate` record to the same log, keyed by tree: the
start order and whether it was a fallback, the queued count read, the
gate's wall time (from its call, where the queue is read, to its
verdict), the local side's time, which side settled each check and
whether the local side never ran because the remote settled while it
waited for a slot (both from the race record), and, read from the head's
jobs, the median runner wait (a job's start minus its creation, over the
jobs a runner picked up: a queued job already carries a start stamp), the
remote run's duration over the jobs completed with the count still
pending, the runner-minutes a run cancelled on a local red had spent, and
whether the run was cold (an `install-toolchain` step of two minutes or
more, or a `rust-cache` restore under five seconds). A job a head cancel
stopped before any runner took it is in no wait, so a local red's waits
read low when GitHub is busy. The digest's **Gate tuning** section
(`.claude/tools/gate_tuning.py`) is a list over the trailing seven days,
no line over 80 columns, that the analyst prints whole each development session:

- **The start flag: two facts, no suggestion.** The minutes saved, for
  each green gate that started together the finish time of the side that
  finished first, which is what local first would have added; and the
  runner-minutes spent on runs a local red cancelled.
- **The threshold: a table and two rules.** One row per queued count read
  below the threshold by a gate that started together, and one for the
  gates that fell back, by each record's own flag, since the threshold
  may have changed during the week; each row gives its gates and their
  median runner wait. A rule needs five gates behind it. **Lower**: the
  smallest count above zero and below the threshold whose gates waited a
  median of a minute or more becomes the suggested threshold. **Raise by
  one**: the fallback cost more than it spared, the cost being the
  shorter side of each green fallback gate, and the spared amount the
  fallback gates that went red locally times the median runner-minutes
  of a cancelled run (silent with no cancelled run to price by). A
  suggestion line names the variable, the value in force, the value
  suggested and the row it rests on, with the reason in one sentence.
- **Two more lines.** The count of cold remote runs, and the flake count:
  a local red then a local green on the same tree, so with no change.

Both values in force are read from the runtime config, as the gate reads
them. Nothing writes the shell profile and nothing tunes itself: the
operator changes a knob there, and the next gate reads it.

## 9. Step-level change gates

CI runs what a change reaches, and the merge queue runs everything but the decks
build and the Postgres tests. `test.yml`'s Rust test jobs do this with its
`Detect changes` job and `code` filter (section 6). The other heavy jobs do it
with one step, the composite action `.github/actions/reach`: `Lint (clippy)`,
`Lint (rustdoc)` and `Lint (tools-tests)` in `lint.yml`, `SDK`, `Frontend`,
`Tests (Postgres)`, and the decks build inside `Lint`. Each job runs the action
right after checkout, naming the classes its heavy steps serve, and conditions
those steps on its `hit` output: every later step, except in `Lint`, where only
the decks build is gated and the hooks always run. On a `pull_request` run that
reaches none of those classes, the job starts, skips those steps and reports
success in seconds.

| Job                               | Classes                |
| --------------------------------- | ---------------------- |
| `Lint (clippy)`, `Lint (rustdoc)` | `rust`                 |
| `Lint (tools-tests)`              | `tools`                |
| `SDK`                             | `rust` or `frontend`   |
| `Frontend`                        | `frontend`             |
| `Lint`'s decks build              | `decks` (queue too)    |
| `Tests (Postgres)`                | `postgres` (queue too) |

A changed file reaches a class when it matches that class's globs, the
`every` list (the tool sources the clippy and rustdoc hooks run
through), or **no class at all**. That last rule makes the gate
fail-closed. A new tree, a workflow file or the action itself reaches
every class, so forgetting to claim a path over-runs and never skips.
Docs and markdown are claimed by `tools`, since some tools tests read
the committed docs. A docs-only PR therefore runs the tools tests and
builds neither Rust nor the frontend. `frontend/package.json` and the
`cfg/` files only a lint hook or a tool
reads (`review_diff.TOOL_CFG_FILES`: the CI-mirror manifest, the
skill-size and pointer-budget baselines, the linters' configs) claim
`tools` too, as in the local gate, where the CI-mirror manifest alone
still reaches every class as one of the gate's own inputs.
`cfg/pre-commit-lint.yml` stays unclaimed, since it sets the clippy and
rustdoc hooks the `rust` class runs.

The root Makefile splits along the same line. Its agent-tooling targets
(the size, wiring, render and config checks, the upkeep and metrics runs
and the `tools-tests` family) live in `.claude/make/agent.mk`, under the
`code` filter's excluded `.claude/**`, so an edit there skips the Rust
suite's heavy steps. The file is included last, so a definition there
would win over the root's. The `agent-mk-check` hook keeps the skip safe.
It fails a non-comment line there naming cargo, anchor or nextest, and a
target or variable the root Makefile or another included file also
defines or expands. Every variable the file assigns must start with
`TOOLS_` or `tools_`, so it cannot set one the root reads or the
environment supplies. It fails a special target, variable or directive, a
pattern target, and a prerequisite or make run that leaves the file. It
fails anything run at parse time but a `command -v` probe, and any line
that is neither an assignment nor a rule. It also fails a root `-include`
of it or of `node/node.mk`. The node's targets live in
`node/node.mk` and the program recipes in `programs/dropset/program.mk`;
both stay code-relevant. `.gitignore` is excluded too: no Rust test reads
it.

- **The queue runs every step but the queue classes' steps.** The action's
  filter steps run only on `pull_request`, except the `decks` and
  `postgres` steps (see the two sections below). On `merge_group`
  and `push` the other steps' outputs are empty, and an empty output
  reads as a hit. That is the unscoped backstop the local gate's scoping
  relies on.
- **An error over-runs.** The filter steps are `continue-on-error`, so a
  paths-filter or API failure also leaves the outputs empty and runs
  everything. Every gated job carries `pull-requests: read`, which the
  filter needs to list a PR's files. GitHub's file listing stops at 3,000
  files without an error, so a larger PR's run can skip a step it should
  have run; the queue catches what it misses.
- **Step level only.** A job-level `if:` would report success with no run
  at all, and a trigger `paths` filter would leave a required check
  pending (`docs/conventions/github-actions.md` → "Required status checks").
  No required check was added, renamed or removed, so the ruleset is
  untouched.
- **The race reads these greens like the `code` filter's.** A gated job's
  green settles the local stage it mirrors (section 7), even when the
  local stage would have run unscoped. That is sound as far as the
  remote classes are: a diff that reaches none of a job's classes cannot
  change its result. The queue reruns it either way, except a queue class's
  job: a skipped `Tests (Postgres)` green settles the local `test-postgres`
  stage, and the queue skips it too, so a diff the filter misses runs the
  Postgres tests first at the push to main (the accepted risk below).
- **One definition, held by the CI-mirror check.** The classes' globs live once
  in the action, in a `claimed` filter per class and an `unclaimed` deny-list of
  every claimed glob. `ci_mirror_check.py` holds them equal to its
  `REMOTE_CLASSES` table, whose `rust` class is `review_diff.RUST_REACHABLE`
  itself and whose `every` list is the clippy hook entry's computed import
  closure. It also holds the backstop: every `hit` term compares `!= 'false'`,
  and the `claimed` and `unclaimed` steps run only on `pull_request` with
  `continue-on-error`.
  Each job's reach step must be `id: 'reach'` with the classes `REMOTE_REACH`
  gives it, and every later step must gate on
  `steps.reach.outputs.hit == 'true'` (`Lint` excepted). A job that drifts, or
  that runs the action unlisted, fails lint. `frontend` is the local gate's
  own class, `ci_reach.FRONTEND_PATHS` (section 7, "The merge gate's reach
  classes"). `tools` is a subset of the local tools reach,
  `review_diff.TOOLS_TESTS_REACH`, which must also cover every `every` path
  (`check_reach`), so a diff that runs `Lint (tools-tests)` remotely runs
  `make tools-tests` locally too. `every` stays remote-only: it replaces the
  local gate's own-inputs list. A remote filter cannot see a Rust test that
  reads a frontend file as a fixture; the queue catches that case.

### The decks build is gated in the queue too

The decks are rarely edited, and their build was about 0.4 minutes of
`Lint`, the queue's slowest job on 42 of 80 entries (2026-12-02 to
2026-12-04); that time is an upper bound on the saving, not a measured
marginal saving. So the decks build is a decided exception to the
queue running everything: it runs only when the diff touches the
`decks` queue class, on `pull_request` and `merge_group` alike. A `push`
to main skips it regardless.

- **The filter**: `decks/**`, `brand-assets/**` (the build's `prebuild`
  copies them in), `pnpm-lock.yaml`, `pnpm-workspace.yaml` (its
  overrides reach the decks install), `frontend/.node-version` (the Node
  the Lint job sets up), `.github/workflows/lint.yml` and the reach
  action itself. Neither `every` nor `unclaimed` widens it, so a change
  elsewhere skips the build.
- **Same detector.** `decks` is a class of the same reach action, with
  its own filter step. That step runs only for a job naming `decks`
  (named alone), on both events. In the queue it diffs the entry's
  `head_sha` against its merge base with main (`merge_group.base_ref`), a
  diff that also covers the entries ahead of it, which a green run can
  merge. Not `base_sha`: that is the group's parent, the entry ahead's
  group commit. A filter error still leaves the output empty,
  and the build runs.
- **Held by the check.** `ci_mirror_check.py` holds the filter equal to
  its `QUEUE_CLASSES` table, and holds the step's guard, its `base` and
  `ref`, and the `hit` term that excludes the class from the other
  branch.
- **The accepted risk.** A change outside the filter that breaks the
  decks build is found at the next decks edit, not at the merge that
  caused it. The `Makefile`, whose `decks-build` recipe the step runs, is
  left out on purpose: it changes often, and claiming it would forfeit
  most of the saving. Locally nothing changes: the merge gate's
  `frontend` class already runs `decks-build` only when its sources are
  reached.

### The Postgres tests are gated in the queue too

`Tests (Postgres)` was the slowest successful job on 41 of 118 settled
queue entries (2026-12-08 to 2026-12-10), and its summed marginal saving,
45.3 minutes, ranked first (`make ci-metrics`, section 4). The only
Postgres tests then were the node's migration tests, so the job is the
second queue class: its steps run only when the diff touches the
`postgres` class, on `pull_request` and `merge_group` alike. A `push` to
main runs them regardless.

- **The filter**: `node/migrations/**`, `node/src/db/**` (the database module
  and its container tests), `node/build.rs` (it makes cargo rebuild the node
  when a migration changes), `node/Cargo.toml` (the database client and the
  container crate), `node/tests/**` (the process tests on the shared Postgres),
  `rust-toolchain.toml`, `.config/nextest.toml` (it shows the seeded test's
  output), `.github/workflows/test.yml` and the reach action itself.
- **Same detector, same check.** The `postgres` step is shaped like the
  `decks` step above, and `ci_mirror_check.py` holds it the same way.
  The job runs on every event and gates only its steps, so the required
  check still reports success when they skip.
- **The accepted risk.** A compile break in the tests fails `Tests`, which
  builds the ignored tests too. A behavior change elsewhere, such as one in the
  node's own code that breaks a process test, or a `Cargo.lock` bump of the
  database client, is found at the next push to main or the next change the
  filter claims: the merge gate's race takes the skipped green for the local
  `test-postgres` stage too. `Cargo.lock` and the `Makefile` are left out
  because they change often. Locally, `make test-postgres` runs the tests
  whenever wanted.

### The queue's Rust legs stay unscoped

The Rust lint legs (`Lint (clippy)`, `Lint (rustdoc)`) and `SDK` run in
full in the queue, and no queue-path skip is built for them. The queue's
full run is the backstop for what a pull request's scoped run skipped
wrongly.

- **The measurement.** Over 80 settled entries (2026-12-04 to 2026-12-07)
  the entry critical path had a 2.6 minute median. The per-job medians, in
  minutes, were `SDK` 2.5, `Lint (rustdoc)` 2.5, `Tests` 2.1,
  `Lint (clippy)` 2.0, `Lint (tools-tests)` 1.9 and `Lint` 1.9. The slowest
  job is not the saving: leaving out `Lint (rustdoc)` would have saved about
  0.1 minutes an entry, because `SDK` then sets the path. The figure for a
  job is its marginal saving: the entry's latest finish minus the latest
  finish of the other jobs, since a skip starts no other job sooner
  (`make ci-metrics`, section 4).
- **The saving was too small.** A skip would have saved at most about 0.5
  minutes an entry, and only with the lint legs and `SDK` gated together.
- **A path filter cannot see every input.** A non-Rust file a crate
  compiles in (`include_str!` and kin) changes the build without matching a
  Rust glob, and only the queue's unscoped run catches it.

## 10. The node version check

`node-version.yml` runs one job, `Dropset node version`, on every
`pull_request` and every `merge_group`, with no path filter, so it
always reports. It runs `.github/scripts/node_version_check.py`, which
the Lint workflow's `make tools-tests` tests, to hold the tag rule and
the bump rule `docs/node/release.md` states ("The version"), and the release
wall ("Staging").

The base the bump rule compares with is the merge base of the two commits the
workflow passes. On a pull request that is the merge base with main. In the
merge queue it is the group commit's first parent, the commit the PR was put on
top of, which already carries every PR ahead in the queue. That parent is taken
rather than the event's `base_sha` so the rule holds however many PRs share a
group. A change is a release when the version differs from the base's; in the
queue also when the PR's own head, read over the API, differs from its fork
point, so the second of two releases that picked one version fails there, not
on main. A base where the crate states no version of its own (it inherits the
workspace's, or has no manifest) has none to beat. The check prints one line:
the verdict, the versions compared and the rule that failed.

The wall runs on a release only. The PR number is the event's on a PR and the
queue branch's in a merge group. The check reads the PR's newest staging
record (a holder record, active or retired), fetches the staged commit when
the checkout lacks it, and compares the node's inputs between it and the
checked commit, naming the first path or lockfile package that differs, or
the root `Cargo.toml` outside its members list. An unreadable record exits 2.
A queue branch names only its own entry, so a release ahead in a group is
walled by its own entry's run: the ruleset's merge queue merges only
entries whose own runs passed, never a group on its head's run alone.

Two staging rules ride on it (`docs/node/release.md`, "Staging"). On a PR and in
the queue, `ImageTag` in `infra/aws/deploy/node-staging.yml` at the checked
commit must be empty. In the queue only, while staging is held, the check fails
if no active holder record exists, if the staging tip is in the group's history
(a holder anywhere in a group of several PRs), or if the record names the PR the
queue branch is for; the PR number is read from the queue branch's name, and a
name that yields none fails too. That rule and the wall read the API with the
job's token, so the job holds `deployments: read` and `pull-requests: read`
beside `contents: read`.

It is a required check (`docs/conventions/github-actions.md` → "Required
status checks"). Its local run is `make node-version-check`, the current
branch against main's tip with `--offline`, which skips the wall: CI holds it.
The workflow runs no `make` target, and carries the usual concurrency backstop
(section 8).

## 11. The node image

`node-image.yml` runs on a push to main that touches a node code path
(`docs/node/release.md`, "The version"), the service template
`infra/aws/node-service.yml`, a deployment file under `infra/aws/deploy/` or
either image workflow, and by hand (`workflow_dispatch`) for a rollback; on
nothing else: no pull request, no merge group. Its `target` job
(`.github/scripts/node_prod_target.py`) reads `ImageTag` from
`infra/aws/deploy/node-prod.yml` at the commit and asks Docker Hub whether that
tag has an image. On a merge, a present tag is nothing to release: the version
is unchanged, so the run ends green having built nothing and without entering
the `node-prod` environment, no approval asked, and its summary says so in one
line. Only an absent tag is a release: it calls the reusable
`node-image-build.yml` with the commit and tag, then the `tag` job
(`.github/scripts/release_tag.py`) writes the Git tag `dropset-node-v<version>`
at the commit, before the wait, so the tag marks what was released whether or
not it is approved. The tag is written once: one already at the commit (a re-run
of the failed jobs) is a no-op, and one at another commit fails the run. A
staging candidate gets no Git tag. `tag` runs only when this run's build pushed
the image: when a second merge at the same version built it first, the image is
that merge's commit, so this run tags and points nothing and the other run
releases. `point` waits only after a release's tag is written. Re-running every
job of a release run finds the image published and releases nothing; re-run the
failed jobs instead, and after a rejected or lapsed approval move `prod` by the
rollback dispatch. A build that fails after its push leaves the release untagged
and unpointed, since a re-run finds the image already pushed: the rollback
dispatch moves `prod`, and `release_tag.py` is run by hand for the tag.
`test_node_version_check.py` holds the trigger paths to the node code paths the
version check script lists.

The tag ruleset ("Node release tags", `dropset-node-v*`) restricts updating and
deleting such a tag, and is meant to restrict creating one, to its bypass list.
The workflow token cannot be on that list, so `tag` does not push with it. Its
job token holds only `contents: read`; its first step mints a token for the
release-tag GitHub App (`actions/create-github-app-token`), the actor meant for
the bypass list, requesting only `contents: write`, and the checkout persists
that token for the push. The App's client ID is the variable
`NODE_RELEASE_APP_CLIENT_ID`; its private key is the secret
`NODE_RELEASE_APP_KEY` of the `node-release-tag` environment, meant to deploy
from main only and to ask no approval, so that no other branch's workflow can
read it; in this workflow only the mint step does. That policy is the
operator's, like `node-prod`'s: GitHub creates a missing environment
unprotected when a job names it, so the branch policy goes on before the secret.
Creating and installing the App, the environment with its policy, the variable
and the secret, listing the App on the bypass list and then restricting creation
are all the operator's; until the App, the variable and the secret exist, a
release run fails at the mint step and `point` does not run (re-run the failed
jobs once they do). Once creation is restricted, a hand run of `release_tag.py`
needs a credential on the bypass list too. The App token holds no `workflows`
grant, so a push GitHub refuses for that reason is reported as refused.

Then the `point` job waits in the `node-prod` environment for the operator's
approval and moves the `prod` branch, the one the prod stack's Git sync watches,
to the commit, through `.github/scripts/move_branch.py` with `prod` its only
allowed branch. A merge's move is a fast-forward, creating `prod` when it is
absent; a commit `prod` is already at or past is refused and the run ends red.
Every move is leased on the `prod` tip `target` read before the wait. A merge's
move still goes ahead when `prod` has only moved forward since (another merge
approved first), and is refused when it moved any other way, so a merge approved
late cannot undo a rollback. The run summary states the commit, the tag and the
image digest. The `node-prod` environment's required reviewers and main-only
deployments, and a ruleset on `prod`, are what protect the branch, since the
dispatcher picks the ref a run executes; this workflow configures neither.
GitHub creates a missing environment unprotected when a job names it, so a run
before it is configured moves `prod` without an approval.

A rollback is the same workflow run by hand with a `commit` input.
Before the wait, `target` checks that main's tip reaches the commit and
that the tag the deployment file names there already has an image; it
rebuilds and tags nothing. After the same approval, `point` makes a forced move
under the same lease. Either way `prod` only names a commit main
reaches: the move checks it again, against the full
`refs/remotes/origin/main`. `point` holds `contents: write` and no
secret, and the ordinary workflow token pushes; only the build job holds
the Docker Hub token. Only the operator runs or approves it; a
session waits for the sync with `deploy_wait.py sync`
(`docs/conventions/aws-infra.md` → "Waiting on a Git sync deploy").

The build job runs on GitHub's ARM runner (`ubuntu-24.04-arm`), so the
`linux/arm64` compile is native. It checks the tag is a plain
`MAJOR.MINOR.PATCH`, or that plus `-rc.N` for a staging candidate
(section 12), resolves the commit, then asks Docker Hub's tag API
anonymously whether `dasmac/dropset-node:<tag>` exists. If it does, the
job pushes nothing and reports that image's digest: a tag is written
once, so a deployment-file change that keeps the version builds nothing.
Only a 404 counts as absent; any other reply fails the job rather than
risk overwriting a published tag. Otherwise it logs in to Docker Hub
(the username variable, the token secret), confirms through the
registry that the tag is absent (the anonymous API answers 404 for a
private repository's tags), builds `node/Dockerfile` from the repo root
with `BUILD_COMMIT` set to the full commit, and pushes the tag. Either way it
prints the image, the commit, the digest and whether it pushed, and
writes them to the run summary. The workflow's outputs carry the commit,
the digest and `pushed` for a caller; when nothing was pushed, the
commit is the one this run resolved, not the image's own. The layer
cache is a GitHub Actions cache in the image's own scope.

The build job's concurrency group is keyed on the tag, with cancellation
off, and the existence check runs inside it. Two quick merges with
different versions build side by side, since neither can touch the
other's tag; two with one version run one after the other, and the
second finds the first's image. A third arrival for that tag evicts the
pending second, which would have pushed nothing anyway. The group is the
second exception to section 8's run-id rule, beside `explorer-image.yml`.

The workflow holds no AWS secret, variable or identity; it deploys only by
moving `prod`. It has no concurrency group (section 8). It is not a
required check and is never added to the ruleset
(`docs/conventions/github-actions.md` → "Required status checks").
No bot opens a PR to move the node image's base pins; a pin is raised
by an ordinary task, whose PR changes the node's inputs but not its
version, so it passes the node version check and ships with the next
release (section 10).

## 12. Node staging

`node-staging.yml`, display name `Node staging`, keeps the staging lease
`docs/node/release.md` describes ("Staging"). It is **not a required check** and
is never added to the ruleset. It runs on `pull_request` (labeled, unlabeled,
synchronize, closed) and on a hand `workflow_dispatch` whose one boolean input,
`force_release`, must be true for it to run. A job-level condition starts a run
only for a PR from this repository carrying the `staging` label or for the event
that removed it, so every other PR, and every fork's, starts no runner. Its
concurrency group is one per PR number, cancellation off, so a newer waiting run
replaces an older one; there is no group across PRs, since GitHub keeps one
waiting run per group and would drop a release. This is the third exception to
section 8's run-id rule.

**Why not `pull_request_target`.** GitHub blocks that trigger on a public
repository by default, and the block shows as a run ending in
`startup_failure` with no job evaluated: its one annotation, on the run's page
and not in the API, names the Actions policy that would allow it. Every run
the file made on it failed so. On `pull_request` the workflow file, and the
reusable build it calls, run as the PR's merge commit has them, so a writer's
PR can edit what runs with the write token and the Docker Hub token. That adds
no reach: any branch pushed here can already add a `pull_request` workflow
holding both, so who can stage is bounded by who can push a branch. A fork's
run holds neither, which is why a fork's PR skips.

Two limits come with `pull_request`. **A head carrying `skip-checks: true`
starts no run** (section 8), so a candidate tag or its emptying pushed in a
session commit stages or releases nothing until a push without the trailer. **A
conflicted PR starts no run**, so removing its label or closing it releases
nothing; the next stage's dead-holder release, or a hand `force_release`, frees
it.

Three jobs, and no job holding a write token or a secret checks out the PR
(`decide` and `point` check out the base branch's tip by name, since
`pull_request`'s default ref is the merge commit and the payload's base commit
can lag main; a PR changing a script and the workflow together stages with
main's script):

- `decide` holds read-only tokens (contents, pull requests, deployments) and
  runs `.github/scripts/staging_decide.py`, which the Lint workflow's
  `make tools-tests` tests. It decides from state read through the API (the
  PR, the staging file and crate manifest at its head, the tips of `staging`,
  `prod` and main, the holder record), never from the event, so a lost or
  repeated event does no harm.
- `build`, on a stage only, calls `node-image-build.yml` with the PR's head
  and the candidate tag. It holds the Docker Hub token and a read-only
  token; the PR's code runs only inside the image build.
- `point` runs in the `staging` environment with `contents: write` and
  `deployments: write` and no secret. It moves `staging` with
  `.github/scripts/move_branch.py`, allow-list `staging`, forced and guarded
  by the tip `decide` read (`--lease`), creating the branch at main's tip
  first if it is absent and skipping a move already at its target, then
  writes or retires the holder record.

Every run's summary is one line from `decide`: who holds staging, at which
commit and tag, or why it was refused; `point` adds one more only when it fails.
A refusal ends the run red and builds nothing. A dead holder (closed or
unlabelled) is still released when this PR's own stage is then refused or its
build fails, and the run ends red after the release. GitHub is expected
(unproven) to reject a workflow-token push that adds commits changing
`.github/workflows/`, so a PR that edits a workflow may not be stageable;
`point` reports that as a refused push.

The holder record is written as a transient deployment, so the success status of
`point`'s own `staging` environment deployment never auto-inactivates it; a
release retires it explicitly. **The `staging` environment must not restrict
deployment branches to `main`**: a PR's run deploys from its merge ref
(`refs/pull/<n>/merge`), so a main-only rule would refuse every PR's run, a
release included. It would guard nothing either, since an edited `point` already
runs from a writer's PR. Creating the environment is the stack chore's.

## 13. Action pins

Every `uses:` naming an action outside this repo is fixed to a full 40-character
commit, GitHub-owned actions included, with no exception. A tag can be moved,
and the next run then executes different code in jobs that hold the Docker Hub
token, a `contents: write` token, the release-tag App's key, the fee wallet
secret, or caches that main's runs restore. A local reference
(`./.github/actions/…`, `./.github/workflows/…`) is not pinned: it runs at the
workflow's own commit. The rule covers `.github/workflows/*.yml` and every
`action.yml` under `.github/actions/`.

A pin is a folded scalar, with the full release version (never a major
tag) in a comment on the `uses:` line and the reference on the next:

```yaml
- uses: >- # v6.1.0
    actions/checkout@<40-character commit>
```

The `action-pins` lint hook (`.claude/tools/action_pins.py`) holds it in
`make lint` and the Lint workflow. It reads lines, not YAML, and accepts the
value on the `uses:` line or folded onto the next, refusing any other shape; it
also refuses a tag, a branch, a short commit, a `docker://` reference and a
missing or major-only comment. A line in a `run:` script that starts with
`uses:` is read as a reference too, so the reader fails closed. It makes no
network call, so a pin to the wrong commit (a fork's, or another release's)
passes it: the PR that writes a pin lists each action's version and commit for
the reviewer to check against the action's repository. The daily dependency
audit (`.claude/tools/deps_audit.py`) checks each pin's commit afterwards,
resolving its comment's tag and reporting a pin whose commit differs.

**Raising a pin is by hand.** Resolve the release tag to its commit in the
action's own repository (`gh api repos/<owner>/<repo>/git/ref/tags/<tag>`; when
its `object.type` is `tag` the tag is annotated, so fetch
`git/tags/<object.sha>` and take that reply's `object.sha`), edit every
reference to that action in one change, and update each comment to the new
version. Prefer a release a few days old over one published that day. Nothing
raises a pin on a schedule and no bot opens a PR for one. GitHub raises no
Dependabot alert for an action pinned to a commit, so the daily dependency audit
asks GitHub's advisory database about every pin with a full version in its
comment (listing the rest as unchecked), and the analyst files a bump task for a
high or critical advisory with a fix, as for the Rust and JavaScript ones. The
repository setting "Require actions to be pinned to a full-length commit SHA",
once enabled, is the server-side backstop, refusing at run time any reference
not fixed to a full commit.

**The node's base images ride the same audit.** Each external `FROM` in
`node/Dockerfile` is pinned by tag and the digest of its multi-arch index. No
advisory names an image build, since a Debian image takes its security fixes as
a newer build, so the daily dependency audit asks Docker Hub anonymously whether
each pin is current: for a dated tag (the runtime's), whether its line has a
newer dated release; for every tag, the build stage's major-only one included,
whether the tag's digest is still the pinned one, since the build uses the
digest. It lists each stale pin (the image, the pinned build, the newest) and
counts an unreachable registry as a failed scanner. It only reports: a stale
pin is raised by an ordinary task with its own issue, whose PR leaves the
node's version unchanged and ships with the next node release.
