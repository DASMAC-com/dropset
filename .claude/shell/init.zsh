#!/usr/bin/env zsh
# cspell:word extendedglob
# cspell:word localoptions
# cspell:word localtraps
# cspell:word unfunction
# cspell:word ncpu
# cspell:word uuidgen
# cspell:word noxtrace
# cspell:word noverbose
# cspell:word PYTHONUNBUFFERED
#
# Dropset session helpers — source this from ~/.zshrc:
#
#   [[ -r ~/repos/dropset/.claude/shell/init.zsh ]] &&
#     source ~/repos/dropset/.claude/shell/init.zsh
#
# Source the BASE checkout's copy, mirroring how Claude Code resolves
# settings.local.json: exactly one live version exists, and the copy inside any
# worktree is inert. Guard the line so a moved or missing checkout costs a
# no-op rather than a broken shell.
#
# WHY THIS FILE EXISTS. Every helper below used to live only as a reference
# implementation in docs/conventions/local-integrations.md that the operator
# hand-copied into an untracked ~/.zshrc — the same failure class as a guard
# hook with no wiring: documented, executable nowhere, drifting silently with
# nobody able to see the drift. One of those copies had been wrong the whole
# time (see `schedule` below). Committing the functions makes the doc describe
# something that actually runs.
#
# WHAT CANNOT RIDE THIS FILE: the guard hooks' settings.json wiring. That is
# JSON read by the harness, not shell read by zsh, so sourcing this changes
# nothing about it — `make hook-wiring` remains the answer there.
#
# SECRETS BOUNDARY. This file is committed, so it carries no real 1Password
# coordinates — only the placeholder shapes. `_dropset_secrets` resolves the real
# vault and item names from an untracked file outside the repo (see below).
# op:// references are pointers rather than values, so naming them here would
# not leak a credential, but it would publish the layout of a personal secret
# store into permanent git history, which is exactly what the convention keeps
# out.
#
# CONTRACT: sourced, never executed. The helpers must change the calling
# shell's directory and environment, which a subshell could not do.

if [[ -n "$BASH_VERSION" ]]; then
  # `echo … >&2`, not `print -u2`: `print` is a zsh builtin, so under bash the
  # message explaining the problem would itself fail with "print: command not
  # found". The guard still worked either way — bash parses command by command,
  # so it returns before reaching the zsh-only expansion below — but it worked
  # without ever telling the operator why.
  echo 'dropset shell helpers: zsh only' >&2
  return 1 2>/dev/null || exit 1
fi

# The shell framework's own auto-title is off, set before anything else here
# runs so a profile that sources this file above the framework's source line
# needs no line of its own. Nothing here needs a framework (the one hook is zsh's `add-zsh-hook`).
DISABLE_AUTO_TITLE=true

# The repo root, derived from this file's own location rather than hardcoded,
# so a checkout at a different path needs no edit. `%x` is the sourced file;
# `:A` resolves it absolutely through symlinks; three `:h` climb
# .claude/shell/init.zsh back to the repo root.
_DROPSET_REPO="${${(%):-%x}:A:h:h:h}"
# The bounded-read wrapper (`_dropset_op_read`) beside THIS file, fixed at source
# time, so the reads never depend on `_DROPSET_REPO` naming a checkout that has it.
_DROPSET_RUN_BOUNDED="$_DROPSET_REPO/.claude/tools/run_bounded.py"
# The dev config reader beside THIS file, fixed the same way. The config itself
# is `.claude/config/dev.toml` in the base checkout (untracked; its keys are the
# rows of `.claude/config/dev.manifest.json`), never the environment.
_DROPSET_DEV_CONFIG="$_DROPSET_REPO/.claude/tools/dev_config.py"

# Internal: READ DEV CONFIG KEYS $@ into the caller's variables, at the point
# of use, each named as the reader names it (`fleet.total` -> `fleet_total`).
# The caller declares them `local` first: zsh's dynamic scope lands each
# assignment in the caller's locals, and nothing is exported, so no child
# inherits config. The reader's output is evaluated WHOLE, never line by line,
# since a quoted value may span lines. A failed read (no file, a malformed one,
# a key the manifest does not know) prints the reader's one-line error, which
# names the key and never a value, and returns 1 with nothing assigned.
_dropset_cfg() {
  local _dropset_cfg_out
  _dropset_cfg_out="$(command python3 "$_DROPSET_DEV_CONFIG" shell "$@")" || return 1
  eval "$_dropset_cfg_out"
}

