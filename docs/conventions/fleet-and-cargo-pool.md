<!-- cspell:word Zchecksum -->

# The cargo pool and the fleet

## The cargo pool

`.claude/shell/init.zsh` exports three variables (`_dropset_cargo_pool`)
whenever the shell is inside a dropset checkout, so every cargo there pools its
compile load with no Makefile or CI in the loop. Cargo reads them from the
environment, and every session verb `cd`s into the repo before launching, so the
session — and every Bash command its agent runs — inherits the pool (the
launcher re-points it at the session's worktree first; see below).

- **`CARGO_BUILD_BUILD_DIR`** is the checkout's **lane** (see "Lanes"
  below): `$CARGO_HOME/target/dropset` for lane 0 and `…/dropset-<lane>`
  for the others (Cargo home defaults to `~/.cargo`), beside the registry.
  A few build directories for every worktree, so dependencies compile once
  per lane instead of per worktree (20–30 GB each). Dependency artifacts
  from different branches coexist, because cargo keys each by its exact
  version and features. The lane is the **build dir only**: the final
  artifacts cargo uplifts (the top-level binaries, examples, the program
  `.so`) land in each checkout's own `target/`, so a test's
  `CARGO_BIN_EXE_<name>` names this checkout's binary, never a sibling's.
  The hook exports no `CARGO_TARGET_DIR`, and unsets one shaped like a
  lane (a shell from before the split). Cargo locks the build dir for
  each compile's length, so two worktrees building at once in one lane
  take turns at full width. The only visible change is cargo's one-line
  `Blocking waiting for file lock on …` message. **The lock covers
  compilation only**: `cargo test` releases it before running its
  doctests, so a doctest compiles (rustdoc) against the lane's
  artifacts while a sibling builds. Distinct per-checkout slots keep a
  sibling's build out of them, but a slot deleted under a doctest
  fails it: a sibling's `cargo clean -p` gives
  `extern location … does not exist`. A bare `E0463` naming the SDK
  or math-core was the other form, on cargo before 1.100 (next bullet).
- **The cdylib crates** (`sdk/interface`, `sdk/math-core`, `programs/dropset`)
  are keyed by **unit directory**. Cargo names a dylib-type crate's library
  output without a hash, so before 1.100 each lane held one `deps/` rlib per
  such crate for every checkout, whatever the key. A sibling's build rewrote it,
  and a doctest pass failed `E0463` on a crate built against the old one. From
  cargo 1.100 each unit sits in `build/<package>/<hash>/`, whose hash takes the
  wrapper key (below), so the key separates every workspace crate.
  `test_shell_cargo_pool.py` turns red if cargo's layout stops giving each
  checkout its own directory. **A known cost:** the Solana platform tools carry
  their own cargo (1.95 on 2026-12-09), set by the platform-tools version, never
  `rust-toolchain.toml`, and it keeps the old naming. The program's SBF build is
  one shared file per lane, so it rebuilds on each change of builder. No doctest
  reads an SBF artifact and the `.so` is copied out under the lock, so this
  costs time, never correctness. Read a platform-tools bump against it: one
  carrying cargo 1.100 or newer gets the new layout by itself. `verify_head.py`
  still retries an `E0463`-only doctest red once, by re-running
  `cargo test --doc` less every crate whose lib sets `doctest = false` (read
  from `cargo metadata`; unreadable metadata skips none), and its verdict line
  records the lane, the key and each missing crate
  (`race=lane:…,key:…,crate:…`). A key naming another checkout points at a
  shared key; one naming its own checkout points at a slot the key cannot reach:
  a cargo before 1.100, or a layout change the pool test flags.
- **`CARGO_BUILD_JOBS`** is the hook's export of the runtime config's
  `cargo_pool.build_jobs`, **required** like the lane count (see "Lanes"
  below), and owned as the lane is: a value set by hand survives. The hook
  derives none. It also bounds any cargo outside the lock.
