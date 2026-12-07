<!-- cspell:word Zchecksum -->

# The cargo pool and the fleet

## The cargo pool

`.claude/shell/init.zsh` exports four variables (`_ds_cargo_pool`) whenever
the shell is inside a dropset checkout, so every cargo there pools its
compile load with no Makefile or CI in the loop. Cargo reads them from the
environment, and every session verb `cd`s into the repo before launching,
so the session — and every Bash command its agent runs — inherits the pool
(the launcher re-points it at the session's worktree first; see below).

- **`CARGO_TARGET_DIR`** is the checkout's **lane** (see "Lanes" below):
  `$CARGO_HOME/target/dropset` for lane 0 and `…/dropset-<lane>` for the
  others (Cargo home defaults to `~/.cargo`), beside the registry. A few
  build directories for every worktree, so dependencies compile once per
  lane instead of per worktree (20–30 GB each). Dependency artifacts from
  different branches coexist, because
  cargo keys each by its exact version and features; the final binaries it
  copies to the top of `debug/` or `release/` are last-build-wins (see the
  carve-outs below). Cargo locks the directory for
  each compile's length, so two worktrees building at once in one lane
  take turns at full width. The only visible change is cargo's one-line
  `Blocking waiting for file lock on …` message. **The lock covers
  compilation only**: `cargo test` releases it before running its
  doctests (measured), so a doctest compiles (rustdoc) against the
  lane's artifacts while a sibling builds. Distinct per-checkout slots
  keep a sibling's build out of them, but a slot deleted under a
  doctest fails it: a sibling's `cargo clean -p` gives
  `extern location … does not exist` (measured). The `E0463` form
  appears in session logs, on a transitive crate or on rustdoc's
  compile of the crate itself with the rlib untouched, and was not
  reproduced. Its one known site, rustdoc compiling `dropset_indexer`
  under `Doc-tests dropset_indexer`, is off the plain `cargo test` that
  `make test` runs: that crate holds no doctest, so its manifest sets
  `doctest = false` (a doctest added there needs the pass back on). An
  explicit `cargo test --doc` overrides the flag and still compiles it
  (measured). The writer is still not found, so another library crate
  depending on the SDK can fail the same way. `E0463` stays the only
  form `verify_head.py` retries, by re-running `cargo test --doc` less
  every crate whose lib sets `doctest = false` (read from
  `cargo metadata`; unreadable metadata skips none), and its verdict
  line then records the lane, the key and each missing crate
  (`race=lane:…,key:…,crate:…`), the evidence for a reproduction
  spike. A key naming another checkout points at a shared key; one
  naming its own checkout means the writer is not yet found.
- **`CARGO_BUILD_JOBS`** comes from the runtime config, **required**
  like the lane count (see "Lanes" below): the hook no longer derives
  it. Exported, it also bounds any cargo outside the lock.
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
  hand pin is any other value. A
  branch that predates the wrapper gets neither, and so keeps the old
  sharing until it rebases. Cargo's own content-hash freshness
  (`-Zchecksum-freshness`) would retire both keys, but it is nightly-only.

**Scoped to dropset checkouts, never machine-wide.** A `chpwd` hook
re-evaluates on every directory change: inside the base repo or any
worktree under it all four are exported, and leaving unsets the ones the hook
set while they still hold its value (a value pinned by hand survives). In
another Anchor repo the pool
would be actively harmful: Anchor reads the program keypair from the
target directory's `deploy/` and creates a random one when it is missing,
so `anchor keys sync` would re-key that repo.

**A launched session gets its worktree's values, not the base's.** Every verb
launches from the base checkout and `claude -w` enters the worktree inside the
CLI, where no `chpwd` fires, so on its own the hook would hand every session
lane 0 and the base checkout's keys — the shared slot the keys exist to prevent.
Every launch therefore goes through `_ds_claude_pooled`, which evaluates the
pool for the worktree it is about to start (`_ds_cargo_pool <dir>`, when that
directory exists) and re-evaluates for the tab's own directory once the session
exits, however it exits. A fresh `task` once bypassed it and launched on the
base keys. A worded tag's worktree would be created by the CLI itself, after
that point, and its session would keep the base keys — one reason `issue` and
every role's start refuse a word at launch (see
`architect-sessions-and-gates.md` → "Architect sessions: temporary worktree, no
PR").

### Lanes

One pool serializes every build through cargo's lock, and one build
cannot fill the machine: its tail is serial (the last large crate, the
link step; rustdoc runs one thread per crate). Measured with one lane, the
machine sat about half idle at load 12–17 on 18 cores with 9–11 cargo
invocations waiting. Before the pool, six per-worktree target
directories ran six builds at once (load 160). Lanes are the middle:
**`DS_CARGO_LANES`** directories, a worktree on lane
*its issue number modulo the count* (a directory named `<n>`, or a
pre-rename `eng-<n>` / `ceo-<n>`), the base repo and any other name on
lane 0. Lane 0 is the original `dropset` directory, so
`DS_CARGO_LANES=1` is the single pool exactly, and adopting lanes strands
no existing build.

**Both knobs are required, with no repo default.** The lane locks bound
how many builds run at once and `CARGO_BUILD_JOBS` bounds each build,
so the fleet's compiler ceiling is **lanes × jobs**. That budget belongs
to one machine, so the runtime config sets both. While the pool is on,
a launch with either unset or not a whole number of at least 1
refuses and names the variable (`_ds_fleet_knobs`), as an unset model
tier does. A bare shell with no lane count falls back to the single
pool, as it does for a malformed one. The values carried over are 2 and 8.

*Why the defaults were retired (measured 2026-10-28).* The hook used
to set jobs to the cores minus two: 16 on an 18-core machine (6
performance, 12 efficiency). With the old default of two lanes, one
task's start beside a sibling's build ran up to 32 `rustc` processes,
on top of Docker and the frontend. The machine froze on each task start
while the load probe still read green. The operator pinned
`CARGO_BUILD_JOBS=8` in the profile, and the repo had no record of it.
A committed `.cargo/config.toml` jobs bound was rejected because it
would bind CI runners and every other machine. A `nice` wrapper around
cargo was cut outright.

What a lane changes for a session: a worktree waits only on builds in
its own lane, so a full-tree lint or test in an odd-numbered worktree
no longer queues an even-numbered worktree's build behind it. Within a
lane, waiting is unchanged.

The knob lives in the untracked runtime config, beside `DS_CARGO_POOL`.
Its costs:

- **Disk**: one dependency set per lane — the single pool measured 46 GB,
  so two lanes are about 92 GB once each has rebuilt after the daily
  wipe. Between wipes a lane grows (see "Where a lane lives" below).
- **Cold builds**: each lane builds the dependency set once, the first
  time a session lands in it.
- **Memory**: each concurrent build carries its own spike (4–8 GiB) on a
  machine that already runs at 39–43 GiB of 48. The load probe's memory
  check is the red that stops the next dispatch.
- **Dedup**: the per-checkout keys already rebuild workspace crates per
  worktree, so lanes lose only shared dependency artifacts.
- **Imbalance**: issue numbers modulo the count can put the busy sessions
  on one lane. Assignment stays this simple until the wait line shows the
  imbalance costs more than it saves.

**Calibrating it.** The digest's pool-lock wait line (measured per
waiting cargo, so it sees an imbalanced lane) says when to add a lane,
and the probe's memory-refusal count says when to drop one. A memory
refusal every day means one lane fewer: one config line, read by shells
opened after the edit (an open tab keeps its old count until it re-sources
the config).