# Sourcing a WORKTREE's copy would make every helper below treat that worktree
# as the base repo — `cdds` lands in it, `issue <n>` looks for worktrees nested
# inside it. It fails quietly and plausibly, which is the worst way to fail, so
# say it out loud. (The file is identical in every checkout; only which copy
# gets sourced matters.)
if [[ "$_DROPSET_REPO" == */.claude/worktrees/* ]]; then
  print -u2 "dropset shell helpers: sourced from a worktree copy" \
    "($_DROPSET_REPO) — source the base checkout's copy instead"
fi

# THE CARGO POOL: every cargo in a dropset checkout — the base repo or any
# worktree under it — shares one of a few build directories (the lanes, below)
# and runs at most `CARGO_BUILD_JOBS` compilers, a bound the hook exports from
# `cargo_pool.build_jobs`. A `chpwd` hook, not a lazy call
# like `_dropset_secrets`, because the point is that every shell in a checkout has
# it — a plain tab, a session, and every Bash command a session's agent runs
# (the launcher evaluates it for the session's worktree, so the client inherits
# it) — with no Makefile in the loop.
# Unbounded, each worktree's cargo planned for the whole machine and kept its
# own 20–30 GB target/ tree; shared, dependencies compile once, cargo's lock on
# the directory makes concurrent builds take turns, and the job bound caps
# anything outside that lock.
#
# SCOPED TO DROPSET, never machine-wide: the keys are dropset checkout paths,
# and another repo's intermediates have no business in a dropset lane. Leaving
# a checkout unsets only what the hook itself exported, so a value pinned by
# hand survives.
#
# `[cargo_pool] enabled = false` in the dev config turns it off, read at every
# directory change into a checkout. An already-exported value of any variable it
# sets wins (for the lane and the per-checkout keys, one not shaped like the
# hook's own), the same
# override shape as `_dropset_secrets`. The directory sits under Cargo
# home, beside the registry, so it is cleaned with the rest of Cargo's state,
# and the startup pass wipes every idle lane daily (`cargo_lanes.py`).
# See docs/conventions/fleet-and-cargo-pool.md → "Where a lane lives, why it
# grows, and the daily wipe".
# Each variable the hook exported, mapped to the value it exported. Leaving a
# checkout unsets a variable only while it still holds that value, so a pin
# made by hand after the export survives too. Declared, never reset:
# `_dropset_reload_init` re-sources this file after a pull, and emptying the map
# then would orphan the exports it owns.
typeset -gA _DROPSET_CARGO_POOL_OWNED
# Whether value $2 of per-checkout variable $1 has a shape the hook itself
# exports: a lane directory for the target dir; otherwise the base repo or one
# worktree, plus the wrapper's path for the wrapper key. A child shell inherits
# the variables but not the map (zsh cannot export one), so the shape is how it
# tells an inherited value from a hand pin.
_dropset_cargo_pool_keyed() {
  local root="$2" rest
  # The lane is the build dir; a lane-shaped target dir is the pre-split
  # hook's export, still inherited by a shell that predates the split.
  if [[ "$1" == (CARGO_BUILD_BUILD_DIR|CARGO_TARGET_DIR) ]]; then
    rest="${root#"${CARGO_HOME:-$HOME/.cargo}/target/dropset"}"
    [[ "$rest" != "$root" ]] && [[ -z "$rest" || "$rest" == -<-> ]]
    return
  fi
  if [[ "$1" == RUSTC_WORKSPACE_WRAPPER ]]; then
    [[ "$root" == */.claude/shell/rustc-workspace-wrapper ]] || return 1
    root="${root%/.claude/shell/rustc-workspace-wrapper}"
  fi
  [[ "$root" == "$_DROPSET_REPO" ]] && return 0
  rest="${root#"$_DROPSET_REPO/.claude/worktrees/"}"
  [[ "$rest" != "$root" && -n "$rest" && "$rest" != */* ]]
}
# $1, when given, is the directory to evaluate for instead of $PWD: the session
# launcher passes the worktree it is about to start in, since it launches from
# the base checkout and the session's shells inherit what it exported.
_dropset_cargo_pool() {
  local var here="${1:-${PWD:A}}" cargo_pool_enabled=1 cargo_pool_lanes=''
  local cargo_pool_build_jobs='' jobs=''
  # Read only inside a checkout, so a `cd` elsewhere runs no reader. An
  # unreadable config keeps the pool on at the single lane, as an unset count
  # does, and says nothing here: a launch's own gate names the problem.
  [[ "$here/" == "$_DROPSET_REPO/"* ]] &&
    _dropset_cfg cargo_pool.enabled cargo_pool.lanes cargo_pool.build_jobs \
      2>/dev/null
  if [[ "$cargo_pool_enabled" == 0 || "$here/" != "$_DROPSET_REPO/"* ]]; then
    for var in "${(k)_DROPSET_CARGO_POOL_OWNED[@]}"; do
      [[ "${(P)var-}" == "${_DROPSET_CARGO_POOL_OWNED[$var]}" ]] && unset "$var"
    done
    _DROPSET_CARGO_POOL_OWNED=()
    for var in CARGO_BUILD_BUILD_DIR CARGO_TARGET_DIR RUSTC_WORKSPACE_WRAPPER \
      CLIPPY_CONF_DIR
    do
      [[ -n "${(P)var-}" ]] && _dropset_cargo_pool_keyed "$var" "${(P)var}" &&
        unset "$var"
    done
    return 0
  fi
  local checkout="$_DROPSET_REPO" rest="$here/" wrapper value target lanes lane=0
  if [[ "$rest" == "$_DROPSET_REPO/.claude/worktrees/"?* ]]; then
    rest="${rest#"$_DROPSET_REPO/.claude/worktrees/"}"
    checkout="$_DROPSET_REPO/.claude/worktrees/${rest%%/*}"
  fi
  # LANES. Cargo locks a target directory for a build's length, so one pool
  # runs one build at a time — and one build cannot fill the machine (a serial
  # tail: the last large crate, the link, rustdoc's one thread per crate). The
  # pool is therefore `cargo_pool.lanes` directories, a worktree on lane <its
  # issue number> modulo the count (the name `<n>`, or a pre-rename `eng-<n>` /
  # `ceo-<n>`), the base repo and any other name on lane 0. Lane 0 is the
  # original `dropset` directory, so `1` is the single pool exactly. The count
  # is REQUIRED from the dev config, like `cargo_pool.build_jobs` (the per-build
  # bound, exported below as `CARGO_BUILD_JOBS`): the fleet's compiler ceiling
  # is their product, so both name one machine's budget and the repo pins
  # neither.
  # A launch refuses while either is unset (`_dropset_fleet_knobs`); a bare shell
  # here falls back to the single pool, the same as a malformed count.
  lanes="$cargo_pool_lanes"
  [[ "$lanes" == <-> ]] && (( lanes >= 1 )) || lanes=1
  rest="${checkout:t}"
  [[ "$checkout" != "$_DROPSET_REPO" && "$rest" == (|*-)<-> ]] &&
    lane=$(( ${rest##*-} % lanes ))
  target="${CARGO_HOME:-$HOME/.cargo}/target/dropset"
  (( lane )) && target+="-$lane"
  # PER-CHECKOUT KEYS. Every worktree builds each workspace crate into the same
  # artifact slot, judged fresh by source mtime against whichever worktree built
  # it last, so an edit older than a sibling's build is silently skipped. A
  # workspace wrapper at this checkout's own path re-keys the workspace crates
  # (and only them): cargo mixes its path into their artifact hashes, so each
  # checkout gets its own slots while dependencies stay shared. Measured on two
  # checkouts sharing one target dir, a sibling's newer build skipped under no
  # wrapper or a shared one, and each of check, build, test and build-sbf
  # compiled the checkout's own source under its own, run at once as well as
  # in turn (the lock serializes compiles, but not the doctests `cargo test`
  # runs after releasing it); `make program` is
  # build-sbf and `make wasm` runs the wrapper under wasm-pack (both
  # measured), while `make idl`, anchor's host `cargo test`, is inferred and
  # not measured. Rustdoc is not wrapped but
  # re-documents every run, so
  # it never reuses a sibling's output. Clippy replaces that wrapper with
  # its driver, but tracks CLIPPY_CONF_DIR, so a per-checkout value makes it
  # rebuild rather than reuse. A private build dir per checkout would also
  # isolate, at the 20–30 GB per worktree the pool exists to save, so the lanes
  # stay shared and the key is what must be right: a launch keys it through
  # `_dropset_claude_pooled`. Like the lane, these follow a `cd` into another
  # checkout. A branch that predates the wrapper gets neither, which is the old
  # behavior, never another checkout's path. CLIPPY_CONF_DIR also moves
  # clippy's config lookup to the checkout root, where the repo's clippy.toml
  # is: a crate-local one would be ignored, so keep every setting in that file.
  #
  # BUILD DIR, NOT TARGET DIR. The lane is cargo's build dir, its intermediates;
  # the final artifacts land in each checkout's own `target/`. With the lane as
  # the target dir those were last-build-wins, so a test that runs a binary
  # through `CARGO_BIN_EXE_<name>` could run a sibling's. The build lock is on
  # the build dir, so the lane stays serial. A lane-shaped target dir (the
  # pre-split export) is unset; a hand pin survives.
  #
  # CDYLIB CRATES. Cargo names the library output of a dylib-type crate (the
  # interface, math-core, the program) without a hash. From cargo 1.100 each
  # unit sits in its own `build/<package>/<hash>/` directory, whose hash takes
  # the wrapper key, so those crates are per checkout too. The Solana platform
  # tools' older cargo keeps one shared file per lane, so the program's SBF
  # build rebuilds on a change of builder: a cost, not a race
  # (docs/conventions/fleet-and-cargo-pool.md → "The cargo pool").
  wrapper="$checkout/.claude/shell/rustc-workspace-wrapper"
  [[ -x "$wrapper" ]] || checkout="" wrapper=""
  # THE JOB BOUND. `cargo_pool.build_jobs` is exported as `CARGO_BUILD_JOBS`
  # under the same ownership as the lane: a value set by hand (or by a profile
  # that still carries its old line) survives, and one unset or malformed in
  # the config exports nothing, so the launch gate is what names the problem.
  # A child shell inherits the value but not the owned map, and the bound has no
  # shape to tell the hook's export from a pin, so a child keeps what it was
  # handed; a config edit reaches a fresh shell.
  [[ "$cargo_pool_build_jobs" == <-> ]] && (( cargo_pool_build_jobs >= 1 )) &&
    jobs="$cargo_pool_build_jobs"
  for var value in CARGO_BUILD_BUILD_DIR "$target" CARGO_TARGET_DIR "" \
    RUSTC_WORKSPACE_WRAPPER "$wrapper" CLIPPY_CONF_DIR "$checkout" \
    CARGO_BUILD_JOBS "$jobs"
  do
    [[ -n "${(P)var-}" && "${(P)var}" != "${_DROPSET_CARGO_POOL_OWNED[$var]-}" ]] &&
      ! _dropset_cargo_pool_keyed "$var" "${(P)var}" && continue
    if [[ -n "$value" ]]; then
      export "$var=$value"
      _DROPSET_CARGO_POOL_OWNED[$var]="$value"
    else
      unset "$var"
      unset "_DROPSET_CARGO_POOL_OWNED[$var]"
    fi
  done
}
autoload -Uz add-zsh-hook
add-zsh-hook chpwd _dropset_cargo_pool
_dropset_cargo_pool

# How recently a fast-forward must have happened for the next one to be skipped.
#
# This is not a micro-optimization. `fleet go` opens many tabs at once and each
# runs a session verb, so without a throttle they race for the base repo's
# `index.lock` and print git errors over one another — a pull is a checkout, not
# just a fetch, so it takes the lock. A minute is far shorter than a working
# session and long enough to collapse a whole fleet launch into one pull.
_DROPSET_PULL_THROTTLE_SECONDS=60

# Fast-forward the BASE checkout's `main` so anything starting from it starts on
# current code. Called by `cdds` and by `_dropset_base`, so every verb in the family
# inherits it: entering the repo — or entering a worktree *from* the repo —
# means having the latest code. Standing operator direction.
#
# Four properties, each load-bearing:
#
#   * **Fast-forward only.** It must never merge or rebase local work. A
#     divergence is reported and otherwise left alone; resolving it is the
#     operator's call, not a side effect of navigation.
#   * **The base checkout only, never a worktree.** A worktree's checkout is a
#     work branch, and pulling inside it would mutate that branch. Worktrees
#     share the object store, so fast-forwarding the base is precisely what
#     makes fresh `origin` refs reachable from them — the whole benefit at none
#     of the risk. On any branch other than `main` this fetches and stops.
#   * **Quiet on success, loud on trouble, fatal never.** A dead network, an
#     expired credential or a diverged `main` must not brick session startup, so
#     every failure path warns and returns 0. That is what makes it safe to hang
#     off a navigation command.
#   * **Bounded.** A stalled transfer is capped by git's own low-speed limit
#     rather than an external `timeout`, which macOS does not ship.
#
# This REPLACES an earlier deliberate choice not to pull here, whose stated
# objection was that a navigation command should not make a network call. The
# objection is answered rather than simply overridden: the call is quiet,
# bounded, throttled and non-fatal, so a bare `cdds` still lands where it says
# it lands and still looks like it succeeded.
# The last pull's outcome, for diagnosis. Set on every path so the three
# indistinguishable-looking cases can be told apart after the fact:
#
#   not-a-repo | throttled | fetched | ok | failed
#
# This exists because an operator reported that `cdds` "did not pull" and the
# observation had three candidate causes that all look identical from outside:
# a stale shell still running pre-pull definitions, a throttled skip (silent by
# design), and a silent failure whose one-line warning scrolls past above a
# screen of session output. Recording the outcome makes the second and third
# distinguishable, and the self-refresh below removes the first.
_DROPSET_PULL_LAST_OUTCOME=""
_DROPSET_PULL_LAST_ERROR=""

# Re-source the helpers when a pull moved them, so an operator's already-open
# terminals pick up verb changes without a new tab. Nothing else refreshed
# them, which made "my shell is stale" the most likely explanation for any
# reported verb misbehavior — and the hardest to tell from a real bug.
#
# $1 = the pre-pull HEAD. The question "did this pull change init.zsh?" is asked
# of GIT, not of the filesystem: an mtime comparison was the first attempt and
# it is wrong, because `stat` reports whole seconds and a fast-forward
# completing in the same second as the check reads as unchanged. A commit range
# is exact and costs one more git call on the only path that can need it.
_dropset_reload_init() {
  local head_before="$1" init="$_DROPSET_REPO/.claude/shell/init.zsh" changed
  [[ -n "$head_before" && -f "$init" ]] || return 0
  changed="$(git -C "$_DROPSET_REPO" diff --name-only "$head_before" HEAD \
    -- .claude/shell/init.zsh 2>/dev/null)"
  [[ -n "$changed" ]] || return 0
  # Recursion guard. Sourcing the file redefines these functions while one of
  # them is executing, which is legal in zsh, but a future top-level statement
  # in init.zsh that called a verb would re-enter the pull. Cheap insurance
  # against a change made far from here.
  [[ -n "$_DROPSET_RELOADING" ]] && return 0
  _DROPSET_RELOADING=1
  # shellcheck disable=SC1090
  source "$init"
  unset _DROPSET_RELOADING
  print -u2 "dropset: session helpers reloaded (init.zsh changed)"
}

# The wrapper exists so the debug line runs on EVERY path, including the early
# returns. `[fleet] pull_debug = true` in the dev config is how a "it didn't
# pull" report gets answered without guessing which of the three causes it was.
_dropset_pull() {
  local fleet_pull_debug=0
  _dropset_pull_impl
  _dropset_cfg fleet.pull_debug 2>/dev/null
  if [[ "$fleet_pull_debug" == 1 ]]; then
    print -u2 "dropset: pull ${_DROPSET_PULL_LAST_OUTCOME}${_DROPSET_PULL_LAST_ERROR:+ — $_DROPSET_PULL_LAST_ERROR}"
  fi
  return 0
}

_dropset_pull_impl() {
  _DROPSET_PULL_LAST_OUTCOME="not-a-repo"
  _DROPSET_PULL_LAST_ERROR=""
  [[ -d "$_DROPSET_REPO/.git" ]] || return 0

  # Claim the throttle slot BEFORE pulling, not after. Two tabs launched in the
  # same instant would otherwise both read a stale stamp and both pull, which is
  # the lock contention this exists to prevent.
  local stamp="$_DROPSET_REPO/.git/.dropset-last-pull"
  local now last
  now="$(date +%s)"
  # `== <->` (all-digits), not `-n`. zsh math context RE-EVALUATES a non-numeric
  # parameter value as an arithmetic expression, which can assign and can index
  # arrays — so a garbage stamp is not merely wrong, it is evaluated. Nothing
  # but this function writes the file, so the risk is theoretical; the guard
  # costs one token and removes the class.
  if [[ -f "$stamp" ]]; then
    last="$(cat "$stamp" 2>/dev/null)"
    if [[ "$last" == <-> ]] && (( now - last < _DROPSET_PULL_THROTTLE_SECONDS )); then
      # Silent by design — but RECORDED, because a throttled skip and a
      # successful quiet pull were previously byte-identical from outside, and
      # that ambiguity is what made the operator's report unfalsifiable.
      _DROPSET_PULL_LAST_OUTCOME="throttled"
      return 0
    fi
  fi
  print -r -- "$now" >| "$stamp" 2>/dev/null

  # Captured before the pull so `_dropset_reload_init` can ask git what moved.
  local head_before
  head_before="$(git -C "$_DROPSET_REPO" rev-parse HEAD 2>/dev/null)"

  local branch err
  branch="$(git -C "$_DROPSET_REPO" symbolic-ref --quiet --short HEAD 2>/dev/null)"

  # GIT_TERMINAL_PROMPT=0 is what makes "fatal never" true. The low-speed knobs
  # bound a stalled TRANSFER, but not an interactive credential prompt: an
  # expired keychain entry makes git block on /dev/tty asking for a username,
  # and with stderr silenced that reads as a hang. Since every session verb now
  # runs this, that would hang session startup itself — the one outcome this
  # helper must never produce. With it set, a missing credential fails fast and
  # takes the warning path below.
  # stderr is CAPTURED rather than discarded, so a failure can report git's own
  # last line. The previous generic sentence made a diverged base, a dirty
  # tree, an expired credential and an offline network all read identically —
  # so the warning told the operator only that something went wrong, which is
  # the part they could already see.
  if [[ "$branch" != "main" ]]; then
    if err="$(GIT_TERMINAL_PROMPT=0 git -c http.lowSpeedLimit=1000 \
      -c http.lowSpeedTime=10 -C "$_DROPSET_REPO" fetch --quiet origin main 2>&1)"; then
      _DROPSET_PULL_LAST_OUTCOME="fetched"
    else
      _DROPSET_PULL_LAST_OUTCOME="failed"
      _DROPSET_PULL_LAST_ERROR="${${err##*$'\n'}:-no detail from git}"
      print -u2 "dropset: could not fetch origin/main — $_DROPSET_PULL_LAST_ERROR"
    fi
    return 0
  fi

  if err="$(GIT_TERMINAL_PROMPT=0 git -c http.lowSpeedLimit=1000 \
    -c http.lowSpeedTime=10 -C "$_DROPSET_REPO" pull --ff-only --quiet 2>&1)"; then
    _DROPSET_PULL_LAST_OUTCOME="ok"
    _dropset_reload_init "$head_before"
  else
    _DROPSET_PULL_LAST_OUTCOME="failed"
    _DROPSET_PULL_LAST_ERROR="${${err##*$'\n'}:-diverged, dirty or offline}"
    print -u2 "dropset: could not fast-forward main — $_DROPSET_PULL_LAST_ERROR" \
      "Continuing on the current checkout."
  fi
}

# `cd` to the base repo checkout. The starting point for anything that must not
# run inside a worktree (a scheduler session).
#
# It fast-forwards `main` on the way in, via `_dropset_pull` — see there for why that
# is safe on a navigation command, and why it never touches a worktree's own
# branch. With a tag, the pull happens in the base repo BEFORE the `cd`, so the
# worktree gets fresh `origin` refs through the shared object store without its
# work branch being touched.
# Takes an OPTIONAL tag: bare `cdds` lands in the base repo, `cdds 1077` lands
# in that issue's worktree. Dropping the argument was a parity gap and a
# silent one — the committed version ignored it and reported success from the
# base repo, which is the worst way to fail: every later edit then targets the
# base copy the worktree build never sees, the exact slip the worktree
# edit-path guard exists to catch downstream. Accepts `1077` or `eng-1077`,
# matching `issue`, and reaches a pre-rename `eng-` / `ceo-` / `exp-`
# directory through `_dropset_worktree_of`.
cdds() {
  cd "$_DROPSET_REPO" || return 1
  _dropset_pull
  [[ -z "$1" ]] && return 0

  local tag dir
  tag="$(_dropset_tag_of "$1")"
  if ! dir="$(_dropset_worktree_of "$tag")"; then
    print -u2 "cdds: no worktree for $tag under $_DROPSET_REPO/.claude/worktrees"
    return 1
  fi
  cd "$_DROPSET_REPO/.claude/worktrees/$dir"
}

# Internal: the same move, for helpers that must launch from the base repo
# rather than trusting the shell's cwd.
#
# It does not restore the previous directory, so a session helper leaves the
# calling shell in the base repo after the session exits. That is a real side
# effect and worth knowing — quit a session started from a worktree and the
# next command runs in the base checkout, which is the slip the worktree
# edit-path guard exists to catch. Left as-is deliberately: a subshell would
# discard the `_dropset_secrets` exports these helpers exist to set.
#
# It fast-forwards `main` too, so every session verb that launches from the base
# repo — including the worktree ones, which start here before `claude -w` — gets
# current code. `_dropset_pull`'s throttle is what keeps a fleet launch from turning
# that into N racing pulls.
_dropset_base() {
  cd "$_DROPSET_REPO" || return 1
  _dropset_pull
}

# Resolve DROPSET_LINEAR_API_KEY from 1Password.
#
# The coordinates — and only the coordinates — come from the dev config's
# `[secrets]` section, read here into this function's locals:
#
#   onepassword_account_ref = "<account>.1password.com"
#   linear_api_key_ref = "op://<vault>/<linear-item>/credential"
#
# ONE untracked file, and only one, so the coordinates have nowhere to
# disagree; anything tracked carries placeholder shapes only. The reader
# refuses a value shaped like a token, so a pasted secret fails at the read.
#
# Four things about the shape below are load-bearing:
#
#   * Resolution is lazy — at session launch, not at shell init. `op read`
#     costs a round trip and can raise a Touch ID prompt, and every plain
#     terminal tab would otherwise pay both for secrets it never uses. Only the
#     session helpers call this, so an ordinary tab stays instant.
#   * The empty-value guard makes it at most one fetch per shell, so helpers
#     that chain into one another don't re-prompt. It also lets an
#     already-exported value win — the override path when a key is pinned by
#     hand, and the escape hatch when no coordinates are set at all.
#   * `--account` is explicit because the laptop is signed into more than one
#     1Password account, and a bare `op read` cannot disambiguate.
#   * An unresolved secret WARNS here; the REFUSAL is `_dropset_secrets_gate`'s, at
#     the shared launcher, which proves each secret works before any session
#     starts. A warning alone launched keyless sessions on 2026-11-30: a
#     dispatched tab's read met an approval prompt nobody was there to answer,
#     printed its warning into a tab nobody watched, and the session's first
#     symptom was a Linear 401 mid-task.
#   * Each read is BOUNDED (`_dropset_op_read`), and a read that times out refuses
#     HERE, at once: non-zero, so every caller stops before the gate. An
#     unanswered approval prompt otherwise held a dispatched tab forever.
#
# A read that actually runs sets `_DROPSET_OP_READ`, so `_dropset_op_signout` can end
# the authorization it opened before any agent command starts.
#
# The dispatcher's hand-off comes first (`_dropset_handoff_take`): a value it
# carried fills its variable, so the empty-value guard skips that read, and a
# launch handed every secret makes no 1Password read and no sign-out. Tracing
# is off throughout, since a traced test of a variable prints its value.
_dropset_secrets() {
  setopt localoptions noxtrace noverbose
  local secrets_onepassword_account_ref secrets_linear_api_key_ref
  _dropset_handoff_take
  # An unreadable config refuses, naming the problem: no coordinate is known.
  _dropset_cfg secrets.onepassword_account_ref secrets.linear_api_key_ref ||
    return 1
  # With coordinates set, exported whether read or already set, so a value
  # set without `export` still reaches the session.
  if [[ -n "$secrets_onepassword_account_ref" &&
    -n "$secrets_linear_api_key_ref" ]]; then
    if [[ -z "$DROPSET_LINEAR_API_KEY" ]]; then
      _dropset_op_read DROPSET_LINEAR_API_KEY secrets_linear_api_key_ref || return 1
    fi
    export DROPSET_LINEAR_API_KEY
  fi

  [[ -z "$DROPSET_LINEAR_API_KEY" ]] &&
    print -u2 '_dropset_secrets: DROPSET_LINEAR_API_KEY unresolved'
  return 0
}

# The secrets hand-off's fixed list and size cap — `secrets_handoff.py`'s
# `NAMES` and `MAX_BYTES`, which these must match. Adding a name is a design
# change, not a patch.
typeset -ga _DROPSET_HANDOFF_NAMES=(DROPSET_LINEAR_API_KEY AWS_BEARER_TOKEN_BEDROCK)
typeset -g _DROPSET_HANDOFF_MAX=16384
# The names this shell took from a hand-off, so the gate's re-read of a
# rejected one can say the dispatcher holds a stale value.
typeset -ga _dropset_handed=()

# Internal: TAKE THE DISPATCHER'S SECRETS HAND-OFF for this launch, when there
# is one. A dispatcher (`session_dispatch.py`, `fleet_resume.py`) makes one
# named pipe per launch, `handoff/<key>.fifo` beside the kick-off files, in a
# directory only the user can enter, and writes the secrets its own process
# holds into it once this side opens it. That way a dispatched tab raises no
# 1Password prompt of its own, and the operator approves once per development session.
#
# The key is `_dropset_launch_key` (dynamic scope): the issue number `issue` sets,
# or the daily verb's name. It is cleared once read, so the take happens once
# per launch however many helpers chain. A typed verb finds no pipe, and its
# launch reads 1Password exactly as before. The hand-off is keyed on the
# launch, never on the verb's name.
#
# The read is bounded (`timeouts.handoff_read_s` seconds, default 5) and runs
# with shell tracing off. A pipe with no writer (its giver died) times out, is
# removed, and the launch falls back. A payload over `_DROPSET_HANDOFF_MAX` bytes,
# or one with any line that is not `NAME=<printable token>` for a listed
# name, is discarded whole. What it carries fills only an EMPTY variable, so
# a value pinned by hand still wins. Anything left empty is read from
# 1Password by `_dropset_secrets`, bounded, as before.
#
# The Bedrock token travels whatever the substrate, but this side never
# exports it as `AWS_BEARER_TOKEN_BEDROCK`: the substrate is not decided yet,
# and that variable is what a Bedrock launch reads. It is parked in the
# hand-over variable `_DROPSET_HANDOFF_BEDROCK`, which `_dropset_bedrock_env` promotes on
# a Bedrock launch. On the subscription it stays parked, carried only so this
# session's own dispatches can pass it on (`secrets_handoff.py`).
#
# `[fleet] secrets_handoff = 0` is the off switch, read from the dev config by
# this taker and by the giver (`secrets_handoff.py`) alike: no pipe is made or
# read, and every launch reads 1Password itself.
#
# Nothing it read is ever printed: every message names the key or the case.
_dropset_handoff_take() {
  setopt localoptions noxtrace noverbose
  local key="$_dropset_launch_key" fifo payload rc line name value bound bad=''
  local fleet_secrets_handoff timeouts_handoff_read_s
  local -A got
  [[ -n "$key" ]] || return 0
  _dropset_launch_key=''
  fifo="$_DROPSET_SUBSTRATE_DIR/handoff/$key.fifo"
  [[ -p "$fifo" ]] || return 0
  # Unreadable, the pipe is left for its giver's own bound: `_dropset_secrets`,
  # next, refuses the launch on the same read.
  _dropset_cfg fleet.secrets_handoff timeouts.handoff_read_s || return 0
  [[ "$fleet_secrets_handoff" == 0 ]] && return 0
  bound="$timeouts_handoff_read_s"
  # The status rides after a `.` sentinel, so `$(…)` strips no trailing
  # newline from the payload and the size test below sees every byte read.
  payload="$(command python3 "$_DROPSET_RUN_BOUNDED" --timeout "$bound" -- \
    head -c "$(( _DROPSET_HANDOFF_MAX + 1 ))" -- "$fifo" 2>/dev/null
    print -rn -- ".$?")"
  rc="${payload##*.}" payload="${payload%.*}"
  if (( rc != 0 )); then
    # No writer within the bound, or the pipe vanished before it opened.
    rm -f -- "$fifo"
    print -u2 "dropset: no secrets hand-off for $key arrived within ${bound}s —" \
      'reading 1Password instead.'
    return 0
  fi
  # An empty read: a stranger opened the pipe beside this launcher and took
  # the one write. Nothing to take, so `_dropset_secrets` reads 1Password.
  [[ -n "$payload" ]] || return 0
  # A payload not ending in a newline was cut short (a writer that died
  # mid-write, or a read shared with a stranger), so its last line is suspect.
  if (( ${#payload} > _DROPSET_HANDOFF_MAX )) || [[ "$payload" != *$'\n' ]]; then
    bad=1
  else
    # Every line ends in a newline; the last one's is dropped here, so the
    # split below yields no empty trailing line (any other empty line is bad).
    for line in "${(@f)${payload%$'\n'}}"; do
      name="${line%%=*}" value="${line#*=}"
      if [[ "$line" != *=* || -z "$value" || "${value//[^!-~]/}" != "$value" ]] ||
        (( ! ${_DROPSET_HANDOFF_NAMES[(Ie)$name]} || ${+got[$name]} )); then
        bad=1
        break
      fi
      got[$name]="$value"
    done
  fi
  if [[ -n "$bad" ]]; then
    print -u2 "dropset: the secrets hand-off for $key was malformed — discarded" \
      'whole; reading 1Password instead.'
    return 0
  fi
  if [[ -n "${got[DROPSET_LINEAR_API_KEY]}" && -z "$DROPSET_LINEAR_API_KEY" ]]; then
    typeset -gx "DROPSET_LINEAR_API_KEY=${got[DROPSET_LINEAR_API_KEY]}"
    _dropset_handed+=(DROPSET_LINEAR_API_KEY)
  fi
  # A fresh hand-off replaces a parked token; one pinned by hand still wins.
  if [[ -n "${got[AWS_BEARER_TOKEN_BEDROCK]}" && -z "$AWS_BEARER_TOKEN_BEDROCK" ]]; then
    typeset -gx _DROPSET_HANDOFF_BEDROCK="${got[AWS_BEARER_TOKEN_BEDROCK]}"
  fi
  return 0
}

# Internal: DROP THE PARKED BEDROCK TOKEN on a verb's way out. Every verb that
# takes the hand-off (`issue`, `schedule`, `curate`, `audit`) runs this in an
# `always` block: a launch has already moved the token into the client's own
# scope (`_dropset_claude`), and a refusal before it would otherwise leave the token
# exported in the tab. A retyped verb then reads 1Password again. It names the
# variable only and prints nothing.
_dropset_handoff_drop() {
  unset _DROPSET_HANDOFF_BEDROCK
}

# Internal: READ THE BEDROCK TOKEN FOR ONE DISPATCH CALL in the operator's own
# shell — the pre-launch's and `fleet go`'s — into `_DROPSET_HANDOFF_BEDROCK`, which
# the CALLER declares `local -x`. The token then reaches that dispatch's
# hand-off and leaves with the caller's scope, never exported in the
# operator's shell. A token this shell already holds needs no read.
#
# Best-effort: a read that times out names what it skips and the dispatch
# goes on, its Bedrock tabs reading 1Password themselves. The off switch
# (`[fleet] secrets_handoff = 0`) reads nothing, and so does an unreadable
# config.
_dropset_handoff_bedrock_read() {
  setopt localoptions noxtrace noverbose
  local fleet_secrets_handoff secrets_onepassword_account_ref
  local secrets_bedrock_api_key_ref
  [[ -z "$AWS_BEARER_TOKEN_BEDROCK" && -z "$_DROPSET_HANDOFF_BEDROCK" ]] || return 0
  _dropset_cfg fleet.secrets_handoff secrets.onepassword_account_ref \
    secrets.bedrock_api_key_ref || return 0
  [[ "$fleet_secrets_handoff" == 0 ]] && return 0
  [[ -n "$secrets_onepassword_account_ref" &&
    -n "$secrets_bedrock_api_key_ref" ]] || return 0
  local _dropset_op_skipping="the Bedrock token's hand-off"
  _dropset_op_read _DROPSET_HANDOFF_BEDROCK secrets_bedrock_api_key_ref
  return 0
}

# Internal: one BOUNDED 1Password read of the reference held by the caller's
# variable named $2 (a `[secrets]` coordinate the caller read) into the
# variable named by $1, through `run_bounded.py` (`command python3`, so a
# function standing in for `python3` never intercepts it). 1Password authorizes
# per terminal session (tty), and a read in a tab it has not yet authorized
# waits on an approval prompt; with nobody at the machine it waited forever.
# The account and the bound (`timeouts.op_read_s` seconds, default 60) are read
# here. A Ctrl-C at the prompt
# still abandons the launch: the wrapper dies by SIGINT, as `op` alone would.
#
# A read that runs out of time signs the CLI out and refuses, naming the
# secret and saying the approval was not answered — worded apart from an empty
# read, which leaves the variable empty and returns 0 so `_dropset_secrets` warns
# and the gate refuses as before. Non-zero means DO NOT LAUNCH. The value goes
# from `op`'s stdout to this shell's variable; the wrapper never sees it.
_dropset_op_read() {
  local value rc bound secrets_onepassword_account_ref timeouts_op_read_s
  _dropset_cfg secrets.onepassword_account_ref timeouts.op_read_s || return 1
  bound="$timeouts_op_read_s"
  value="$(command python3 "$_DROPSET_RUN_BOUNDED" --timeout "$bound" -- \
    op read --account "$secrets_onepassword_account_ref" "${(P)2}")"
  rc=$?
  _DROPSET_OP_READ=1
  if (( rc == 124 )); then
    _dropset_op_timed_out "$1" "$bound"
    return 1
  fi
  typeset -g "$1=$value"
  return 0
}

# Internal: the refusal of a bounded 1Password read of secret $1 that ran out
# of its $2-second bound — shared by `_dropset_op_read` and the sign-in gate's probe
# so the two word it alike. Signs the CLI out (the caller has set
# `_DROPSET_OP_READ`), then names the unanswered approval prompt.
_dropset_op_timed_out() {
  _dropset_op_signout
  print -u2 "dropset: the 1Password read of $1 timed out after ${2}s —" \
    'its approval prompt was not answered.'
  # A best-effort caller names what it skips in `_dropset_op_skipping` (dynamic
  # scope); every other caller is a launch, and refuses.
  if [[ -n "$_dropset_op_skipping" ]]; then
    print -u2 "dropset: skipping $_dropset_op_skipping."
  else
    print -u2 'dropset: NOT launching; approve it at the machine by' \
      're-running the same command.'
  fi
}

# Internal: refuse a launch whose session secrets do not WORK, naming the
# service. `secrets_probe.py` makes one cheap authenticated call per service
# (Linear's `viewer`, GitHub's `/user`) and prints only pass or fail — never a
# value, so nothing reaches the session's history.
#
# Bedrock is probed (a one-result `ListInferenceProfiles`) only when its token
# came from the dispatcher's hand-off (`_dropset_handed`, set by `_dropset_bedrock_env`):
# a token this launch just read from 1Password is as fresh as a re-read would
# be, so only a handed one, held since the dispatcher launched, can be stale.
#
# A secret that is SET but REJECTED (the probe's `rejected (…)` reason) is
# re-read from 1Password once, when its own `[secrets]` coordinate is set,
# then re-probed: the shell is holding a value rotated since it read it,
# because `_dropset_secrets`'s empty-value guard keeps an exported value for the
# tab's life. This is how a rotation reaches a long-lived tab without a hand
# edit. Nothing else is re-read: an EMPTY secret's read already failed this
# launch (most often an unanswered approval prompt, and a second prompt would
# only hang), and an UNREACHABLE service says nothing about the value, so a
# working key is never dropped for an outage.
#
# `[fleet] secrets_verify = false` skips the probe: the suites' fixture sets
# it, since a launch test must not reach the network, and so can an offline
# launch.
_dropset_secrets_gate() {
  setopt localoptions noxtrace noverbose
  local out svc var ref fleet_secrets_verify secrets_onepassword_account_ref
  local secrets_linear_api_key_ref secrets_bedrock_api_key_ref
  local -a reread probed=()
  _dropset_cfg fleet.secrets_verify secrets.onepassword_account_ref \
    secrets.linear_api_key_ref secrets.bedrock_api_key_ref || return 1
  [[ "$fleet_secrets_verify" == 0 ]] && return 0
  # Only on a Bedrock launch still holding the token: a later subscription
  # launch in the same tab must not probe a token it no longer carries.
  (( ${_dropset_handed[(Ie)AWS_BEARER_TOKEN_BEDROCK]} )) &&
    [[ -n "$CLAUDE_CODE_USE_BEDROCK" && -n "$AWS_BEARER_TOKEN_BEDROCK" ]] &&
    probed=(linear bedrock)
  out="$(python3 "$_DROPSET_REPO/.claude/tools/secrets_probe.py" "${probed[@]}")" &&
    return 0
  for svc in ${${(M)${(f)out}:#*: FAIL — rejected*}%%:*}; do
    case $svc in
      linear) var=DROPSET_LINEAR_API_KEY ref=secrets_linear_api_key_ref ;;
      bedrock) var=AWS_BEARER_TOKEN_BEDROCK ref=secrets_bedrock_api_key_ref ;;
      *) continue ;;
    esac
    [[ -n "${(P)var}" && -n "$secrets_onepassword_account_ref" &&
      -n "${(P)ref}" ]] || continue
    unset "$var"
    reread+=("$svc")
    # A handed-over value rotated since the dispatcher read it: every tab it
    # opens would meet the same rejection until it is relaunched.
    if (( ${_dropset_handed[(Ie)$var]} )); then
      _dropset_handed=("${(@)_dropset_handed:#$var}")
      print -u2 "dropset: $var from the dispatcher's hand-off was rejected —" \
        'the dispatcher holds a stale value. Re-reading it from 1Password;' \
        "close and relaunch the dispatcher's session to refresh it."
    fi
  done
  if (( ${#reread} )); then
    # A re-read that times out has refused already, naming the secret.
    _dropset_secrets || return 1
    # `_dropset_secrets` reads only the Linear key; the Bedrock token is read here,
    # and recorded as this launch's own so the substrate restore still
    # recognizes it (`_dropset_substrate_unset`).
    if (( ${reread[(Ie)bedrock]} )); then
      _dropset_op_read AWS_BEARER_TOKEN_BEDROCK secrets_bedrock_api_key_ref ||
        return 1
      export AWS_BEARER_TOKEN_BEDROCK
      _DROPSET_LAUNCHER_TOKEN="$AWS_BEARER_TOKEN_BEDROCK"
    fi
    if out="$(python3 "$_DROPSET_REPO/.claude/tools/secrets_probe.py" "${probed[@]}")"; then
      print -u2 "dropset: re-read ${reread[*]} from 1Password — this shell" \
        'held a rejected value (a rotated token).'
      return 0
    fi
  fi
  if [[ -n "$out" ]]; then
    print -rlu2 -- "${(@)${(f)out}/#/dropset: }"
    [[ "$out" == *bedrock:\ FAIL* ]] && _dropset_bedrock_gate_hint
  else
    print -u2 'dropset: the secrets probe printed no verdict (see its error above).'
  fi
  print -u2 'dropset: a session secret did not verify — refusing to launch.' \
    'Unlock 1Password (or fix the item) and re-run the same command.'
  return 1
}

# Internal: sign the 1Password CLI out once this launch's own reads are done.
#
# The CLI's desktop-app authorization stays warm for ten idle minutes per
# terminal session, a tty (twelve hours hard), and every agent shell under the
# tab would inherit it. Signing out right after the reads means no agent command
# rides the launcher's authorization; the first `op run` an agent's make target
# makes prompts the operator again. Commit signing is untouched: it goes
# through the 1Password SSH agent, not the CLI sign-in.
#
# Only when a read ran (`_DROPSET_OP_READ`), and the flag is cleared, so it is once
# per launch however many helpers chain. A failure WARNS and never stops the
# launch, as an unresolved secret does.
_dropset_op_signout() {
  local secrets_onepassword_account_ref
  [[ -n "$_DROPSET_OP_READ" ]] || return 0
  _DROPSET_OP_READ=''
  # Unreadable, the sign-out has no account to name: it warns, as a failed one.
  _dropset_cfg secrets.onepassword_account_ref &&
    op signout --account "$secrets_onepassword_account_ref" >/dev/null 2>&1 ||
    print -u2 'dropset: op signout failed — the 1Password CLI authorization' \
      'stays warm in this tab until it idles out.'
  return 0
}

# Internal: THE 1PASSWORD SIGN-IN GATE — refuse daily-role verb $1 when the
# 1Password CLI cannot read, before any marker, session id or transcript of the
# launch exists. Measured 2026-11-29: a macOS update reset the CLI's desktop-app
# integration, the Bedrock token read failed with "You are not currently signed
# in" part-way through a launch, and what that launch had already left behind
# made every later `schedule` (the fresh-day read is `dev`'s now) read the day
# as warm.
#
# The probe is one `op read` of a configured reference with its value sent to
# /dev/null — the cheapest call that proves a read works, printing no secret.
# `op account list` lists configured accounts, signed in or not, so it cannot
# tell. A read that passes sets `_DROPSET_OP_READ`, so the next `_dropset_claude` sign-out
# in this tab ends the authorization it opened (the pre-launch, which starts
# no client here, leaves it to idle out), and the launch's own reads ride it.
# The probe is bounded like every other read (`_dropset_op_read`): past
# `timeouts.op_read_s` it refuses with the same unanswered-prompt wording.
#
# It probes only when a read is pending: coordinates set and a value they
# resolve still empty in this shell, the Bedrock token counting unless $2 (the
# typed substrate word) is `anthropic` — which is what makes `<verb> anthropic`
# a real way round a failing token read in a shell already holding the session
# keys. `--always` probes whenever coordinates are set — the pre-launch's,
# since it reads the Bedrock token for its tabs' hand-off, and the tabs, new
# shells, read the keys this shell does not hold. It runs in
# the operator's own terminal, never in an agent session (the private-key guard
# blocks `op` there).
_dropset_op_gate() {
  local always='' verb word ref name rc bound timeouts_op_read_s
  local secrets_onepassword_account_ref secrets_linear_api_key_ref
  local secrets_bedrock_api_key_ref
  [[ "$1" == --always ]] && { always=1; shift; }
  verb="$1" word="$2"
  # An unreadable config refuses here, before anything of the launch exists.
  if ! _dropset_cfg timeouts.op_read_s secrets.onepassword_account_ref \
    secrets.linear_api_key_ref secrets.bedrock_api_key_ref; then
    print -u2 "$verb: the dev config did not read (above) — NOT launching."
    return 1
  fi
  bound="$timeouts_op_read_s"
  [[ -n "$secrets_onepassword_account_ref" ]] || return 0
  if [[ -z "$always" ]] &&
    ! [[ ( -n "$secrets_linear_api_key_ref" && -z "$DROPSET_LINEAR_API_KEY" ) ||
      ( "$word" != anthropic && -n "$secrets_bedrock_api_key_ref" &&
        -z "$AWS_BEARER_TOKEN_BEDROCK" ) ]]; then
    return 0
  fi
  if [[ -n "$secrets_linear_api_key_ref" ]]; then
    ref="$secrets_linear_api_key_ref" name=DROPSET_LINEAR_API_KEY
  else
    ref="$secrets_bedrock_api_key_ref" name=AWS_BEARER_TOKEN_BEDROCK
  fi
  [[ -n "$ref" ]] || return 0
  command python3 "$_DROPSET_RUN_BOUNDED" --timeout "$bound" -- \
    op read --account "$secrets_onepassword_account_ref" "$ref" >/dev/null
  rc=$?
  if (( rc == 0 )); then
    _DROPSET_OP_READ=1
    return 0
  fi
  if (( rc == 124 )); then
    _DROPSET_OP_READ=1
    _dropset_op_timed_out "$name" "$bound"
    return 1
  fi
  # `<verb> anthropic` is offered only where it is a way round: this shell
  # already holds the session keys, so the Bedrock token is the one read left.
  # The pre-launch reads the Bedrock token for its tabs' hand-off whatever the
  # word, so there it never is.
  local alt=''
  [[ -z "$always" && "$word" != anthropic &&
    ! ( -n "$secrets_linear_api_key_ref" && -z "$DROPSET_LINEAR_API_KEY" ) ]] &&
    alt="; or launch \`$verb anthropic\` instead"
  print -u2 "$verb: the 1Password CLI cannot read — NOT launching. Unlock the" \
    '1Password app, check Settings → Developer → "Integrate with 1Password' \
    "CLI\", or run \`op signin\`$alt."
  return 1
}

# Ensure this shell holds a USABLE AWS session before a daily-role verb launches, and
# refuse the launch if it does not.
#
# Why a gate rather than a mid-session fix: the login is **interactive**, so a
# session that discovers an expired token mid-conversation cannot self-heal.
# Measured — a scheduler session's Cost Explorer read failed on an expired
# session and the spend report had to be deferred a day. Launch time is the one
# moment interactivity is free: the operator is at the keyboard typing the verb
# anyway.
#
# Four things about the shape below are load-bearing:
#
#   * It **probes before logging in**. The login stops for the operator, so
#     a still-valid session must not pay for one. `sts get-caller-identity` is the
#     cheapest call that actually proves the credentials resolve, and it is what
#     fails with `Token has expired and refresh failed` when an SSO session
#     has lapsed.
#   * **The probe is what decides, not the login's exit status.** A login can
#     exit 0 having left a profile that still cannot call STS, so the gate
#     re-probes afterwards and trusts only that. The invariant defended is
#     "this session's credentials RESOLVE", never "a login ran".
#
#     Be precise about that invariant, because the obvious stronger phrasing is
#     wrong: `sts:GetCallerIdentity` is authorization-free, succeeding for any
#     signature that verifies, so a green gate does **not** prove Cost Explorer
#     is readable — on this account cost access is separately gated (it needs a
#     root-only billing toggle, and `PowerUserAccess` does not cover
#     everything). The gate rules out an EXPIRED session, which is the measured
#     failure; it does not rule out a live session lacking `ce:*`.
#
#     It also checks validity NOW, not remaining lifetime: a token with a minute
#     left passes, and SSO tokens are hours-scoped while a scheduler session is
#     long-lived and resumable. So this narrows the mid-conversation failure
#     rather than closing it. A stricter form would read the SSO cache's
#     `expiresAt` and re-login below a threshold; that is deliberately not built
#     yet.
#   * **The profile comes from the untracked dev config**, never from here.
#     `aws.profile` is honored when set; unset, the CLI resolves its own
#     default, which is the common case. Naming a profile in a committed file
#     would hard-code one machine's SSO config — and this account's profile
#     names carry the account id.
#   * **The login is `aws sso login --use-device-code --no-browser`, its output
#     piped through `_dropset_aws_login_filter`, which opens the browser.** The
#     filter opens the link that fills the code in (the line carrying
#     `user_code=`) in the default browser itself, so which link opens does not
#     depend on the CLI's version, and prints two lines: `If no browser opened:
#     <link>` and the CLI's success line. The bare link, the code and the CLI's
#     sentences are dropped; a line the filter does not recognize prints as it
#     is, so a changed CLI shows more, never less. The browser opens because an
#     admin sign-in is done by hand in a private window, and the default
#     browser's identity is the right one for sessions. Nothing long is pasted
#     back into the terminal, which is why this replaced `aws login --remote`.
#
# **The profile must be SSO-shaped, and a profile that is not is refused, not
# routed elsewhere.** `aws sso login` only refreshes a profile carrying
# `sso_session` (or the legacy inline `sso_start_url`); a `login_session`
# profile written by `aws login` fails with "Missing the following required SSO
# configuration values". The gate checks that shape locally, after the probe
# failed and before attempting the login, and refuses with the `aws configure
# sso` instruction. Silently falling back to `aws login --remote` would keep
# two login paths alive and hide which one ran. Measured on aws-cli/2.38.4.
#
# **An absent CLI warns rather than blocking.** The gate exists to catch an
# EXPIRED token, which is the measured failure; a machine with no `aws` at all
# has nothing to log into, and refusing to start a scheduler session there would
# make the committed verb unusable on any checkout without AWS. A failed or
# dismissed login is a different condition and does stop the launch — that is a
# live credential problem the operator can act on.
_dropset_aws_login() {
  local verb="$1" aws_profile
  local -a profile=()

  if ! command -v aws >/dev/null 2>&1; then
    print -u2 "$verb: no \`aws\` CLI on PATH — launching WITHOUT cost-read" \
      "access. Install AWS CLI v2 to restore the login gate."
    return 0
  fi
  _dropset_cfg aws.profile || return 1
  [[ -n "$aws_profile" ]] && profile=(--profile "$aws_profile")

  if aws sts get-caller-identity "${profile[@]}" >/dev/null 2>&1; then
    return 0
  fi

  # A local config read, so unlike `help` below it is safe on the hot path.
  if [[ -z "$(aws configure get sso_session "${profile[@]}" 2>/dev/null)" &&
    -z "$(aws configure get sso_start_url "${profile[@]}" 2>/dev/null)" ]]; then
    print -u2 "$verb: AWS session expired or absent, and the profile it" \
      "probes (aws.profile, or the CLI default when unset) has no SSO" \
      "settings, so \`aws sso login\` cannot refresh it — NOT launching. Run" \
      "\`aws configure sso\` to make it an SSO profile (or point" \
      "aws.profile at one in the dev config), then re-run \`$verb\`."
    return 1
  fi

  print -u2 "$verb: AWS session expired or absent — logging in before launch."
  # The login's own status is unread: the re-probe below decides. Unbuffered,
  # so the link shows while the CLI waits rather than after it exits.
  PYTHONUNBUFFERED=1 aws sso login --use-device-code --no-browser \
    "${profile[@]}" 2>&1 | _dropset_aws_login_filter

  if aws sts get-caller-identity "${profile[@]}" >/dev/null 2>&1; then
    return 0
  fi

  # The re-probe failed, so this is a refusal — UNLESS this `aws` is simply too
  # old to have `--use-device-code` at all, which is the same "AWS is not set
  # up here" shape as no `aws` and takes the same warn-and-launch branch.
  # Blocking it would be strictly worse than having no CLI, which launches fine.
  # This escape is reachable only for an SSO-shaped profile: a non-SSO one was
  # already refused above, old CLI or not, since no login can refresh it.
  #
  # **This check sits here, on the already-failing path, and not before the
  # login where it reads more naturally.** The placement IS the safety property.
  # `help` renders through groff and a pager — the one part of the CLI that can
  # fail for reasons having nothing to do with whether a flag exists (no
  # `groff`, a misconfigured `AWS_PAGER`, a pager that exits non-zero on closed
  # stdout). Deciding the hot path on that call means a broken pager on a
  # CURRENT CLI silently warn-and-launches every expired session, which is
  # exactly the failure this gate exists to catch. Placed here it can only ever
  # widen an outcome that is already a refusal. `AWS_PAGER=` removes the
  # likeliest cause on top of that.
  #
  # The cost of the later placement is one stray unknown-option error from the
  # attempted login on a genuinely old CLI — worth paying to keep a fragile
  # call off the path that matters, and the message below says to ignore it.
  # An unreadable help reads as "no flag", which only widens a refusal. The
  # match is on rendered text, so a renderer's backspace overstrike (bold as
  # `-\b-`) is stripped first, or a current CLI would read as an old one.
  local sso_help
  sso_help="$(AWS_PAGER= aws sso login help 2>/dev/null)"
  sso_help="${sso_help//?$'\b'/}"
  if [[ "$sso_help" != *--use-device-code* ]]; then
    print -u2 "$verb: this \`aws\` has no \`sso login --use-device-code\`" \
      "(needs a recent AWS CLI v2; measured on 2.38.4) — launching WITHOUT" \
      "cost-read access, and ignore any unknown-option or \`Invalid choice\`" \
      "error above. Upgrade" \
      "the CLI, or log in by hand first."
    return 0
  fi

  # Name BOTH causes. The probe cannot tell an expired session from an
  # unreachable STS, so a session with perfectly good credentials that is
  # merely offline lands here — and a message naming only the profile sends
  # the operator to the wrong knob.
  print -u2 "$verb: AWS credentials still do not resolve, so this session is" \
    "NOT launching — it would hit the same error mid-conversation with no way" \
    "to fix it from inside. Either the login did not complete, or AWS was" \
    "unreachable (offline, captive portal, STS throttle). Re-run \`$verb\`" \
    "once \`aws sso login --use-device-code\` succeeds, or check" \
    "aws.profile in the dev config."
  return 1
}

# Internal: the filter `_dropset_aws_login` pipes the CLI's login output through.
# The line with `user_code=` carries the link that fills the code in: it is
# opened in the default browser (`open`, else `xdg-open`) and printed as
# `If no browser opened: <link>`. The CLI's own bare link, code and sentences
# are dropped once that link shows, and printed after a quiet second when it
# does not; any other line, the success line included, prints as it is.
_dropset_aws_login_filter() {
  setopt localoptions extendedglob noxtrace noverbose
  local line url opener
  local -a held
  local saw='' flushed='' rc
  for opener in open xdg-open; do
    command -v "$opener" >/dev/null 2>&1 && break
    opener=
  done
  while true; do
    # While lines are held and no code-filling link has shown, the read is
    # timed: a quiet second means the CLI is waiting on the operator, and the
    # held lines (the bare link and code) are printed then, never at the end.
    if (( $#held )); then
      IFS= read -r -t 1 line
    else
      IFS= read -r line
    fi
    rc=$?
    if (( rc )); then
      if (( $#held )); then
        print -u2 -r -- "${(F)held}"
        held=()
        flushed=1
        continue
      fi
      break
    fi
    case "$line" in
      *user_code=*)
        if [[ "$line" =~ 'https?://[^[:space:]]+' ]]; then
          url="$MATCH"
          saw=1
          held=()
          # stdin from /dev/null: an opener must not read the CLI's pipe.
          [[ -n "$opener" ]] && "$opener" "$url" >/dev/null 2>&1 </dev/null
          print -u2 -r -- "If no browser opened: $url"
        else
          print -u2 -r -- "$line"
        fi
        ;;
      [[:space:]]#) ;;
      # Held, not dropped, until the code-filling link shows: a CLI without it
      # still gives the operator the bare link and the code.
      'Browser will not be automatically opened'* | \
        'Please visit the following URL'* | 'Then enter the code'* | \
        'Alternatively, you may visit'* | http(|s)://[^[:space:]]## | \
        [A-Z0-9][A-Z0-9][A-Z0-9][A-Z0-9]-[A-Z0-9][A-Z0-9][A-Z0-9][A-Z0-9])
        if [[ -n "$saw" ]]; then
          :
        elif [[ -n "$flushed" ]]; then
          print -u2 -r -- "$line"
        else
          held+=("$line")
        fi
        ;;
      *) print -u2 -r -- "$line" ;;
    esac
  done
  return 0
}

# Internal: a deterministic per-day session UUID, seeded by kind + full date.
#
# The full date is in the seed so that `schedule-18` in August and
# `schedule-18` in September cannot collide; the display name stays day-only by operator choice,
# and this id is what actually disambiguates them. The kind prefix keeps the
# second daily verb, `curate`, from colliding with `schedule`'s ids.
#
# An optional $2 is the planning CYCLE: N > 0 appends `-cN`, a fresh id under
# the same display name (see `schedule`). Cycle 0 is the bare seed, so ids computed
# before cycling existed are unchanged. An optional $3 is the date (YYYYMMDD),
# so `schedule` hashes the launch day it fixed rather than sampling `date` again.
# resolve_session.py's `daily_session_id` mirrors this seed, and
# .claude/scripts/test_daily_cycle_loop.py pins the two against each other.
_dropset_daily_sid() {
  local raw seed="dropset-$1-${3:-$(date +%Y%m%d)}"
  (( ${2:-0} > 0 )) && seed+="-c$2"
  if (( $+commands[md5] )); then
    raw="$(printf '%s' "$seed" | md5 -q)"
  else
    raw="$(printf '%s' "$seed" | md5sum)"
    raw="${raw%% *}"
  fi
  print -r -- \
    "${raw:0:8}-${raw:8:4}-${raw:12:4}-${raw:16:4}-${raw:20:12}"
}

# Internal: one warning when model $1 has no `[models.rates]` entry, since
# its cost will read as excluded at the close. NEVER fails: pricing does not
# gate a launch, so an unreadable config skips it. The id is reduced as
# `session_metrics.normalize_model_id` reduces a transcript's — the window
# suffix and a Bedrock spelling's region, vendor prefix and version dropped, on
# the launch id and on each entry's id — and an alias (`opus`), which names no
# id an entry could carry, is not warned about. The reader hands the shell the
# table's model ids alone, never a rate.
_dropset_rate_id() {
  local id="${1%\[*\]}"
  if [[ "$id" == (*.|)anthropic.claude-* ]]; then
    id="${id#*anthropic.}"
    id="${id%-v[0-9]*}"
  fi
  print -r -- "$id"
}

_dropset_rate_warn() {
  local bare id models_rates
  bare="$(_dropset_rate_id "$1")"
  [[ "$bare" == claude-* ]] || return 0
  _dropset_cfg models.rates 2>/dev/null || return 0
  for id in "${(@f)models_rates}"; do
    [[ -n "$id" && "$(_dropset_rate_id "$id")" == "$bare" ]] && return 0
  done
  print -ru2 -- "dropset: $bare has no [models.rates] entry — its cost" \
    'will read as excluded at the close. Launching anyway.'
  return 0
}

# Internal: the start-or-resume core, given an already-computed session id.
#
# THE IDEMPOTENCY IS FORCED, NOT OVER-ENGINEERED. It would be simpler to ask
# the CLI whether a named session exists, and there is no way to: `claude` has
# no session-listing flag in any spelling, `-n/--name` sets only a DISPLAY
# name, and `-r/--resume` takes a session ID (a bare string opens an
# interactive picker filtered by that term — which is not a resume). So the
# only deterministic handle is a session id we compute ourselves, with the
# on-disk transcript as the existence check.
#
# The model rides BOTH branches; the name and the initial prompt ride only the
# create path. That split is the point, and getting it wrong is silent: `-n`
# sets a display name and the prompt bootstraps a skill, so re-passing either
# on a resume is meaningless — but the model is per-launch, and a scheduler
# session is reopened many times a day. Pinning it only on create would honor
# the pin on the day's FIRST launch and quietly drop to the saved default on
# every reopen after it — the "still works, so nobody notices" slip.
#
# The caller computes the id, so one core serves every key: `schedule` keys on the
# day (`_dropset_daily_sid`, inside its cycle loop); `plan` keys
# on its ISSUE, because a design thread outlives a day and resuming it tomorrow is
# the whole point. Everything below the id — the idempotency, the model pin
# riding both branches, the permission mode — is identical for both, and the
# operator's stated abstraction is that these launchers differ only in the
# briefing.
#
#   $1 session id   $2 display name   $3 initial prompt
#   $4 model to pin, resolved by `_dropset_tier` — required
#   $5 worktree tag, or "" to run in the base checkout
#
# THE MODEL TRAVELS AS `ANTHROPIC_MODEL`, SCOPED TO THE ONE `claude` COMMAND —
# not as a `--model` flag, and not exported. The environment is the delivery
# the Bedrock path already used, so both substrates now pin the same way; and a
# command-scoped assignment cannot outlive the session into the tab, so a bare
# `claude` typed there afterwards is unmanaged rather than silently pinned.
# The caller has already put the shell on its substrate (`_dropset_substrate_enter`).
#
# THE WORKTREE FLAG RIDES THE CREATE BRANCH ONLY. `-w` *creates* a worktree, so
# passing it on the resume branch would ask for a second one every time a
# long-lived thread is reopened. The asymmetry is the point, not an oversight.
#
# THE EXISTENCE CHECK IS BY ID, NOT BY SLUG. It used to build one path from the
# base repo's slug, on the belief that `claude -w <tag>` files its transcript
# there. Current Claude Code files it under the WORKTREE's slug instead
# (measured: a `-w` session's transcript sits only under
# `…-claude-worktrees-<tag>`), so every reopen of a worktree-launched advisor
# session missed, took the create branch, and re-ran the bootstrap
# prompt on top of the existing history. The id is a UUID we computed, so a
# glob over every project directory answers "does this session exist" without
# knowing the filing rule — older sessions filed under the base slug included.
# A live worktree is where any hit resumes: a copy under another slug is first
# hard-linked under the worktree's (`resolve_session.py --adopt-session`), or
# the resume refuses with the instruction that works. Only a pruned worktree
# resumes from the base checkout, with its warning.
# Internal: THE shared launcher — every managed `claude` start or resume goes
# through here. $1 the session's model, the rest `claude`'s own arguments.
#
# On Bedrock it binds every sub-agent slot to a tier (see "Model tiers"), and
# `local -x` scopes each to this one command exactly as `ANTHROPIC_MODEL` is:
# none outlives the session into the tab. A tier that does not resolve refuses
# the launch, since an unbound slot silently runs Claude Code's own table. The
# refusal comes after the caller made its worktree and marker; a relaunch once
# the tier is set reads both back, so the orphan costs nothing.
#
# Every 1Password read a launch makes is done by now, the Bedrock bearer token
# included, so the CLI is signed out here (`_dropset_op_signout`), right after the
# secrets gate, whose re-read of a rejected value is a read too. A secret that
# does not verify refuses here; the `issue resume` picker, the one launch
# that bypasses this function, runs the same gate itself.
_dropset_claude() {
  setopt localoptions noxtrace noverbose
  local secrets_ok=1
  # A parked Bedrock token (`_dropset_handoff_take`) lives only as long as this
  # client: moved from the tab's shell into this command's scope, so it is gone
  # once the session exits.
  local parked="${_DROPSET_HANDOFF_BEDROCK-}"
  unset _DROPSET_HANDOFF_BEDROCK
  [[ -n "$parked" ]] && local -x _DROPSET_HANDOFF_BEDROCK="$parked"
  parked=''
  _dropset_secrets_gate || secrets_ok=0
  _dropset_op_signout
  (( secrets_ok )) || { _dropset_substrate_unset; return 1; }
  _dropset_fleet_knobs || { _dropset_substrate_unset; return 1; }
  local -a mcp
  _dropset_mcp_args "${_dropset_mcp_role-}" "${_dropset_class_key:-${_dropset_mcp_role-}}" ||
    { _dropset_substrate_unset; return 1; }
  mcp=("${reply[@]}")
  local -x ANTHROPIC_MODEL="$1"
  _dropset_rate_warn "$1"
  shift
  # The iTerm permission debounce, under the name the painter's hooks and the
  # per-tty monitor they start read (see iterm-colors.sh). The monitor reads it
  # once at start, so a change needs a fresh launch, then
  # `iterm_deploy.py --restart` to replace the monitor. A launch output, not
  # config: the hooks' own name, scoped to this one command.
  local iterm_perm_debounce_seconds=5 models_background
  local session_autocompact_window=1000000
  _dropset_cfg iterm.perm_debounce_seconds models.background \
    session.autocompact_window || {
    _dropset_substrate_unset
    return 1
  }
  local -x ITERM_PERM_DEBOUNCE_SECONDS="$iterm_perm_debounce_seconds"
  # The client's auto-compact window, from `session.autocompact_window`: a
  # launch output on this one command's environment, never exported into the
  # shell (see session-helpers.md, "The auto-compact window").
  local -x CLAUDE_CODE_AUTO_COMPACT_WINDOW="$session_autocompact_window"
  # The id this launch seeded or resumes, exported so the session's metrics
  # tail resolves it on its first path whatever the verb. `--resume <tag>` (a
  # picker filter) and `--continue` name no id, so an inherited one is blanked
  # rather than passed on to a different session.
  local -x CLAUDE_SESSION_ID=''
  local i
  for (( i = 1; i < $#; i++ )); do
    [[ "${@[i]}" == (--session-id|--resume) &&
      "${@[i+1]}" =~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' ]] &&
      CLAUDE_SESSION_ID="${@[i+1]}"
  done
  if [[ -n "$CLAUDE_CODE_USE_BEDROCK" ]]; then
    local executor helper
    # Not silenced: a sub-agent tier missing its window suffix warns here,
    # since only the session's own tier was resolved before.
    { read -r executor; } <<< "$(_dropset_tier executor bedrock)"
    { read -r helper; } <<< "$(_dropset_tier helper bedrock)"
    if [[ -z "$executor" || -z "$helper" ]]; then
      print -u2 'dropset: a Bedrock launch binds sub-agents to the executor and' \
        'helper tiers — set models.executor and models.helper. Refusing.'
      _dropset_substrate_unset
      return 1
    fi
    # A task launch's sub-agents inherit the session's own tier; every other
    # role keeps the executor. The `opus` slot is a per-call choice, not the
    # no-model default, so it stays on the executor.
    local subagent="$executor"
    [[ "${_dropset_subagent_inherit-}" == yes ]] && subagent="$ANTHROPIC_MODEL"
    local -x CLAUDE_CODE_SUBAGENT_MODEL="$subagent"
    local -x ANTHROPIC_DEFAULT_OPUS_MODEL="$executor"
    local -x ANTHROPIC_DEFAULT_SONNET_MODEL="$helper"
    # Background only notes an unset value (`_dropset_bedrock_env`); unbound, the
    # slot is Claude Code's own.
    [[ -n "$models_background" ]] &&
      local -x ANTHROPIC_DEFAULT_HAIKU_MODEL="$models_background"
  fi
  # A caller that names a class record (`_dropset_class_key`, see `_dropset_class_stamp`)
  # launches from a subshell that stamps its own pid and then `exec`s, so the
  # record names the `claude` process itself. A function `claude` (the test
  # stub) cannot be exec'd, so it is called instead.
  if [[ -n "$_dropset_class_key" ]]; then
    (
      _dropset_class_stamp "$_dropset_class_key" "$_dropset_class"
      (( $+functions[claude] )) && { claude "${mcp[@]}" "$@"; exit; }
      exec claude "${mcp[@]}" "$@"
    )
  else
    claude "${mcp[@]}" "$@"
  fi
}

# Internal: THE MCP SERVER SET a launch passes, left in `reply` as the strict
# pair (`--strict-mcp-config --mcp-config <set file>`). $1 the launch role —
# `_dropset_mcp_role`, which every launch entry sets in dynamic scope (`task`,
# `chore`, `plan`, `schedule`, `curate`, `audit`) — and $2 the session
# key the set file is named for. `mcp_server_set.py write` resolves the set
# (the role's empty default, joined with the issue body's and the session
# record's names) and writes the file; its `check` is the
# start check, refusing a file that differs from the resolved set. The strict
# pair alone also drops the hosted (claude.ai) connectors. A launch naming no
# role refuses rather than loading every MCP server. The set is fixed for the
# life of the client: changing it is a quit and a reopen, never `/mcp`, whose
# toggle is written per project path and outlives the session.
_dropset_mcp_args() {
  local role="$1" key="$2" line file
  local tool="$_DROPSET_REPO/.claude/tools/mcp_server_set.py"
  reply=()
  if [[ -z "$role" ]]; then
    print -u2 'dropset: this launch names no MCP role (`_dropset_mcp_role`) —' \
      'refusing rather than loading every MCP server.'
    return 1
  fi
  line="$(python3 "$tool" write --role "$role" --key "$key" \
    --dir "$_DROPSET_SUBSTRATE_DIR")" || return 1
  file="${line%%$'\t'*}"
  [[ "$line" == *$'\t'* && -f "$file" ]] || {
    print -ru2 -- "dropset: mcp_server_set.py wrote no set file ('$line')."
    return 1
  }
  python3 "$tool" check --role "$role" --key "$key" --dir "$_DROPSET_SUBSTRATE_DIR" \
    --file "$file" || return 1
  print -ru2 -- "dropset: MCP servers: ${line#*$'\t'}"
  reply=(--strict-mcp-config --mcp-config "$file")
}

# Internal: split the TRAILING SERVER WORDS off "$@" — `+<name>` adds a
# configured MCP server to the session's record, `-<name>` removes one — the
# words every launch verb takes after its own arguments (`issue 1234
# +aws-docs`, `schedule bedrock +linear`). The rest is left in `reply`, the
# words in `_dropset_mcp_edits`, which the caller declares local (dynamic scope).
# The grammar is `session_dispatch.validate`'s, which types the same words.
_dropset_mcp_split() {
  local -a args=("$@")
  _dropset_mcp_edits=()
  while (( $#args )) && [[ "$args[-1]" =~ '^[+-][A-Za-z0-9][A-Za-z0-9_-]*$' ]]; do
    _dropset_mcp_edits=("$args[-1]" "${_dropset_mcp_edits[@]}")
    args[-1]=()
  done
  reply=("${args[@]}")
}

# Internal: write the session RECORD of MCP servers, `<key>.servers` beside the
# substrate marker (a name per line; a daily role's key is `sessions/<id>`),
# which every launch and reopen reads through `_dropset_mcp_args`. $1 the record key,
# $2 the launch role, the rest `+<name>` / `-<name>` words applied in order
# (`mcp_server_set.py record` refuses an unknown name, listing the configured
# ones, and a `-` of a role default). `_dropset_mcp_from`, when the caller sets it,
# is a key whose record seeds an empty one (a daily role's cycle relaunch).
# A launch with no words and no seed leaves the record as it is.
_dropset_mcp_record() {
  local key="$1" role="$2"
  shift 2
  (( $# )) || [[ -n "${_dropset_mcp_from-}" ]] || return 0
  local -a from=()
  [[ -n "${_dropset_mcp_from-}" ]] && from=(--from "$_dropset_mcp_from")
  python3 "$_DROPSET_REPO/.claude/tools/mcp_server_set.py" record --key "$key" \
    --role "$role" --dir "$_DROPSET_SUBSTRATE_DIR" "${from[@]}" -- "$@" >/dev/null
}

# Internal: refuse a launch while either fleet knob the machine-load probe
# requires is unset or not a number, naming the key — the same refusal an
# unset model tier gets. `fleet.total` is the ceiling on top-level sessions
# of every class, `fleet.cpu_load_max` the one-minute load average above
# which no new builder starts; both are per machine, so the repo carries no
# default. Read live from the dev config at every launch, so an edit there
# reaches the next one, a cycle relaunch included.
#
# The cargo pool's two knobs join them while the pool is on: `cargo_pool.lanes`
# (how many builds run at once across the fleet) and `cargo_pool.build_jobs`
# (how many compiler processes one build runs), each a whole number of at least
# 1. Their product is the fleet's compiler ceiling, so neither has a repo
# default. While a profile still sets `CARGO_BUILD_JOBS`, that variable stands
# in for an unset `cargo_pool.build_jobs`; the refusal comes only when both are
# unset, and names the key.
#
# NOTHING IS EXPORTED but one: the load probe, the dispatchers and the lane tool
# read the file themselves, as the gate here does. `CARGO_BUILD_JOBS` is cargo's
# own name, exported on success (when the pool's hook has not already), since
# cargo reads its job bound from its environment.
_dropset_fleet_knobs() {
  local name value rc=0 fleet_total fleet_cpu_load_max cargo_pool_enabled
  local cargo_pool_lanes cargo_pool_build_jobs
  # Name, value pairs, in the order the refusals print.
  local -a knobs
  _dropset_cfg fleet.total fleet.cpu_load_max cargo_pool.enabled \
    cargo_pool.lanes cargo_pool.build_jobs || return 1
  knobs=(fleet.total "$fleet_total" fleet.cpu_load_max "$fleet_cpu_load_max")
  # An inherited bound (the hook's export, a hand pin or a profile that still
  # sets the variable) wins, as it does in the hook, and is the value checked
  # and exported; the key is the bound for a shell with none, so both profiles
  # work at once.
  [[ "$cargo_pool_enabled" == 0 ]] ||
    knobs+=(cargo_pool.lanes "$cargo_pool_lanes" \
      cargo_pool.build_jobs "${CARGO_BUILD_JOBS:-$cargo_pool_build_jobs}")
  for name value in "${knobs[@]}"; do
    if [[ -z "$value" ]]; then
      print -u2 "dropset: $name is unset — set it in the dev config (the" \
        'repo pins no fleet budget). Refusing to launch.'
      rc=1
    elif [[ $name == (cargo_pool.lanes|cargo_pool.build_jobs) ]]; then
      [[ "$value" == <-> ]] && (( value >= 1 )) && continue
      print -ru2 -- "dropset: $name ('$value') is not a whole number of at" \
        'least 1. Refusing to launch.'
      rc=1
    elif [[ "$value" != <->(|.<->) || \
      ( $name == fleet.total && "$value" != <-> ) ]]; then
      print -ru2 -- "dropset: $name ('$value') is not a non-negative" \
        'number. Refusing to launch.'
      rc=1
    fi
  done
  # An inherited value (the hook's export or a hand pin) is already in place;
  # only a bare shell, which the hook never reached, gets the key's value.
  (( rc )) || [[ "$cargo_pool_enabled" == 0 ]] ||
    export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-$cargo_pool_build_jobs}"
  return $rc
}

# Internal: `_dropset_claude` ($2…) with the cargo pool keyed for worktree $1 (a
# directory name under .claude/worktrees, or "" for none). EVERY LAUNCH INTO A
# WORKTREE GOES THROUGH HERE: the launcher runs in the base checkout and `-w`
# enters the worktree inside the CLI, where no `chpwd` fires, so a launch that
# skipped it handed its session the BASE checkout's lane and per-checkout keys
# — one artifact slot shared by every such session, the leak in which one
# sibling's in-flight rename failed builds in four others. The pool is keyed
# only for an existing directory: `_dropset_worktree_ensure` creates it on every
# create path, and a resume whose worktree is gone keeps the base keys. A
# worded tag, whose worktree only the CLI would have created, is refused at
# launch for exactly that reason. The `always` hands the tab back its own
# values however the launch ends.
_dropset_claude_pooled() {
  local wt_dir="$_DROPSET_REPO/.claude/worktrees/$1"
  shift
  [[ "$wt_dir" != */ && -d "$wt_dir" ]] && _dropset_cargo_pool "$wt_dir"
  {
    _dropset_claude "$@"
  } always {
    _dropset_cargo_pool
  }
}

