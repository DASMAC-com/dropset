# The session verbs

## The family, one line each

(A task worktree arrives on its `eng-<n>` branch, which
`_dropset_worktree_ensure` pre-creates before `claude -w` reuses it; only a
failed pre-create leaves the CLI's `worktree-<n>`, which `init-pr` renames — see
`plan-sessions-and-gates.md` → "Session and worktree naming" for the naming
table.)

- **`_dropset_pull`** (internal) — fast-forward the **base** checkout's
  `main`. Everything below inherits it, via `cdds` or via the internal
  `_dropset_base`, because the standing direction is that entering the repo —
  or entering a worktree *from* the repo — means having current code.
  Four properties carry the design:

  - **Fast-forward only.** It never merges or rebases local work; a
    divergence is reported and left for the operator.
  - **The base checkout only, never a worktree.** A worktree's checkout
    is a work branch, so pulling inside it would mutate that branch.
    Worktrees share the object store, so fast-forwarding the base is
    exactly what makes fresh `origin` refs reachable from them — the
    benefit at none of the risk. On any branch but `main` it fetches and
    stops.
  - **Quiet on success, loud on trouble, fatal never.** A dead network,
    an expired credential or a diverged `main` warns and returns 0. A
    navigation command must not be able to brick session startup.
  - **Throttled** (60s, stamped in `.git/.ds-last-pull`, claimed
    *before* the pull). Not an optimization: `fleet go` opens many tabs
    at once and a pull takes `index.lock`, so without the throttle they
    race and print git errors over each other.

  **Two things make "it didn't pull" falsifiable** — a stale shell, a
  throttled skip and a scrolled-past failure warning otherwise look
  identical from outside:

  - **The outcome is recorded**, in `_DROPSET_PULL_LAST_OUTCOME`:
    `not-a-repo` / `throttled` / `fetched` / `ok` / `failed`, with
    `_DROPSET_PULL_LAST_ERROR` carrying **git's own last stderr line** rather
    than a generic sentence, so a divergence, a dirty tree, an expired
    credential and a dead network read apart. `[fleet] pull_debug = true`
    in the dev config prints the outcome on every path, the early
    returns included.
  - **The helpers self-refresh.** When a pull changes `init.zsh`, it is
    re-sourced in the same shell, so already-open terminals pick up verb
    changes without a new tab and "your shell is stale" stops being a
    live explanation for a verb problem. Whether the file moved is asked
    of **git** (a commit-range `diff --name-only`), not of the
    filesystem: an mtime comparison is wrong, because `stat` reports
    whole seconds and a fast-forward finishing inside the same second
    reads as unchanged. A recursion guard keeps a future top-level
    statement in `init.zsh` from re-entering the pull.

  Both are covered by `.claude/scripts/test_dropset_pull.py`, which drives
  the real function against a two-repository git fixture — the throttle,
  the ff-only and non-`main` branches, the failure text, the debug flag
  and the self-refresh. It runs inside `make tools-tests`.

- **`cdds`** — `cd` to the base repo checkout. The starting point for
  anything that must not run inside a worktree (a scheduler session).
  **It fast-forwards `main` on the way in**, through
  the shared `_dropset_pull` helper described above. With a tag
  (`cdds 1077`), the pull happens in the base repo *before* the `cd`, so
  the worktree gets fresh `origin` refs through the shared object store
  without its work branch being touched.