**The off switch** is `DS_CARGO_POOL=0` in the runtime config, set
**before** the line that sources the init (set later, it takes effect at
the next `cd`). All four then stay unset
and everything behaves as before. A value of any of them that is
already exported wins over the default (for the lane and the two keys, a
value not shaped like the hook's own; see above). CI never sources the
init, so its builds are unchanged.

**Two carve-outs: the Anchor build and the TUI's bots.** Anchor reads the
program keypair from `<target dir>/deploy/` and no flag overrides that path, and
by default it also writes the `.so` and IDL there. A lane's `deploy/` has
no per-branch fingerprint. So `make program-keypair` (and the TUI's deploy
action) stages `keys/AAAA.json` in the current lane's `deploy/` as well as
the worktree's. That key is the same localnet file for every worktree, so
sharing it is harmless, and each lane gets it on its first stage. Every
`anchor build` the Makefile or the TUI runs also writes its outputs back
into the worktree's own `target/` (the `.so` via `cargo build-sbf`'s
`SBF_OUT_PATH`, the IDL via `--idl` / `--idl-ts`), where the litesvm tests
and the TUI read them. `make tui-prebuild` likewise copies the maker and
taker bots from the lane's `debug/`, which every build in that lane
overwrites, into the worktree's `target/debug/`, where the TUI execs them.
One narrow window remains in both: cargo releases the lock when the build
exits, just before the copy, so a second worktree in the lane relinking
the same artifact in that instant can hand this one its build. It is rare,
since the other build must finish its own compile first; a rebuild clears
it. **A hand-typed `anchor build` gets none of this.** Go through
`make program`, or run it as `env -u CARGO_TARGET_DIR anchor build`.

