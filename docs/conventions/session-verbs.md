# The session verbs

## The family, one line each

(A task worktree arrives on its `eng-<n>` branch, which `_ds_worktree_ensure`
pre-creates before `claude -w` reuses it; only a failed pre-create leaves the
CLI's `worktree-<n>`, which `init-pr` renames — see
`architect-sessions-and-gates.md` → "Architect sessions" for the naming table.)

- **`_ds_pull`** (internal) — fast-forward the **base** checkout's
  `main`. Everything below inherits it, via `cdds` or via the internal
  `_ds_base`, because the standing direction is that entering the repo —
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

  **Two things exist because "it didn't pull" was unfalsifiable.** An
  operator ran `cdds`, observed no pull, and the report had three
  candidate causes that looked identical from outside: a stale shell
  still running pre-pull definitions, a throttled skip (silent by
  design), and a silent failure whose one-line warning scrolled past
  above a screen of session output.

  - **The outcome is recorded**, in `_DS_PULL_LAST_OUTCOME`:
    `not-a-repo` / `throttled` / `fetched` / `ok` / `failed`, with
    `_DS_PULL_LAST_ERROR` carrying **git's own last stderr line** rather
    than a generic sentence — the old warning made a divergence, a dirty
    tree, an expired credential and a dead network read alike, telling
    the operator only that something went wrong. `DS_PULL_DEBUG=1 cdds`
    prints the outcome on every path, including the early returns, which
    is how such a report gets answered instead of guessed at.
  - **The helpers self-refresh.** When a pull changes `init.zsh`, it is
    re-sourced in the same shell, so already-open terminals pick up verb
    changes without a new tab. Nothing did that before, which is what
    made "your shell is stale" simultaneously the most likely
    explanation for any reported verb problem and the hardest to
    distinguish from a real bug. Whether the file moved is asked of
    **git** (a commit-range `diff --name-only`), not of the filesystem:
    an mtime comparison was the first attempt and is wrong, because
    `stat` reports whole seconds and a fast-forward finishing inside the
    same second reads as unchanged. A recursion guard keeps a future
    top-level statement in `init.zsh` from re-entering the pull.

  Both are covered by `.claude/scripts/test_ds_pull.py`, which drives
  the real function against a two-repository git fixture — the throttle,
  the ff-only and non-`main` branches, the failure text, the debug flag
  and the self-refresh. It runs inside `make tools-tests`.

- **`cdds`** — `cd` to the base repo checkout. The starting point for
  anything that must not run inside a worktree (a scheduler session).
  **It fast-forwards `main` on the way in**, through
  the shared `_ds_pull` helper described below. With a tag
  (`cdds 1077`), the pull happens in the base repo *before* the `cd`, so
  the worktree gets fresh `origin` refs through the shared object store
  without its work branch being touched.

- **`issue <n>` on a `[Task/…]` title** — start a **worktree** session:
  `claude -w <tag> -n <tag> --permission-mode auto /init-pr`. This is what
  creates the `<n>` worktree, pre-created on its `eng-<n>` branch (the naming
  table under `architect-sessions-and-gates.md` → "Architect sessions"). This is
  the implementation-session entry point. `issue 882` and `issue eng-882` agree,
  and a worded tag refuses.

  **`-w <tag>` on a worktree that already exists reuses it** — routine
  now that an architect and a task can target the same tag. Measured
  2026-10-15 with three `-p` launches on one scratch tag: every one
  opened the same `.claude/worktrees/<tag>` on the same
  `worktree-<tag>` branch, an untracked file written by the second
  survived into the third, `git worktree list` gained no second entry,
  and nothing errored. So re-entry needs no guard (two **concurrent**
  sessions on one tag were not measured). Launched from inside another
  worktree, it was still created under the **base** checkout's
  `.claude/worktrees/`, and it stays
  `locked` (`claude session <tag>`) after the process exits.

  **It runs on Bedrock**, per the substrate rule (`session-helpers.md` →
  "Substrate").
  `-n <tag>` names the session in the prompt box, the `/resume` picker
  and the terminal title, and it is **load-bearing for `fleet`**, whose
  already-open check matches that name (see `fleet-and-cargo-pool.md` →
  "The fleet verbs").
  A task reopen finds the session through `resolve_session.py` — the
  tag's worktree, then the transcript whose cwd stamps point into it —
  never by the name. `/init-pr` runs the bootstrap without being
  asked, the same trick `schedule` uses.

  A `[Task/Anthropic]` token launches it on the **subscription**, for
  work that needs web search or deep research. There is no typed
  substrate word, so a new launch with Linear unreachable refuses.