- **`RUSTC_WORKSPACE_WRAPPER`** and **`CLIPPY_CONF_DIR`** are the
  per-checkout keys: the checkout's own
  `.claude/shell/rustc-workspace-wrapper` (a passthrough) and the
  checkout's root. Without them a workspace crate is **not** keyed by its
  inputs. Cargo hashes its path relative to the workspace root, the same in
  every worktree, so all worktrees share one artifact slot per crate. Cargo
  then judges that slot fresh by this checkout's source mtimes against the
  last build, whichever worktree ran it. An edit older than a sibling's
  build is silently skipped: a false `no method named …` on code just
  written, or a pass on code never compiled. Check, build and test are all
  affected, not only clippy. The wrapper's path re-keys the workspace
  crates alone, so dependencies stay shared. Clippy swaps that wrapper for
  its own driver but tracks `CLIPPY_CONF_DIR`, so the second key makes it
  rebuild instead. Clippy thus still has one slot per crate, and two
  worktrees alternating `cargo clippy` re-lint each other's crates. No
  `clippy.toml` exists, so the second key changes no lint configuration (a
  future one belongs at the root). These two and the lane follow a
  `cd` into another checkout. A child shell inherits them without the
  hook's record of what it exported, so the hook treats any value shaped
  like one of its own (a lane directory, a checkout's key) as its own; a
  hand pin is any other value. A branch that predates the wrapper gets
  neither, and so shares slots until it rebases. Cargo's own
  content-hash freshness (`-Zchecksum-freshness`) would make both keys
  unnecessary, but it is nightly-only.

**Scoped to dropset checkouts, never machine-wide.** A `chpwd` hook
re-evaluates on every directory change: inside the base repo or any
worktree under it all four are exported, and leaving unsets the ones the hook
set while they still hold its value (a value pinned by hand survives). The
keys are dropset paths, and another repo's intermediates do not belong in a
lane.

**A launched session gets its worktree's values, not the base's.** Every verb
launches from the base checkout and `claude -w` enters the worktree inside the
CLI, where no `chpwd` fires, so on its own the hook would hand every session
lane 0 and the base checkout's keys — the shared slot the keys exist to prevent.
Every launch therefore goes through `_dropset_claude_pooled`, which evaluates
the pool for the worktree it is about to start (`_dropset_cargo_pool <dir>`,
when that directory exists) and re-evaluates for the tab's own directory once
the session exits, however it exits. A worded tag's worktree would be created by
the CLI itself, after that point, and keep the base keys — one reason a worded
tag refuses at launch (`plan-sessions-and-gates.md` → "Session and worktree
naming").

### Lanes

One pool serializes every build through cargo's lock, and one build
cannot fill the machine: its tail is serial (the last large crate, the
link step; rustdoc runs one thread per crate), so one lane leaves the
machine about half idle, while a build directory per worktree overloads
it. Lanes are the middle: **`cargo_pool.lanes`** directories, a worktree on
lane *its issue number modulo the count* (a directory named `<n>`, or a
pre-rename `eng-<n>` / `ceo-<n>`), the base repo and any other name on
lane 0. Lane 0 is the `dropset` directory, so `lanes = 1` is the
single pool exactly.

**Both knobs are required, with no repo default.** The lane locks bound
how many builds run at once and `cargo_pool.build_jobs` bounds each build,
so the fleet's compiler ceiling is **lanes × jobs**. That budget belongs
to one machine, so the runtime config sets both. While the pool is on,
a launch with either unset or not a whole number of at least 1
refuses and names the key (`_dropset_fleet_knobs`; an inherited
`CARGO_BUILD_JOBS` still stands in for an unset job key), as an unset model
tier does. A bare shell with no lane count falls back to the single
pool, as it does for a malformed one. The values in use are 2 lanes and
8 jobs: two lanes at 16 jobs each (cores minus two) froze an 18-core
machine on every task start while the load probe still read green. A
committed `.cargo/config.toml` jobs bound is ruled out, since it would
bind CI runners and every other machine, and so is a `nice` wrapper
around cargo.

What a lane changes for a session: a worktree waits only on builds in
its own lane, so a full-tree lint or test in an odd-numbered worktree
does not queue an even-numbered worktree's build behind it.

The knob lives in the dev config's `[cargo_pool]` table, beside `enabled`.
Its costs:

- **Disk**: one dependency set per lane, roughly 46 GB each once rebuilt
  after the daily wipe. Between wipes a lane grows (see "Where a lane
  lives" below).
- **Cold builds**: each lane builds the dependency set once, the first
  time a session lands in it.
- **Memory**: each concurrent build carries its own spike (4–8 GiB). The
  load probe's memory check is the red that stops the next dispatch.
- **Dedup**: the per-checkout keys already rebuild workspace crates per
  worktree, so lanes lose only shared dependency artifacts.
- **Imbalance**: issue numbers modulo the count can put the busy sessions
  on one lane. Assignment stays this simple until the wait line shows the
  imbalance costs more than it saves.

**Calibrating it.** The digest's pool-lock wait line (measured per
waiting cargo, so it sees an imbalanced lane) says when to add a lane,
and the probe's memory-refusal count says when to drop one. A memory
refusal every day means one lane fewer: one config line, read at the next
`cd` into a checkout and by `cargo_lanes.py` at its next run.

**The off switch** is `[cargo_pool] enabled = false` in the dev config, read at
every `cd` into a checkout, so an edit takes effect at the next one.
All four then stay unset and cargo uses each checkout's own `target/`. A value
of any of them that is already exported wins over the default (for the lane and
the two keys, a value not shaped like the hook's own; see above). A pinned
`CARGO_TARGET_DIR` moves only the final artifacts: the lane stays the build dir
beside it, so leave the pool with the switch or a pinned build dir. CI never
sources the init, so its builds are unchanged.

**The Anchor build and the TUI's bots need no carve-out.** Anchor reads
the program keypair from `<target dir>/deploy/`, and `cargo build-sbf`
honors the build dir (measured: the intermediates stay in the lane, the
`.so` lands in the worktree), so both are the worktree's own. Two guards
stay for a **set** `CARGO_TARGET_DIR`, a hand pin or a shell from before
the split: `make program-keypair` (and the TUI's deploy action) stages the
key in that target dir's `deploy/` too, and `make tui-prebuild` copies the
bots from its `debug/` into the worktree's. Every `anchor build` the
Makefile or the TUI runs writes its outputs into the worktree's `target/`
whatever the target dir (the `.so` via `SBF_OUT_PATH`, the IDL via
`--idl` / `--idl-ts`).

**Cleaning.** `make clean` removes the worktree's own `target/` (plus its
`node_modules` and `.next`), never the pool; `close_session.py` runs it before
removing a worktree. Under the pool that `target/` holds the final artifacts
(about 8 MB after `make program`, more with the bots and node binaries) and,
until the editor joins, rust-analyzer's checks. **Never
`cargo clean` the pool from a worktree.** A bare `cargo clean` wipes the current
lane, the build of every worktree on it, and `cargo clean -p <crate>` is no
narrower than it looks: it removes that crate's slots for **every** checkout on
the lane, under their running builds (a likely cause of test binaries vanishing
mid-run). The worktree pruner frees no build artifacts, so the lanes are where
disk accumulates, and the daily wipe below is what bounds them.

### Where a lane lives, why it grows, and the daily wipe

A lane is a plain directory under the cargo home's `target/`:
`$CARGO_HOME/target/dropset` for lane 0, `…/dropset-<i>` for lane `i`.
Nothing creates it ahead of time. The directory-change hook exports
`CARGO_BUILD_BUILD_DIR` to the checkout's lane (its issue number modulo
`cargo_pool.lanes`, the base checkout on lane 0), and cargo creates the
directory on the first build into it. A lane is **serial** because cargo
locks its build directory for a build's length.

A lane **grows without bound**. The workspace wrapper keys every
workspace crate's artifacts by the checkout's path, so each worktree that
ever built on the lane leaves its own slots behind after its worktree is
gone. And a dependency bump leaves the old version's artifacts beside the
new, since cargo never removes what it no longer needs.

**The bound is a daily wipe.** The upkeep pass's `lanes` step
(`.claude/tools/cargo_lanes.py`) lists each lane and every non-lane entry under
the target root, with its size and whether a cargo build is running on it right
now. The build-queue read is the load probe's own, each cargo root attributed to
the entry its `CARGO_BUILD_BUILD_DIR` names (else its target dir, for a
pre-split shell). It removes every lane with no build running, and every
non-lane entry but a private target directory (below): the stale
two-hex-character directories of an older layout, a lane above the current
count, a `.wipe-` tombstone left by an interrupted wipe. A lane with a build
running is skipped and the line says so. A session that opened before the
pre-launch and started a build is the usual cause, and that lane waits for the
close-out wipe, or the upkeep wipe when there is none. **The wipe always
applies**: it is a cache clean, not a destructive item, so only a private
directory's orphan removal waits on a ticked item. A build the process table
missed fails and reruns; the lane is a cache. The `dev` pre-launch runs
upkeep, so a fresh day's `dev` triggers the wipe each development session. The
first build on each lane that day pays a cold dependency build of about five
minutes, and every later build is incremental.

**There are two wipes; the upkeep one is the backstop.** The
scheduler's close-out runs the same tool with `--apply` as the last
step of the fleet wind-down, after the roll-call and before the day
report (`fleet-winddown.md` → "The lane wipe"), the one moment every
lane is known idle. The upkeep wipe still covers a day with no
close-out, a lane the wind-down held, and anything built by hand
overnight.

**A private target directory is the one exception to either wipe.** A
session's private directory (`dropset-<n>` for its issue number; see "A
false error" below) is held while its issue lives or its status cannot
be read, so the close-out wipe, which passes no issue status
(`--closed-issues`), holds every one. An **orphan**, whose issue's status
type is completed or canceled (the worktree rule, never PR-merged), goes
at the upkeep wipe only through the lanes row's ticked `fix` item; until
then it is a `would remove` row. The closing session's own goes first, at
`close_session.py`'s Done or Canceled close, which removes it before the
worktree and reports the bytes freed. The prune is the backstop for a
session that never closed through the tool.

**By hand, the tool is safe any time.** The target root holds only the
lanes, the private directories and the debris listed above, all of it
build cache, so the tool with `--apply` can be run at any time; it holds
every private directory and costs one cold build per lane. Removing the
target root itself while no cargo runs also clears it, but deletes live
sessions' private directories too, so prefer the tool.
`rm -rf "$CARGO_BUILD_BUILD_DIR"` while no build runs still clears just the
current lane.

A session launched before an init change does not see the new variables
(see the shell-snapshot note under `session-secrets.md` → "Editing the
profile"). **A session launched before the build-dir split** still builds
with the lane as its target dir, so the race on a test's
`CARGO_BIN_EXE_<name>` stays open for it. It needs no action to keep
building: rebasing changes nothing it runs. To close the race, relaunch
the session (`issue <n>` resumes it) at a safe point; a plain tab picks
the split up on its next `cd`.

**A false error on code you just wrote** (a `no method named …`, an E0432 /
E0609 on a field or item another branch renames, or test binaries vanishing
mid-run) is a session whose keys are not its own, so a sibling's in-flight
rename fails its builds. Check with `printenv RUSTC_WORKSPACE_WRAPPER`: it must
name this worktree's `.claude/shell/rustc-workspace-wrapper`. When it names the
base checkout, or is unset (a branch that predates the wrapper), the remedy is a
**rebuild under the right key**, never a clean: prefix the session's cargo and
make commands with `RUSTC_WORKSPACE_WRAPPER=<w>` and
`CLIPPY_CONF_DIR=<worktree>`, `<w>` being the worktree's wrapper path above,
which compiles into this checkout's own slots. Failing that, give the session a
private `CARGO_BUILD_BUILD_DIR` (in a pre-split session, with
`env -u CARGO_TARGET_DIR` too): one cold build, no sibling can reach it. Name it
`$CARGO_HOME/target/dropset-<n>` for the issue number, the name the close and
the upkeep prune know. Never delete it by hand: the close does it. Its existence
is itself the signal that the pool misbehaved, so the session digest flags a
session whose Bash commands set it (`CARGO_BUILD_BUILD_DIR=`, or a pre-split
`CARGO_TARGET_DIR=` or `--target-dir`), and that flag outlives the directory.
Set it that way, not through an inherited environment, so the digest sees it.

**The editor is not in the pool.** VS Code launched from the Dock does
not inherit shell exports, so its rust-analyzer checks into each
worktree's `target/` with an unbounded job count.

### A binary an integration test runs

`CARGO_BIN_EXE_<name>` names this checkout's own binary, since the lane is the
build dir and the final artifacts stay in each checkout's `target/` (see the
lane bullet above); `.claude/tools/tests/test_shell_cargo_pool.py` repeats the
race against the hook's exports. The race stays open only in a session
launched before the build-dir split, whose lane is still its target dir. There
a test (the node's process tests, `node/tests/`) can run a sibling's build and
fail on output its own branch never prints: relaunch the session to close the
race, or re-run the test, which copies its own binary back first.

### Gate slots

Lanes bound compilation only. The merge gate (`verify_head.py --full`) and a
bare `make tools-tests` each hold one of `gate.slots` machine-wide slots
(default 4, `off` for none) for their whole run, waiting asleep while every slot
is held; a run nested in a holder inherits its slot through
`DROPSET_GATE_SLOT_HELD`. The mechanism, the wait line and the measured cores:
`docs/ci.md` → "Gate slots".

## The fleet verbs

- **`fleet down`** — the development session's wind-down listing
  (`.claude/tools/fleet_winddown.py`, read-only): In Review finishes, an In
  Progress PR waiting only on its checks finishes on green, everything else
  pauses, each live PR's mergeability, checks and queue entry beside it, then
  the three message texts the scheduler sends. The protocol starts at
  `fleet-winddown.md` → "The listing".

- **`fleet [go]`** — resume the whole **fleet**: one iTerm tab per
  in-flight Linear issue, each with `issue <n>` typed **and Enter
  pressed**, and each flagged green for attention. The batch counterpart
  to `issue <n>`, for after a machine restart — the loaded window
  becomes a to-attend list with nothing left to type.

  Each tab's `issue <n>` reads that session's own substrate marker, so a
  mixed fleet resumes on the right provider per session and `fleet` needs
  no substrate knowledge (`session-helpers.md` → "Substrate: which
  provider a session runs against").

  A bare `fleet` prints the plan and opens nothing; `fleet go` applies it.
  Read-only by default deliberately: one verb can open many tabs and
  resume many sessions, so seeing the list first is worth a word. Both
  pass the dispatcher's machine gate (below) with each session's class
  read back from its record; what it holds, `fleet go --over-budget`
  admits.

  Three things it gets right, and each is a reason it is a tool rather
  than a shell one-liner:

  - **In-flight means state *type* `started`**, not the state names —
    which covers **In Progress and In Review**, and In Review is
    load-bearing since a merged PR with outstanding follow-up stays
    there (see `linear-automation.md` → "The Linear state tracks the
    SESSION, not the PR"). Matching the type means a workflow rename
    cannot silently drop a session from the fleet. An In Review issue
    whose PR has merged is reopened too, and the roll-call marks it
    `PR merged, tail outstanding` (one GraphQL read of the branches;
    a failed read only drops the note).
  - **It skips an issue whose session is already open**, so it is safe
    to run twice. The signal is the iTerm session *name*, which carries
    the tag because `task` passes `-n <tag>` — so the two are coupled:
    if `task` ever stops setting a display name, this stops recognizing
    live sessions and starts double-resuming. An iTerm it cannot reach
    at all yields an **empty** live set, so `--apply` would open a
    duplicate tab per issue: visible, and cheap to close. The opposite
    default would resume nothing and print a clean summary, which is the
    failure nobody notices.
  - **The attention mark is driven from outside the tab.** A coprocess
    bound to a key can only ever reach its own session, so the launcher
    reads each new tab's `tty` back from the API and calls
    `iterm-attend.sh --tty <path> --mark`. `--mark` *sets* green rather
    than toggling: a toggle's outcome depends on the tab's history, and
    a launcher wants green, not "the other one".

  The deterministic half — the Linear query, the tag derivation, the
  already-live check, the tab driving — is the committed tool
  `.claude/tools/fleet_resume.py`; `fleet` is the thin verb over it, per
  the skill-tooling convention.

  **A scheduler session's dispatch opens a TAB, never a window.**
  `.claude/tools/session_dispatch.py` is the dispatch arm — it types a
  ready task's verb into a new tab, authorized by the operator's yes
  exactly as `fleet go` is. The tab lands in the **dispatching session's
  own window**: the operator drives the fleet from one window, so a
  dispatched session has to appear beside the scheduler that
  started it rather than as another window to find; `iterm_api` has no
  `open_window` op. **A dispatched `fleet` opens no tab at all**: the
  dispatcher runs `fleet_resume.py` in process, so its roll-call prints
  into the scheduler's own session and the sessions it resumes open as
  tabs beside it. The operator's own typed `fleet go` is unchanged.

  Two properties worth keeping when editing it. It takes **several verbs
  in one call**, separated by a bare `+`, for one driver round trip
  instead of one per tab — and it validates every verb before opening
  anything, so a batch with one typo dispatches nothing rather than half
  of itself (a *held* verb is different — see the machine gate below).
  And it still **never types into the current session**: when iTerm
  cannot be driven it prints the verbs for the operator to run by hand.
  That hazard — a launch verb typed into a session already running
  something — is what the failure path guards.

  **The machine gate.** Before any tab opens
  the dispatcher classes each verb, an `issue <n>` by the role its
  marker records or else its title token names — an architect,
  `schedule` and `fleet` **free**, a task **building**, a chore building
  only when its issue body names a build or deploy command in code
  (`make`, `cargo`, `anchor`, `docker`, or a localnet), unreadable
  reading as building, `--class` overriding — and reads
  `machine_load.py` before each placement.
  It admits what fits and prints each other verb as `held` with the
  number that refused it, plus what would free a slot; unlike a typo, a
  held verb is valid, so a partial batch is correct here. A refusal on
  the pool-lock wait is re-probed once first (the probe is one
  snapshot). The load limit holds builders only; kernel pressure and the
  memory reserve hold every class. Every slot, free or building, spends
  the same `fleet.total`. An architect also spends one of
  `fleet.n_agents.plan` and a task one of `fleet.n_agents.task`, counted
  from live, issue-keyed `.class` records (an architect's `.tier` reads
  `advisor`, a task's is absent), plus those
  the batch already admitted and any gate reserved inside the reservation
  TTL (the ledger names them);
  the `issue resume` picker, whose role is unknown at dispatch, is exempt.
  A held one prints `architects (N of C)` or `tasks (N of C)`
  and a held architect names the idle architects whose issue is handed
  off. The roll-call ends with `clients N of T (builders B, free F)`,
  then `, architects A of C, tasks A of C` before the closing parenthesis.
  `--over-budget` admits past the machine checks and the two caps;
  the total has no
  override but the config, and a probe with no reading (exit 3) leaves
  the total alone binding, said aloud — unless the total is itself
  unset, which holds the batch and names the variable. The class
  is recorded as `<key>.class` beside the substrate marker: the
  dispatcher writes a chore's, and the launcher stamps
  `<class> <claude pid>` from a subshell that then `exec`s `claude`, so
  the probe counts sessions by class and a resume reads the class back.

  **Three bounds, one total.** Every Claude session carries its own
  overhead, so `fleet.total` bounds all of them together. Plan agents
  draw on the operator's attention, so `fleet.n_agents.plan` (default 4,
  alias `fleet.architect_total`) is a target the operator keeps: while
  fewer are live and an unblocked design is in Todo, the scheduler
  launches one ahead of a task, and its dispatch line says how many are
  live against it. Task agents draw on build and test resources, so
  `fleet.n_agents.task` (default 16) is the count the scheduler keeps
  live while unblocked Todo tasks exist, and the one at which the launch
  gate and the dispatch probe refuse another task; a launch is still held
  on load and memory. Chores draw on neither: they are dispatched from
  what is left under the total once both targets are met or have nothing
  to launch, and are never held to make room. A target set below the live
  count stops nothing; no session of that kind launches until the count
  falls under it. A process table that cannot be read holds every architect
  but never a task, which counts only what the batch and the ledger placed.
  Both have defaults, so no launch refuses a missing key,
  and a changed value reaches a session at its next launch.

  **A blocked issue is held before the machine gate.** Just before the
  tabs open, the dispatcher re-reads each issue-keyed verb's blocking
  edges live from Linear and prints `held  <verb>: blocked by <ids>`
  for any with an open blocker, so an edge placed while the dispatch
  was being decided still binds; `--over-budget` never lifts it. The
  edge read is bounded and paged as the board listing's is: an issue
  with more edges than one page has the rest read to the end, never
  judged from the first page. An unreadable read (no `DROPSET_LINEAR_API_KEY`,
  Linear down, a completion that fails) admits the batch with a note,
  never halting the fleet.

  **Neither caller moves the operator's view.** iTerm selects every tab
  it creates, which would pull the operator out of whatever session they
  were reading. Typing needs no focus —
  `async_send_text` reaches an unselected session — so `open_tabs`
  captures the window's selected tab before creating anything,
  re-selects it after every create (the steal then lasts one round trip,
  not the batch) and once more on the way out, failure path included,
  without raising the window. The selected tab, not the caller's (that
  is only the fallback when no selection is known): the caller is the
  planning tab, and restoring it would pull an operator reading some
  other tab onto it. iTerm's API has no create-unselected
  option, so the one-round-trip flash is the floor. A refused re-select
  is reported as `focus_restored: false` and never fails the batch: the
  commands were typed, and a not-ok answer would put them in the retry
  set and double them. Since both callers go through `open_tabs`, so
  would any future one.

  **New tabs land just before the daily-role tabs resting last** (the curator's
  last, the scheduler's beside it), by creation index
  (`async_create_tab(index=…)`) rather than a later reorder, so the curator tab
  stays where `Cmd-9` reaches it. iTerm has no tab pin or fixed-index facility
  to use instead. While the reorderer runs, a daily-role tab that is not in the
  last run is in an attention group, and the default append is then already the
  resting order.

  **Every tab either launcher opens gets the green Attend mark**
  (`iterm_api.mark_attention`, the same `iterm-attend.sh --mark` the
  operator's shortcut applies), so a dispatched or resumed session reads
  as waiting until visited. It clears exactly as a hand-set mark does —
  including on the session's own next paint, so a verb launched with a
  kick-off prompt may clear it on its first `UserPromptSubmit`.

  **No AppleScript.** iTerm is driven through its Python API via the
  shared `.claude/tools/iterm_api.py`, the one owner of iTerm automation
  in this repo; never add an AppleScript caller. The library is
  not stdlib and is not installed: iTerm ships a Python environment
  carrying it, so `iterm_api` stays importable from ordinary `python3`
  and shells out to that interpreter for the calls that need it, one
  JSON request in and one JSON response out.

  **The apply path's effect is not unit-testable** (asserting it would
  mean opening tabs in a live window and resuming real work sessions),
  and it is **not** covered by a mock, which would only assert that the
  module's idea of the API is self-consistent. What is asserted
  instead is the positional contract between the two halves — one tty
  per command, in order, gaps preserved — since a short response would
  otherwise shift every tag/tty pairing by one.
