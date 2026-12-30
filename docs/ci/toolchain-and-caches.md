# The toolchain, its bumps and the caches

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
entry; `admin-localnet` uses that and the Solana toolchain cache:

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
  drift from the Makefile's anchor and platform-tools pins and its SBF and
  Solana floors. An exact hit skips `cargo build-sbf` entirely. A miss saves
  straight after the build and IDL steps, so a job whose tests then fail keeps
  the artifact.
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
`push: main` to warm the pre-commit hook cache (see below) and to save the
clippy leg's `rust-clippy` entry. `sdk.yml` saves no Rust cache, so it reads
the test jobs' key.

### Only a push to main saves

The `test` job's rust-cache step, the clippy leg's in `lint.yml` and the
toolchain save in `install-toolchain` save only on a push to main. Every other
run restores those layers and never writes them. The reason is the scoping rule
above. A merge-queue run's ref (`gh-readonly-queue/main/pr-N-<sha>`) is used
once, so nothing reads what it saves again. A PR ref's entries are read only by
that same PR's re-runs. Both kinds still count against the 10 GB repo limit.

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

The `sdk` job, the rustdoc leg of `lint-rust`, `admin-localnet` and the test
jobs all name one cache key, the test jobs' `rust-test` one. That input
**replaces** rust-cache's automatic job-id component, so jobs naming the same
key resolve to the same entry instead of each storing a near-identical copy. The
key names no runner image, so it is safe only while every job sharing it lands
on the same image: a reader on an older Ubuntu release than the writer's would
restore build-script and proc-macro binaries linked against a newer glibc, which
fail to load. Keep every sharer on one `runs-on` label, and know that even one
label can span two images while GitHub rolls `ubuntu-latest` forward.

Only the `test` job **writes** that entry, and only on a push to main (see
above). Every other sharer sets `save-if: false` and is restore-only, which is
load-bearing rather than tidy: rust-cache skips its save whenever the restore
was an exact key match, so the first writer to finish on a fresh key decides
that entry's contents for the whole lockfile-plus-toolchain generation. `test`
builds the whole workspace and is the slowest, so any second writer beats it
and freezes a thinner entry.

That happened while four jobs wrote. `test-postgres` finished first: it
restored the previous generation's entry, built its few crates and saved the
result, so the test jobs' new dependencies were not stored. Each queue run then
reported `full match: true` and still recompiled hundreds of crates, adding
about 70 seconds to each of the three test jobs. An exact-match line in the log
says the key matched, not that the entry holds what the job needs.

One writer has one weak case. rust-cache hashes every installed Rust toolchain
into the key, and a job that misses the Solana toolchain cache reinstalls and
registers the platform-tools one before that step. If `test` does that on a
push, it saves under a key the other jobs do not compute, and they go without a
fresh entry until the next push that restores the toolchain.

The clippy leg is the exception, with its own `rust-clippy` entry that it saves
on a push to main. `cargo clippy` checks dependencies rather than building
them, and a test build stores no check metadata, so the shared entry left it
rechecking most of the dependency tree (dependencies were about 90% of compile
unit-seconds in a cold local build). The second entry counts against the 10 GB
repo limit, which the repo already runs at.

This was worth doing because the duplication was measured, not suspected: on
a single PR ref there were four entries with identical dependency hashes —
`rust-test` 1.19 GB, `rust-postgres` 0.81 GB, `rust-lint` 0.60 GB, `rust-sdk`
0.44 GB. Repo-wide the cache stood at ~10.8 GB against GitHub's 10 GB
per-repo limit, so entries were being evicted continuously, which is the real
explanation for the `pre-commit` cache's roughly even hit/miss split.

`test-postgres` keeps no cache of its own. It restores the `rust-test` entry
(section 6, "Tests (Postgres)"), and its old `rust-postgres` entry is no
longer saved.

### The visibility guard

Each of the three program test jobs ends with a `Cache effectiveness summary`
step writing `sccache --show-stats` into the run summary, fenced so the
column-aligned table survives Markdown rendering. All three also report their
SBF cache hit flag and key, so a wrong restore can be read from the run.
`test-postgres` and `admin-localnet` run without sccache, so they have none.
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