- **A task reopen** — `issue <n>` on a recorded task resolves the
  number to the `<n>` worktree (or a pre-rename
  `eng-<n>` / `ceo-<n>` / `exp-<n>` one), and resumes that
  session's most recent conversation there, **on the substrate it
  launched with and its tier's model**. The number-to-worktree
  resolution is the whole point — you type `issue 814`, not a
  UUID. **`issue resume`**, with no number, opens
  the picker, which is the one form that still reaches a session whose
  worktree has already been pruned.

  **A live worktree is where a session resumes, whatever slug its
  transcript is filed under.** Some `-w` sessions still file under the
  base checkout's slug (why is unexplained: the 11-23 tasks did, the
  11-24 ones did not, on one client version). Reopened in the base,
  such a session has every relative path in its history, and the
  worktree edit-path guard, pointed at the wrong tree. So both resume
  paths (a task reopen through `resolve_session.py --adopt`, and an
  architect reopen through `--adopt-session`) first
  **hard-link** the transcript under the worktree's slug (its `<id>/`
  sub-agent sidecar symlinked beside it, so cost readers see every
  sub-agent), then resume it by id from inside the worktree. The daily
  digest counts one file per inode. Every later resume takes the
  worktree-slug fast path, so even a client that rewrote the file rather
  than appending to it (unverified either way) would leave the copy that
  is read live. A link that fails **refuses** and prints the instruction
  that works: resume from the base checkout, then ask the session to
  call `EnterWorktree` with the worktree's path. Only a **pruned**
  worktree (with its warning on the architect path) or a
  tag nothing resolves (the picker) still opens in the base.