# Internal: write the class record the machine-load probe counts sessions by —
# `<key>.class` beside the substrate marker, holding `<class> <pid>`. $1 the
# marker key, $2 the class, or "" to keep the recorded one (the dispatcher
# writes a chore's from its issue body), else `building`. Called from the
# launch subshell just before `exec`, so the pid is `claude`'s; a record
# counts only while that pid is a live `claude`, so it needs no cleanup.
# Best-effort, like `_dropset_substrate_write`: a lost record counts as building.
_dropset_class_stamp() {
  local file="$_DROPSET_SUBSTRATE_DIR/$1.class" cls
  cls="$(_dropset_class_resolve "$1" "$2")"
  zmodload -F zsh/system p:sysparams 2>/dev/null || return 0
  mkdir -p "${file:h}" 2>/dev/null || return 0
  print -r -- "$cls $sysparams[pid]" >| "$file" 2>/dev/null
  return 0
}

# Internal: the class a launch runs as — $2 when given, else the one recorded
# in `<$1>.class`, else `building` (an unrecorded session counts as building).
# Shared by the class record and the launch record, so the two never disagree.
_dropset_class_resolve() {
  local file="$_DROPSET_SUBSTRATE_DIR/$1.class" recorded
  if [[ -n "$2" ]]; then
    print -r -- "$2"
    return 0
  fi
  [[ -n "$1" && -r "$file" ]] && read -r recorded _ < "$file" 2>/dev/null
  [[ "$recorded" == (building|free) ]] && print -r -- "$recorded" ||
    print -r -- building
}