**Cleaning.** `make clean` removes the worktree's own `target/` (plus its
`node_modules` and `.next`), never the pool; `close_session.py` runs it
before removing a worktree. Under the pool that `target/`
holds the Anchor outputs, the copied bots and, until the editor joins,
rust-analyzer's checks. **Never `cargo clean` the pool from a
worktree.** A bare `cargo clean` wipes the current lane, the build of
every worktree on it, and `cargo clean -p <crate>` is no narrower than it
looks: it removes that crate's slots for **every** checkout on the lane,
under their running builds (a likely cause of the "test binaries
vanished" failure). The worktree pruner frees no build artifacts, so the
lanes are where disk accumulates, and the daily wipe below is what bounds
them.

### Where a lane lives, why it grows, and the daily wipe

A lane is a plain directory under the cargo home's `target/`:
`$CARGO_HOME/target/dropset` for lane 0, `…/dropset-<i>` for lane `i`.
Nothing creates it ahead of time. The directory-change hook exports
`CARGO_TARGET_DIR` to the checkout's lane (its issue number modulo
`DS_CARGO_LANES`, the base checkout on lane 0), and cargo creates the
directory on the first build into it. A lane is **serial** because cargo
locks its target directory for a build's length.

A lane **grows without bound**. The workspace wrapper keys every
workspace crate's artifacts by the checkout's path, so each worktree that
ever built on the lane leaves its own slots behind after its worktree is
gone. And a dependency bump leaves the old version's artifacts beside the
new, since cargo never removes what it no longer needs. Measured
2026-10-28: lane 0 at 101 GiB, lane 1 at 42 GiB.

**The bound is a daily wipe.** The upkeep pass's `lanes` step
(`.claude/tools/cargo_lanes.py`) lists each lane and every non-lane entry
under the target root, with its size and whether a cargo build is running
on it right now. The build-queue read is the load probe's own, each
cargo root attributed to the entry its `CARGO_TARGET_DIR` names. It
removes every lane with no build running, and every non-lane entry but a
private target directory (below): the stale two-hex-character
directories of an older layout, a lane above the current count, a
`.wipe-` tombstone left by an interrupted wipe. A lane
with a build running is skipped and the line says so. A session that
opened before the pre-launch and started a build is the usual cause, and
that lane waits for the close-out wipe that evening, or the next
morning's when there is none. **The wipe applies whether or not upkeep
is armed** (operator direction, 2026-10-30): it is a cache clean,
not a destructive item, so
`DS_UPKEEP_ARMED` gates only the worktree prune. A build the process
table missed fails and reruns; the lane is a cache.
The `schedule` pre-launch runs upkeep, so a bare `schedule` triggers the wipe
each morning. The first build on each lane that day pays a cold
dependency build of about five minutes, and every later build is
incremental. The localnet program keypair in the lane's `deploy/` is
re-staged from the committed file by `make program-keypair`, which
`make program`, `make idl`, `make tui-prebuild` and the other program
targets run first.

**There are two wipes; the morning one is the backstop.** The
scheduler's close-out runs the same tool with `--apply` as the last
step of the fleet wind-down, after the roll-call and before the day
report (`fleet-winddown.md` → "The lane wipe"), the one moment every
lane is known idle. The morning wipe still covers a day with no
close-out, a lane the wind-down held, and anything built by hand
overnight.

**A private target directory is the one exception to either wipe.** A
session's private directory (`dropset-<n>` for its issue number; see "A
false error" below) is held while its issue lives or its status cannot
be read, so the close-out wipe, which passes no issue status
(`--closed-issues`), holds every one. An **orphan**, whose issue's status
type is completed or canceled (the worktree rule, never PR-merged), goes
at the morning wipe only when upkeep is armed. Disarmed, it is a
`would remove` row. The closing session's own goes first, at
`close_session.py`'s Done or Canceled close, which removes it before the
worktree and reports the bytes freed. The prune is the backstop for a
session that never closed through the tool.

