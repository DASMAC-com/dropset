# Local-first remote runs and change gates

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
verdict), the local side's time, which side settled each check, whether
the local side never ran because the remote settled while it waited for
a slot, that wait and the local run's mean and peak cores (all from the
race record), the load and core count at its start, and, read from the
head's jobs, the median runner wait (a job's start minus its creation,
over the jobs a runner picked up: a queued job already carries a start
stamp), the
remote run's duration over the jobs completed with the count still
pending, the runner-minutes a run cancelled on a local red had spent, and
whether the run was cold (an `install-toolchain` step of two minutes or
more, or a `rust-cache` restore under five seconds). A job a head cancel
stopped before any runner took it is in no wait, so a local red's waits
read low when GitHub is busy. The digest's **Gate tuning** section
(`.claude/tools/gate_tuning.py`) is a list over the trailing seven days,
no line over 80 columns, that the auditor prints whole each development session:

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
  of a cancelled run (silent with no cancelled run to price by). The
  registry question `gate_queued_threshold` applies them and prints the
  one suggestion; the block prints none.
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
(the size, wiring, render and config checks, the startup and metrics runs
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