# Internal: the kick-off `session_dispatch.py --kickoff` left for issue $1, as
# `<$1>.kickoff.md` beside its class record. Set REPLY to $2 (the boot prompt,
# or "" for a reopen) followed by the kick-off text, and remove the file, so
# the text is delivered exactly once: a new session gets it as the boot
# skill's arguments, a reopened one (`claude --resume <id> <prompt>`) as its
# next message. With no file, REPLY is $2 unchanged. Set in REPLY rather than
# printed, so a substitution never strips the text's newlines.
_dropset_kickoff() {
  local file="$_DROPSET_SUBSTRATE_DIR/$1.kickoff.md" text
  REPLY="$2"
  [[ -n "$1" && -r "$file" ]] || return 0
  text="$(<"$file")" 2>/dev/null || return 0
  if [[ -n "$text" ]]; then
    # Two steps: `$'…'` is not expanded inside a `${2:+…}` alternative.
    REPLY="Kick-off from the dispatcher:"$'\n\n'"$text"
    [[ -n "$2" ]] && REPLY="$2"$'\n\n'"$REPLY"
  fi
  rm -f -- "$file"
  return 0
}

_dropset_session() {
  local sid="$1" name="$2" prompt="$3" model="$4" worktree="$5"

  if [[ -z "$model" ]]; then
    print -u2 'dropset: no model resolved for this session — refusing to launch.'
    return 1
  fi

  local wt_dir wt_slug
  local -a worktree_flag prompt_arg found
  [[ -n "$worktree" ]] && worktree_flag=(-w "$worktree")
  # An ARRAY rather than a bare "$prompt", so a verb with no bootstrap skill to
  # run passes no positional at all. Spelled directly, an empty prompt reaches
  # the CLI as an empty argument, which is a different thing from omitting it.
  [[ -n "$prompt" ]] && prompt_arg=("$prompt")

  _dropset_base || return 1
  _dropset_secrets || return 1

  # `(N)` makes a miss an empty array rather than a glob error. The config dir
  # follows `CLAUDE_CONFIG_DIR` the way resolve_session.py's `claude_home` does.
  found=("${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/projects/*/"$sid".jsonl(N))

  if (( ${#found} )); then
    # The project slug replaces every `/` and `.` in the cwd with `-` — the
    # rule resolve_session.py's `slugify` encodes. `$PWD` is the base checkout
    # here (`_dropset_base`), so this is the worktree path Claude Code slugged.
    # Every hit is tested, not the first: a session once resumed from inside
    # its worktree can have a copy under BOTH slugs, and glob order is not a
    # contract. `(I)` matches per element; a quoted `(M)…:#` would match the
    # JOINED array as one string and miss whenever the base copy sorts last.
    [[ -n "$worktree" ]] && wt_dir="$PWD/.claude/worktrees/$worktree"
    wt_slug="${wt_dir//[\/.]/-}"
    # A LIVE WORKTREE IS WHERE THE SESSION RESUMES, whatever slug its
    # transcript is filed under. A copy filed only under the base slug (some
    # `-w` sessions still land there, unexplained — ENG-2468) is first
    # hard-linked under the worktree's slug, so the client finds it from
    # inside; a link that fails refuses, printing the instruction that works,
    # rather than reopening in base, where every relative path in the history
    # and the worktree edit-path guard point at the wrong tree.
    if [[ -n "$wt_dir" && -d "$wt_dir" ]]; then
      if (( ! ${found[(I)*/$wt_slug/$sid.jsonl]} )); then
        python3 "$_DROPSET_REPO/.claude/tools/resolve_session.py" \
          --adopt-session "$sid" --worktree "$wt_dir" >/dev/null || return 1
      fi
      cd "$wt_dir" || return 1
      # The auditor's purge drops an idle worktree's node_modules, so a resume
      # reinstalls them before the session runs its first pnpm command. A
      # no-op when they are present; a failure is said, never a stop.
      python3 "$_DROPSET_REPO/.claude/tools/ensure_node_modules.py" \
        --worktree-root "$wt_dir" >&2 ||
        print -u2 "dropset: node_modules reinstall failed in $wt_dir —" \
          "run \`pnpm --dir frontend install\` before a pnpm command."
    fi
    # A resume passes no `-w`, so a worktree that has since been pruned is NOT
    # re-created: the session reopens with its cwd in the base checkout while
    # every path in its history points into a directory that no longer exists.
    # That is the worktree-edit-path pitfall arriving by default, and it is a
    # state only this change makes reachable — before it, neither verb had a
    # worktree, so resuming in the base repo was always right. Say it out loud
    # rather than letting it read as a normal reopen.
    if [[ -n "$worktree" ]] && ! _dropset_worktree_of "$worktree" >/dev/null; then
      print -u2 "dropset: worktree $worktree is gone — resuming in the base" \
        "checkout. Re-creating it restores TRACKED files only; an untracked" \
        "spec file written there is not recoverable, so work from Linear."
    fi
    # The caller's class (`_dropset_class_key` / `_dropset_class`, in scope here), the
    # same one its class record stamps.
    _dropset_load_record "$sid" "$(_dropset_class_resolve "$_dropset_class_key" "$_dropset_class")"
    # A kick-off dispatched to an issue whose session already exists is its
    # next message, so `issue <n>`'s idempotent relaunch loses nothing.
    _dropset_kickoff "$_dropset_class_key" ''
    [[ -n "$REPLY" ]] && prompt_arg=("$REPLY") || prompt_arg=()
    # Keyed for the worktree even without the `cd` (a pruned worktree resumes
    # from base), so the session still builds in the worktree's pool slot.
    _dropset_claude_pooled "$worktree" "$model" --resume "$sid" \
      --permission-mode auto "${prompt_arg[@]}"
  else
    [[ -n "$worktree" ]] && _dropset_worktree_ensure "$worktree"
    _dropset_session_mark "$sid"
    _dropset_load_record "$sid" "$(_dropset_class_resolve "$_dropset_class_key" "$_dropset_class")"
    if [[ -n "$prompt" ]]; then
      _dropset_kickoff "$_dropset_class_key" "$prompt"
      prompt_arg=("$REPLY")
    fi
    _dropset_claude_pooled "$worktree" "$model" --session-id "$sid" -n "$name" \
      --permission-mode auto "${worktree_flag[@]}" "${prompt_arg[@]}"
  fi
  local rc=$?
  _dropset_exit_estimate "$sid"
  return $rc
}

# Internal: does a transcript for session id $1 exist? The same glob
# `_dropset_session` tests, for a verb that must pick a substrate before it launches.
_dropset_session_exists() {
  local -a found
  found=("${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/projects/*/"$1".jsonl(N))
  (( ${#found} ))
}

# Internal: once a daily-role client has exited, set aside session $1's
# transcript when it records NO successful assistant turn — a launch that
# failed (every reply an API error, or none at all) rather than a session.
# Left in place it makes the day read warm to `_dropset_dev_fresh_day` and the next
# launch resume a session that never ran, which on 2026-11-29 the operator had
# to find and move by hand. Renamed to `<sid>.jsonl.stray` beside itself, never
# deleted: the `*.jsonl` globs stop matching it, the next launch creates the
# session afresh under the same id, and a misjudged one is one `mv` back. Says
# so in one line. A transcript with any successful reply is never touched, so a
# real session whose first reply happened to fail is kept.
_dropset_stray_transcript() {
  local f
  for f in "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/projects/*/"$1".jsonl(N); do
    awk '/"type": *"assistant"/ && !/"isApiErrorMessage": *true/ { found = 1; exit }
      END { exit !found }' "$f" && continue
    mv -f -- "$f" "$f.stray" &&
      print -u2 "dropset: set aside $f.stray — the launch recorded no" \
        'successful reply, so the next launch starts it afresh.'
  done
  return 0
}

# Internal: THE EXIT EPILOGUE — once `claude` returns, by `/exit`, Ctrl+C or
# Ctrl+D, print the session's cost estimate (`session_metrics.py --brief`) and
# write its sidecar beside the substrate marker, `sessions/<sid>.estimate`,
# which the daily digest compares its own figure against. A resumed session
# prints its cumulative figure, since the transcript is the whole session.
#
#   $1 session id, or "" to resolve it by tag after exit
#   $2 worktree tag — read only when $1 is empty
#   $3 launch time in epoch seconds — with $2, a transcript written before it
#      is not this launch's
#   $4 the id the launch resolved, priced when the by-tag lookup finds none
#
# The by-tag lookup is `resolve_session.py --last-session`, not the launch
# resolver: a session that closed its own worktree leaves its transcript under
# that worktree's slug, which the launch resolver stops looking at once the
# directory is gone. When that slug is gone too (an adopted transcript, whose
# original stays under the base's), `--continue` kept the id it resumed, so $4
# names the session still. It is the same block the closing message printed,
# now with the final figures: this print includes the closing turns.
#
# BEST-EFFORT: a failure prints one warning line naming the tool's exit code
# and the last line of its stderr (a usage error adds a line saying the
# shell predates the tool), and returns 0, so it never
# changes the exit status; the callers return `claude`'s own status. NOT A SessionEnd HOOK: a hook's stdout goes to
# the debug log and is never shown, and its default budget is 1.5 seconds. The
# one case this misses, the terminal closed outright, is left to the next
# digest.
#
# A session that closed its own worktree leaves this shell in a deleted
# directory, where every Python call fails with "No such file or directory",
# so the epilogue first moves the shell to the base checkout; a directory that
# is gone holds nothing to return to.
_dropset_exit_estimate() {
  local sid="$1" since=()
  [[ -n "$3" ]] && since=(--since "$3")
  if [[ ! -d "$PWD" ]] && ! cd "$_DROPSET_REPO" 2>/dev/null; then
    print -u2 'dropset: no session estimate — the working directory is gone' \
      'and the base checkout is unreachable.'
    return 0
  fi
  if [[ -z "$sid" && -n "$2" ]]; then
    sid="$(python3 "$_DROPSET_REPO/.claude/tools/resolve_session.py" \
      --tag "$2" --repo "$_DROPSET_REPO" --last-session "${since[@]}" 2>/dev/null)"
    [[ -n "$sid" ]] || sid="$4"
  fi
  if [[ -z "$sid" ]]; then
    print -u2 'dropset: no session estimate — the session id did not resolve.'
    return 0
  fi
  # stderr is captured, stdout still reaches the terminal through fd 3.
  local err rc why
  { err="$(python3 "$_DROPSET_REPO/.claude/tools/session_metrics.py" --brief \
    --session-id "$sid" \
    --estimate-out "$_DROPSET_SUBSTRATE_DIR/sessions/$sid.estimate" \
    2>&1 1>&3 3>&-)"; rc=$?; } 3>&1
  (( rc )) || return 0
  # An array, so a one-line stderr indexes its line, not its last character.
  local -a err_lines=( ${(f)err} )
  why="${err_lines[-1]}"
  print -r -u2 -- "dropset: no session estimate for ${sid%%-*} —" \
    "session_metrics.py exited $rc: ${why:-no error text}"
  # 2 with a usage line is the argument parser's error: the call this shell
  # sourced no longer matches the tool on disk (a flag retired since it
  # started). Python's own 2 for a missing script prints no usage line.
  (( rc == 2 )) && [[ "$err" == *usage:* ]] &&
    print -u2 'dropset: this shell predates the tool;' \
    'open a new tab to source the current call.'
  return 0
}

# Internal: set this iTerm session's `user.$1` variable to $2 ('' clears).
#
# A session variable rather than a title match, so a rename never breaks it, and
# rather than a /tmp file keyed by tty, so a reused tty never inherits a stale
# value. iTerm takes the value base64-encoded. A no-op outside iTerm or with no
# terminal on stdout.
_dropset_iterm_var() {
  [[ "$TERM_PROGRAM" == iTerm.app && -t 1 ]] || return 0
  printf '\e]1337;SetUserVar=%s=%s\a' "$1" "$(print -rn -- "$2" | base64)"
}

# Internal: set this tab's `user.dropset_role` to $1 ('' clears) — a daily role, or
# the worker kind `issue` launched — which `iterm-reorder.py` sorts by.
_dropset_iterm_role() {
  _dropset_iterm_var dropset_role "$1"
}

# Internal: hand this tab its promotion cap, `iterm.tab_promote_minutes`, as
# `user.dropset_promote_min` ('' clears it). iTerm starts the reorderer with no
# shell environment, so the knob rides on the tab; a changed value reaches a
# tab at its next launch or reopen. The reorderer reads unset, `0` or a
# non-number as no promotion, which is what an unreadable config hands it.
_dropset_iterm_promote() {
  local iterm_tab_promote_minutes=''
  (( $# )) || _dropset_cfg iterm.tab_promote_minutes 2>/dev/null
  _dropset_iterm_var dropset_promote_min "${1-$iterm_tab_promote_minutes}"
}

# Internal: whether `[iterm] disabled = true` opts this shell out of every
# escape. Read only once the cheap tests passed, so a non-iTerm shell runs no
# reader; an unreadable config reads as enabled, as an unset toggle does.
_dropset_iterm_disabled() {
  local iterm_disabled=0
  _dropset_cfg iterm.disabled 2>/dev/null
  [[ "$iterm_disabled" == 1 ]]
}

# THE SESSION→TTY MAP, written once at source time so the attend toggle and the
# colors script (`iterm-attend.sh`, `iterm-colors.sh`) find this shell's tty.
# The file is keyed by the bare session UUID (`${ITERM_SESSION_ID##*:}`), NEVER
# the whole id: its leading window/tab/pane prefix drifts when a pane is moved
# or split, so a coprocess launched later would look under a different key than
# the shell registered. Keep this rationale so the line is not "simplified" back
# to the full id. A profile that still carries the same line writes the same
# file with the same content, harmlessly. Only a shell whose standard input is
# a tty writes it: a non-tty shell that inherits the session id would put the
# text "not a tty" over the real map.
if [[ -n "${ITERM_SESSION_ID-}" && -t 0 ]] && ! _dropset_iterm_disabled; then
  { tty > "/tmp/iterm-session-tty-${ITERM_SESSION_ID##*:}" } 2>/dev/null
fi

# Internal: title this iTerm tab $1 (OSC 1, the tab title). It holds after the
# prompt returns until something retitles the tab — a Claude session started
# in it, or a prompt theme's own title hook. Same guard as the role, plus
# `iterm.disabled`, which opts out of every escape.
_dropset_iterm_title() {
  [[ "$TERM_PROGRAM" == iTerm.app && -t 1 ]] && ! _dropset_iterm_disabled ||
    return 0
  printf '\e]1;%s\a' "$1"
}

# Internal: give this tab the green attend mark a dispatched tab gets, through
# the committed `iterm-attend.sh --tty <tty> --mark` (sets, never toggles).
# Best-effort: a missing script or a refused mark is silent.
_dropset_iterm_attend() {
  local script="$_DROPSET_REPO/.claude/scripts/iterm-attend.sh"
  [[ "$TERM_PROGRAM" == iTerm.app && -n "$TTY" && -x "$script" ]] &&
    ! _dropset_iterm_disabled || return 0
  "$script" --tty "$TTY" --mark >/dev/null 2>&1
  return 0
}

# Internal: a deterministic per-TOPIC session UUID, seeded by kind + topic.
#
# Deliberately no date in the seed, which is the one substantive difference from
# `_dropset_daily_sid`: a plan session is a long-horizon thread that is meant to
# be resumed days later. Putting the date in would silently start a fresh
# conversation each day and lose the thread — the exact failure the verb
# exists to prevent.
_dropset_topic_sid() {
  local raw
  if (( $+commands[md5] )); then
    raw="$(printf 'dropset-%s-%s' "$1" "$2" | md5 -q)"
  else
    raw="$(printf 'dropset-%s-%s' "$1" "$2" | md5sum)"
    raw="${raw%% *}"
  fi
  print -r -- \
    "${raw:0:8}-${raw:8:4}-${raw:12:4}-${raw:16:4}-${raw:20:12}"
}

# Internal: the session id of the plan thread on issue $1. A thread created
# under the retired `architect` seed keeps its id: that one is taken when it has
# a transcript and the new seed has none. REMOVE-ALIAS(ENG-2989)
_dropset_plan_sid() {
  local sid old
  sid="$(_dropset_topic_sid plan "$1")"
  if ! _dropset_session_exists "$sid"; then
    old="$(_dropset_topic_sid architect "$1")"
    _dropset_session_exists "$old" && sid="$old"
  fi
  print -r -- "$sid"
}

# ---------------------------------------------------------------------------
# Substrate: which provider a session runs against.
#
# THE RULE IS CAPABILITY, NOT ATTENDANCE. A session runs on Bedrock unless it
# needs something Bedrock lacks — web search or deep research (web fetch works
# there, measured 2026-10-23) — or it is a Claude subscription session by role (`plan`).
# `schedule` left the subscription by default for pricing: a base-repo scheduler session on
# the subscription gets only a figure at Bedrock rates, never a billed one, and
# `schedule anthropic` remains the way back.
# Sub-agents are NOT a differentiator: Opus-spawning-Opus sub-agents are
# verified working on Bedrock.
#
# An earlier framing split on attendance (unattended work goes to Bedrock) and
# was superseded: who is watching says nothing about which tools the session
# needs, and the verbs that actually broke on Bedrock broke on capability.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Model tiers: which model a verb launches, named by ROLE, never by model.
#
#   ADVISOR      issue <n>, plan            substrate: the token's
#                (a board role's tier and default substrate: `tier.<role>`,
#                `substrate.<role>` in the dev config)
#   EXECUTOR     issue <n>, task                 substrate: the token's
#                sub-agents (not a task's)       (Bedrock launches only)
#                the `opus` alias                (Bedrock launches only)
#   HELPER       issue <n>, chore                substrate: the token's
#                the `sonnet` alias              (Bedrock launches only)
#   BACKGROUND   Claude Code's small-model slot  follows the session's substrate
#
# The names are capability-per-role on purpose, after the advisor/executor
# pairing in Claude's own docs: the advisor tier decides, the executor tier
# carries the work out, and the helper tier does the minor non-repo jobs that
# merit neither (a Sonnet-class model is the natural value). A family name
# (opus, haiku) drifts the first time the role changes family, and Claude
# Code owns those as its own alias slots; a substrate name ("seat") breaks the first time the top
# model leaves the subscription. The verb → tier table is the code below, and
# the tier → model + substrate table is the dev config's `[models]` section:
#
#   advisor                            (substrate: the verb's or token's)
#   executor                           (substrate: the issue token's)
#   helper                             (substrate: the issue token's)
#   background                         (applied on Bedrock launches only)
#
# NO MODEL ID IS COMMITTED, deliberately, and there is no fallback. A model
# ships every couple of months and the point of the tiers is to hot-swap it, so
# the one place a model is pinned is the dev config; the repo carries the key
# names and the schema only. A tier left unset refuses to launch and
# names the key, rather than quietly running a committed id that has gone
# a generation stale — the slip that motivated the tiers in the first place.
#
# ONE MODEL ID SERVES BOTH SUBSTRATES. Claude Code maps a first-party id
# (`claude-<family>-<version>`) to the `us.anthropic.` cross-region profile when
# it runs on Bedrock (measured from its request log), so a substrate override
# flips the provider without a second spelling. A Bedrock-form id still works on
# Bedrock; it just stops being portable.
#
# The BACKGROUND slot is Claude Code's small/fast model, exported as
# `ANTHROPIC_DEFAULT_HAIKU_MODEL`. Its docs name session title generation as the
# example background task and give no fuller list, so this claims no more; a
# failure there degrades a nicety, never task output. Pinned on Bedrock launches
# only — on the subscription Claude Code's own default is right — and unset
# there it is an informational line, not a refusal, since per the same docs a
# Bedrock session with `ANTHROPIC_MODEL` set routes background tasks to that
# model. Claude Code maps a first-party id in this slot to its `us.anthropic.`
# profile, as it does the primary model's (measured from its request log), so a
# first-party id is portable; a Bedrock-form id must be the exact profile id.
#
# EVERY SUB-AGENT LANE IS BOUND TO A TIER on every Bedrock launch (`_dropset_claude`,
# scoped to the one `claude` command as `ANTHROPIC_MODEL` is):
#
#   Agent `model:`  slot                              tier
#   (none)          CLAUDE_CODE_SUBAGENT_MODEL        executor (a task: its own)
#   opus            ANTHROPIC_DEFAULT_OPUS_MODEL      executor
#   sonnet          ANTHROPIC_DEFAULT_SONNET_MODEL    helper
#   haiku           ANTHROPIC_DEFAULT_HAIKU_MODEL     background
#
# The slot words are Claude Code's, not ours: its Agent tool accepts `opus`,
# `sonnet`, `haiku` or a raw model id and has no `helper` or `executor` slot,
# so a skill wanting a helper lane must spell it `sonnet`, and this binding is
# what makes that word mean the helper tier. So skill prose names the TIER with
# the slot word in parentheses — "the helper tier, spelled `sonnet` in the
# Agent call" — never the family alone. A per-call model and agent frontmatter
# still beat the no-model default, per Claude Code's sub-agent docs; the `[1m]`
# suffix rides along unchanged; the session's own model stays the explicit
# `ANTHROPIC_MODEL`. If Claude Code ever accepts custom alias names, the slot
# words retire for the tier names. On the subscription no slot is bound: a
# sub-agent with no model runs the session's own tier.
#
# The auto-mode permission classifier is deliberately absent: Claude Code picks
# its model itself and exposes no configuration for it, so it has no tier.
# ---------------------------------------------------------------------------

# Where a session's substrate choice is recorded. See `_dropset_substrate_write`.
_DROPSET_SUBSTRATE_DIR="$_DROPSET_REPO/.claude/session-substrate"

# Internal: normalize a worktree tag. An issue reference becomes its BARE
# NUMBER — `882`, `eng-882`, and the retired role spellings `ceo-882` and
# `exp-882` all print `882` — so every issue-keyed session, tab and worktree
# directory is named by the number alone (operator ruling: the prefix is dead
# screen estate, and the number is what the operator looks up). Anything else
# passes through lowercased: the launch verbs refuse it, and `cdds` and
# `issue` use it to reach an existing worktree. Git
# BRANCHES are the one place the `eng-` prefix survives, for every verb that
# takes a worktree (`_dropset_worktree_ensure`), because Linear's GitHub integration
# links on that form.
#
# `10#` forces base ten, so a padded `0123` names issue 123, not octal 83.
#
# ONE owner, because the start and resume sides MUST agree. They did not: the
# start side let a non-`eng` name through literally while the resume side did
# `eng-${1#eng-}`, which force-prefixes. So a launch on `my-thing` recorded its
# substrate under `my-thing` and its resume looked for
# `eng-my-thing`, missed, and silently resumed on the subscription — a miss in exactly
# the direction the design calls silent. Deriving both from here makes the
# agreement structural rather than something two call sites have to remember.
_dropset_tag_of() {
  local tag="${1:l}"
  [[ "$tag" == (eng|ceo|exp)-<-> ]] && tag="${tag#*-}"
  [[ "$tag" == <-> ]] && tag=$(( 10#$tag ))
  print -r -- "$tag"
}

# Internal: the worktree directory that holds a tag, or non-zero when none does.
#
# The bare tag first, then the spellings worktrees were created under before
# the bare-number rename — `eng-<n>` for `task` and issue-keyed `explore`,
# `ceo-<n>` for a `plan` launched with a numeric topic, `exp-<n>` for an
# older explore. Those directories are grandfathered rather than moved: an
# in-flight session's transcript stamps its cwd into the old path, so renaming
# the directory would orphan the conversation. This lookup is the compatibility
# seam, and it retires itself as the old worktrees are pruned. A worded
# `ceo-<topic>` names no issue, so no number reaches it.
_dropset_worktree_of() {
  local tag="$1" dir
  local -a candidates=("$tag")
  [[ "$tag" == <-> ]] && candidates+=("eng-$tag" "ceo-$tag" "exp-$tag")
  for dir in "${candidates[@]}"; do
    if [[ -d "$_DROPSET_REPO/.claude/worktrees/$dir" ]]; then
      print -r -- "$dir"
      return 0
    fi
  done
  return 1
}

# Internal: the worktree a launch should pass to `claude -w` — the existing one
# for this tag, pre-rename spellings included, or the bare tag when none exists.
# Creating a bare `<n>` beside a live `eng-<n>` / `ceo-<n>` would split the
# thread: every resume prefers the bare directory, so the old conversation
# would go unreachable by number. It does not know which session kind is
# launching: with two pre-rename kinds on one number it takes the first in
# `_dropset_worktree_of`'s order, the same cross-kind sharing the bare `<n>` accepts.
_dropset_launch_dir() {
  _dropset_worktree_of "$1" || print -r -- "$1"
}

# Internal: pre-create an issue-keyed worktree on its `eng-<n>` branch, before
# `claude -w <n>` runs. ONE SCHEME FOR EVERY VERB THAT TAKES A WORKTREE — `task`
# and `plan` alike: the directory is the bare number and the
# branch is `eng-<n>` (operator ruling, 2026-10-20). The CLI has no flag to
# choose the branch and names it `worktree-<n>`, which only `init-pr` ever
# renamed, so a read-only session's branch read differently from a task's. But
# `-w` REUSES an existing worktree — every `task` relaunch relies on that — so
# creating it here first is how the branch gets the scheme's name.
#
# A no-op for an existing directory (pre-rename spellings included, which
# `_dropset_launch_dir` has already resolved) and for a worded tag, which no launch
# verb lets through. An `eng-<n>`
# branch that outlived its worktree is checked out where it stands, not reset
# to `origin/main` — it may hold the earlier session's work. `--no-track`:
# from `origin/main` git would otherwise set main as the upstream, and then
# `git status` and the pruner's unpushed count would read against the wrong
# branch. Best-effort: on any failure it warns and the CLI creates the worktree
# itself, under the old branch name, which the pruner still resolves.
_dropset_worktree_ensure() {
  local dir="$1" branch="eng-$1" wt="$_DROPSET_REPO/.claude/worktrees/$1"
  [[ "$dir" == <-> && ! -d "$wt" ]] || return 0
  if git -C "$_DROPSET_REPO" show-ref --verify --quiet "refs/heads/$branch"; then
    git -C "$_DROPSET_REPO" worktree add --quiet "$wt" "$branch"
  else
    git -C "$_DROPSET_REPO" worktree add --quiet --no-track -b "$branch" "$wt" \
      origin/main
  fi || print -u2 "dropset: could not pre-create worktree $dir on $branch —" \
    "the CLI will create it as worktree-$dir"
  return 0
}

# Internal: the substrate-marker key for a tag. A marker written before the
# rename sits under `eng-<n>`; reading it there keeps a pre-rename Bedrock
# session resuming on Bedrock instead of silently moving to the subscription.
_dropset_marker_key() {
  local tag="$1"
  if [[ "$tag" == <-> && ! -f "$_DROPSET_SUBSTRATE_DIR/$tag" \
    && -f "$_DROPSET_SUBSTRATE_DIR/eng-$tag" ]]; then
    tag="eng-$tag"
  fi
  print -r -- "$tag"
}

# Internal: may an advisor launch record its tier for this tag? Only when the
# marker already says advisor (a reopen) or no worktree exists yet (this launch
# creates it). The advisor `.tier` LIFTS the pruner's executor refusal, so it
# must never land on an unmarked tree another launch made — a hand-run
# `claude -w <n>` may hold uncommitted work there.
_dropset_advisor_may_mark() {
  [[ "$(cat "$_DROPSET_SUBSTRATE_DIR/$1.tier" 2>/dev/null)" == advisor ]] \
    || ! _dropset_worktree_of "$1" >/dev/null
}

# Resolve a tier to the model and substrate a launch uses. Prints two lines,
# model then substrate. NON-ZERO MEANS DO NOT LAUNCH.
#
#   $1 tier (`advisor` | `executor` | `helper`)
#   $2 substrate override, or "" for the default (the advisor's: its config)
#
# This is the deterministic, pre-session half of fail-fast: a tier whose config
# does not resolve refuses here, offline and free, rather than starting a
# session that fails on its first turn. Measured, that is what the CLI does
# with an unknown id — it starts, then the first request returns `400 The
# provided model identifier is invalid`. Whether an id names a real model is a
# network question and is NOT asked per launch; `models check` asks it for free.
#
# A configured model on Bedrock carrying no window suffix WARNS and is still
# used: the override is the operator's to make, and Bedrock defaults an
# unsuffixed id to 200k without saying so.
_dropset_tier() {
  local tier="$1" override="$2" model substrate var="models.$1"
  local src="the $tier substrate" models_advisor models_executor models_helper
  case "$tier" in
    # A daily verb's substrate is its word (default `substrate.<role>`) and a
    # plan's its issue token's, handed in as the override on every launch
    # and reopen; only `models` passes none.
    advisor)
      _dropset_cfg models.advisor || return 1
      model="$models_advisor"
      substrate="${override:-bedrock}"
      ;;
    # A task's or chore's substrate is its issue token's, handed in as the
    # override on every launch and reopen; only `models` passes none.
    executor)
      _dropset_cfg models.executor || return 1
      model="$models_executor"
      substrate="${override:-bedrock}"
      ;;
    helper)
      _dropset_cfg models.helper || return 1
      model="$models_helper"
      substrate="${override:-bedrock}"
      ;;
    *)
      print -u2 "dropset: unknown model tier '$tier'"
      return 1
      ;;
  esac

  if [[ -z "$model" ]]; then
    print -u2 "dropset: $var is unset — set it to a model id in the dev" \
      'config (the repo pins no model). Refusing to launch.'
    return 1
  fi

  if [[ "$substrate" != (anthropic|bedrock) ]]; then
    # `-r` throughout: these echo operator config, so escapes stay literal.
    print -ru2 -- "dropset: $src ('$substrate') must be" \
      'anthropic or bedrock — refusing to launch.'
    return 1
  fi
  if [[ "$model" == *[[:space:]]* ]]; then
    print -ru2 -- "dropset: $var ('$model') is not a model id — refusing to launch."
    return 1
  fi
  if [[ "$substrate" == bedrock \
    && "$model" != *'[1m]' && "$model" != *'[200k]' ]]; then
    print -ru2 -- "dropset: $var ('$model') has no context-window suffix —" \
      'Bedrock will use 200k, not 1M, and will not say so.'
  fi
  print -r -- "$model"
  print -r -- "$substrate"
}

# Internal: put the calling shell on a tier's substrate. $1 substrate, $2 verb
# name for messages. Non-zero means DO NOT LAUNCH.
#
# THE ORDER IS THE SUBSCRIPTION PIN. An anthropic launch clears whatever an earlier
# Bedrock launch in this tab left behind FIRST, and only then does the verb hand
# its own model to `claude` — so an inherited pin can never win.
_dropset_substrate_enter() {
  if [[ "$1" == bedrock ]]; then
    _dropset_bedrock_env
  else
    _dropset_subscription_guard "$2"
  fi
}

# Record the substrate a session launched on, keyed by worktree tag.
#
# Every call site (the task, plan and chore starts) passes a worktree
# tag. The per-SESSION record beside it is `_dropset_session_mark`'s: one tag can
# hold several sessions on different substrates, and a base-repo session
# (`schedule`) has no tag at all.
#
# WHY A MARKER AT ALL: a resume must land on the substrate its session started
# on, and the slip is silent in BOTH directions. A Bedrock session resumed onto
# the subscription quietly eats its 5-hour window; a subscription session resumed
# onto Bedrock quietly spends credits on attended work. Neither errors, so
# neither gets noticed until the bill or the window does the telling.
#
# Best-effort by design — an unwritable state directory must not fail a launch,
# so every path returns 0. The cost of a missing marker is the conservative
# default — anthropic substrate, and (see `_dropset_resume_tier`) the advisor tier's
# model rather than the executor's — which is the next function.
#
# An optional $3 tier (`advisor` | `helper`) is written to `<key>.tier`;
# omitting it removes any such file, so the last launch that writes the marker decides
# its resume tier.
#
# The issue token a NEW launch ran under (`Task/Bedrock`) is written to
# `<key>.token` when the caller's `_dropset_launch_token` is set — `issue`'s
# new-launch path sets it, a reopen does not, so a resume never rewrites it and
# a retitled issue keeps the token its money was spent as. `fleet_cost.py`'s
# by-verb row keys a session on it before its bootstrap prompt. Beside it,
# `<key>.claude` holds `yes` or `no` from `_dropset_launch_claude` (the title was
# `Claude:` work), the same way: so a retitled issue keeps its launch flag,
# which splits the by-verb row's Claude column.
_dropset_substrate_write() {
  local key="$1" substrate="$2" tier="$3"
  mkdir -p "$_DROPSET_SUBSTRATE_DIR" 2>/dev/null || return 0
  print -r -- "$substrate" >| "$_DROPSET_SUBSTRATE_DIR/$key" 2>/dev/null
  if [[ -n "$tier" ]]; then
    print -r -- "$tier" >| "$_DROPSET_SUBSTRATE_DIR/$key.tier" 2>/dev/null
  else
    rm -f "$_DROPSET_SUBSTRATE_DIR/$key.tier" 2>/dev/null
  fi
  if [[ -n "$_dropset_launch_token" ]]; then
    print -r -- "$_dropset_launch_token" >| "$_DROPSET_SUBSTRATE_DIR/$key.token" 2>/dev/null
  fi
  if [[ -n "$_dropset_launch_claude" ]]; then
    print -r -- "$_dropset_launch_claude" >| "$_DROPSET_SUBSTRATE_DIR/$key.claude" 2>/dev/null
    # The filed estimate (`<key>.estimate`, changed lines): written when the
    # launch's body stated one, cleared when it did not, so a retitled or
    # re-estimated issue never keeps an earlier launch's figure.
    if [[ -n "$_dropset_launch_estimate" ]]; then
      print -r -- "$_dropset_launch_estimate" >| "$_DROPSET_SUBSTRATE_DIR/$key.estimate" 2>/dev/null
    else
      rm -f "$_DROPSET_SUBSTRATE_DIR/$key.estimate" 2>/dev/null
    fi
  fi
  return 0
}

# Record the substrate a NEW session launched on, keyed by its session id:
# `sessions/<id>` holding `bedrock` or `anthropic`. Read by `schedule`'s reopen and
# by the pricing tools, which before it could not tell a Bedrock base-repo
# session from a subscription one, and reclassified a worktree's earlier sessions
# whenever a relaunch on the other substrate overwrote its tag marker.
#
# Decided by `CLAUDE_CODE_USE_BEDROCK`, so it runs after the caller has entered
# its substrate. WRITTEN ON CREATE ONLY, never on a resume (which never calls
# this) — but every create OVERWRITES. A create is reached only while no
# transcript exists, so an earlier record for the same id belongs to a launch
# that never started a session (a refused model, a tab closed at startup);
# keeping it would pin that attempt's substrate onto the session that did run,
# and every later reopen would resume it on the wrong provider.
# Best-effort, like `_dropset_substrate_write`.
_dropset_session_mark() {
  local dir="$_DROPSET_SUBSTRATE_DIR/sessions" substrate=anthropic
  [[ -n "$1" ]] || return 0
  [[ -n "$CLAUDE_CODE_USE_BEDROCK" ]] && substrate=bedrock
  mkdir -p "$dir" 2>/dev/null || return 0
  print -r -- "$substrate" >| "$dir/$1" 2>/dev/null
  return 0
}

# Internal: THE LAUNCH RECORD — run the machine-load probe and append its
# reading to `sessions/<id>.load` beside the session's substrate record, with
# the probe's `--sample` line to the fleet log at the same moment. $1 the
# session id, $2 its class, resolved by `_dropset_class_resolve` exactly as the
# class record is, so a chore the dispatcher classed as building records as
# building. Unlike `_dropset_session_mark` it runs on EVERY
# launch, create and resume alike, and appends, so a resumed session's record
# accumulates one line per reopen — the digest's wait section reads them.
# Best-effort and silent: a failed probe still appends a `no-reading` line,
# and nothing here can refuse a launch. Disowned in the background (`&!`), so
# a wedged system command (each probe read has a 10-second timeout) never
# delays the launch; the reading is taken the instant the launch starts.
_dropset_load_record() {
  [[ -n "$1" ]] || return 0
  mkdir -p "$_DROPSET_SUBSTRATE_DIR/sessions" 2>/dev/null || return 0
  python3 "$_DROPSET_REPO/.claude/tools/machine_load.py" --json --sample \
    --class "$2" --record "$_DROPSET_SUBSTRATE_DIR/sessions/$1.load" \
    >/dev/null 2>&1 &!
  return 0
}

# Internal: a fresh random session id, lowercased the way Claude Code writes
# one, for a launch with no computed id to key its `_dropset_session_mark` on.
_dropset_new_sid() {
  local raw
  if (( $+commands[uuidgen] )); then
    raw="$(uuidgen)"
  elif [[ -r /proc/sys/kernel/random/uuid ]]; then
    raw="$(</proc/sys/kernel/random/uuid)"
  fi
  print -r -- "${raw:l}"
}

# Read back a recorded substrate. Prints `bedrock` or `anthropic`.
#
# **Absent means anthropic**, deliberately: every session that existed before
# markers did was a subscription session, and the conservative error is spending the
# subscription window rather than spending credits on something unintended. A
# garbage value — and the retired `seat` spelling — reads as anthropic for the
# same reason.
_dropset_substrate_read() {
  local marker="$_DROPSET_SUBSTRATE_DIR/$1" recorded=''
  [[ -f "$marker" ]] && recorded="$(cat "$marker" 2>/dev/null)"
  if [[ "$recorded" == 'bedrock' ]]; then
    print -r -- 'bedrock'
  else
    print -r -- 'anthropic'
  fi
}

# Which tier an `issue <n>` reopen re-pins. Prints `executor`, `advisor` or
# `helper`.
#
# A `<key>.tier` file reading `advisor` or `helper` wins: the plan agent and
# chore launches write one beside their substrate marker, so a
# `[Plan/Bedrock]` thread reopens on Bedrock AND on the advisor model, and
# a chore on the helper model. Otherwise a marker's PRESENCE is the tier record —
# present means an executor session (a task launch, which clears any `.tier` it
# finds), absent means an advisor session that wrote no marker (an older
# advisor launch, or a plan agent in a tree it may not mark). The pruner (`prune_worktrees.tier_of`) reads the same files but treats absent as
# unknown: it is the destructive side.
# The tier lives in its own file because session_metrics.py reads the marker
# as one bare word, so a second field in it would break that reader.
_dropset_resume_tier() {
  local tier=''
  [[ -f "$_DROPSET_SUBSTRATE_DIR/$1.tier" ]] \
    && tier="$(cat "$_DROPSET_SUBSTRATE_DIR/$1.tier" 2>/dev/null)"
  if [[ "$tier" == (advisor|helper) ]]; then
    print -r -- "$tier"
  elif [[ -f "$_DROPSET_SUBSTRATE_DIR/$1" ]]; then
    print -r -- 'executor'
  else
    print -r -- 'advisor'
  fi
}

# Internal: the model tier a NEW task launch of substrate $1 takes. Prints
# `executor` or `helper`; non-zero refuses the launch. The token's third part
# (`_dropset_launch_tier`, set by `issue` from `[Task/Bedrock/Helper]`) wins on
# either substrate. Otherwise a `Claude:` title (`_dropset_launch_claude`)
# reads `tier.task.claude` (alias `models.claude_task_tier`) and any other task
# `tier.task.product`; both default to the executor. The Claude default's
# `helper` holds only on Bedrock: on the subscription a review agent naming no
# model runs the session's own tier.
_dropset_task_tier_pick() {
  local tier_task_claude tier_task_product pick key=tier.task.product
  _dropset_cfg tier.task.claude tier.task.product || return 1
  if [[ -n "$_dropset_launch_tier" ]]; then
    pick="$_dropset_launch_tier" key='the issue token'
  elif [[ "$_dropset_launch_claude" == yes ]]; then
    pick="${tier_task_claude:-executor}" key=tier.task.claude
    [[ "$1" == bedrock ]] || pick=executor
  else
    pick="${tier_task_product:-executor}"
  fi
  case "$pick" in
    executor | helper) print -r -- "$pick" ;;
    *)
      print -ru2 -- "issue: $key ('$pick') must be executor or helper —" \
        'refusing to launch.'
      return 1
      ;;
  esac
}

# Internal: the model tier a fixed-tier role ($1: `chore` or `plan`) launches
# on, from `tier.chore` / `tier.plan`. Prints `advisor`, `executor` or `helper`;
# non-zero refuses the launch. The role's marker file still reads `helper` for a
# chore and `advisor` for a plan thread whatever the key says: it names the
# role to a reopen, not the model.
_dropset_role_tier() {
  local tier_chore tier_plan pick
  _dropset_cfg tier.chore tier.plan || return 1
  case "$1" in
    chore) pick="${tier_chore:-helper}" ;;
    *) pick="${tier_plan:-advisor}" ;;
  esac
  case "$pick" in
    advisor | executor | helper) print -r -- "$pick" ;;
    *)
      print -ru2 -- "issue: tier.$1 ('$pick') must be advisor, executor or" \
        'helper — refusing to launch.'
      return 1
      ;;
  esac
}

# Internal: the model tier and default substrate a board role ($1: `curate`,
# `schedule` or `audit`) launches on, from `tier.$1` and `substrate.$1`. Prints
# two lines, tier then substrate; non-zero refuses the launch. Both keys are
# required: an unset or unknown value names its key. A typed substrate word wins
# over the second line, which the caller applies.
_dropset_board_pick() {
  local tier_curate tier_schedule tier_audit pick_tier pick_sub var
  local substrate_curate substrate_schedule substrate_audit
  _dropset_cfg tier.curate tier.schedule tier.audit \
    substrate.curate substrate.schedule substrate.audit || return 1
  var="tier_$1"
  pick_tier="${(P)var}"
  var="substrate_$1"
  pick_sub="${(P)var}"
  if [[ "$pick_tier" != (advisor|executor|helper) ]]; then
    print -ru2 -- "$1: tier.$1 ('$pick_tier') must be advisor, executor or" \
      'helper — refusing to launch.'
    return 1
  fi
  if [[ "$pick_sub" != (anthropic|bedrock) ]]; then
    print -ru2 -- "$1: substrate.$1 ('$pick_sub') must be anthropic or" \
      'bedrock — refusing to launch.'
    return 1
  fi
  print -r -- "$pick_tier"
  print -r -- "$pick_sub"
}

# Internal: record, under `<tag>.ran-tier`, the model tier ($2) this launch of
# issue $1 resolved. Written by every issue-keyed launch, reopens included, and
# read by no verb: `.tier` names the session's ROLE to a reopen, the pruner and
# the cost tool, so it cannot say which tier ran. Best-effort, like
# `_dropset_substrate_write`.
_dropset_ran_tier_write() {
  mkdir -p "$_DROPSET_SUBSTRATE_DIR" 2>/dev/null || return 0
  print -r -- "$2" >| "$_DROPSET_SUBSTRATE_DIR/$1.ran-tier" 2>/dev/null
  return 0
}

# Internal: record, under `<key>.task-tier`, the tier task $1 launched on ($2).
# NEVER the `.tier` file: `helper` there means a chore to the reopen path, the
# cost tool (`fleet_cost._chore_marker`) and the pruner
# (`prune_worktrees.tier_of`), so a task recorded that way would reopen as a
# chore. Best-effort, like `_dropset_substrate_write`.
_dropset_task_tier_write() {
  mkdir -p "$_DROPSET_SUBSTRATE_DIR" 2>/dev/null || return 0
  # Line two records the sub-agent tier, which a task binds to its own.
  printf '%s\nsubagent-tier=%s\n' "$2" "$2" \
    >| "$_DROPSET_SUBSTRATE_DIR/$1.task-tier" 2>/dev/null
  return 0
}

# Internal: the tier a task reopen re-pins for marker key $1. `helper` only
# when its `.task-tier` says so; absent (a launch before the knob) or anything
# else is executor.
_dropset_task_tier_read() {
  local recorded=''
  [[ -f "$_DROPSET_SUBSTRATE_DIR/$1.task-tier" ]] \
    && read -r recorded < "$_DROPSET_SUBSTRATE_DIR/$1.task-tier" 2>/dev/null
  if [[ "$recorded" == helper ]]; then
    print -r -- helper
  else
    print -r -- executor
  fi
}

# Export the Bedrock environment, or fail loudly. Non-zero means DO NOT LAUNCH.
#
# This is the hard gate the substrate rule needs on the Bedrock side: launching
# with `CLAUDE_CODE_USE_BEDROCK=1` and no bearer token produces an opaque
# provider error several turns in, long after the operator has started working.
# Failing here costs one line and names the fix.
#
# **What this gate does NOT do is call the provider.** A live probe would cost a
# round trip on every launch to answer a question the session's own first turn
# answers for free, so the ratified "provider answering" half is served by
# making that first failure legible rather than by pre-flighting it. A handed
# token is the secrets gate's to probe; `chore` and `audit` probe the model
# itself (`_dropset_model_probe`), and `models check` diagnoses by hand.
#
# No MODEL is exported here, nor any sub-agent slot: `_dropset_claude` hands them to
# `claude` for that one command, the same way on both substrates.
#
# The region is `bedrock.region` (default us-west-2, the agent stack's: the
# key works only there), pinned like the model tiers, read here at launch.
_dropset_bedrock_env() {
  # Tracing off: a traced copy of the token prints its value.
  setopt localoptions noxtrace noverbose
  local bedrock_region models_background fleet_secrets_handoff
  local secrets_onepassword_account_ref secrets_bedrock_api_key_ref
  _dropset_cfg bedrock.region models.background \
    fleet.secrets_handoff secrets.onepassword_account_ref \
    secrets.bedrock_api_key_ref || return 1
  # Background is the one tier that only NOTES an unset value: its failures
  # degrade auxiliary niceties only, and with `ANTHROPIC_MODEL` set Claude Code
  # routes background tasks to the session's model instead.
  if [[ -z "$models_background" ]]; then
    print -u2 'dropset: models.background is unset — background tasks on' \
      'Bedrock fall back to the session model.'
  fi

  # Two of the variables below — `AWS_REGION` and the bearer token — are SHARED
  # with the operator's own environment rather than owned by this launcher, so
  # what they held before this launch is recorded and later restored. See
  # `_dropset_substrate_unset`, which undoes a launch rather than blanket-clearing.
  #
  # FIRST launch in a shell wins. Recording again on a second `task` in the
  # same tab would capture the FIRST launch's own values as the "prior" ones,
  # so the restore would put Bedrock's region and token back instead of the
  # operator's — the staleness this guard exists to avoid, one level up.
  if [[ -z "$_DROPSET_SUBSTRATE_TOUCHED" ]]; then
    _DROPSET_PRIOR_REGION="${AWS_REGION-}"
    _DROPSET_PRIOR_TOKEN="${AWS_BEARER_TOKEN_BEDROCK-}"
    _DROPSET_SUBSTRATE_TOUCHED=1
  fi

  export CLAUDE_CODE_USE_BEDROCK=1
  export AWS_REGION="$bedrock_region"
  export ENABLE_PROMPT_CACHING_1H=1
  # The slots are `_dropset_claude`'s, per command; one an older copy of this file
  # exported into the tab must not reach a launch whose tier left it unbound.
  unset ANTHROPIC_DEFAULT_HAIKU_MODEL ANTHROPIC_DEFAULT_OPUS_MODEL
  unset ANTHROPIC_DEFAULT_SONNET_MODEL CLAUDE_CODE_SUBAGENT_MODEL

  # Resolved at launch, or handed over by the dispatcher (below), never held in
  # a long-lived shell of its own — the same lazy shape,
  # the same bound and the same empty-value override as `_dropset_secrets`, for the
  # same reasons, read before `_dropset_claude` signs the CLI out.
  #
  # A token the dispatcher handed over (`_dropset_handoff_take`) is promoted first,
  # after the prior value is recorded, so the restore treats it like a read
  # one. It is the dispatcher's copy, held since that session launched, so it
  # is no fresher than the dispatcher. The hand-over variable is cleared on
  # every Bedrock launch, promoted or not, so one place holds the token.
  local timed_out=''
  if [[ -z "$AWS_BEARER_TOKEN_BEDROCK" && -n "$_DROPSET_HANDOFF_BEDROCK" &&
    "$fleet_secrets_handoff" != 0 ]]; then
    export AWS_BEARER_TOKEN_BEDROCK="$_DROPSET_HANDOFF_BEDROCK"
    _dropset_handed+=(AWS_BEARER_TOKEN_BEDROCK)
  fi
  unset _DROPSET_HANDOFF_BEDROCK
  if [[ -n "$secrets_onepassword_account_ref" &&
    -n "$secrets_bedrock_api_key_ref" ]]; then
    if [[ -z "$AWS_BEARER_TOKEN_BEDROCK" ]]; then
      _dropset_op_read AWS_BEARER_TOKEN_BEDROCK secrets_bedrock_api_key_ref ||
        timed_out=1
    fi
    export AWS_BEARER_TOKEN_BEDROCK
  fi

  # What this launch actually installed. The restore compares against these, so
  # a value the operator swapped by hand afterwards is recognized as theirs and
  # left alone.
  _DROPSET_LAUNCHER_REGION="${AWS_REGION-}"
  _DROPSET_LAUNCHER_TOKEN="${AWS_BEARER_TOKEN_BEDROCK-}"

  # The timed-out read has refused already, naming the token.
  [[ -n "$timed_out" ]] && { _dropset_substrate_unset; return 1; }

  if [[ -z "$AWS_BEARER_TOKEN_BEDROCK" ]]; then
    print -u2 'dropset: no Bedrock bearer token — cannot start a Bedrock session.'
    print -u2 '         Set onepassword_account_ref and bedrock_api_key_ref under'
    print -u2 '         [secrets] in the dev config, or launch on the anthropic'
    print -u2 '         substrate instead.'
    _dropset_substrate_unset
    return 1
  fi

  return 0
}

# Internal: a model id's Bedrock inference-profile id — a first-party
# `claude-*` becomes `us.anthropic.<id>` and any window suffix is dropped.
# Prints nothing for an alias (`fable`, `opus`), which Claude Code resolves and
# Bedrock cannot.
_dropset_bedrock_profile() {
  local profile="${1%%\[*}"
  [[ "$profile" == claude-* ]] && profile="us.anthropic.$profile"
  [[ "$profile" == *anthropic.* ]] && print -r -- "$profile"
}

# Internal: ask Bedrock whether `$1` actually ANSWERS for this shell's agent
# key, by sending it a one-token request. Non-zero means DO NOT LAUNCH, with
# the error printed. Run after `_dropset_bedrock_env`.
#
# This is the live half `_dropset_bedrock_env` deliberately leaves out, paid for
# where it earns its keep: the first chore (1843) opened a tab whose every turn
# failed with a 403 — the agent identity lacked the Marketplace actions that
# enable the helper model — so the session never read its issue and only looked
# alive. `models check` cannot see that: a control-plane read passes for a model
# the account may not invoke. A Converse call with `maxTokens: 1` costs a few
# input tokens, not the eight cents a Claude Code turn costs.
#
# The header rides stdin (`-H @-`), not argv, so `ps` never shows the token;
# `print` is a builtin, so no child's argv carries it either.
_dropset_model_probe() {
  local profile out code
  profile="$(_dropset_bedrock_profile "$1")"
  if [[ -z "$profile" ]]; then
    print -ru2 -- "dropset: '$1' is an alias, so it cannot be probed — skipping."
    return 0
  fi
  out="$(print -r -- "Authorization: Bearer $AWS_BEARER_TOKEN_BEDROCK" \
    | curl -sS --max-time 15 -H @- -w '\n%{http_code}' -X POST \
      -H 'Content-Type: application/json' \
      -d '{"messages":[{"role":"user","content":[{"text":"ok"}]}],"inferenceConfig":{"maxTokens":1}}' \
      "https://bedrock-runtime.$AWS_REGION.amazonaws.com/model/$profile/converse" 2>&1)"
  code="${out##*$'\n'}"
  if [[ "$code" != 200 ]]; then
    print -ru2 -- "dropset: $profile does not answer on Bedrock (HTTP $code) —" \
      'refusing to open a session that would fail every turn:'
    print -ru2 -- "  ${out%$'\n'*}"
    # A body naming Marketplace actions means the account has not yet
    # subscribed to the model: Bedrock subscribes on a first call, which needs
    # Marketplace actions the agent key deliberately lacks (the 1898 incident).
    if [[ "$out" == *Marketplace* || "$out" == *marketplace* ]]; then
      print -ru2 -- \
        "dropset: the account's Bedrock model agreement is missing — accept" \
        'it once from the admin SSO login. This is not a credential failure,' \
        "and widening the agent's policy is not the fix."
    else
      _dropset_bedrock_gate_hint
    fi
    return 1
  fi
}

# Internal: the hint a Bedrock launch prints when it cannot reach Bedrock. The
# agent key works from one source address only, the `AllowedSourceCidr`
# parameter on the `dropset-bedrock-agent` stack, so a machine whose public
# address changed is refused on every call. That is one cause among several,
# so the hint says "may" and follows the error rather than replacing it.
# The lookup is bounded (5 s) and best-effort: one that fails still names the
# parameter.
_dropset_bedrock_gate_hint() {
  local addr
  addr="$(curl -sS --max-time 5 https://checkip.amazonaws.com 2>/dev/null)"
  addr="${${addr%%$'\n'*}//[[:space:]]/}"
  [[ "$addr" =~ '^[0-9a-fA-F:.]+$' ]] || addr='unknown (the lookup failed)'
  print -ru2 -- "dropset: this machine's public address is $addr. The Bedrock" \
    "key's source-address gate may be the cause: if that address is new, set" \
    'AllowedSourceCidr on the dropset-bedrock-agent stack to it (CloudFormation' \
    'console, the stack, Update, use the current template).'
}

# Clear the Bedrock exports from the calling shell.
#
# THIS IS NOT TIDINESS, IT IS THE SUBSCRIPTION PIN. These helpers export into the
# CALLING shell — they have to, since a child process could not set the
# environment `claude` inherits — so the variables outlive the session that set
# them. Run a Bedrock `issue 1234`, quit it, and that tab is still a Bedrock tab: the next
# `schedule` in it would silently run against credits on the executor's model.
# The absence of `CLAUDE_CODE_USE_BEDROCK` IS how an anthropic launch is
# expressed, so such a launch has to make that absence true rather than merely
# assert it. `ANTHROPIC_MODEL` is cleared with the rest, and the verb then
# passes its own tier's model to `claude` for that one command only — so an
# anthropic launch leaves no model pin behind in the tab either.
#
# TWO CLASSES OF VARIABLE, and conflating them is what made earlier versions of
# this wrong in both directions.
#
# The five Claude ones are **owned**: nothing but this launcher sets them, so
# clearing them outright is always right.
#
# `AWS_REGION` and `AWS_BEARER_TOKEN_BEDROCK` are **shared** with the operator's
# own environment. Clearing those outright destroys values the launcher never
# owned — an `AWS_REGION` from the shell profile, or a bearer token exported by
# hand (which `_dropset_bedrock_env`'s empty-value guard exists to honor, so running
# with no 1Password coordinates at all is supported). Destroying the token in
# particular makes the NEXT `task` in the tab fail, pointing at config the
# operator deliberately did not set.
#
# So this UNDOES a launch instead of clearing: `_dropset_bedrock_env` records what
# each shared variable held beforehand and what it then installed, and this
# restores the former — but only where the current value is still the latter.
# Three cases fall out, all of them wrong under a blanket clear:
#
#   * no launch recorded in this shell — the values are not ours; leave them.
#   * a second `task` in the same tab — the FIRST launch's record wins, so the
#     restore reaches the operator's values rather than Bedrock's.
#   * the operator swapped one by hand after a launch — it no longer matches
#     what we installed, so it is recognized as theirs and kept.
_dropset_substrate_unset() {
  # Owned outright by this launcher: nothing else in the operator's shell sets
  # them, so they are cleared unconditionally. The alias slots are now scoped
  # to the `claude` command (`_dropset_claude`); clearing them still heals a tab an
  # older copy of this file exported them into.
  unset CLAUDE_CODE_USE_BEDROCK ANTHROPIC_MODEL ANTHROPIC_DEFAULT_HAIKU_MODEL
  unset ANTHROPIC_DEFAULT_OPUS_MODEL ANTHROPIC_DEFAULT_SONNET_MODEL
  unset CLAUDE_CODE_SUBAGENT_MODEL ENABLE_PROMPT_CACHING_1H

  # `AWS_REGION` and the bearer token are SHARED with the operator, so this
  # UNDOES a launch rather than clearing them. Absent a recorded launch they
  # were never ours — a `schedule` in a fresh tab must not destroy an `AWS_REGION`
  # the profile exported.
  [[ -n "$_DROPSET_SUBSTRATE_TOUCHED" ]] || return 0

  # Restore only what is still what the launch installed. If the operator has
  # since swapped either by hand, that value is theirs and stays.
  if [[ "${AWS_REGION-}" == "$_DROPSET_LAUNCHER_REGION" ]]; then
    if [[ -n "$_DROPSET_PRIOR_REGION" ]]; then
      export AWS_REGION="$_DROPSET_PRIOR_REGION"
    else
      unset AWS_REGION
    fi
  fi
  # The handed mark leaves with the launch, restored or kept: a token left in
  # the tab is the operator's, so the secrets gate never takes a later one
  # for the dispatcher's.
  _dropset_handed=("${(@)_dropset_handed:#AWS_BEARER_TOKEN_BEDROCK}")
  if [[ "${AWS_BEARER_TOKEN_BEDROCK-}" == "$_DROPSET_LAUNCHER_TOKEN" ]]; then
    if [[ -n "$_DROPSET_PRIOR_TOKEN" ]]; then
      export AWS_BEARER_TOKEN_BEDROCK="$_DROPSET_PRIOR_TOKEN"
    else
      unset AWS_BEARER_TOKEN_BEDROCK
    fi
  fi

  unset _DROPSET_PRIOR_REGION _DROPSET_PRIOR_TOKEN _DROPSET_SUBSTRATE_TOUCHED
  unset _DROPSET_LAUNCHER_REGION _DROPSET_LAUNCHER_TOKEN
}

# Anthropic-substrate launches call this: warn if the shell arrived carrying
# Bedrock exports, then clear them — the model pin included, so the verb's own
# tier model is the one that reaches `claude`. $1 is the verb name.
#
# Warning alone was the ratified behavior and is not sufficient on its own — it
# tells the operator about a slip it then allows to happen. The warning is kept
# because a silent correction hides that the tab was in an unexpected state.
_dropset_subscription_guard() {
  if [[ -n "$CLAUDE_CODE_USE_BEDROCK" ]]; then
    print -u2 "$1: this shell carried Bedrock exports (a previous \`task\` in" \
      "the same tab); clearing them — $1 is a subscription verb."
  fi
  _dropset_substrate_unset
}

# THE TASK LAUNCH: a WORKTREE session on one Linear task, the implementation
# entry point, reached only through `issue <n>` (below) on a title whose issue
# token is `[Task/<Substrate>]`. The token's substrate is the only source:
# `[Task/Anthropic]` exists for ONE capability reason — web search is
# unavailable on Bedrock — so a title carries it when the task needs live web
# research, not by habit.
#
# Creates the bare-number worktree directory (`issue 882` → `882`) on branch
# `eng-882`, the form Linear's GitHub integration links — pre-created by
# `_dropset_worktree_ensure`, since the CLI cannot choose the branch. Should that
# fail, the CLI's `worktree-882` arrives and `init-pr` renames it.
#
# Three things ride the launch, and each was a parity gap when this helper was
# committed — the operator's own profile had been passing all three, and the
# committed copy silently did not, so a session started by verb differed
# from one started by hand:
#
#   * `--permission-mode auto`. The shared `settings.local.json` sets no
#     default permission mode, and `permissions.defaultMode` is honored ONLY in
#     user-level or managed settings — a project file setting it is silently
#     ignored — so the launch flag is the only lever the repo actually has.
#
#     This was `acceptEdits`, which was worse in both directions at once.
#     `auto` is the CLI's own default on this plan tier, so passing
#     `acceptEdits` was actively opting OUT of it, and nobody decided to:
#     the flag predates auto mode existing. And `auto` is the more supervised
#     of the two — a background classifier reviews each action, approving safe
#     ones and BLOCKING dangerous ones (force pushes, mass deletion, secret
#     exfiltration) — where `acceptEdits` auto-accepts every edit with no
#     review at all. It also prompts less. The old comment here claimed the
#     flag was needed or the session would "prompt on every edit", which
#     inverted the truth once auto became the default.
#
#     Explicit ask and deny rules still apply, and the five PreToolUse guard
#     hooks fire regardless of permission mode — the policy layers compose
#     rather than substitute.
#   * `-n "$tag"` — a display name, so the session is identifiable in the
#     prompt box, the `/resume` picker, and the terminal title — and it is
#     load-bearing for `fleet`, whose already-open check matches the iTerm
#     session name, so dropping it makes fleet double-resume. A reopen finds
#     the session through `resolve_session.py` — the tag's worktree, then the
#     transcript whose cwd stamps point into it — never by the name.
#   * `/init-pr` as the initial prompt, so the bootstrap runs without being
#     asked for — the same trick `schedule` uses for its own skill.

# The removed typed verbs, dropped from a shell that sourced an older copy and
# re-sources this one (`_dropset_reload_init`): left defined, a stale `chore bedrock
# <n>` would reach the internal start with no title read.
unfunction task chore architect 2>/dev/null

# THE ONE ISSUE VERB: `issue <n>` launches or reopens the session for issue
# <n>, its role and substrate read from the title's issue token
# (`[<Verb>/<Substrate>]`, docs/conventions/linear-automation.md → "The issue
# token"). It is the only typed verb for an issue-keyed session: the task,
# chore and plan launches are the internal `_dropset_<role>_start` functions it
# calls, and `fleet go` and the dispatcher type `issue <n>` too.
#
# Idempotent. A launch already recorded for the number — its substrate marker
# exists, and the session it names is found — reopens on its recorded tier and
# substrate with no title read (a plan agent and a chore by their computed id,
# a task through the resolver), so a title edited since is ignored, a number
# whose marker another role wrote reopens THAT session rather than starting a
# second role, and an unreachable Linear never blocks a reopen. A stale marker
# (no session found) falls through to a new launch, never to a picker; a
# resolver that gives no answer refuses. Nothing recorded: read the title
# (`verb_check.py <n>`, which refuses a title with no token, `[Operator]`, a
# malformed bracket, or an unreadable title, naming the fix) and start the
# role it names.
#
# No substrate word, no `fresh`: a session keeps its substrate for life.
# `issue resume` with no number is the resume picker, which still reaches a
# session whose worktree was pruned.
#
# EVERY EXIT SIGNS THE 1PASSWORD CLI OUT. A launch signs out in `_dropset_claude`,
# but any refusal before it, in any start or reopen, has no launch to do it,
# and the reads made so far would stay warm in the tab. So `_dropset_op_signout`
# runs in an `always` block around the whole verb, the one exit path every
# start shares; after a launch it is a no-op, its read flag already cleared.
# The forms this verb takes are pinned against `session_dispatch.validate` by
# `.claude/tools/tests/issue_grammar.py`: a new form gets a row there.
#
# THE KIND MARKER. At its one launch point, fresh or reopen, the verb marks
# the tab with the role it resolved (`_dropset_issue_mark`: `dropset_role` set to
# `task`, `chore` or `plan`, with the promotion cap beside it), which
# `iterm-reorder.py` sorts a waiting tab by; the `always` block clears both on
# every way out. Independent of `iterm.board_tabs_last`, which governs
# only the board roles' marker.
issue() {
  { _dropset_issue_launch "$@" } always {
    _dropset_op_signout
    _dropset_handoff_drop
    _dropset_iterm_role ''
    _dropset_iterm_promote ''
  }
}

# Internal: mark this tab as an `issue` launch of role $1 (see `issue`).
_dropset_issue_mark() {
  _dropset_iterm_role "$1"
  _dropset_iterm_promote
}

# Internal: the body of `issue`, which signs out however this returns.
_dropset_issue_launch() {
  # Trailing `+<name>` / `-<name>` words edit the session's MCP server record.
  local -a _dropset_mcp_edits
  _dropset_mcp_split "$@"
  set -- "${reply[@]}"
  if [[ "$1" == resume ]]; then
    if [[ -n "$2" ]]; then
      print -u2 'issue: `issue resume` takes no number — `issue <n>` reopens one'
      return 1
    fi
    if (( $#_dropset_mcp_edits )); then
      print -u2 'issue: `issue resume` takes no server words —' \
        'reopen the session with `issue <n> +<name>`'
      return 1
    fi
    # The picker resolves no role before it chooses, so its tab carries no
    # kind (it queues as an executor) but does carry the promotion cap.
    _dropset_iterm_promote
    _dropset_task_resume
    return
  fi
  if [[ -z "$1" || -n "$2" ]]; then
    print -u2 'Usage: issue <n> [+<server>|-<server>]... | issue resume'
    return 1
  fi
  local tag key role substrate
  tag="$(_dropset_tag_of "$1")"
  if [[ "$tag" != <-> || "$tag" == 0 ]]; then
    print -u2 'issue: takes a Linear issue number — file the issue first'
    return 1
  fi
  # A dispatched tab's secrets hand-off, taken first: the dispatcher waits
  # only a few seconds once it has typed, and a reopen runs the resolver and
  # a pull before its own secrets read.
  local _dropset_launch_key="$tag"
  _dropset_handoff_take
  key="$(_dropset_marker_key "$tag")"
  if [[ -f "$_DROPSET_SUBSTRATE_DIR/$key" ]]; then
    local recorded=0
    _dropset_issue_recorded "$tag" "$key" || recorded=$?
    if (( recorded == 2 )); then
      print -u2 "issue: could not tell whether $tag's recorded session still" \
        'exists (the session resolver gave no answer) — not starting another.'
      return 1
    fi
    if (( recorded == 0 )); then
      case "$(_dropset_resume_tier "$key")" in
        helper) role=chore ;;
        advisor) role=plan ;;
        *) role=task ;;
      esac
      # A task's record sits under its marker key (a legacy `eng-<n>` one
      # included, which its resume reads); the others' under the tag.
      local record_key="$tag"
      [[ "$role" == task ]] && record_key="$key"
      _dropset_mcp_record "$record_key" "$role" "${_dropset_mcp_edits[@]}" || return 1
      print -r -- "$tag: $role on $(_dropset_substrate_read "$key") (reopen)"
      # A plan agent reopens by its computed id, the way a chore does inside
      # `_dropset_task_resume`: its worktree is temporary, and a pruned one would
      # send the resolver's route to a picker. The recorded substrate is
      # passed explicitly, read through `key` (a legacy `eng-` marker
      # included), so the line printed is the one entered; the session
      # existing, the start reads no title and runs no check.
      _dropset_issue_mark "$role"
      if [[ "$role" == plan ]]; then
        _dropset_plan_start "$tag" "$(_dropset_substrate_read "$key")"
      else
        _dropset_task_resume "$tag"
      fi
      return
    fi
  fi
  _dropset_issue_line "$tag" || return 1
  local -a words=(${=REPLY})
  role="$words[1]" substrate="$words[2]"
  case "$role" in
    task|chore|plan) ;;
    *)
      print -ru2 -- "issue: the title guard named no launch role ('$REPLY')"
      return 1
      ;;
  esac
  # The guard's later words: `claude` (a `Claude:` title), a task's filed size
  # `est=<n>` (recorded beside the flag) and `servers=<a>,<b>` (the body's
  # `**Servers**:` line). A NEW launch's record is the body's names then the
  # typed words; any record left by a launch that never started goes.
  local _dropset_launch_claude=no _dropset_launch_estimate='' w
  local _dropset_launch_tier=''
  local -a body_words=()
  for w in "${(@)words[3,-1]}"; do
    case "$w" in
      claude) _dropset_launch_claude=yes ;;
      tier=helper | tier=executor) _dropset_launch_tier="${w#tier=}" ;;
      est=<->) _dropset_launch_estimate="${w#est=}" ;;
      servers=*) body_words=(${(s:,:)${w#servers=}}) ;;
    esac
  done
  rm -f "$_DROPSET_SUBSTRATE_DIR/$tag.servers" 2>/dev/null
  _dropset_mcp_record "$tag" "$role" "${(@)body_words/#/+}" "${_dropset_mcp_edits[@]}" ||
    return 1
  print -r -- "$tag: $role on $substrate"
  # Read by `_dropset_substrate_write` (dynamic scope): the token this launch ran
  # under, recorded beside the marker, and whether its title was Claude work.
  # The reopen branch above never sets them.
  local _dropset_launch_token="${(C)role}/${(C)substrate}"
  _dropset_issue_mark "$role"
  "_dropset_${role}_start" "$tag" "$substrate"
}

# Internal: does the session marker $2 records for tag $1 still exist? A
# chore's or a plan agent's session id is computed (`_dropset_topic_sid`), so its
# transcript is looked for directly, worktree or none; a task asks the
# resolver `_dropset_task_resume` uses, whose `picker` verdict means nothing
# resolved.
# 0 reopen, 1 stale (start anew), 2 no answer from the resolver (refuse).
_dropset_issue_recorded() {
  case "$(_dropset_resume_tier "$2")" in
    helper)
      _dropset_session_exists "$(_dropset_topic_sid chore "$1")"
      return
      ;;
    advisor)
      _dropset_session_exists "$(_dropset_plan_sid "$1")"
      return
      ;;
  esac
  local mode
  { read -r mode; } <<< "$(python3 "$_DROPSET_REPO/.claude/tools/resolve_session.py" \
    --tag "$1" --repo "$_DROPSET_REPO" --format lines)"
  [[ -n "$mode" ]] || return 2
  [[ "$mode" != picker ]]
}