- **`issue <n>` on a `[Task/…]` title** — start a **worktree** session:
  `claude -w <tag> -n <tag> --permission-mode auto /init-pr`. This is what
  creates the `<n>` worktree, pre-created on its `eng-<n>` branch (the naming
  table under `plan-sessions-and-gates.md` → "Session and worktree
  naming"). This is
  the implementation-session entry point. `issue 882` and `issue eng-882` agree,
  and a worded tag refuses.

  **`-w <tag>` on a worktree that already exists reuses it**: re-entry
  opens the same `.claude/worktrees/<tag>` on the same branch, untracked
  files survive, and `git worktree list` gains no second entry, so
  re-entry needs no guard (two **concurrent** sessions on one tag are
  unmeasured). Launched from inside another worktree, it is still
  created under the **base** checkout's `.claude/worktrees/`, and it
  stays `locked` (`claude session <tag>`) after the process exits.

  **It runs on Bedrock**, per the substrate rule (`session-helpers.md` →
  "Substrate").
  `-n <tag>` names the session in the prompt box, the `/resume` picker
  and the terminal title, and it is **load-bearing for `fleet`**, whose
  already-open check matches that name (see `fleet-and-cargo-pool.md` →
  "It skips an issue whose session is already open").
  A task reopen finds the session through `resolve_session.py` — the
  tag's worktree, then the transcript whose cwd stamps point into it —
  never by the name. `/init-pr` runs the bootstrap without being
  asked, the same trick `schedule` uses.

  A `[Task/Anthropic]` token launches it on the **subscription**, for
  work that needs web search or deep research. With no substrate word
  (`session-helpers.md` → "`issue <n>` is the one issue verb"), a new
  launch with Linear unreachable refuses.

- **A task reopen** — `issue <n>` on a recorded task resolves the
  number to the `<n>` worktree (or a pre-rename
  `eng-<n>` / `ceo-<n>` / `exp-<n>` one), and resumes that
  session's most recent conversation there, **on the substrate it
  launched with and its tier's model**. The number-to-worktree
  resolution is the whole point — you type `issue 814`, not a
  UUID. **`issue resume`**, with no number, opens
  the picker, which is the one form that still reaches a session whose
  worktree has already been pruned.

  **A live worktree is where a session resumes, whatever slug its transcript is
  filed under.** Some `-w` sessions file under the base checkout's slug, on
  current clients too, for no known reason. Reopened in the base, such a session
  has every relative path in its history, and the worktree edit-path guard,
  pointed at the wrong tree. So both resume paths (a task reopen through
  `resolve_session.py --adopt`, and an architect reopen through
  `--adopt-session`) first **hard-link** the transcript under the worktree's
  slug (its `<id>/` sub-agent sidecar symlinked beside it, so cost readers see
  every sub-agent), then resume it by id from inside the worktree. The daily
  digest counts one file per inode. Every later resume takes the worktree-slug
  fast path, so even a client that rewrote the file rather than appending to it
  (unverified either way) would leave the copy that is read live. A link that
  fails **refuses** and prints the instruction that works: resume from the base
  checkout, then ask the session to call `EnterWorktree` with the worktree's
  path. Only a **pruned** worktree (with its warning on the architect path) or a
  tag nothing resolves (the picker) still opens in the base.

- **There is no `explore` verb** — research is the `architect` skill's survey
  shape, chosen by the issue body, and web research takes the
  `[Architect/Anthropic]` token (see `session-helpers.md` → "Substrate: which
  provider a session runs against"). A session launched with no
  initial prompt **sits idle until a human types something**, silently, which
  is why every issue verb passes its skill as the prompt.

- **`issue <n>` on a `[Chore/…]` title** — start **or resume** a chore session
  on issue `n`, on the **helper** tier: the base checkout and no worktree, a
  computed id like an architect's, `/chore <n>` in place of `/init-pr`, a model
  probe before a Bedrock launch, and a `helper` substrate marker so a resume
  keeps both model and provider. A reopen keeps the recorded substrate. See
  `plan-sessions-and-gates.md` → "Chore sessions: no worktree" for the
  shape.

- **`schedule [anthropic|bedrock] [+<server>|-<server>]...`** — start **or
  resume** the **scheduler**'s session alone, with no pass; `dev` (below) starts
  the development session. Typed before any pass that day, it prints one line
  ("Starting the scheduler by hand; no development session was started today",
  naming `dev`) and starts anyway, as `curate` and `analyze` do with their own
  names. It derives the session name `schedule-<day-of-month>` from today's date
  (run on the 14th → `schedule-14`; the daily id seed, the cycle counter and
  markers and the iTerm role stay keyed `plan`, the skill's old name, so
  existing ids keep resolving), `cd`s to the base repo, and launches Claude Code
  on the advisor tier with `/schedule` as the initial prompt, on Bedrock. The
  optional word is the substrate override — `schedule anthropic` for the
  subscription; a reopen keeps the substrate its session recorded. See
  `session-helpers.md` → "The substrate override" for the retention line.

  `schedule` is **idempotent by design** — if today's latest `schedule-<day>`
  session (see cycling below) exists it resumes it, otherwise it creates
  it. That collapses
  the new-vs-resume split into one verb, which is the point: a scheduler
  session is opened and reopened many times in a day, and having to
  remember which state it is in is the friction the helper removes, so
  a separate resume twin is ruled out.

  **It also relaunches a cycled session in place.** When a scheduler session
  cycles (the `schedule` skill's "Cycling"), it checkpoints, leaves a
  `schedule-cycle-pending` marker under `.claude/session-substrate/` and ends
  its own client. `schedule` wraps the client in a loop: on an exit with the
  marker present it bumps the day's `schedule-cycle-<YYYYMMDD>` counter and
  relaunches in the **same tab** under a fresh id (the daily seed plus `-c<N>`)
  and the **same** display name, so worker addressing never changes. It refuses
  to relaunch while a live session already holds the name — or when that check
  itself fails — since a duplicate name would break that addressing. The
  relaunch carries `DROPSET_PLAN_DATE` (the launch day) and `DROPSET_DAILY_KIND`
  (`schedule`) into the client, so the session's own tools still compute its id
  after midnight and `daily_cycle.py` knows which daily role it serves. A later
  bare `schedule` resumes the day's latest cycle — and **refuses while a live
  client already holds it** (`daily_cycle.py live-name`), naming the tab to
  switch to, since a resume by id would fork the running scheduler into a second
  client. The same guard covers `curate` and `analyze`; a check that cannot
  answer warns and resumes.

  Four things it makes deterministic:

  - **The model.** Scheduler sessions run the advisor tier
    deliberately — fidelity over tokens — pinned on create and resume
    alike, and refused before launch when the tier does not resolve.
    Skill frontmatter (`model: fable` on the `schedule` skill) covers only
    a mid-session `/schedule`.

  - **The directory.** A scheduler session touches the board, not a
    branch, so it must run in the base repo. `schedule` `cd`s there
    itself rather than trusting the shell's cwd.

  - **The bootstrap.** Passing `/schedule` as the initial prompt means the
    skill's bootstrap read happens without being asked for.

  - **The permission mode.** `--permission-mode auto`, on both the
    create and the resume path. This is a **permission posture**, not a
    convenience, which is why it belongs in an exhaustive list rather
    than being left implicit. Every session verb passes it, so it is
    the family's posture rather than anything specific to the
    scheduler.

    The flag is the only lever available: the shared
    `settings.local.json` sets no default, and
    `permissions.defaultMode` is honored **only** in user-level or
    managed settings — a project file setting it is *silently
    ignored*.

    **Why `auto` and not `acceptEdits`.** `auto` is the CLI's own
    default on this plan tier, and the more supervised of the two: a
    background classifier reviews each action, approving safe
    operations and **blocking** dangerous ones (force pushes, mass
    deletion, secret exfiltration), where `acceptEdits` auto-accepts
    every edit with no review. It also prompts less, so there is
    nothing to trade off.

    **Do not expect a fully unattended run.** The classifier still
    routes to a prompt: explicit `ask` rules apply, `deny` rules
    apply, and the git and Claude config trees are protected paths
    that always go through it. The six `PreToolUse` guard hooks fire
    regardless of permission mode — the policy layers compose rather
    than substitute, so `auto` is not a way around a guard.

    One interaction worth knowing when firming a rule: entering auto
    mode **drops overly broad allow-rules** (a bare `Bash(*)`, a
    wildcard interpreter) while keeping narrow ones like
    `Bash(python3 .claude/tools/*)`, restoring them on exit. A firmed
    rule that is too broad therefore stops taking effect in the mode
    every session runs in, which is one more reason
    `allowlist.py add` refuses a bare-verb wildcard on a hazardous
    program.

  `dev`, `schedule`, `curate` and `analyze` are the daily **base-repo** session
  verbs; the read-only advisor verb, `architect`, runs in its own worktree.

  `date +%-d` gives an unpadded day, so the 5th is `schedule-5`, not
  `schedule-05`.

- **`dev [anthropic|bedrock]`** — start the **development session**: on a fresh
  day the pre-launch, on a started day the scheduler, started or reopened, the
  word being the scheduler's. A day is fresh while either no pre-launch has run
  that day (`plan-prelaunch-<YYYYMMDD>` beside the substrate markers) and the
  pass has not stamped it — a scheduler started by hand that day included — or
  the pre-launch that ran left no scheduler, curator or analyst session. The
  pre-launch then sets aside a dead scheduler started by hand (its transcript
  kept, the day's `schedule-cycle-<day>` counter moved past it) so the dispatch
  starts a fresh one; a live one is left to the live guard. Then `dev` prints
  `dev: pre-launch`, clears inherited Bedrock exports, runs the 1Password
  sign-in gate (`plan-sessions-and-gates.md` → "The 1Password sign-in gate"),
  the AWS gate and then `.claude/tools/upkeep.py run --if-stale` in the typed
  tab: fast-forward, CLI upgrade, the prune of completed or canceled issues'
  worktrees (always a dry run: the analyst's own prune removes them), the
  dismissal of every merged or closed PR's notifications (always armed — it
  destroys nothing), the cargo-lane report and wipe (always armed — a cache
  clean; see `fleet-and-cargo-pool.md` → "There are two wipes"), the settings
  checks and the purge dry-run. On a terminal the pass redraws two stderr lines
  in place, the current step and the whole pass, each against the last run's
  time, so a hung step names itself; a failed step prints the step log above the
  report; Ctrl-C there skips the pass rather than the launch. It then writes the
  day's marker — holding the scheduler verb, `schedule` or `schedule anthropic`
  — and opens **two tabs in one `session_dispatch.py curate + analyze` batch**,
  in parallel: the curator bootstraps the day and writes the state of play while
  the analyst folds the levers. The **scheduler opens last**: on the curator's
  `state of play written` the analyst dispatches the verb
  `DROPSET_ANALYZE_SCHEDULER` names, which the `analyze` helper reads from the
  marker. The AWS login prints **two lines**: `If no browser opened: <link>`
  (the filter in `_dropset_aws_login` opens that link itself) and the CLI's
  success line. The terminal printout is **three headed blocks**: Sign-ins, Cost
  and **Handoffs**, which the shell prints after a blank line: `Opened` with
  each tab's tty and the client count, one `Secrets handed to <tab>.` line per
  tab (a failed hand-off names its keys), any hold or driver failure as the tool
  wrote it, and last the wait (`Waiting on curate-<day>'s state of play; …`).
  **Cost is three tables.** The day table (`Day`, `Billed`, `Metered`,
  `Subscription`) has the subscription note and the drift line under it. The
  Sessions table is the digest renderer's (`digest_tables.day_lines` with a
  week), over the stored digests: a row per role and model, a Claude task apart
  from a product task, yesterday's `Sessions`, `Turns`, `Cost` and `Per session`
  beside the 7 days' `Sessions` and `Cost`, then `Total`. A model on the
  subscription is its own row marked `*` (the footnote prints only with one) and
  `unattributed` prints only when it holds a session. Under it the **Claude
  share** table (`digest_tables.claude_share`): `task`, `architect`, `chore`,
  `All roles`, each period's `Sessions` and `Cost` beside the share that was
  `Claude:` work (a session with no recorded flag counts as not, and a note
  counts them). The items (`fix`, `operator`, `hand` or `failed`) stay off the
  terminal: they go to the Planning document and the items file, which the
  analyst reads. `run --all` prints the full grouped report. Either form's cap
  cuts from the bottom. Lines from other pre-launch checks have one place,
  `_dropset_prelaunch_notes`, and print above the first block. The typed tab's
  prompt returns with the log in its scrollback. A tab the machine gate
  **holds** is said out loud and never overridden here. For a tab that neither
  opened nor was held: an analyst runs in the typed tab instead, and an analyst
  that finds no `curate-<day>` live dispatches the curator as its first act. A
  pre-launch that left no curator or analyst session reads as fresh again
  despite the marker (`plan-sessions-and-gates.md` → "The 1Password sign-in
  gate"), so a retry is a pre-launch. The report lands under the Planning
  document's upkeep heading as the same blocks plus the items, Markdown bold and
  one line per cost day and per Sessions row, which the curator's bootstrap
  reads; the analyst prunes finished worktrees unasked, and the other
  destructive items (allowlist cruft, permission-refresh additions, judged
  memories, the purge apply) wait for its tab's one `AskUserQuestion`. **Every
  later `dev` that day is warm** and starts or reopens the scheduler in the tab
  it was typed in, with no pass and no analyst. The marker is what stops a pass
  that failed to stamp from re-running the pre-launch on each `dev`. A failed
  pass warns and the pre-launch proceeds.

  **Disk is a step of the pass, not a launch-tab print**
  (`.claude/tools/disk_report.py --json`, after the prune, so a
  worktree it just pruned is never reported). Each bucket of 5 GB or
  more is an analyst item: a `fix` whose tick runs
  `upkeep_fixes.py disk <id>`, its commands from the tool's fixed
  table (never text a session composes), printing free space before
  and after (the Time Machine snapshots are one); a bucket with no
  runnable command is an `operator` item naming the step. The pool covers the
  dev-tool caches, Docker (never `--volumes`), `~/Library/Caches`,
  a small `Application Support` allow-list, the rustup toolchains
  and suspect worktrees; the probes run at once under a 15 s budget.
  A hand run prints the digest as before (`--all` for every bucket
  over the 500 MB floor).

  **The `stores` step accounts for local state**
  (`.claude/tools/store_check.py --json`): each untracked entry of the
  agent directory, and of this project's transcript directories, that
  no row of the store manifest names is one `operator` item, with its
  path, size and age, naming the exact step: give it a manifest row
  and a purge rule, or fix the tool that wrote it and delete it. It
  deletes nothing (`skill-tooling.md` → "A tool that writes local
  state adds its store to the manifest").

- **`curate [anthropic|bedrock] [+<server>|-<server>]...`** — start **or
  resume** the **curator**'s daily session: the development session's bootstrap
  that writes the state of play, then review between Backlog and Todo — the
  scheduler's companion, opened by the `dev` pre-launch beside the analyst.
  Built from the same parts as `schedule` (one shared `_dropset_daily_role`
  body): the advisor tier, Bedrock by default, `anthropic` by word, a reopen
  keeping the substrate its session recorded; the base repo, no worktree, no PR,
  no issue; display name `curate-<day>`, initial prompt `/curate`; the same
  idempotent create-or-resume and the same in-place cycle loop on its own
  `curate-cycle-<YYYYMMDD>` counter and `curate-cycle-pending` marker, carrying
  `DROPSET_DAILY_KIND=curate`. It is a **free** daily-role verb (class stamped
  `free` through the shared resolver; lane 0, as the base checkout always is).
  It runs the 1Password sign-in gate (`plan-sessions-and-gates.md` → "The
  1Password sign-in gate") but **no AWS gate** (it reads no cost data) and **no
  upkeep pass** (that is the `dev` pre-launch's). Its tab carries
  `ds_role=curate` around the loop, cleared on every way out: `iterm-reorder.py`
  rests it last, just after the scheduler's tab, so `Cmd-9` lands on it, and
  `session_dispatch.py` opens worker tabs before both. Sourcing the init warns
  once if a `curate` command on `PATH` is shadowed. `fleet` and `issue <n>`
  leave it alone — it names no issue.

- **`analyze [anthropic|bedrock] [+<server>|-<server>]...`** — start **or
  resume** the day's **analyst**, the session the `dev` pre-launch opens beside
  the curator's tab to run the start-up work: the **executor** tier, Bedrock by
  default, `anthropic` by word, a reopen keeping the substrate its session
  recorded; the base repo, no worktree, no PR, no issue; display name
  `analyze-<day>`, initial prompt `/analyze`, a daily id seeded `analyze` with
  no cycle loop, carrying `DROPSET_DAILY_KIND=analyze` (a daily tab to the
  painter; the cycle hook skips it). Its per-session substrate record is written
  on create, so the pricing tools meter it as any other session, and
  `fleet_cost.py` keys it `analyze`, in `board`. A **free** daily-role verb,
  whose reopen refuses while a live client holds it, as `schedule`'s does. It
  runs the 1Password sign-in gate but no AWS gate and no upkeep pass (the
  pre-launch ran both). Its tab carries `ds_role=analyze`: `iterm-reorder.py`
  rests it before the scheduler's, and `session_dispatch.py` opens worker tabs
  before it. What the session does is the `analyze` skill's: the day's lever
  fold in this visible tab (its stamp, `.claude/.fold-last-run.json`, written by
  `upkeep.py fold-stamp` and said by the scheduler through
  `upkeep.py fold-today`), the fold's hand-off to the already-running curator,
  the scheduler's dispatch on the curator's `state of play written` message, and
  the session's one destructive ask — the upkeep pass's typed items, one
  question per kind and one tick per item, and the judged memories, each applied
  only where the operator ticks it and each ticked upkeep item re-checked
  (`upkeep.py recheck`). Two acts sit outside the ask: the unasked prune and the
  daily memory judge, below. The session ends on a stand-down ask, put only once
  the scheduler's tab is open; a yes ends the session
  (`close_session.py --end`), the tab left green and first for the
  operator to close; "Keep it open" leaves it running.

  **Done means prune.** An issue marked Done or Canceled releases
  everything attached to it, and the analyst prunes it without
  asking: `upkeep.py prune --apply`, its first act once the fold is
  done or skipped, removes the checkout under
  `.claude/worktrees/<n>`, its `.git/worktrees` registration
  (`git worktree prune` after the removal) and the local branch.
  Eligibility is the board rule — status type completed or
  canceled, no open PR for the branch — and only a live session's
  lock holds a tree (a stale one is lifted). Two more holds, each
  reported by name and never retried: **a tree is pruned only after
  the digest has read its session** — one whose transcript was
  written at or after the latest digest window's close (the digest
  directory's `history.jsonl`) is held `not yet digested` and goes
  at the next start — and Linear unreachable prunes nothing. The
  analyst reports each removed name with its tip
  (`git branch <name> <tip>` restores a branch). Uncommitted edits
  in a tree still present on a Done issue are lost; Done is the
  operator's own word.

  **The memory store expires daily.** It is a per-machine scratch store the
  fleet cannot read, so nothing in it is kept — `feedback` memories included: a
  how-to-work rule that matters is a skill or convention line, not a note no
  review reads. The mechanical `memory_audit.py` stays in the upkeep pass as a
  pre-filter, and the report's `memory` line says the `MEMORY.md` line count.
  Daily, on its own gate (`memory_scan_gate.py judge-check`, a time-only marker
  beside the scan's, the same 20-hour floor), the analyst spawns one read-only
  sub-agent that reads every memory against HEAD and returns one of two verdicts
  and a fact per file: **memorialize** (the fact belongs in a committed doc,
  skill or convention; filed as the one `Claude:` docs task each run files) or
  **drop**. The deletes ride the destructive ask with "delete all N" the
  recommended first option; a memorialized memory is deleted only once its fact
  is queued. A memorialize task the curator kills loses the fact, by a judgement
  that it did not matter; a failed judge carries no memory section, and the
  store grows one more day.

- **`issue <n>` on an `[Architect/…]` title** — start **or resume** an
  **architect** session on the design thread governed by issue `<n>`: the CEO
  hat, and the complement to `schedule` rather than a variant of it. Same tier
  and same idempotency, its substrate the token's; the different halves are the
  briefing (`/architect ENG-<n>`), what it may write — **no scheduling writes**:
  it files its own tasks and moves its own governing issue to In Review, but
  places no edge its filing yes did not ratify, re-prioritizes nothing, closes
  nothing beyond its own rejects and edits no other issue, except that a child
  design writes its agreed changes into its parent's (or an ancestor's)
  `# Design spec` section, never that issue's state, title or edges — and
  **where it runs**, its own temporary worktree `<n>` rather than the base repo
  (see `plan-sessions-and-gates.md` → "Plan sessions: temporary
  worktree, no PR").

  It keys on the **issue, not the date**, which is the one substantive
  difference from `schedule`: a design thread outlives a day, so
  `_dropset_topic_sid` omits the date from the seed. Putting the date in
  would silently start a fresh conversation each day and lose the
  thread — the failure the verb exists to prevent. Each issue gets its
  own resumable session, so parallel threads never share context, and a
  thread first launched as `architect 1572` keeps its id, since its
  topic seed is that same string.

  The session, tab and worktree are all the bare number, like every issue-keyed
  session; a topic is refused with a pointer to file or name the issue first.
  The branch exists because a git worktree always carries one — `eng-<n>`, per
  the naming table under `plan-sessions-and-gates.md` → "Session and
  worktree naming"; what these sessions never do is **commit to or push** it,
  which is why the pruner gates them by tier rather than by pushed state.

  These verbs share one core, `_dropset_session`, which takes
  an already-computed id — `schedule` hands it a daily id,
  an architect a computed one keyed on the issue number. That split is
  deliberate: the operator's stated abstraction is that these launchers
  differ **only in the briefing**.

  `_dropset_session` takes the worktree tag as an optional last argument, and
  **the `-w` flag rides the create branch only.** `-w` *creates* a
  worktree, so passing it on resume would ask for a second one every
  time a long-lived thread is reopened. **The existence check is by
  session id, not by slug**: it globs every project directory for
  `<id>.jsonl`, because current Claude Code files a `-w` session under
  the **worktree's** slug while older ones sit under the base repo's;
  a slug-built probe would miss the former and re-run the bootstrap
  prompt on every reopen. A worktree-slug hit resumes from inside the
  worktree.

  An architect start records its substrate in the marker **and** an
  `advisor` tier beside it (`<n>.tier`), so a Bedrock architect comes
  back on Bedrock and the advisor model through `issue <n>` and `fleet`
  alike. It never overwrites a marker a task session wrote on the same
  number.

## Why `schedule` computes a session id

The idempotency is **forced, not over-engineered**: the obvious
implementation (probe for a named session, resume it by name) does not
work. Verified against `claude --help`:

- There is **no session-listing flag**, in any spelling
  (`claude --list-sessions` does not exist).
- **`-n/--name` sets only a *display* name** (prompt box, `/resume`
  picker, terminal title). Nothing resolves a session *by* it.
- **`-r/--resume` takes a session ID.** A bare string opens an
  interactive picker filtered by that term, so
  `claude --resume "$name"` is non-deterministic.

So the only deterministic handle is an id the helper computes itself: a
**per-day session UUID** seeded from kind + full date, with the on-disk
transcript as the existence check. The seed carries the **full** date so
`schedule-18` in August and `schedule-18` in September cannot collide — the
display name stays day-only, and the id is what disambiguates. The
transcript-path slug replaces every `/` and `.` with `-`, the same rule
`.claude/tools/resolve_session.py`'s `slugify` encodes.

The rule generalizes: **a committed code block that invokes a CLI flag
is checkable against that CLI's `--help`** — check it at filing time,
not at wiring time.

The split is deliberate and matches the session kinds: **implementation**
sessions (`issue <n>` on a task) run one deterministic spec to completion and
are addressed by their Linear number; the **daily standing** session
(`schedule`) runs in the base repo, recurs daily, and is addressed by the day
they started. `architect` is a third kind and fits neither row — it takes a
worktree and is addressed by its Linear number like the first, and is idempotent
like the second.
