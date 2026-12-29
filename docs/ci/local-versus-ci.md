# Local runs versus CI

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
(`docs/conventions/github-actions.md` → "Required status checks") and the rows
disagree on a context, when a row names a workflow that does not gate the
queue, when a row names a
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
check. The root `clippy.toml` belongs to no crate, so a change to it runs
`clippy` over the whole workspace, and seeds the whole workspace for the
tests of section 6 too.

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

The job installs the Rust toolchain and nextest and restores the `rust-test`
cache entry; it needs no Solana toolchain and no sccache. An empty variable
makes the target print a line and succeed, without calling nextest. The target
runs with `--run-ignored all`, so it also runs every `#[ignore]`d test a listed
crate has; a crate added with an ignored test that needs a network or a
credential needs that binary filtered out with `-E 'not binary_id(...)'`. A
required check must not depend on a live third-party host.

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
acts on a verdict only when its `sha` is HEAD's. A failed head read is
not a move: the race reads again, never passing on that tick, and five
failures in a row end it `GIT-UNREADABLE`. The kill signals the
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
follows. The gate refuses a local `GREEN` whose `sha` is not the head it
reads after the verdict (in the race, the triggered head too), since a
verdict settled from CI alone reads no HEAD. The race's rules there:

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

| Class      | Reached by                                                                                                                                                                                                                                                                                     | Targets                                                    |
| ---------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| `rust`     | the affected set `cargo_scope.py` computes (section 6)                                                                                                                                                                                                                                         | `clippy`, `rustdoc`, `sdk-test`                            |
| `program`  | a path the test workflow's `code` filter passes, as CI gates it (CI gates `test-postgres` by the narrower `postgres` class, section 9)                                                                                                                                                         | `test`, `test-no-teardown`, `test-parity`, `test-postgres` |
| `frontend` | frontend, SDK TypeScript, decks, brand-asset sources and the pnpm manifests                                                                                                                                                                                                                    | `biome`, `tsc`, `tsc-sdk`, `decks-build`, `sdk-test`       |
| `tools`    | CI's remote `tools` class (`.claude/`, `.github/scripts/`, docs and markdown, the dictionary, `frontend/package.json`, the Grafana tree, `infra/aws/sql/`), plus `keys/`, the release scripts, the reach action, `.gitignore` and any unclaimed path (`infra/aws/` templates, `.dockerignore`) | `tools-tests`                                              |
| `always`   | every branch                                                                                                                                                                                                                                                                                   | `lint`'s file-level hooks                                  |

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

- **What takes a slot.** `verify_head.py --full` and bare
  `make tools-tests` (`gate_slots.py run --label tools-tests --`, CI
  excepted). The abridged forms and `make tools-test T=…` take none.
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