# Internal: the `<role> <substrate>` the title's issue token names for a NEW
# `issue` launch (then `claude` when the title is `Claude:` work, and
# `servers=<a>,<b>` from the body's `**Servers**:` line),
# set in REPLY (read in the caller's shell, so the secrets it
# reads are not lost in a subshell). Non-zero refuses, the guard's reason on
# stderr; `issue`'s exit path signs the 1Password CLI out.
_dropset_issue_line() {
  local line
  REPLY=''
  # A timed-out read has already said NOT launching and signed out.
  _dropset_secrets || return 1
  line="$(python3 "$_DROPSET_REPO/.claude/tools/verb_check.py" --plan-word "$1")"
  [[ $? -eq 0 && -n "$line" ]] || return 1
  REPLY="$line"
}

# Internal: the worktree launch itself. $1 the issue number, $2 the substrate
# the title's token named — `issue` has already read the title, the guard.
_dropset_task_start() {
  local tag model substrate _dropset_mcp_role=task _dropset_subagent_inherit=yes
  # Shared with the resume side, which is the whole point — see `_dropset_tag_of`.
  tag="$(_dropset_tag_of "$1")"
  # A WORKTREE IS NAMED FOR ITS ISSUE, NEVER A WORD (operator ruling,
  # 2026-10-30). A worded tag's worktree did not exist until the CLI made it,
  # after `_dropset_claude_pooled` had keyed the cargo pool, so its session built on
  # the base checkout's slots; and nothing legitimate launched one.
  if [[ "$tag" != <-> || "$tag" == 0 || -z "$2" ]]; then
    print -u2 'issue: a task launch takes an issue number and the substrate' \
      "its title names — launch it with \`issue <n>\`"
    return 1
  fi
  local tier
  tier="$(_dropset_task_tier_pick "$2")" || return 1
  { read -r model; read -r substrate; } <<< "$(_dropset_tier "$tier" "$2")"
  [[ -n "$substrate" ]] || return 1

  _dropset_base || return 1
  _dropset_secrets || return 1
  _dropset_substrate_enter "$substrate" 'issue' || return 1

  # A task always starts a NEW session, so it gets a fresh id to key the
  # per-session record on; the tag marker below is what its resume reads.
  # Generated before either is written, so a refusal leaves both untouched.
  local sid
  sid="$(_dropset_new_sid)"
  if [[ -z "$sid" ]]; then
    print -u2 'issue: could not generate a session id (no uuidgen or' \
      '/proc uuid) — refusing to launch.'
    _dropset_substrate_unset
    return 1
  fi

  # Recorded BEFORE the launch, not after: `claude` blocks for the life of the
  # session, so an after-the-fact write would land whenever the operator
  # happened to quit — and never at all if the terminal were closed instead.
  _dropset_substrate_write "$tag" "$substrate"
  _dropset_task_tier_write "$tag" "$tier"
  _dropset_ran_tier_write "$tag" "$tier"
  _dropset_session_mark "$sid"
  _dropset_load_record "$sid" building

  local dir="$(_dropset_launch_dir "$tag")"
  local _dropset_class_key="$tag" _dropset_class=building
  _dropset_worktree_ensure "$dir"
  _dropset_kickoff "$tag" /init-pr
  _dropset_claude_pooled "$dir" "$model" -w "$dir" -n "$tag" --session-id "$sid" \
    --permission-mode auto \
    "$REPLY"
  local rc=$?
  _dropset_exit_estimate "$sid"
  return $rc
}