- **`explore` is RETIRED into the architect role** — its research and audit work
  are the `architect` skill's survey and audit shapes, chosen by the issue body,
  and its web-research escape is the `[Architect/Anthropic]` token (see
  `architect-sessions-and-gates.md` → "Architect sessions: temporary worktree,
  no PR"). A session launched with no initial prompt **sits idle until a human
  types something**, silently (measured on the 1196 audit), which is why every
  issue verb passes its skill as the prompt.

- **`issue <n>` on a `[Chore/…]` title** — start **or resume** a chore session
  on issue `n`, on the **helper** tier: the base checkout and no worktree, a
  computed id like an architect's, `/chore <n>` in place of `/init-pr`, a model
  probe before a Bedrock launch, and a `helper` substrate marker so a resume
  keeps both model and provider. A reopen keeps the recorded substrate. See
  `architect-sessions-and-gates.md` → "Architect sessions: temporary worktree,
  no PR" for the shape.

- **`schedule [anthropic|bedrock]`** — start **or resume** the **scheduler**'s
  session. It derives the session name `schedule-<day-of-month>` from today's
  date (run on the 14th → `schedule-14`; the daily id seed, the cycle counter
  and markers and the iTerm role stay keyed `plan`, the skill's old name, so no
  resume broke when the verb was renamed), `cd`s to the base repo, and launches
  Claude Code on the advisor tier with `/schedule` as the initial prompt, on
  Bedrock. The optional word is the substrate override — `schedule anthropic`
  for the subscription; a reopen keeps the substrate its session recorded. See
  `session-helpers.md` → "Model tiers" for the retention line.

  `schedule` is **idempotent by design** — if today's latest `schedule-<day>`
  session (see cycling below) exists it resumes it, otherwise it creates
  it. That collapses
  the new-vs-resume split into one verb, which is the point: a scheduler
  session is opened and reopened many times in a day, and having to
  remember which state it is in is the friction the helper removes. An
  `rpaps` twin was considered and rejected for that reason.

  **It also relaunches a cycled session in place.** When a scheduler
  session cycles (the `schedule` skill's "Cycling"), it closes out, leaves
  a `plan-cycle-pending` marker under `.claude/session-substrate/` and
  ends its own client. `schedule` wraps the client in a loop: on an exit
  with the marker present it bumps the day's `plan-cycle-<YYYYMMDD>`
  counter and relaunches in the **same tab** under a fresh id (the
  daily seed plus `-c<N>`) and the **same** display name, so worker
  addressing never changes. It refuses to relaunch while a live session
  already holds the name — or when that check itself fails — since a
  duplicate name would break that addressing. The relaunch carries
  `DS_PLAN_DATE` (the launch day) and `DS_DAILY_KIND` (`plan`) into
  the client, so the session's own tools still compute its id after
  midnight and `plan_cycle.py` knows which daily role it serves. A later
  bare `schedule` resumes the day's latest cycle — and **refuses while a
  live client already holds it** (`plan_cycle.py live-name`), naming
  the tab to switch to: a resume by id never checked, and a second
  `schedule` once forked the running scheduler into a second client. The
  same guard covers `curate` and `analyze`; a check that cannot answer
  warns and resumes.

  **On a fresh day it is the pre-launch, not the scheduler.** A day is fresh
  while no scheduler session of that day exists and either no pre-launch has run
  that day (`plan-prelaunch-<YYYYMMDD>` beside the substrate markers) and the
  pass has not stamped it, or the pre-launch that ran left no curator or analyst
  session. Then `schedule` prints `schedule: pre-launch`, clears inherited
  Bedrock exports, runs the 1Password sign-in gate
  (`architect-sessions-and-gates.md` → "The 1Password sign-in gate"), the AWS
  gate and then `.claude/tools/upkeep.py run --if-stale` in the typed tab:
  fast-forward, CLI upgrade, the prune of completed or canceled issues'
  worktrees (a dry run unless the runtime config exports `DS_UPKEEP_ARMED=1`),
  the dismissal of every merged or closed PR's notifications (always armed — it
  destroys nothing), the cargo-lane report and wipe (always armed — a cache
  clean; see `fleet-and-cargo-pool.md` → "The cargo pool"), the settings checks
  and the purge dry-run. The pass prints a line to stderr as each step starts
  (its name, what it does, the timeout bounding its slowest call) and ends (the
  elapsed seconds, or `crashed`), then a total, so a hung step names itself;
  Ctrl-C there skips the pass rather than the launch. It then writes the day's
  marker — holding the scheduler verb, `schedule` or `schedule anthropic` — and
  opens **two tabs in one `session_dispatch.py curate + analyze` batch**, in
  parallel: the curator bootstraps the day and writes the state of play while
  the analyst folds the levers. The **scheduler opens last**: on the curator's
  `state of play written` the analyst dispatches the verb `DS_ANALYZE_SCHEDULER`
  names, which the `analyze` helper reads from the marker. The pass's report is
  **grouped by what the reader does with a line**: each step records
  `attention`, `changed` or `clean`, and the blocks run NEEDS A LOOK, DONE (the
  parked counts always), COST (an aligned local-day table and one drift line),
  then CLEAN, a roll call of names — the cap cuts from the bottom. Lines from
  other pre-launch checks have one place, `_ds_prelaunch_notes`, and print above
  the first block. On a clean dispatch the dispatch lines fold into two closing
  lines (a hold or a driver failure still prints as the tool wrote it):
  `Opened:` with each tab's tty and the client count, then the wait
  (`Waiting on curate-<day>'s state of play; …`), and the typed tab's prompt
  returns with the log in its scrollback. A tab the machine gate **holds** is
  said out loud and never overridden here. For a tab that neither opened nor was
  held: an analyst runs in the typed tab instead, and an analyst that finds no
  `curate-<day>` live dispatches the curator as its first act. A morning that
  left no curator or analyst session reads as fresh again despite the marker
  (`architect-sessions-and-gates.md` → "The 1Password sign-in gate"), so a retry
  is a pre-launch. The report lands under the Planning document's upkeep heading
  with the same grouping, as bullets and one line per cost day, which the
  curator's bootstrap reads; the analyst prunes finished worktrees unasked, and
  the other destructive items (allowlist cruft, permission-refresh additions,
  judged memories, the purge apply) wait for its tab's one `AskUserQuestion`.
  **Every later `schedule` that day is warm** — the one the analyst types into
  the scheduler's tab first — and runs the scheduler in the tab it was typed in,
  with no pass and no analyst. The marker is what stops a pass that failed to
  stamp from re-running the pre-launch on each `schedule`. `DS_SKIP_UPKEEP=1`
  skips the pass and still opens the tabs; a failed pass warns and the
  pre-launch proceeds.

  **Every `schedule` prints the disk digest first**
  (`.claude/tools/disk_report.py`): after the pass in the pre-launch,
  so a worktree it just pruned is never reported, and before the
  scheduler on a warm `schedule`. It is **advisory** — it prints the
  exact command that clears each bucket and runs none. The default is
  a headline (free space on the data volume, a low-space warning, and
  a line when local Time Machine snapshots pin deleted blocks) and
  the **five** biggest buckets by claimable size; `--all` lists every
  bucket over the 500 MB floor. The pool covers the dev-tool caches,
  Docker (never `--volumes`), `~/Library/Caches` (Sparkle update
  payloads named as a pattern), a small `Application Support`
  allow-list, the rustup toolchains (manual, with a pinned-by and
  removal-candidate sub-list) and worktrees, which print only when
  suspect and untouched for five days. The probes run at once, each
  with a 10 s timeout, under one whole-run budget of 15 s (`--budget`),
  so the digest costs about fifteen seconds at worst; a timed-out probe
  prints `unavailable`, a failed `git worktree list` reports no
  worktree rather than guessing, and a failed digest never stops the
  launch.

  Four things it makes deterministic, each of which used to be a
  manual step the operator could forget:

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

    **Why `auto` and not `acceptEdits`.** The verbs used to pass
    `acceptEdits`, which was worse in both directions at once. `auto`
    is the CLI's own default on this plan tier, so passing
    `acceptEdits` was actively opting out of it, and nobody decided
    to — the flag predates auto mode existing. And `auto` is the more
    supervised of the two: a background classifier reviews each
    action, approving safe operations and **blocking** dangerous ones
    (force pushes, mass deletion, secret exfiltration), where
    `acceptEdits` auto-accepts every edit with no review. It also
    prompts less, so there was nothing to trade off.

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
    every session now runs in, which is one more reason
    `allowlist.py add` refuses a bare-verb wildcard on a hazardous
    program.

  This **supersedes** hand-naming a base-repo session `planning-<day>`
  and resuming it by that name. `schedule`, `curate` and `analyze` are the
  daily **base-repo** session verbs; the read-only advisor verb,
  `architect`, runs in its own worktree.

  `date +%-d` gives an unpadded day, so the 5th is `schedule-5`, not
  `schedule-05`.

- **`curate [anthropic|bedrock]`** — start **or resume** the **curator**'s daily
  session: the start-of-day bootstrap that writes the state of play, then review
  between Backlog and Todo — the scheduler's companion, opened by the fresh-day
  `schedule` pre-launch beside the analyst. Built from the same parts as
  `schedule` (one shared `_ds_daily_role` body): the advisor tier, Bedrock by
  default whatever `DS_MODEL_ADVISOR_SUBSTRATE` says, `anthropic` by word, a
  reopen keeping the substrate its session recorded; the base repo, no worktree,
  no PR, no issue; display name `curate-<day>`, initial prompt `/curate`; the
  same idempotent create-or-resume and the same in-place cycle loop on its own
  `curate-cycle-<YYYYMMDD>` counter and `curate-cycle-pending` marker, carrying
  `DS_DAILY_KIND=curate`. It is a **free** daily-role verb (class stamped `free`
  through the shared resolver; lane 0, as the base checkout always is). It runs
  the 1Password sign-in gate (`architect-sessions-and-gates.md` → "The 1Password
  sign-in gate") but **no AWS gate** (it reads no cost data) and **no upkeep
  pass** (that is the `schedule` pre-launch's). Its tab carries `ds_role=curate`
  around the loop, cleared on every way out: `iterm-reorder.py` rests it just
  left of the scheduler's tab, which stays outermost, and `session_dispatch.py`
  opens worker tabs left of both. Sourcing the init warns once if a `curate`
  command on `PATH` is shadowed. `fleet` and `issue <n>` leave it alone — it
  names no issue.

- **`analyze [anthropic|bedrock]`** — start **or resume** the day's **analyst**,
  the session the `schedule` pre-launch opens beside the curator's tab to run
  the mechanical morning: the **executor** tier, Bedrock by default, `anthropic`
  by word, a reopen keeping the substrate its session recorded; the base repo,
  no worktree, no PR, no issue; display name `analyze-<day>`, initial prompt
  `/analyze`, a daily id seeded `analyze` with no cycle loop. Its per-session
  substrate record is written on create, so the pricing tools meter it as any
  other session, and `fleet_cost.py` keys it `analyze`, in `board`. A **free**
  daily-role verb, whose reopen refuses while a live client holds it, as
  `schedule`'s does. It runs the 1Password sign-in gate but no AWS gate and no
  upkeep pass (the pre-launch ran both). Its tab carries `ds_role=analyze`:
  `iterm-reorder.py` rests it left of the curator's, and `session_dispatch.py`
  opens worker tabs left of it. What the session does is the `analyze` skill's:
  the day's lever fold in this visible tab (its stamp,
  `.claude/.fold-last-run.json`, written by `upkeep.py fold-stamp` and said by
  the scheduler through `upkeep.py fold-today`), the fold's hand-off to the
  already-running curator, the scheduler's dispatch on the curator's
  `state of play written` message, and the morning's one destructive ask — the
  transcript purge, the upkeep report's other destructive items (allowlist
  cruft, permission-refresh candidates) and the judged memories, each applied
  only where the operator ticks it. Two acts sit outside the ask: the unasked
  prune and the daily memory judge, below. The session ends on a stand-down ask,
  put only once the scheduler's tab is open; a yes signals the tab parked
  (`iterm_api.py --signal-parked`), and "Keep it open" leaves it.

  **Done means prune.** An issue marked Done or Canceled releases
  everything attached to it, and the analyst prunes it without
  asking (operator ruling, 2026-10-29): `upkeep.py prune --apply`,
  its first act once the fold is done or skipped, removes the
  checkout under
  `.claude/worktrees/<n>`, its `.git/worktrees` registration
  (`git worktree prune` after the removal) and the local branch.
  Eligibility is the board rule — status type completed or
  canceled, no open PR for the branch — and only a live session's
  lock holds a tree (a stale one is lifted). Two more holds, each
  reported by name and never retried: **a tree is pruned only after
  the digest has read its session** — one whose transcript was
  written at or after the latest digest window's close (the digest
  directory's `history.jsonl`) is held `not yet digested` and goes
  the next morning — and Linear unreachable prunes nothing. The
  analyst reports each removed name with its tip
  (`git branch <name> <tip>` restores a branch). Uncommitted edits
  in a tree still present on a Done issue are lost; Done is the
  operator's own word.

  **The memory store expires daily** (operator direction,
  2026-10-30). It is a per-machine scratch store the fleet cannot
  read, so nothing in it is kept — `feedback` memories included: a
  how-to-work rule that matters is a skill or convention line, not a
  note no review reads. The mechanical `memory_audit.py` stays in the
  upkeep pass as a pre-filter, and the report's `memory` line says
  the `MEMORY.md` line count. Daily, on its own gate
  (`memory_scan_gate.py judge-check`, a time-only marker beside the
  scan's, the same 20-hour floor), the analyst spawns one read-only
  sub-agent that reads every memory against HEAD and returns one of
  two verdicts and a fact per file: **memorialize** (the fact belongs
  in a committed doc, skill or convention; filed as the one `Claude:`
  docs task each run files) or **drop**. The deletes ride the
  destructive ask with "delete all N" the recommended first option;
  a memorialized memory is deleted only once its fact is queued. A
  memorialize task the curator kills loses the fact, by a judgement
  that it did not matter; a failed judge carries no memory section,
  and the store grows one more day.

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
  (see `architect-sessions-and-gates.md` → "Architect sessions: temporary
  worktree, no PR").

  It keys on the **issue, not the date**, which is the one substantive
  difference from `schedule`: a design thread outlives a day, so
  `_ds_topic_sid` omits the date from the seed. Putting the date in
  would silently start a fresh conversation each morning and lose the
  thread — the failure the verb exists to prevent. Each issue gets its
  own resumable session, so parallel threads never share context, and a
  thread first launched as `architect 1572` keeps its id, since its
  topic seed is that same string.

  The session, tab and worktree are all the bare number, like every issue-keyed
  session; a topic is refused with a pointer to file or name the issue first.
  The branch exists because a git worktree always carries one — `eng-<n>`, per
  the naming table under `architect-sessions-and-gates.md` → "Architect
  sessions"; what these sessions never do is **commit to or push** it, which is
  why the pruner gates them by tier rather than by pushed state.

  These verbs share one core, `_ds_session`, which takes
  an already-computed id — `schedule` hands it a daily id,
  an architect a computed one keyed on the issue number. That split is
  deliberate: the operator's stated abstraction is that these launchers
  differ **only in the briefing**.

  `_ds_session` takes the worktree tag as an optional last argument, and
  **the `-w` flag rides the create branch only.** `-w` *creates* a
  worktree, so passing it on resume would ask for a second one every
  time a long-lived thread is reopened. **The existence check is by
  session id, not by slug**: it globs every project directory for
  `<id>.jsonl`, because current Claude Code files a `-w` session under
  the **worktree's** slug while older ones sit under the base repo's.
  A slug-built probe missed the former and re-ran the bootstrap prompt
  on every reopen. A worktree-slug hit resumes from inside the worktree.

  An architect start records its substrate in the marker **and** an
  `advisor` tier beside it (`<n>.tier`), so a Bedrock architect comes
  back on Bedrock and the advisor model through `issue <n>` and `fleet`
  alike. It never overwrites a marker a task session wrote on the same
  number.

## Why `schedule` computes a session id

The idempotency is **forced, not over-engineered**, and the reasoning is
worth recording because the obvious implementation is the one that was
published here and never worked. Verified against `claude --help`:

- There is **no session-listing flag**, in any spelling. The block this
  doc used to carry probed `claude --list-sessions`, and hedged with
  "adjust the existence probe to whichever form your CLI supports" —
  pointing at a dead end, since none does.
- **`-n/--name` sets only a *display* name** (prompt box, `/resume`
  picker, terminal title). Nothing resolves a session *by* it.
- **`-r/--resume` takes a session ID.** A bare string opens an
  interactive picker filtered by that term, so the old block's
  `claude --resume "$name"` was non-deterministic too — both halves
  were wrong, not just the probe.

So the only deterministic handle is an id the helper computes itself: a
**per-day session UUID** seeded from kind + full date, with the on-disk
transcript as the existence check. The seed carries the **full** date so
`schedule-18` in August and `schedule-18` in September cannot collide — the
display name stays day-only by operator choice, and the id is what
disambiguates. The transcript-path slug replaces every `/` and `.` with
`-`, the same rule `.claude/tools/resolve_session.py`'s `slugify`
encodes.

The lesson generalizes past this one block: **a committed code block
that invokes a CLI flag is checkable against that CLI's `--help`**, and
this one would have been caught at filing time rather than at wiring
time.

The split is deliberate and matches the session kinds: **implementation**
sessions (`issue <n>` on a task) run one deterministic spec to completion and
are addressed by their Linear number; the **daily standing** session
(`schedule`) runs in the base repo, recurs daily, and is addressed by the day
they started. `architect` is a third kind and fits neither row — it takes a
worktree and is addressed by its Linear number like the first, and is idempotent
like the second.