**By hand, the tool is safe any time.** The target root holds only the
lanes, the private directories and the debris listed above, all of it
build cache, so the tool with `--apply` can be run at any time; it holds
every private directory and costs one cold build per lane. Removing the
target root itself while no cargo runs also clears it, but deletes live
sessions' private directories too, so prefer the tool.
`rm -rf "$CARGO_TARGET_DIR"` while no build runs still clears just the
current lane.

**Adopting it, once.** A session launched before the init change does not see
the variables (see the shell-snapshot note under `session-secrets.md` → "Session
secrets"), so the pool fills as sessions relaunch. The first build into an empty
lane is a full cold build. Each existing worktree's own `target/` is dead weight
once its session runs pooled; delete it with `make clean` in that worktree.

**A false error on code you just wrote** (a `no method named …`, an
E0432 / E0609 on a field or item another branch renames, or test binaries
vanishing mid-run) is a session whose keys are not its own. A launch keys
its session through `_ds_claude_pooled`; before that existed, a fresh
`task` handed its session the **base** checkout's keys, so every such
session shared one slot set and a sibling's in-flight rename failed
builds in all of them. Check with `printenv RUSTC_WORKSPACE_WRAPPER`: it
must name this worktree's `.claude/shell/rustc-workspace-wrapper`. When it
names the base checkout, or is unset (a branch that predates the wrapper),
the remedy is a **rebuild under the right key**, never a clean: prefix the
session's cargo and make commands with `RUSTC_WORKSPACE_WRAPPER=<w>` and
`CLIPPY_CONF_DIR=<worktree>`, `<w>` being the worktree's wrapper path
above, which compiles into this checkout's own slots. Failing that, give the
session a private `CARGO_TARGET_DIR` (or `env -u CARGO_TARGET_DIR`, the
worktree's own `target/`): one cold build, no sibling can reach it. Name it
`$CARGO_HOME/target/dropset-<n>` for the issue number, the name the close
and the upkeep prune know. Never delete it by hand: the close does it. Its
existence is itself the signal that the pool misbehaved, so the session
digest flags a session whose Bash commands set it (`CARGO_TARGET_DIR=`
or `--target-dir`), and that flag outlives the directory. Set it that
way, not through an inherited environment, so the digest sees it.

**The editor is not in the pool yet.** VS Code launched from the Dock does
not inherit shell exports, so its rust-analyzer still checks into each
worktree's `target/` with an unbounded job count. A follow-up task hands it
the same values and bounds its checks. Until that lands, the pool is not
complete.

## The fleet verbs

- **`fleet down`** — the evening's wind-down listing
  (`.claude/tools/fleet_winddown.py`, read-only): In Review finishes,
  everything else pauses, each live PR's mergeability and queue entry
  beside it, then the two message texts the scheduler sends. The
  protocol is `fleet-winddown.md`.

- **`fleet [go]`** — resume the whole **fleet**: one iTerm tab per
  in-flight Linear issue, each with `issue <n>` typed **and Enter
  pressed**, and each flagged green for attention. The batch counterpart
  to `issue <n>`, for after a machine restart — the loaded window
  becomes a to-attend list with nothing left to type.

  Because each tab types `issue <n>`, which reads that session's own
  substrate marker, a **mixed fleet** of Bedrock and subscription sessions comes
  back on the right provider per session — and `fleet` itself needs no
  substrate knowledge at all.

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
  started it rather than as another window to find. That is an operator
  ruling of 2026-09-10, made on seeing two resumes arrive as separate
  windows, and it **reverses** an earlier "one iTerm window per session
  is load-bearing" rule that this doc, the `schedule` skill and the tool's
  own docstring all used to state. The reversal retired
  `iterm_api.open_window` outright, since the dispatcher was its only
  caller and the launcher already opened tabs. **A dispatched `fleet`
  opens no tab at all**: the dispatcher runs `fleet_resume.py` in
  process, so its roll-call prints into the scheduler's own session and
  the sessions it resumes open as tabs beside it — the tab driver's
  window-create fallback once put a dispatched `fleet go` in a window of
  its own. The operator's own typed `fleet go` is unchanged.

  Two properties worth keeping when editing it. It takes **several verbs
  in one call**, separated by a bare `+`, for one driver round trip
  instead of one per tab — and it validates every verb before opening
  anything, so a batch with one typo dispatches nothing rather than half
  of itself (a *held* verb is different — see the machine gate below).
  And it still **never types into the current session**: when iTerm
  cannot be driven it prints the verbs for the operator to run by hand.
  That hazard — a launch verb typed into a session already running
  something — is what the failure path guards, and it was never what the
  window-per-session rule bought.

  **The machine gate replaces the session count.** Before any tab opens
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
  the same `DS_FLEET_TOTAL`. An architect also spends one of the
  optional `DROPSET_FLEET_ARCHITECT_TOTAL`, counted from live,
  issue-keyed `.class` records whose `.tier` reads `advisor`, plus those
  the batch already admitted; a held one prints `architects (N of C)`
  and names the idle architects whose issue is handed off. The roll-call
  ends with `clients N of T (builders B, free F)`, and with that cap set
  `, architects A of C` before the closing parenthesis.
  `--over-budget` admits past the machine checks and the architects'
  cap; the total has no
  override but the config, and a probe with no reading (exit 3) leaves
  the total alone binding, said aloud — unless the total is itself
  unset, which holds the batch and names the variable. The class
  is recorded as `<key>.class` beside the substrate marker: the
  dispatcher writes a chore's, and the launcher stamps
  `<class> <claude pid>` from a subshell that then `exec`s `claude`, so
  the probe counts sessions by class and a resume reads the class back.

  **A blocked issue is held before the machine gate.** Just before the
  tabs open, the dispatcher re-reads each issue-keyed verb's blocking
  edges live from Linear and prints `held  <verb>: blocked by <ids>`
  for any with an open blocker, so an edge placed while the dispatch
  was being decided still binds; `--over-budget` never lifts it. The
  edge read is bounded and paged as the board listing's is: an issue
  with more edges than one page has the rest read to the end, never
  judged from the first page. An unreadable read (no `LINEAR_API_KEY`,
  Linear down, a completion that fails) admits the batch with a note,
  never halting the fleet.

  **Neither caller moves the operator's view.** iTerm selects every tab
  it creates, so a dispatch or a fleet resume used to pull the operator
  out of whatever session they were reading. Typing needs no focus —
  `async_send_text` reaches an unselected session — so `open_tabs`
  captures the window's selected tab before creating anything,
  re-selects it after every create (the steal then lasts one round trip,
  not the batch) and once more on the way out, failure path included,
  without raising the window. The selected tab, not the caller's (that
  is only the fallback when no selection is known): the caller is the
  planning tab, and restoring that pulled an operator reading some other
  tab onto it. iTerm's API has no create-unselected
  option, so the one-round-trip flash is the floor. A refused re-select
  is reported as `focus_restored: false` and never fails the batch: the
  commands were typed, and a not-ok answer would put them in the retry
  set and double them. Since both callers go through `open_tabs`, so
  would any future one.

  **New tabs land just left of the daily-role tabs resting at the right
  edge** (the scheduler's outermost, the curator's beside it), by
  creation index (`async_create_tab(index=…)`) rather than a later
  reorder, so the planning tab stays where `Cmd-9` reaches it. iTerm
  has no tab pin or fixed-index facility to use instead. While the
  reorderer runs, a daily-role tab that is not at the edge is in an attention
  group, and the default append is then already the resting order.

  **Every tab either launcher opens gets the green Attend mark**
  (`iterm_api.mark_attention`, the same `iterm-attend.sh --mark` the
  operator's shortcut applies), so a dispatched or resumed session reads
  as waiting until visited. It clears exactly as a hand-set mark does —
  including on the session's own next paint, so a verb launched with a
  kick-off prompt may clear it on its first `UserPromptSubmit`.

  **No AppleScript.** iTerm is driven through its Python API via the
  shared `.claude/tools/iterm_api.py`, the one owner of iTerm automation
  in this repo. This tool and `session_dispatch.py` were the only two
  AppleScript callers, and consolidating them retired the language from
  the toolbox rather than leaving a second copy to drift. The library is
  not stdlib and is not installed: iTerm ships a Python environment
  carrying it, so `iterm_api` stays importable from ordinary `python3`
  and shells out to that interpreter for the calls that need it, one
  JSON request in and one JSON response out.

  **The apply path's effect is still not unit-testable** (asserting it
  would mean opening tabs in a live window and resuming real work
  sessions). This used to be covered indirectly by compiling the emitted
  AppleScript with `osacompile`; there is no analogue for a Python API
  call, and it is **not** replaced by a mock, which would only assert
  that the module's idea of the API is self-consistent. What is asserted
  instead is the positional contract between the two halves — one tty
  per command, in order, gaps preserved — since a short response would
  otherwise shift every tag/tty pairing by one.