# Internal: reopen a recorded session by number — `issue 814` with a marker
# recorded resolves to the `814` worktree, or a pre-rename `eng-814` /
# `ceo-814` / `exp-814` one, and continues its most recent conversation there,
# on the substrate that session launched with; a chore's helper tier hands
# back to `_dropset_chore_start`, which reopens by its computed id. With no number
# it is `issue resume`, the picker. The number-to-worktree resolution is the
# whole point — you resume a number, not a UUID.
#
# **Where the session actually lives is not guessable from the directory**, which
# is why this delegates. Older Claude Code filed a `claude -w <tag>` session's
# transcript under the BASE repo's project slug, with every `cwd` stamp pointing
# into the worktree, so a bare `claude --continue` inside the worktree found
# nothing. Current Claude Code files it under the worktree's own slug instead
# (measured 2026-10-13), which the resolver's `continue` mode reaches; both
# layouts are still on disk, and base filing recurred for some 11-23 sessions,
# so the resolver handles both — and resumes either inside a live worktree.
#
# `resolve_session.py` decides which of the three addressing forms reaches the
# session; this function only launches. `fleet` types `issue <n>`, so fleet
# resume inherits the fix.
_dropset_task_resume() {
  local _dropset_mcp_role=task
  # No number: the picker, from wherever the shell already is. The operator's
  # form, and worth keeping for a reason the tag form cannot cover — a session
  # whose worktree has already been pruned is still reachable this way.
  #
  # The picker cannot know which session will be chosen, so it cannot re-export
  # the right substrate — but it must not leave the tab's CURRENT one in place
  # either, or picking a subscription session in a tab that last ran a Bedrock
  # task resumes it on Bedrock. Clearing makes the residual leak
  # one-directional and matches the standing "absent marker = subscription"
  # default: the worst case becomes a Bedrock session resumed on the
  # subscription, which is loud (the model banner changes) rather than silent.
  if [[ -z "$1" ]]; then
    _dropset_subscription_guard 'issue resume'
    _dropset_secrets || return 1
    # The picker skips `_dropset_claude`, so it runs the secrets gate itself, and
    # passes the MCP server set too. Knowing no role before the pick, it takes
    # the task set: a task is what the picker reopens.
    local secrets_ok=1
    _dropset_secrets_gate || secrets_ok=0
    _dropset_op_signout
    (( secrets_ok )) || return 1
    _dropset_mcp_args task picker || return 1
    local session_autocompact_window=1000000
    _dropset_cfg session.autocompact_window || return 1
    local -x CLAUDE_CODE_AUTO_COMPACT_WINDOW="$session_autocompact_window"
    print -r -- "issue resume: a session resumed this way runs the client's" \
      'default model — reopen with `issue <n>` to keep its tier.'
    claude "${reply[@]}" --resume --permission-mode auto
    return
  fi

  local tag model substrate
  tag="$(_dropset_tag_of "$1")"

  # Re-pin the MODEL from the tier table as well as re-exporting the substrate,
  # BEFORE moving the shell. The tier comes from the `.tier` file, or else the
  # marker's presence (see `_dropset_resume_tier`), so a plan session comes
  # back on the advisor model rather than the saved default; the substrate is the one the
  # session recorded, not today's config, so a resume never switches provider
  # mid-conversation. Order matters: either step can refuse, and resolving
  # after the `cd` below would leave the operator relocated into the worktree
  # with no session and no explanation of the move.
  local key
  key="$(_dropset_marker_key "$tag")"
  # A chore has no worktree to resolve, so its own start reopens it — by the
  # id it computed, on the recorded substrate, model probe included.
  if [[ "$(_dropset_resume_tier "$key")" == helper ]]; then
    _dropset_chore_start "$tag" "$(_dropset_substrate_read "$key")"
    return
  fi
  substrate="$(_dropset_substrate_read "$key")"
  # A task keeps the tier it launched on (`_dropset_task_tier_read`), never today's
  # `tier.task.*` keys, so a flip reaches new launches only.
  local tier="$(_dropset_resume_tier "$key")"
  [[ "$tier" == executor ]] && tier="$(_dropset_task_tier_read "$key")"
  # A plan tree resumed here (advisor) keeps the executor for sub-agents.
  local _dropset_subagent_inherit=''
  [[ "$tier" != advisor ]] && _dropset_subagent_inherit=yes
  { read -r model; read -r substrate; } <<< \
    "$(_dropset_tier "$tier" "$substrate")"
  [[ -n "$substrate" ]] || return 1
  _dropset_substrate_enter "$substrate" 'issue' || return 1

  local mode sid run_from
  {
    read -r mode
    read -r sid
    read -r run_from
  } <<< "$(python3 "$_DROPSET_REPO/.claude/tools/resolve_session.py" \
    --tag "$tag" --repo "$_DROPSET_REPO" --format lines --adopt)"

  # `--adopt` linked a base-filed transcript under the live worktree's slug,
  # so `resume` runs from the worktree. A link that failed is `refuse`, its
  # instruction already on stderr: launch nothing rather than reopen in base.
  [[ "$mode" == refuse ]] && return 1
  # A worktree pruned between the resolve and here must not fall through to
  # the base-checkout `cd` below with a resume-by-id.
  if [[ "$mode" == resume ]] && ! cd "$run_from"; then
    print -u2 "dropset: $run_from is gone — not resuming $sid in the base."
    return 1
  fi

  # Fall back to the base repo rather than returning: `${...:-}` guards an EMPTY
  # run_from, not a STALE one. A transcript's cwd stamps outlive the worktree
  # they name, so a pruned worktree yields a path that no longer exists — and a
  # bare `|| return 1` would make this exit silently with no session and no
  # picker, which is worse than every pre-change failure path.
  cd "${run_from:-$_DROPSET_REPO}" || cd "$_DROPSET_REPO" || return 1
  _dropset_pull
  _dropset_secrets || return 1
  # The class the session launched with, read back rather than re-inspected.
  local _dropset_class_key="$key" _dropset_class=''

  _dropset_ran_tier_write "$tag" "$tier"

  # The tag picker resolves no id, so it leaves no record.
  _dropset_load_record "$sid" "$(_dropset_class_resolve "$_dropset_class_key" "$_dropset_class")"

  # Keyed for the worktree whichever form runs: the picker form launches from
  # the base repo, where the `cd` above keyed the base's slots.
  local wt since
  wt="$(_dropset_worktree_of "$tag")"
  # The launch time in epoch seconds (a prompt escape, so no module), so the
  # exit estimate prices only a transcript this launch wrote.
  since="$(print -P '%D{%s}')"
  case "$mode" in
    continue)
      # The worktree has its own transcript, so per-directory addressing works
      # and this is the original fast path.
      _dropset_claude_pooled "$wt" "$model" --continue --permission-mode auto
      ;;
    resume)
      # A transcript filed under another slug, now linked under the
      # worktree's: resume it by id from inside the worktree.
      _dropset_claude_pooled "$wt" "$model" --resume "$sid" --permission-mode auto
      ;;
    *)
      # Nothing resolved — the worktree was pruned, or the session never
      # started. `--resume <tag>` filters the picker rather than resuming, which
      # is a pick rather than a resume, but it is the last form that can reach
      # anything.
      _dropset_claude_pooled "$wt" "$model" --resume "$tag" --permission-mode auto
      ;;
  esac
  # Only the `resume` form knows its id before the launch. `continue` and the
  # tag picker resolve it after exit, as the newest transcript under the
  # worktree's slug written since the launch — present even once the session
  # has removed its worktree; `continue` falls back to the id it resolved. The
  # tag picker launches from the base, so its session is usually filed under
  # the base's slug, resolves to none and prints the one warning; it is priced
  # only when it wrote under the worktree's. The no-number picker above prints
  # nothing.
  local rc=$? launch_sid="$sid"
  [[ "$mode" == resume ]] || sid=''
  _dropset_exit_estimate "$sid" "$tag" "$since" "$launch_sid"
  return $rc
}

# Internal: the model-free development-session startup pass (.claude/tools/startup.py), run in
# the operator's terminal by the `dev` pre-launch, so a hung step is
# visible here rather than buried in a session. The tool writes the Planning
# document's startup heading, which the bootstrap reads; destructive items wait
# for the auditor's one consolidated question.
#
# Secrets first: the pass reads the board and the PR set. `--if-stale` makes a
# same-day reopen free — the tool's own stamp answers "ran today", and it stamps
# only a run whose report reached the document. A failure WARNS and the
# launch proceeds: startup is best-effort, and a scheduler session must never be
# held hostage to it.
#
# The local INT trap is what makes Ctrl-C on a hung step mean "skip startup"
# rather than "abort schedule": without it interactive zsh abandons the calling
# function when a foreground child dies by SIGINT, and since an interrupted
# pass writes no stamp, every retry would hang on the same step. The child
# still receives the signal — a trap, unlike an ignore, is reset across exec.
#
# The pass's `config` step checks the dev config file against its committed
# manifest (`dev_config.py compare`), reading the file itself, so
# nothing is handed to it here.
_dropset_startup() {
  setopt localoptions localtraps
  local rc note interrupted=''
  local -a notes
  if ! cd "$_DROPSET_REPO"; then
    _dropset_prelaunch_notes
    print -u2 'dropset: no base checkout to run the startup pass in — skipping.'
    return 0
  fi
  # Named the daily-role way (`startup-<unpadded day>`) with its role set, so the tab says
  # which wait it is on; the title outlives the pass, and the green mark at the
  # end says it is done whatever the exit.
  if ! _dropset_iterm_disabled; then
    _dropset_iterm_title "startup-$(date +%-d)"
    _dropset_iterm_role startup
  fi
  # Before the secrets fetch, so Ctrl-C during an `op read` is covered too.
  trap 'interrupted=1' INT
  # Best-effort here as everywhere in the pass: a read past its bound skips
  # the pass (`_dropset_op_read` words it so) and the pre-launch goes on.
  local _dropset_op_skipping='the startup pass'
  _dropset_secrets || { _dropset_iterm_attend; return 0; }
  for note in ${(f)"$(_dropset_prelaunch_notes)"}; do
    # One token with `=`, so a line that starts with `-` is never read as a flag.
    notes+=("--note=$note")
  done
  python3 "$_DROPSET_REPO/.claude/tools/startup.py" run --if-stale "${notes[@]}"
  rc=$?
  _dropset_iterm_attend
  if [[ -n "$interrupted" ]]; then
    print -u2 'dropset: startup interrupted — launching anyway.'
  elif (( rc != 0 )); then
    print -u2 "dropset: the startup pass failed (exit $rc) — launching anyway."
  fi
  return 0
}

# Internal: the pre-launch's own lines, one per check, printed above the
# startup report's first block (bare, when the pass is skipped). This is the ONE
# place a pre-launch check — a disk-usage report, a sign-in probe — adds its
# line: print it here, one line each, so the development session's tab reads top to bottom
# as header, these lines, then Sign-ins. None yet.
_dropset_prelaunch_notes() {
  :
}

# THE CHORE LAUNCH, start OR reopen — a minor job whose deliverable lands
# OUTSIDE the repo (a key file for 1Password, a local deploy, a one-off probe),
# reached through `issue <n>` on a `[Chore/<Substrate>]` title, on the helper
# tier.
#
# The gap it fills: a task is the executor tier plus a bootstrap PR, a
# plan is the advisor tier, and nothing was both cheap and PR-less. The
# session is READ-ONLY toward the repo, files anything repo-bound as a
# follow-up task, and goes to In Review at handoff, Done only on the operator's
# word.
#
# NO WORKTREE: it launches in the base checkout. A chore never produces a PR,
# so a worktree would protect nothing and cost a checkout, a branch and a prune
# entry. The prompt is just `/chore <n>` — the skill bootstraps and the Linear
# issue is the whole brief, so this verb carries no prose of its own.
#
# A Bedrock launch — a resume included — PROBES THE MODEL first
# (`_dropset_model_probe`) and refuses on anything but an answer (an alias, which
# Bedrock cannot resolve, is skipped with a note): a tab that fails every turn
# is worse than no tab.
#
# The marker carries a `helper` tier, so `issue <n>` — and `fleet go`, which
# types it — reopens by the computed id on the recorded substrate. `issue`
# reaches a new chore launch only when no live session is recorded for the
# number, so the marker is this launch's to write.
#
# Internal: $1 the issue number, $2 the substrate — the title's on a new
# launch, the recorded one on a reopen.
_dropset_chore_start() {
  local tag model substrate _dropset_mcp_role=chore
  tag="$(_dropset_tag_of "$1")"
  if [[ "$tag" != <-> || "$tag" == 0 || -z "$2" ]]; then
    print -u2 'issue: a chore launch takes an issue number and its substrate' \
      "— launch it with \`issue <n>\`"
    return 1
  fi
  local tier
  tier="$(_dropset_role_tier chore)" || return 1
  { read -r model; read -r substrate; } <<< "$(_dropset_tier "$tier" "$2")"
  [[ -n "$substrate" ]] || return 1
  _dropset_substrate_enter "$substrate" 'issue' || return 1
  if [[ "$substrate" == bedrock ]] && ! _dropset_model_probe "$model"; then
    _dropset_substrate_unset
    return 1
  fi
  _dropset_substrate_write "$tag" "$substrate" helper
  _dropset_ran_tier_write "$tag" "$tier"
  # A chore's class is the one the dispatcher recorded from its body.
  local _dropset_class_key="$tag" _dropset_class=''
  _dropset_session "$(_dropset_topic_sid chore "$tag")" "$tag" "/chore $tag" "$model" ''
}

# Internal: the current daily-role cycle recorded in counter file $1, or 0.
# `10#` so a hand-edited `01` reads as 1, matching resolve_session's int().
_dropset_daily_cycle() {
  local cycle=0
  [[ -r "$1" ]] && cycle="$(<"$1")"
  [[ "$cycle" == <-> ]] && print -r -- $(( 10#$cycle )) || print -r -- 0
}

# Start OR resume today's SCHEDULER (planning) session. The name is derived
# from the date.
#
#   schedule             `tier.schedule` on `substrate.schedule`
#   schedule <word>      the same tier on the typed substrate — the override
#
# ON BEDROCK a scheduler session is priced like a worker rather than
# vanishing into the subscription's opaque allowance (`substrate.schedule`). Its lever fold's
# `model: opus` spawn lands on the executor model there (`_dropset_claude`).
#
# A REOPEN KEEPS THE SUBSTRATE ITS SESSION RECORDED (`_dropset_session_mark`), read
# from today's current cycle before anything is entered. A word that disagrees
# warns and is ignored, as `issue <n>` keeps a thread on its own provider;
# a session with no record (one opened before the record existed) reads as
# anthropic, as an unmarked reopen does everywhere.
#
# Retention: on Bedrock a Fable-class model falls under the account's standing
# AWS human-review opt-in (a model allowing mode `none` does not); the operator
# accepts that as standing.
#
# Idempotent by design — a scheduler session is opened and reopened many times
# in a day, and having to remember which state it is in is the friction this
# removes. An `rpaps` twin was considered and rejected for that reason.
#
# Things it makes deterministic, each of which used to be a manual step the
# operator could forget:
#
#   * The model. Scheduler sessions run the advisor tier deliberately —
#     fidelity over tokens — resolved from the runtime config and refused
#     before launch when it does not resolve, on create and resume alike. No
#     skill frontmatter names a model, so the config is the one place it is set.
#   * The directory. A scheduler session touches the board, not a branch, so it
#     runs in the base repo.
#   * The bootstrap. Passing `/schedule` as the initial prompt means the skill's
#     bootstrap read happens without being asked for.
#   * The AWS session. `_dropset_aws_login` refuses the launch when credentials do
#     not resolve — a scheduler session reads cost and account data, the login is
#     interactive, and a session cannot fix an expired token from the inside.
#     Deliberately not called a "hard" gate: it has two documented
#     warn-and-launch escapes (no `aws` at all, and an `aws` too old for
#     `sso login --use-device-code`), so it is hard only when AWS is present
#     and current. It runs
#     AFTER the subscription guard on purpose: the guard clears an `AWS_REGION`
#     inherited from a previous `task` in the same tab, and the AWS CLI reads
#     that variable, so probing first would probe under the Bedrock launcher's
#     environment rather than the operator's own. On Bedrock the probe runs
#     under the launcher's region, which is the region the session uses.
#     It and `dev`'s pre-launch are the only AWS-gated launches, now
#     `housekeeping` is retired.
#     `plan` is deliberately NOT gated — it argues design rather than
#     reading cost data, and an interactive login is a poor thing to stand
#     between the operator and a design thought. Add it only if a plan agent
#     session is actually found wanting one.
#   * The 1Password sign-in. `_dropset_op_gate` refuses `dev`, `schedule`, `curate`
#     and `audit` with a one-line recovery when the CLI cannot read, before any
#     marker or transcript exists; and a launch that fails after that leaves
#     the day fresh (`_dropset_stray_transcript` sets aside a transcript with no
#     reply, and `_dropset_dev_fresh_day` reads a pre-launch that left no curator
#     or auditor session as fresh).
#   * The 5-hour window. A scheduler session opens it only as
#     on the subscription; on Bedrock it spends no subscription allowance at
#     all.
#
# `date +%-d` gives an unpadded day, so the 5th is `schedule-5`, not
# `schedule-05`.
#
# THE PRE-LAUNCH is `dev`'s (below), never `schedule`'s: `schedule` starts or
# reopens the scheduler alone and runs no pass. On a FRESH day
# (`_dropset_dev_fresh_day`) `dev` starts no session in the typed tab: it runs the
# AWS gate and the startup pass (its disk step's buckets are the auditor's items;
# no digest prints in the tab) there, in the foreground with the pass's progress
# lines, then opens the curator's and the auditor's tabs; the auditor opens the
# scheduler's once the curator has written the state of play
# (`_dropset_dev_prelaunch`). The typed tab's prompt returns with the log in its
# scrollback. A `dev` typed later that day is WARM and starts or reopens the
# scheduler in its tab, with no pass. A role verb typed before any pass today
# still starts its role, after the one-line notice (`_dropset_dev_notice`).
#
# THE CYCLE LOOP. A scheduler session that cycles (the `schedule` skill's "Cycling")
# closes out, writes `schedule-cycle-pending` beside the substrate markers and ends
# its own client; this loop sees the marker and relaunches IN THIS TAB — no tab
# opened or closed — under a fresh id (the launch day's counter,
# `schedule-cycle-<date>`, bumped) and the same display name, so worker addressing
# never changes. The launch day is fixed ONCE, before the loop: a cycle past
# midnight keeps `schedule-<launch day>` and that day's ids rather than turning
# into tomorrow's session under a new name. It refuses to relaunch while a live
# session already holds the name, since a duplicate name would break that
# addressing. Before each relaunch it runs the launch gate on the fleet and
# cargo knobs, read live from the dev config (`_dropset_relaunch_knobs`), so a
# value raised since the tab opened reaches the cycled session's gate. The
# counter is per day, so a later bare `schedule` the same day resumes the latest
# cycle; daily_cycle.py and resolve_session.py read the same counter, and
# DROPSET_DAILY_DATE carries the launch day into the client.
#
# THE ROLE MARKER. Around the loop the tab carries the iTerm user variable
# `dropset_role=schedule`, which `iterm-reorder.py` reads to rest a scheduler tab
# just before the curator's, which is last (Command-9), and
# `session_dispatch.py` reads to open new tabs before both. Set once
# outside the loop, so a cycle relaunch inherits it, and cleared by the
# `always` block on every way out. `[iterm] board_tabs_last = false` in
# the dev config skips it for all three board-role tabs, which then sort like
# any other: a waiting one queues as an executor.
#
# THE DISPLAY NAME is `schedule-<day>` — the verb-form word for the scheduler,
# beside the curator's `curate-<day>` (operator, 2026-10-26). The verb and its
# skill followed the name, and so did the daily id seed, the cycle counter and
# the markers and the iTerm role (`schedule`).
schedule() {
  local -a _dropset_mcp_edits
  _dropset_mcp_split "$@"
  set -- "${reply[@]}"
  if [[ -n "$2" || ( -n "$1" && "$1" != (anthropic|bedrock) ) ]]; then
    print -u2 'Usage: schedule [anthropic|bedrock] [+<server>|-<server>]...' \
      '  (the name is derived from the date)'
    return 1
  fi
  # A dispatched tab's secrets hand-off (`_dropset_handoff_take`), keyed by name.
  local _dropset_launch_key=schedule
  {
    _dropset_handoff_take
    _dropset_dev_notice scheduler
    _dropset_daily_role schedule schedule "$1"
  } always {
    _dropset_handoff_drop
  }
}

# `dev [anthropic|bedrock]` starts the DEVELOPMENT SESSION: on a fresh day the
# pre-launch (the pass, then the curator's and the auditor's tabs, the
# scheduler's last), on a started day the scheduler, started or reopened. The
# substrate word is the scheduler's, carried on the day's marker. The operator's
# start verb (2026-12-09); the scheduler keeps its name, skill and session name.
dev() {
  if [[ -n "$2" || ( -n "$1" && "$1" != (anthropic|bedrock) ) ]]; then
    print -u2 'Usage: dev [anthropic|bedrock]   (the name is derived from the date)'
    return 1
  fi
  local _dropset_launch_key=dev
  {
    _dropset_handoff_take
    local day="$(date +%Y%m%d)"
    if _dropset_dev_fresh_day "$day"; then
      _dropset_dev_prelaunch "$day" "$1"
      return
    fi
    _dropset_daily_role schedule schedule "$1"
  } always {
    _dropset_handoff_drop
  }
}

# Internal: has today's startup pass run? The pre-launch's marker
# (`dev-prelaunch-<day>`, $1 the day) or the pass's own stamp. `startup.py`
# refuses anywhere but the base checkout, hence the subshell.
_dropset_startup_ran_today() {
  local seen
  [[ -f "$_DROPSET_SUBSTRATE_DIR/dev-prelaunch-$1" ]] && return 0
  seen="$(cd "$_DROPSET_REPO" 2>/dev/null &&
    python3 "$_DROPSET_REPO/.claude/tools/startup.py" ran-today 2>/dev/null)"
  [[ "$seen" == *'"ran_today": true'* ]]
}

# Internal: THE HAND-START NOTICE — $1 the role's name. A role verb typed before
# any pass today never refuses for that: it says so in one line and starts its
# role, which is how the tabs come up when the `dev` flow is broken.
_dropset_dev_notice() {
  _dropset_startup_ran_today "$(date +%Y%m%d)" && return 0
  print -u2 -r -- "Starting the $1 by hand; no development session was" \
    'started today. Run `dev` for the startup pass and the other tabs.'
}

# Internal: is $1 (YYYYMMDD) a FRESH day for `dev`? A day whose pre-launch ran
# (`dev-prelaunch-<day>`) is warm once that pre-launch LEFT a session — a
# scheduler, curator or auditor transcript of today's — and fresh again if it
# left none (every tab refused, or a launch that recorded no reply, which
# `_dropset_stray_transcript` sets aside), whatever the pass stamped: that is the
# development session of 2026-11-29, where a failed launch left the day reading
# warm with no curator or auditor behind it. A curator or auditor still STARTING
# — its shell alive but its client not yet up, most often waiting on a 1Password
# prompt — counts as a session (`_dropset_dev_role_run`), so a `dev` typed then never
# starts a second pre-launch. With no marker, the day is fresh while the startup
# pass has not stamped it — a scheduler started by hand that day included, so
# the `dev` its notice names still runs the pass and opens the tabs. The marker
# still makes a pass that failed to stamp cost one pre-launch, not one per
# `dev`.
_dropset_dev_fresh_day() {
  local kind pid counter="$_DROPSET_SUBSTRATE_DIR/schedule-cycle-$1"
  if [[ -f "$_DROPSET_SUBSTRATE_DIR/dev-prelaunch-$1" ]]; then
    _dropset_session_exists "$(_dropset_daily_sid schedule "$(_dropset_daily_cycle "$counter")" "$1")" &&
      return 1
    # `analyze`: REMOVE-ALIAS(ENG-2989), the auditor's id and marker under its
    # pre-rename name, so a tab opened before the rename still counts as live.
    for kind in curate audit analyze; do
      _dropset_session_exists "$(_dropset_daily_sid "$kind" 0 "$1")" && return 1
      pid=''
      [[ -r "$_DROPSET_SUBSTRATE_DIR/$kind-starting-$1" ]] &&
        pid="$(<"$_DROPSET_SUBSTRATE_DIR/$kind-starting-$1")"
      [[ "$pid" == <-> ]] && kill -0 "$pid" 2>/dev/null && return 1
    done
    return 0
  fi
  ! _dropset_startup_ran_today "$1"
}

# Internal: retire a scheduler started by hand before today's pre-launch — $1
# the day. A resume sends no `/schedule` prompt (`_dropset_session` passes only a
# kick-off), so a dead hand-started session the auditor's dispatch reopened
# would sit on context older than the state of play the curator writes. Its
# transcript is left in place and the day's cycle counter moves past it, so the
# dispatch creates a fresh session under the same name. A LIVE one is left
# alone: a bumped id would dodge `_dropset_live_guard` and run two clients under one
# name, and the guard refuses the new tab instead. An unanswered probe retires
# nothing, for the same reason. Only the pre-launch calls it, so a scheduler
# started by hand after it is not covered, and a retired session is reached
# only by its id.
_dropset_dev_retire_stale_scheduler() {
  local counter="$_DROPSET_SUBSTRATE_DIR/schedule-cycle-$1" cycle rc
  cycle="$(_dropset_daily_cycle "$counter")"
  _dropset_session_exists "$(_dropset_daily_sid schedule "$cycle" "$1")" || return 0
  python3 "$_DROPSET_REPO/.claude/tools/daily_cycle.py" live-name \
    "schedule-${${1[7,8]}#0}" >/dev/null 2>&1
  rc=$?
  (( rc == 1 )) || return 0
  print -r -- $(( cycle + 1 )) >| "$counter" || return 0
  print -u2 'dev: a scheduler started by hand before the state of play is' \
    'set aside; the day gets a fresh one.'
}

# Internal: the fresh-day PRE-LAUNCH — $1 the day, $2 the scheduler's substrate
# word or "". The AWS gate and the pass run in this tab (the gate first, so a
# refused login stops the pre-launch before the minutes-long pass, and in the
# operator's own environment: inherited Bedrock exports are cleared first, as
# the subscription guard would). The day's marker is written only after the
# pass, so a refused login or a Ctrl-C at the gate leaves the day fresh for a
# retry.
#
# Then ONE dispatch opens the curator's and the auditor's tabs
# (`session_dispatch.py curate + audit`), in parallel: the curator runs the
# day's bootstrap and writes the state of play while the auditor folds the
# levers. The SCHEDULER opens last — the auditor dispatches it on the
# curator's `state of play written` — so the day's marker carries the
# scheduler verb (`schedule` plus any substrate word typed), which the `audit`
# helper exports as `DROPSET_AUDIT_SCHEDULER`. What opened is read back from the
# dispatch's own per-tab lines, failure listing included, and so is what the
# machine gate HELD: a hold is the gate's refusal, so it is said out loud and
# never overridden by a fallback here. What the dispatch said prints as one
# `Handoffs` block after a blank line: the `Opened` line (each tab's tty and
# the client count), a secrets line per tab, any hold or driver failure as the
# tool wrote it, and last what the development session waits on — once an
# auditor is up; a held auditor is itself the wait.
# FALLBACKS, for a tab that neither opened nor was held: an auditor that did
# not open runs in this tab instead; a curator that did not open is dispatched
# by the auditor as its first act, which finds no `curate-<day>` live.
_dropset_dev_prelaunch() {
  setopt localoptions extendedglob noxtrace noverbose
  local day="$1" word="$2" out rc line clients='' curate_tab='' audit_tab=''
  local curator="curate-${${day[7,8]}#0}"
  local -a opened
  local wait="Waiting on $curator's state of play; the auditor opens the scheduler on it."
  print -u2 'dev: pre-launch'
  _dropset_substrate_unset
  _dropset_op_gate --always dev "$word" || return 1
  _dropset_aws_login 'dev' || return 1
  _dropset_startup
  mkdir -p "$_DROPSET_SUBSTRATE_DIR" &&
    print -r -- "schedule${word:+ $word}" >| "$_DROPSET_SUBSTRATE_DIR/dev-prelaunch-$day"
  _dropset_dev_retire_stale_scheduler "$day"
  # The Bedrock token for the tabs' hand-off, scoped to this function
  # (`_dropset_handoff_bedrock_read`): the curator and auditor carry it on to the
  # scheduler and the workers whatever their own substrate.
  local -x _DROPSET_HANDOFF_BEDROCK="${_DROPSET_HANDOFF_BEDROCK-}"
  _dropset_handoff_bedrock_read
  # Both streams: a driver that fails part-way lists the tabs it DID open on
  # stderr, and those must not be launched a second time here.
  out="$(python3 "$_DROPSET_REPO/.claude/tools/session_dispatch.py" \
    curate + audit 2>&1)"
  rc=$?
  # The per-tab, roll-call and client-count lines fold into the one `Opened`
  # line and each tab's good secrets hand-off into `Secrets handed to <tab>.`
  # (keys named only by a failed one); anything else (a hold, a failed
  # hand-off, a driver failure) rides the block as the tool wrote it, less its
  # prefix. All of it lands in the Handoffs block, the waiting line last.
  local text fallback=''
  local -a block secrets other
  for line in "${(@f)out}"; do
    [[ -z "${line//[[:space:]]/}" ]] && continue
    [[ "$line" == [[:space:]]#curate(| *)' -> '* ]] && curate_tab=opened
    [[ "$line" == [[:space:]]#audit(| *)' -> '* ]] && audit_tab=opened
    [[ "$line" == 'held  curate'(| *)':'* ]] && curate_tab=held
    [[ "$line" == 'held  audit'(| *)':'* ]] && audit_tab=held
    if [[ "$line" == [[:space:]]#(curate|audit)(| *)' -> '* ]]; then
      opened+=("${${line## #}%% *} (${${line##* -> }#/dev/})")
    elif [[ "$line" == 'clients '<->' of '<->* ]]; then
      clients="${${line#clients }%% \(*}"
    elif [[ "$line" == 'session-dispatch: secrets handed to '* ]]; then
      text="${line#session-dispatch: secrets handed to }"
      secrets+=("Secrets handed to ${text%% \(*}.")
    elif [[ "$line" != 'sessions now open: '* ]]; then
      text="${line#session-dispatch: }"
      [[ "$text" == secrets* ]] && text="${(U)text[1]}${text[2,-1]}"
      other+=("$text")
    fi
  done
  (( $#opened )) && block+=("Opened ${(j:, :)opened}.${clients:+ $clients clients.}")
  block+=("${secrets[@]}" "${other[@]}")
  [[ "$curate_tab" == held ]] && block+=('The machine gate held the curator — type `curate` once a slot frees.')
  [[ "$audit_tab" == held ]] && block+=('The machine gate held the auditor — type `audit` once a slot frees; the scheduler waits on it.')
  if [[ "$audit_tab" == held ]]; then
    [[ -z "$curate_tab" ]] && block+=("The curator's tab did not open" \
      "(dispatch exit $rc) — type \`curate\` in a new tab.")
  elif [[ "$audit_tab" == opened ]]; then
    [[ -z "$curate_tab" ]] && block+=("The curator's tab did not open" \
      "(dispatch exit $rc) — the auditor dispatches it first.")
    block+=("$wait")
  else
    fallback=1
    if [[ -n "$curate_tab" ]]; then
      block+=("The auditor's tab did not open (dispatch exit $rc) —" \
        'running it in this tab.')
    else
      block+=("Neither tab opened (dispatch exit $rc) — running the auditor" \
        'in this tab; it dispatches the curator first.')
    fi
    block+=("$wait")
  fi
  print
  if [[ -t 1 ]]; then print $'\e[1mHandoffs\e[0m'; else print 'Handoffs'; fi
  print -r -- "${(F)${(@)block/#/  }}"
  if [[ -n "$fallback" ]]; then
    audit
    return
  fi
  return 0
}

# Internal: refuse to resume daily role $2 (display name; $1 the verb, for the
# message) while a live client already holds it. Resuming by id never checks,
# so a second `schedule` forks the running session into a second client — measured
# 2026-10-28, when a test harness's dispatched `schedule anthropic` did exactly that
# to the live scheduler, twice. Refuses only on a positive answer from
# `daily_cycle.py live-name` (0 held, 1 free); an unanswered check warns and
# proceeds, so a broken probe never locks the operator out of their own session.
_dropset_live_guard() {
  local rc
  python3 "$_DROPSET_REPO/.claude/tools/daily_cycle.py" live-name "$2" 2>/dev/null
  rc=$?
  if (( rc == 0 )); then
    print -u2 "$1: $2 already has a live client — switch to its tab; a second" \
      'resume would fork the session.'
    return 1
  fi
  (( rc == 1 )) ||
    print -u2 "$1: could not check for a live $2 client (exit $rc) — resuming."
  return 0
}

# Internal: start OR resume today's session of a DAILY-ROLE verb — the body
# `schedule` and `curate` share. $1 the kind (the id seed, the counter and
# marker names and the iTerm role), $2 the verb (the display-name prefix, the
# `/<verb>` prompt and the name every message carries), $3 the substrate word
# or "". The scheduler's kind and verb are both `schedule`, the curator's both
# `curate`. Everything `schedule`'s
# header describes holds for both; the AWS gate is the scheduler's alone, and
# the startup pass is the pre-launch's (`_dropset_dev_prelaunch`), never a daily
# role's.
#
# DROPSET_DAILY_DATE tells the session its LAUNCH day and DROPSET_DAILY_KIND its
# kind, so daily_cycle.py and resolve_session.py name it after midnight, and a bare
# `daily_cycle.py check` serves whichever daily role ran it.
_dropset_daily_role() {
  local kind="$1" verb="$2" model substrate day counter cycle name rc
  local relaunch='' word="$3" sid marker="$_DROPSET_SUBSTRATE_DIR/$1-cycle-pending"
  local iterm_board_tabs_last=1 _dropset_mcp_role="$verb" prev_key=''
  local pick_tier pick_sub
  # The verb's server words; `dev`, which takes none, reaches here with none.
  (( ${+_dropset_mcp_edits} )) || local -a _dropset_mcp_edits=()
  { read -r pick_tier; read -r pick_sub; } <<< "$(_dropset_board_pick "$kind")"
  [[ -n "$pick_sub" ]] || return 1
  day="$(date +%Y%m%d)" name="$verb-$(date +%-d)"
  counter="$_DROPSET_SUBSTRATE_DIR/$kind-cycle-$day"
  sid="$(_dropset_daily_sid "$kind" "$(_dropset_daily_cycle "$counter")" "$day")"
  if _dropset_session_exists "$sid"; then
    _dropset_live_guard "$verb" "$name" || return 1
    local recorded="$(_dropset_substrate_read "sessions/$sid")"
    if [[ ! -f "$_DROPSET_SUBSTRATE_DIR/sessions/$sid" ]]; then
      print -u2 "$verb: $name has no substrate record — reopening on anthropic," \
        'where an unmarked reopen reads.'
    elif [[ -n "$word" && "$word" != "$recorded" ]]; then
      print -u2 "$verb: $name is recorded on $recorded — keeping it; a session" \
        'keeps its substrate.'
    fi
    word="$recorded"
  fi
  # The gate reads the resolved word (a reopen's recorded one, else the key's
  # default), so it probes the Bedrock token exactly for a Bedrock launch.
  _dropset_op_gate "$verb" "${word:-$pick_sub}" || return 1
  { read -r model; read -r substrate; } <<< \
    "$(_dropset_tier "$pick_tier" "${word:-$pick_sub}")"
  [[ -n "$substrate" ]] || return 1
  _dropset_substrate_enter "$substrate" "$verb" || return 1
  if [[ "$kind" == schedule ]]; then
    # A refused login must not leave a Bedrock launch's exports — the bearer
    # token included — behind in the tab with no session to show for them.
    if ! _dropset_aws_login 'schedule'; then
      _dropset_substrate_unset
      return 1
    fi
  fi
  _dropset_cfg iterm.board_tabs_last
  [[ "$iterm_board_tabs_last" == 1 ]] && _dropset_iterm_role "$kind"
  {
  while true; do
    cycle="$(_dropset_daily_cycle "$counter")"
    if [[ -n "$relaunch" ]]; then
      # Fail CLOSED: 0 is "held", 1 is "free", anything else is unanswered.
      python3 "$_DROPSET_REPO/.claude/tools/daily_cycle.py" live-name "$name"
      rc=$?
      if (( rc != 1 )); then
        print -u2 "dropset: not cycling — a live $name session exists, or" \
          "the check failed (exit $rc); relaunching would break the name."
        return 1
      fi
      _dropset_relaunch_knobs || return 1
    fi
    rm -f "$marker"
    sid="$(_dropset_daily_sid "$kind" "$cycle" "$day")"
    local _dropset_class_key="sessions/$sid" _dropset_class=free
    # The session's server record: the typed words, and on a cycle relaunch
    # the previous cycle's record (a new id, so a new key) carried forward.
    local _dropset_mcp_from="$prev_key"
    # The typed words apply once, to the first cycle; a relaunch carries the
    # record they made (re-applying a `-name` for a since-dropped server
    # would refuse and end the loop).
    # A refused word leaves no Bedrock exports behind in the tab.
    if [[ -z "$prev_key" ]]; then
      _dropset_mcp_record "$_dropset_class_key" "$verb" "${_dropset_mcp_edits[@]}" ||
        { _dropset_substrate_unset; return 1; }
    else
      _dropset_mcp_record "$_dropset_class_key" "$verb" ||
        { _dropset_substrate_unset; return 1; }
    fi
    prev_key="$_dropset_class_key"
    DROPSET_DAILY_DATE="$day" DROPSET_DAILY_KIND="$kind" \
      _dropset_session "$sid" "$name" "/$verb" "$model"
    rc=$?
    _dropset_stray_transcript "$sid"
    [[ -f "$marker" ]] || return $rc
    mkdir -p "$_DROPSET_SUBSTRATE_DIR"
    print -r -- $(( cycle + 1 )) >| "$counter"
    relaunch=1
  done
  } always {
    _dropset_iterm_role ''
  }
}

# Internal: THE KNOB GATE before a cycle relaunch. The fleet and cargo knobs
# are read live from the dev config (`_dropset_fleet_knobs`), so a value the
# operator raised there since the tab opened (the load limit on a quiet
# evening) reaches the cycled session's gate with no re-read of its own (the
# probe it runs reads the file too), and a knob
# still missing refuses the relaunch by name rather than starting a session
# that cannot dispatch. `CARGO_BUILD_JOBS`, cargo's own name, keeps the value
# the tab's shell was opened with.
_dropset_relaunch_knobs() {
  _dropset_fleet_knobs && return 0
  print -u2 'dropset: not cycling — set the knob(s) above in the dev' \
    'config, then type the verb again.'
  return 1
}

# Start OR resume today's CURATOR session — review between Backlog and Todo,
# the scheduler's companion. Built from the same parts as `schedule`:
#
#   curate             `tier.curate` on `substrate.curate`
#   curate <word>      the same tier on the typed substrate — the override
#
# A reopen keeps the substrate its session recorded; the
# base repo, no worktree, no PR; its own cycle counter and marker (`curate-cycle-<date>`,
# `curate-cycle-pending`); display name `curate-<day>`, prompt `/curate`. A
# free, non-building daily-role verb, so its class is stamped `free` through the same
# resolver and it builds on lane 0, as the base checkout always does.
#
# NO AWS GATE (it reads no cost data) and NO STARTUP PASS (that is the `dev`
# pre-launch's). Its tab carries `dropset_role=curate`, which rests it
# last, after the scheduler's (`iterm-reorder.py`), so Command-9
# lands on it, and `session_dispatch.py` opens worker tabs before both.
curate() {
  local -a _dropset_mcp_edits
  _dropset_mcp_split "$@"
  set -- "${reply[@]}"
  if [[ -n "$2" || ( -n "$1" && "$1" != (anthropic|bedrock) ) ]]; then
    print -u2 'Usage: curate [anthropic|bedrock] [+<server>|-<server>]...' \
      '  (the name is derived from the date)'
    return 1
  fi
  local _dropset_launch_key=curate
  {
    _dropset_handoff_take
    _dropset_dev_notice curator
    _dropset_dev_role_run curate _dropset_daily_role curate curate "$1"
  } always {
    _dropset_handoff_drop
  }
}

# Internal: run "$@" — a pre-launch role's launch, $1 its kind — holding the
# day's STARTING mark, `<kind>-starting-<YYYYMMDD>` beside the substrate
# markers, which holds this shell's pid and is removed on every way out. From
# the verb typed until the client's transcript exists there is nothing else
# for `_dropset_dev_fresh_day` to see — longest while the sign-in gate or a key
# read waits on a 1Password prompt — and a `dev` typed then would start a
# second pre-launch. A tab closed outright leaves the file behind, which is why
# the check also asks whether the pid still runs.
_dropset_dev_role_run() {
  local mark="$_DROPSET_SUBSTRATE_DIR/$1-starting-$(date +%Y%m%d)"
  shift
  mkdir -p "$_DROPSET_SUBSTRATE_DIR" && print -r -- $$ >| "$mark"
  {
    "$@"
  } always {
    rm -f "$mark"
  }
}

# A one-time, source-time check: a `curate` command on PATH would be shadowed
# by the function above, silently.
if (( $+commands[curate] )); then
  print -u2 "dropset: the curate helper shadows $commands[curate]."
fi

# Start OR resume today's AUDITOR session — the day's dispatcher, which the
# `dev` pre-launch opens beside the curator's tab:
#
#   audit            `tier.audit` on `substrate.audit`
#   audit <word>     the same tier on the typed substrate — the override
#
# The base checkout, no worktree, no PR; display name `audit-<day>`, prompt
# `/audit`, a daily id seeded `audit` (`_dropset_daily_sid`, no cycling). Its
# per-session substrate record is written on create (`_dropset_session_mark`), the
# marker the pricing tools read, and a reopen keeps the substrate it recorded. A
# free daily-role verb, stamped `free`. Its tab carries `dropset_role=audit`, which
# rests it before the scheduler's (`iterm-reorder.py`) and keeps worker tabs
# before it (`session_dispatch.py`). NO AWS GATE and NO STARTUP PASS — the
# pre-launch ran both, or none ran (a hand start, after its notice).
# `DROPSET_AUDIT_SCHEDULER` names the scheduler verb the session dispatches on
# the curator's `state of play written`: the caller's value when non-empty, else
# the one the day's pre-launch marker records, else `schedule`.
audit() {
  local -a _dropset_mcp_edits
  _dropset_mcp_split "$@"
  set -- "${reply[@]}"
  if [[ -n "$2" || ( -n "$1" && "$1" != (anthropic|bedrock) ) ]]; then
    print -u2 'Usage: audit [anthropic|bedrock] [+<server>|-<server>]...' \
      '  (the name is derived from the date)'
    return 1
  fi
  local _dropset_launch_key=audit
  {
    _dropset_handoff_take
    _dropset_dev_notice auditor
    _dropset_dev_role_run audit _dropset_audit "$1"
  } always {
    _dropset_handoff_drop
  }
}

# Internal: the `audit` launch proper, $1 the substrate word or "".
_dropset_audit() {
  local day model substrate name sid rc word="$1" _dropset_mcp_role=audit
  local pick_tier pick_sub
  (( ${+_dropset_mcp_edits} )) || local -a _dropset_mcp_edits=()
  { read -r pick_tier; read -r pick_sub; } <<< "$(_dropset_board_pick audit)"
  [[ -n "$pick_sub" ]] || return 1
  day="$(date +%Y%m%d)" name="audit-$(date +%-d)"
  sid="$(_dropset_daily_sid audit 0 "$day")"
  if _dropset_session_exists "$sid"; then
    _dropset_live_guard audit "$name" || return 1
    local recorded="$(_dropset_substrate_read "sessions/$sid")"
    if [[ ! -f "$_DROPSET_SUBSTRATE_DIR/sessions/$sid" ]]; then
      print -u2 "audit: $name has no substrate record — reopening on" \
        'anthropic, where an unmarked reopen reads.'
    elif [[ -n "$word" && "$word" != "$recorded" ]]; then
      print -u2 "audit: $name is recorded on $recorded — keeping it; a session" \
        'keeps its substrate.'
    fi
    word="$recorded"
  fi
  # The gate reads the resolved word (a reopen's recorded one, else the
  # `substrate.audit` default), so it probes the Bedrock token only for a
  # Bedrock launch.
  _dropset_op_gate audit "${word:-$pick_sub}" || return 1
  { read -r model; read -r substrate; } <<< \
    "$(_dropset_tier "$pick_tier" "${word:-$pick_sub}")"
  [[ -n "$substrate" ]] || return 1
  _dropset_substrate_enter "$substrate" 'audit' || return 1
  if [[ "$substrate" == bedrock ]] && ! _dropset_model_probe "$model"; then
    _dropset_substrate_unset
    return 1
  fi
  local scheduler="${DROPSET_AUDIT_SCHEDULER-}" mark="$_DROPSET_SUBSTRATE_DIR/dev-prelaunch-$day"
  local iterm_board_tabs_last=1
  [[ -z "$scheduler" && -s "$mark" ]] && scheduler="$(<"$mark")"
  _dropset_cfg iterm.board_tabs_last
  [[ "$iterm_board_tabs_last" == 1 ]] && _dropset_iterm_role audit
  # The promotion cap rides on the tab whatever the switch: a waiting auditor
  # queues with the chores, and is promoted like one.
  _dropset_iterm_promote
  {
    local _dropset_class_key="sessions/$sid" _dropset_class=free
    _dropset_mcp_record "$_dropset_class_key" audit "${_dropset_mcp_edits[@]}" ||
      { _dropset_substrate_unset; return 1; }
    # DROPSET_DAILY_KIND tells the tab painter this is a daily tab; the cycle
    # hook skips `audit`, which has no cycle loop.
    DROPSET_AUDIT_SCHEDULER="${scheduler:-schedule}" \
      DROPSET_DAILY_DATE="$day" DROPSET_DAILY_KIND=audit \
      _dropset_session "$sid" "$name" '/audit' "$model"
    rc=$?
    _dropset_stray_transcript "$sid"
  } always {
    _dropset_iterm_role ''
    _dropset_iterm_promote ''
  }
  return $rc
}

# macOS ships /usr/sbin/audit, the root-only BSM audit control utility: shadowing
# it is intended, so it alone draws no notice at every shell start.
if (( $+commands[audit] )) && [[ "$commands[audit]" != /usr/sbin/audit ]]; then
  print -u2 "dropset: the audit helper shadows $commands[audit]."
fi

# REMOVE-ALIAS(ENG-2989): the verb before its rename, so a habit or a session
# launched before it still opens the auditor. Drop it with the other holdover
# aliases once no such session is live.
analyze() { audit "$@"; }

# THE PLAN LAUNCH, start OR reopen, on one design thread — the CEO hat,
# reached through `issue <n>` on a `[Plan/<Substrate>]` title. Same tier
# as `schedule` and the same idempotency; a different job.
#
# Keyed on the thread's GOVERNING ISSUE NUMBER (operator direction — there is
# no topic argument), so each long-horizon thread gets its own resumable
# session and parallel threads never share context.
#
# A design thread is a board-tracked task like any other that happens to do
# read-only spec work, so it is named like one: the session, the tab and the
# worktree are all the bare number. A thread with no governing issue files or
# names one first. The session id seeds on the number, and a number outlives a
# day, so the thread stays resumable by construction — and a pre-rename thread
# launched as `architect 1572` (name `ceo-1572`) keeps its id, since the old
# topic seed was that same string. Its resume passes no `-w`; should the create
# branch be taken anyway, `_dropset_launch_dir` reuses `ceo-1572` rather than
# creating a bare `1572` beside it.
#
# The advisor tier like `schedule`, for the same reason: this session argues
# strategy, and fidelity beats tokens. It makes no SCHEDULING writes — it files
# its own tasks and moves its own governing issue to In Review, but places no
# edge its filing yes did not ratify, re-prioritizes nothing, closes nothing
# beyond its own rejects and edits no other issue, except that a child design
# writes its agreed changes into an ancestor's `# Design spec` section; see
# the skill. Its substrate is the token's, kept for the thread's life.
#
# **It runs in its own worktree, named `<n>`, and that worktree is
# TEMPORARY WORKING STATE** — somewhere to iterate a spec or plan file with the
# operator, nothing more (operator ruling, 2026-09-14). The session is
# **read-only toward the repo: no commits, no PR.** Durable state lives in
# **Linear**; anything repo-bound, a ratified spec included, lands later via a
# follow-up worker task.
#
# TWO SUPERSEDED FRAMINGS, both worth naming so neither gets resurrected. The
# verb originally ran in the **base repo**, and a spec left untracked there was
# protected by nothing — the first one sat awaiting feedback with its issue
# already marked Done and nothing recognized it as live work. The fix attempted
# on 09-11 was a worktree plus an **open PR**, on the reasoning that
# the pruner will not remove a worktree holding unpushed work. That is now
# superseded rather than unsolved: the failure was the spec file being the only
# copy of live work, and what prevents it is **durable state living in Linear**,
# which makes the worktree's contents expendable by construction. So the
# protection no longer needs a PR to exist.
#
# Its worktree, being keyed on the issue (`<n>` on branch `eng-<n>`, as every
# verb's is), is eligible for the pruner once that issue's status type is
# completed or canceled — never while it is In Review. The advisor `.tier` this
# verb records lifts the pruner's executor refusal, so an untracked spec file
# no longer holds the worktree back; only a commit of its own does.
#
# Internal: the opening prompt of a plan launch for issue $1 in worktree $2.
# Skills load from the launch checkout, so one from before the rename (a
# leftover worktree, or an `eng-<n>` branch checked out where it stands) has no
# `plan` skill, and `/plan` there would open the client's plan mode. It gets the
# old skill's name. REMOVE-ALIAS(ENG-2989)
_dropset_plan_prompt() {
  local skill=.claude/skills/plan/SKILL.md verb=plan
  local wt="$_DROPSET_REPO/.claude/worktrees/$2"
  if [[ -d "$wt" ]]; then
    [[ -f "$wt/$skill" ]] || verb=architect
  elif git -C "$_DROPSET_REPO" show-ref --verify --quiet "refs/heads/eng-$1"; then
    git -C "$_DROPSET_REPO" cat-file -e "refs/heads/eng-$1:$skill" 2>/dev/null ||
      verb=architect
  fi
  print -r -- "/$verb ENG-$1"
}

# Internal: $1 the issue number, $2 the substrate — the title's on a new
# launch, the recorded one on a reopen (`issue` reopens a plan agent here, by
# its computed id, so a pruned worktree never sends it to a picker).
_dropset_plan_start() {
  local tag model substrate _dropset_mcp_role=plan
  tag="$(_dropset_tag_of "$1")"
  if [[ "$tag" != <-> || "$tag" == 0 || -z "$2" ]]; then
    print -u2 'issue: a plan launch takes the governing issue number' \
      "and its substrate — launch it with \`issue <n>\`"
    return 1
  fi
  local tier
  tier="$(_dropset_role_tier plan)" || return 1
  { read -r model; read -r substrate; } <<< "$(_dropset_tier "$tier" "$2")"
  [[ -n "$substrate" ]] || return 1
  _dropset_substrate_enter "$substrate" 'issue' || return 1
  # Recorded so `issue <n>` and `fleet go` bring the thread back on its own
  # substrate and the advisor tier — unless a worktree another launch made
  # holds the number with no advisor marker, whose executor gate the advisor
  # `.tier` would lift.
  if _dropset_advisor_may_mark "$tag"; then
    _dropset_substrate_write "$tag" "$substrate" advisor
  else
    print -u2 "issue: worktree $tag was made by another launch with no" \
      'marker — leaving it unmarked, so the pruner keeps its executor gate.'
  fi
  # Written even for a tree left unmarked: no verb or pruner reads it.
  _dropset_ran_tier_write "$tag" "$tier"
  local _dropset_class_key="$tag" _dropset_class=free
  local dir="$(_dropset_launch_dir "$tag")"
  _dropset_session "$(_dropset_plan_sid "$tag")" \
    "$tag" "$(_dropset_plan_prompt "$tag" "$dir")" "$model" "$dir"
}

# Resume the whole FLEET: one iTerm tab per in-flight Linear issue, each with
# its session resumed and flagged green for attention. The batch counterpart to
# `issue <n>`, for after a machine restart.
#
# `fleet` prints the plan and opens nothing; `fleet go` applies it. The default
# is read-only deliberately — this one verb can open many tabs and resume many
# sessions, so seeing the list first is worth one extra word.
#
# It resolves the fleet itself (state type `started`, so In Progress *and* In
# Review) and skips any issue whose tab is already open, so it is safe to run
# twice. The deterministic work — the Linear query, the tag derivation, the
# already-live check, the window driving — lives in the committed tool; this is
# the thin verb over it, per the skill-tooling convention.
#
# Each tab it opens types `issue <n>`, which reads that session's own
# substrate marker — so a mixed fleet of Bedrock and subscription sessions comes back
# on the right provider per session, with no substrate knowledge here.
#
# `fleet down` closes the development session: the wind-down listing (In Review
# finishes, an In Progress PR waiting only on checks finishes on green, a chore
# on its terminal brief is listed `awaiting Done` and sent no message, the rest
# pauses) and the three message texts the scheduler sends.
# Read-only; see docs/conventions/fleet-winddown.md.
fleet() {
  setopt localoptions noxtrace noverbose
  _dropset_base || return 1
  _dropset_secrets || return 1
  # The Bedrock token too, for `go`'s hand-off, scoped to this call
  # (`_dropset_handoff_bedrock_read`); the listing and `down` open no tab.
  local -x _DROPSET_HANDOFF_BEDROCK="${_DROPSET_HANDOFF_BEDROCK-}"
  [[ "$1" == go ]] && _dropset_handoff_bedrock_read
  # The tool needs only the exported key, and each tab it opens is a launch
  # that signs out on its own.
  _dropset_op_signout
  if [[ "$1" == "go" && -z "$2" ]]; then
    python3 "$_DROPSET_REPO/.claude/tools/fleet_resume.py" --apply
  elif [[ "$1" == "go" && "$2" == "--over-budget" && -z "$3" ]]; then
    python3 "$_DROPSET_REPO/.claude/tools/fleet_resume.py" --apply --over-budget
  elif [[ "$1" == "down" && -z "$2" ]]; then
    python3 "$_DROPSET_REPO/.claude/tools/fleet_winddown.py"
  elif [[ -z "$1" ]]; then
    python3 "$_DROPSET_REPO/.claude/tools/fleet_resume.py"
  else
    print -u2 'Usage: fleet [go [--over-budget] | down]   (no argument = show' \
      'the plan; `go` = open the tabs; `--over-budget` = past the machine' \
      'gate; `down` = the wind-down listing and messages, read-only)'
    return 1
  fi
}

# Show the model-tier table as this shell resolves it, or check it.
#
#   models         print tier, model and substrate — offline, no network
#   models check   also ask Bedrock whether each tier's model exists
#
# THE CHECK IS FREE, AND THAT IS WHY IT IS A SEPARATE STEP. Proving an id
# names a real model by CALLING the model costs real money per launch
# (measured: about eight cents for one minimal Fable turn), while
# `get-inference-profile` is a control-plane read that costs nothing. It needs
# the admin login rather than the agent key, so the bearer token is stripped —
# with it set, the call silently runs as the agent user and reads as
# AccessDenied. One limit, stated so a pass is not over-read: an `ACTIVE`
# profile does not prove the ACCOUNT may invoke it (a model whose use-case
# form was never submitted still reads `ACTIVE`).
#
# Every tier is checked in its BEDROCK form, including an anthropic-substrate
# advisor tier: `schedule bedrock` sends that same id to Bedrock, so it has to
# resolve there too. Every id, background included, is mapped to its Bedrock
# profile: a first-party `claude-*` becomes `us.anthropic.<id>`, and any window
# suffix is dropped. An advisor, executor or helper alias (`fable`, `opus`)
# cannot be checked: Claude Code resolves it, not Bedrock, so it is reported
# rather than failed. A background alias fails instead: Claude Code resolves
# `haiku` THROUGH this slot, so an alias here is circular.
models() {
  if [[ -n "$1" && "$1" != check ]]; then
    print -u2 'Usage: models [check]'
    return 1
  fi
  local tier model substrate profile entry rc=0 models_advisor models_executor
  local models_helper models_background aws_profile bedrock_region
  local -a profile_flag
  _dropset_cfg models.advisor models.executor models.helper models.background \
    aws.profile bedrock.region || return 1
  for tier in advisor executor helper; do
    # Reset first: a failed `_dropset_tier` prints nothing, and the previous tier's
    # values must not survive into this row.
    model='' substrate=''
    { read -r model; read -r substrate; } <<< "$(_dropset_tier "$tier" '')"
    if [[ -n "$substrate" ]]; then
      # A launch's substrate is its verb's word or issue token's, not a setting.
      substrate="the launch's substrate"
      [[ "$tier" != advisor ]] && substrate="the issue token's"
      print -r -- "$tier  $model  ($substrate)"
    else
      rc=1
    fi
  done
  print -r -- "background  ${models_background:-<unset>}  (Bedrock launches only)"
  [[ "$1" == check ]] || return $rc

  # The same admin profile `_dropset_aws_login` probes, or the check would report a
  # false FAIL for an operator whose admin login lives under a named profile.
  [[ -n "$aws_profile" ]] && profile_flag=(--profile "$aws_profile")
  for entry in "advisor:$models_advisor" "executor:$models_executor" \
    "helper:$models_helper" "background:$models_background"; do
    tier="${entry%%:*}" model="${entry#*:}"
    [[ -n "$model" ]] || continue
    profile="$(_dropset_bedrock_profile "$model")"
    if [[ -z "$profile" ]]; then
      if [[ "$tier" == background ]]; then
        print -r -- "FAIL   $tier $model — an alias; this slot needs a model id"
        rc=1
      else
        print -r -- "skip   $tier $model — an alias; Claude Code resolves it"
      fi
      continue
    fi
    if env -u AWS_BEARER_TOKEN_BEDROCK aws bedrock get-inference-profile \
      "${profile_flag[@]}" --region "$bedrock_region" \
      --inference-profile-identifier "$profile" >/dev/null 2>&1; then
      print -r -- "ok     $tier $profile"
    else
      print -r -- "FAIL   $tier $profile — no such inference profile, or the" \
        'admin login has expired'
      rc=1
    fi
  done
  return $rc
}
