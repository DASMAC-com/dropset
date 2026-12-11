<!-- cspell:word venv -->

<!-- cspell:word repoint -->

# iTerm2 tab-color integration

A set of shell scripts under `.claude/scripts/` drive the color of the
iTerm2 tab (and, optionally, the window background) from Claude Code
hooks, so a glance at the tab strip tells you which session needs you.

## What the tab signals

- **Green** — Claude wants a reply: it is done (a `Stop`), or it is
  asking you a question (the `AskUserQuestion` tool). Go respond. A
  daily tab's message turn it handled alone stays as it was ("Quiet
  message turns").
- **Yellow** — Claude needs an approval to keep going: a harness
  permission prompt, or it is about to edit a file. Go approve.
- **No tint** — working, or you acknowledged it with the attend
  shortcut.
- **Green at the left edge** — a parked or ended session (a park, a
  finished session's end, or a paused chore's stateless `--end`, every
  one through `close_session.py`): it waits on exactly one operator
  action, its close (`fleet-winddown.md` → "The stand-down act"). The
  mark holds only because the client then ends; one left running repaints
  it. The mark outlives
  the client the close tool ends: the SessionEnd hook re-asserts it rather than
  clearing it, and the attend shortcut drops the parked status, so it
  stays cleared.

`AskUserQuestion` (a tool, so green) and a permission prompt (a
harness-native dialog, so yellow) are *different mechanisms*, which is
why they get different colors — see "How the color is chosen" below.

iTerm mutes the color of a non-selected tab and there is no setting to
stop it, so the tints are picked bright enough to stay legible when the
tab isn't focused.

## The scripts

All live in `.claude/scripts/` and are dependency-free bash:

- `iterm-colors.sh` — shared palette and the SetColors emit helpers,
  sourced by the rest. The five states and the `PAINT_WINDOW_BG` toggle
  (off by default: only the tab is tinted) live here; edit this file to
  recolor everything. Two things propagate differently:
  `iterm-monitor.sh` re-reads the palette on each state change, so a
  running session picks up an edit immediately, while
  `iterm-reorder.py` reads it **once at startup** and needs restarting:
  it classifies any unrecognized hex as "neutral", so a recolor it has
  not re-read silently breaks FIFO attention ordering. When it cannot
  find the file it falls back to built-in hexes and says so on stderr.
- `iterm-paint.sh` — the hook painter. Every hook calls this one script;
  it reads the hook event on stdin and picks the color itself (see
  below).
- `iterm-monitor.sh` — a per-TTY daemon that applies the state color and
  continuously suppresses iTerm's own attention/badge requests. It
  re-reads the palette on each state change, so edits to
  `iterm-colors.sh` apply to a running session without a restart.
- `iterm-start.sh` / `iterm-stop.sh` — SessionStart / SessionEnd:
  start/stop the monitor and set the initial / cleared state. On a tty
  with a parked sentinel the stop hook instead writes and emits the
  green mark again, so a parked tab stays green after its client exits;
  the start hook removes the sentinel with the others it reseeds (not on
  `compact`). (The painter also restarts a missing monitor on any hook;
  see "Deploying to `~/.claude`".)
- `iterm-attend.sh` — the "attend" toggle (bound to a keyboard
  shortcut): flips the tab between the green mark and neutral, like
  mark-as-unread. Two optional flags let a caller mark a tab it does
  **not** live in: `--tty <path>` targets another session, and `--mark`
  sets green outright instead of toggling. The fleet-resume launcher
  uses both — a coprocess bound to a key can only reach its own session,
  and a launcher wants green rather than "the other one". A third,
  `--parked`, valid only with `--mark`, also writes the parked sentinel;
  only `iterm_api.signal_parked` passes it. Any run without it removes
  the sentinel, so the shortcut on a parked tab drops its parked status
  and it stays cleared.
- `iterm-restart-monitors.sh` / `iterm-reset-windows.sh` — recovery
  sweeps (see "Recovery" below).
- `iterm-reorder.py` — the FIFO tab-reorderer (see "FIFO attention
  ordering" below). Python, not bash, because reordering is only possible
  through iTerm2's Python API.

Per-TTY state and pid files live under `/tmp/iterm-color-<tty>` and
`/tmp/iterm-monitor-<tty>.pid`; the shell-registered session→tty map
lives under `/tmp/iterm-session-tty-<uuid>`. Those prefixes are defined
once in `iterm-colors.sh`. Beside each state file sit its per-tty
sentinels: `.askq` (a selector's sticky green), `.permwait` and
`.permpending` (the permission yellow's heal and debounce), `.trigger`,
`.turn` and `.need` (a daily tab's turn trigger, open turn and
needs-the-operator flag, see "Quiet message turns"), and `.parked` (a
park's mark, holding the parked tab's iTerm session UUID, empty when
`ITERM_SESSION_ID` was unset).
Closing a parked tab runs
nothing, so its state file and `.parked` stay in `/tmp` while macOS
hands the freed tty to the next tab; the reorderer deletes both when
the sentinel names a different session than the tab now on that tty,
and reads the tab as neutral (an empty sentinel is skipped).
`iterm-reset-windows.sh` removes every one of them.

## How the color is chosen

The painter is the single decision point, and this is deliberate.
**Matching `PreToolUse` hooks run in parallel with no ordering
guarantee**, so two hooks painting different colors for one event (neutral
on `*`, green on `AskUserQuestion`) race, and the tab color is
non-deterministic. Collapsing every event to *one*
hook that calls `iterm-paint.sh`, which then derives the color from the
event on stdin, makes the color a deterministic function of the event:

- `PreToolUse` with `tool_name` `AskUserQuestion` → green; anything else
  → neutral (edit tools included, see "The yellow trigger" below).
- `PermissionRequest` → yellow, except for `AskUserQuestion`, which
  leaves its green standing.
- `Notification` with `notification_type` `permission_prompt` → yellow;
  any other notification leaves the tab unchanged.
- `Stop` → green, **unless** the payload's `background_tasks` or
  `session_crons` is non-empty → slate (see "Self-waiting is quiet"
  below), or a daily tab's message turn → as the message found it (see
  "Quiet message turns"). `PostToolUse` / `UserPromptSubmit` → neutral.

Every yellow above is **debounced**, not painted on the spot. A stray
yellow is a trigger problem, never a window one: the fix is to what
fires it, since a dispatch never steals focus ("Neither caller moves the
operator's view" under the session helpers). A parked tab's green is
not stray: it waits on one operator action, its close.

`AskUserQuestion` **does** fire a companion `Notification`
(`permission_prompt`) — from the harness's side the selector is a block
on user input, which looks like a permission — so the raw event mapping
above would paint the tab yellow right after the tool's green, by
last-write. The `permission_prompt` payload carries nothing that tells
that companion apart from a genuine tool-permission prompt, so the
painter makes the `AskUserQuestion` green **sticky**: painting it drops a
per-tty sentinel (`/tmp/iterm-color-<tty>.askq`), and **every**
`permission_prompt` `Notification` is suppressed while that sentinel is
present. The harness **re-fires** that notification periodically while
the selector waits, so the suppression must last until the selector is
answered (its `PostToolUse`) or any other paint clears the sentinel —
there is deliberately **no time window** (a re-fired notification would
repaint yellow mid-wait). The sentinel is cleared on any
other paint, and a stale one from a crashed session is dropped at session
start, so a genuine permission prompt that follows unrelated work still
turns the tab yellow.

**A permission yellow also self-heals, because nothing on the denial path
repaints.** The painter's only neutral-painting events are `PostToolUse`,
`UserPromptSubmit` and a non-permission `PreToolUse` — and a tool that a
`PreToolUse` guard blocks *after* the operator has already approved it
runs none of them. The wedge is exactly that: approve, a guard
denies, the tool errors red, and the tab stays yellow over a session that
wants nothing; a dialog the operator denies is the same case. So the
`PermissionRequest` that arms a yellow sets a per-tty `.permwait`
sentinel, every `permission_prompt` refreshes it, and the monitor clears
the tint once that sentinel goes stale.

The heal keys on the same re-fire behavior the sticky-green guard relies
on: the harness re-fires `permission_prompt` while a prompt waits, so a
prompt that still wants an answer keeps refreshing the sentinel and never
goes stale, while a resolved one — approved *or* denied — stops being
re-fired and heals. The threshold
(`ITERM_PERM_WAIT_STALE_SECONDS`, default 120s) is deliberately generous
because the two errors are not symmetric: healing too eagerly drops the
yellow on a prompt that really is waiting, and a missed prompt stalls the
session, which is worse than the lingering tint being fixed. A direct
yellow (`iterm-paint.sh <hex>`, no hook event) carries no sentinel and is
never healed — its lifetime is not governed by permission re-fires.

**The heal is tested, and the threshold is pinned rather than
justified.** `heal_stale_permission` lives in `iterm-colors.sh` rather
than in the monitor so it can be sourced — the monitor ends in an
infinite poll loop, so sourcing *that* to reach the function would hang
— and `.claude/scripts/test_iterm_heal.py` drives the real shell in a
subprocess, covering the heal, the `-ge` boundary, and each of the four
cases that must **not** heal. The predicate deliberately stays shell:
the monitor calls it every ~3s per tab and that file avoids process
spawns at poll cadence on purpose, so having it call a Python helper
would undo a decision made for a measured reason. Python driving shell
also means the coverage lands in `make tools-tests`, which already
discovers `test_*.py` there, instead of needing a shell test runner the
repo does not have.

`ITERM_PERM_WAIT_STALE_SECONDS`'s default is the one behavioral constant here
with **no measurement behind it**: its correctness rests on the harness
re-firing `permission_prompt` more often than the threshold, an interval nobody
has measured. The test pins the value and its override rather than asserting the
value is right; the failure direction is the argument for it.

**The yellow trigger is a dialog actually shown, never a guess.** The
rule: the tab turns yellow only while a permission request is waiting on
the operator, never for one the auto-mode classifier or an allow rule
decides, however many arrive. What the harness sends, measured with a hook
tap:

- An auto-approved call fires **neither** `PermissionRequest` nor
  `permission_prompt` — only its `PreToolUse` and `PostToolUse`, however
  long it runs.
- A dialog that reaches the operator fires `PermissionRequest` about
  0.1s after `PreToolUse`, then `permission_prompt` **6.0s later**, every
  time (tool prompts and `AskUserQuestion` selectors alike).

So `PermissionRequest` is the trigger, and an edit tool's `PreToolUse`
arms nothing: most edits are auto-approved, and many take 7–18s from
`PreToolUse` to `PostToolUse`, so arming on the guess that one might
prompt surfaces a yellow nobody was asked for, which no debounce window
can fix.

**The painter must be wired to `PermissionRequest`** (see "Wiring the
hooks" below, in the path form your settings file takes). Without it a
dialog still turns yellow through its `permission_prompt`, six seconds
later than intended.

**A yellow waits a few seconds before it shows.** The painter only
**arms** a yellow (a per-tty `.permpending` sentinel), and the monitor
**promotes** it to the state file once it has outlived the debounce;
any other paint cancels the arm. The reorderer reads the state file,
which is untouched until promotion, so a dialog answered at once — the
operator already in that tab — never moves it. A re-fire neither
restarts the timer nor re-arms a yellow already showing. The arm keeps
its timestamp when the `permission_prompt` adds its message; when that
message lands on a yellow already promoted (the usual case, five seconds
being shorter than six), it is delivered then, once, under a
`.permnotified` marker any other paint clears.

**Tuning the debounce.** Set `DS_ITERM_PERM_DEBOUNCE_SECONDS` in the
runtime config (default 5; a manifest row like every other value). The
session launcher (`_ds_claude`) hands it to the hooks as
`ITERM_PERM_DEBOUNCE_SECONDS`, the name `iterm-colors.sh` reads, and
`runtime_config_check.py --static` holds the script's own fallback to
the row's default through the row's `maps_to`. The value travels in
each session's environment, and the per-tty monitor reads it **once at
start** from the hook that spawned it. So a change reaches only sessions
launched after it, from a shell that has re-read the profile (a new
tab), and only once their tab's monitor is replaced:
`python3 .claude/tools/iterm_deploy.py --restart` stops every monitor,
and each starts again on its session's next hook with that session's
value.
A session launched before the change keeps the old value until it is
relaunched. Too short and a dialog answered at once flickers; too long
and a waiting one surfaces late.

## Self-waiting is quiet

A session that ends its turn on a CI watch, a sub-agent fan-out or its own
scheduled wake-up will resume by itself, and green — "reply wanted" — told
the operator otherwise. The `Stop` payload lists exactly this
(`background_tasks`, `session_crons`), so a `Stop` with either non-empty
paints the **slate** `STATE_WAITING`, which the reorderer sorts with the
neutral tabs. A harness that sends neither field reads as not waiting, which
paints green: silencing a session that needed a reply would be the worse
error. The gap is a session that has anything long-lived in either list —
a recurring `/loop` cron, a dev server left running in the background —
**and** ends on a plain-text question: every such `Stop` reads slate, and
its `idle_prompt` is dropped, until the job resumes the session. The house
rule that a decision goes through `AskUserQuestion`, which paints its own
green, keeps that gap narrow.

**The OS notification follows the same split, once the harness hands it
over.** A hook cannot suppress Claude Code's own notification, so the only
way to stop a self-waiting session notifying is to switch the harness's
channel off and send it from here, where the two classes can be told apart.
That switch is user-local and one-time: set notifications to disabled in
`/config`, which is the `preferredNotifChannel` value
`notifications_disabled`.

`painter_owns_notifications` looks for that value in `~/.claude.json`, so
through `/config` alone the two never both fire: until it is set the harness
notifies and the painter sends nothing. Where `/config` stores it is
**unverified** — if the setting is written elsewhere the detection reads "not
owned" (the safe direction: no double notification, the harness keeps
notifying). Exporting `ITERM_PAINTER_NOTIFY=1` hands it over by hand, and does
so unconditionally, so set it only once the harness channel really is off or
both will fire (`0` forces it back). Once it is set, the painter sends an iTerm
OSC 9 notification for the needs-operator class only: a permission prompt when
its debounce promotes it, an `AskUserQuestion` selector once (not on every
re-fire), an elicitation or `agent_needs_input`, and `idle_prompt` **unless the
tab is slate**. Covered by `.claude/scripts/test_iterm_attention.py`, which
drives the real painter through an `ITERM_TTY_PATH` override of the tty walk.

## Quiet message turns

A scheduler, curator or analyst tab (`$DS_DAILY_KIND`) whose turn a
cross-session message started ends as the message found the tab, not green,
unless the session **needs the operator**, so a message it handled alone never
moves the tab left: neutral, or the green of an unread reply or attend mark
already showing. Its `idle_prompt` notification is dropped too.
A turn the operator, the launch or the session's own task notification started
ends as before; the last because an operator's own request is often answered
on one. The painter records the trigger per tab (`.trigger`) when the prompt
arrives and reads it at the `Stop`; the operator's next prompt, or an answered
selector, clears it and the flag (`.need`). A message joining a turn already
open (`.turn`, dropped at the `Stop`) keeps that turn's trigger, so an
operator's turn a message lands in still ends green; a turn that ended with no
`Stop` (an interrupt) leaves the next one erring green, never quiet.

**Needs the operator** is one of three:

- an ask: a question dialog, which counts by itself;
- a refusal: the session declined what a message asked, or a guard stopped it
  and it cannot go on;
- a finding that changes the session's plan: a hold, a failed sign-in, a
  dequeue, a spend flag.

For a refusal or a finding, raise the flag with one call,
`python3 .claude/tools/iterm_api.py need`, which keeps the tab green until the
operator next types. A daily session asks through the dialog, never in plain
text at the end of a message turn. On the operator's next typed turn it leads
with one line counting the messages it handled since the last look, the
backstop for a flag it should have raised and did not. An unwired painter
changes nothing.

## FIFO attention ordering

Beyond coloring, `iterm-reorder.py` keeps each window's tabs sorted into
attention groups so you can park at position 1 and sweep right:

```txt
[ yellow: any kind ] [ green board ] [ closed ] [ promoted ]
[ green chores ] [ green executors ] [ green designs ]
[ the rest ] [ analyze ] [ plan ] [ curate ]
```

- **Yellow**: any tab at a permission prompt, whatever its kind. Every
  yellow tab sits left of every green tab, a green board tab and a
  closed tab included. Inside yellow the kinds run board, chores,
  executors, designs.
- **Green board**: a curator or scheduler tab wanting a reply.
- **Closed**: a tab whose tty carries a live parked sentinel
  (`/tmp/iterm-color-<tty>.parked`, written by the session close),
  whatever its kind or role. The reorderer only reads the sentinel; the
  close's one-shot move to the left edge stays the fallback where the
  reorderer is not running.
- **Promoted**: a green chore, executor or design tab that has waited
  past its cap (below), oldest first.
- **Green chores** (chore tabs and a waiting analyst), **executors**
  (task tabs, and any waiting tab of unknown kind: a tab opened before
  the marker, a plain client, the upkeep tab), **designs** (architect
  tabs).
- **The rest**, then the resting daily roles. The last row's bracketed
  names are `user.ds_role` **values, not verbs**: `plan` is the
  scheduler's role, set by `schedule` (`session-verbs.md` →
  "`schedule [anthropic|bedrock]`").

**Seniority** is FIFO: a tab takes its number when it starts waiting and
keeps it until it stops, across a yellow-to-green change, so a new
waiting tab goes to the back of its group. A closed tab is numbered by
when it closed. Clear position 1 and the next slides in.

**The curator tab is always locatable, by position alone** (no color of its
own). Resting, it sorts last, so `Cmd-9`, which selects the last tab even with
fewer than nine, always lands on it; the resting scheduler and analyst tabs sit
just left of it. A waiting curator or scheduler tab still heads the green tabs.
The reorderer reads the iTerm user variable `user.ds_role`, never the title:
`plan`, `curate` or `analyze` from the daily-role launchers, and `task`, `chore`
or `architect` from `issue <n>`, each set around the session and cleared on
exit. A split tab takes its panes' outermost daily role, else their leftmost
worker kind. `session_dispatch.py` places a new tab by the same roles: a curator
tab rightmost, another daily role just left of the rightmost curator tab, a
worker left of the daily-role run; it reads a worker kind as no daily role. Set
`DROPSET_DAILY_TABS_RIGHTMOST=0` in the runtime config to skip the daily roles'
marker (the worker kind is independent of it); the daily-role tabs then sort
like any other, a waiting one as an executor. The old name,
`DS_PLAN_TAB_RIGHTMOST`, is not read: left in the config, it is ignored and the
switch reads as on.

**Promotion** is set by `DROPSET_TAB_PROMOTE_MINUTES`, which the `issue`
and `analyze` launchers pass to the tab as `user.ds_promote_min` (iTerm
starts the reorderer with no shell environment), so a change reaches a
tab at its next launch or reopen. Unset, `0` or not a number means none.
A tab's waited time accrues **only while the operator is present**,
within two minutes of the last answer in any tab, which is the painter's
`/tmp/iterm-operator-prompt` stamp (an operator prompt or an answered
selector), a tab leaving yellow, or a closed tab closed. A tab leaving
green is **not** one: `UserPromptSubmit` fires for a wake-up too, so the
painter skips a launch's boot prompt and a prompt opening
`<task-notification` or `<cross-session-message`. A cron, loop or wake-up
fire arrives unwrapped and is recognized by its transcript row
(`turnOrigin` `scheduled`, or `isMeta`), not by its prompt text. Waited
time survives a yellow-to-green change, so prompt time counts; a restart
resets it.

Failure paths, none breaking the order: a tab with no kind, an
`issue resume` session included, sorts as an executor; a stale sentinel
on a reused tty is deleted by the reorderer, while an empty one reads as
closed until the next session start on that tty; an empty or torn read
holds the color last shown, never reading as an answer; a reorderer
older than the launcher keeps the old order, and the reverse reads every
worker as an executor.

The reorderer never steals focus: every reorder goes through
`async_set_tabs`, which preserves the selected tab, and no code path
selects a tab. A tab you're working in slides to its queue position but
stays focused until *you* navigate away (e.g. `Cmd-1` to jump to the
longest-waiting item).

Reordering a tab is **only possible through iTerm2's Python API**
(`window.async_set_tabs`) — no escape sequence moves a tab — so this half
of the integration is a Python daemon, separate from the per-TTY color
hooks. It reads the same `/tmp/iterm-color-<tty>` state the hooks write,
maps each tab to it via the session's `tty` variable, and tracks
seniority and waited time itself. The pure ordering (`Queue`) is
unit-tested in `.claude/scripts/test_iterm_reorder.py`; the live
reordering can only be exercised against a running iTerm2. A running
reorderer keeps its old code until restarted.

To run it: enable the API (Prefs → General → Magic → **Enable Python
API**), then run `iterm-reorder.py` as a long-lived script — either drop
it in `~/Library/Application Support/iTerm2/Scripts/AutoLaunch/` (iTerm2
provisions its `iterm2`-package venv and launches it at startup) or run
it by hand in a venv that has the `iterm2` package. It is additive: the
color hooks keep working whether or not the reorderer is running.

## Wiring the hooks

Add to the **project** file, `.claude/settings.json`. Every event routes
to the one painter, except SessionStart / SessionEnd which manage the
monitor:

<!-- markdownlint-disable MD013 -->

```json
{
  "hooks": {
    "SessionStart": [
      { "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-start.sh\"" } ] }
    ],
    "PreToolUse": [
      { "matcher": "*", "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-paint.sh\"" } ] }
    ],
    "PostToolUse": [
      { "matcher": "*", "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-paint.sh\"" } ] }
    ],
    "UserPromptSubmit": [
      { "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-paint.sh\"" } ] }
    ],
    "Notification": [
      { "matcher": "*", "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-paint.sh\"" } ] }
    ],
    "PermissionRequest": [
      { "matcher": "*", "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-paint.sh\"" } ] }
    ],
    "Stop": [
      { "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-paint.sh\"" } ] }
    ],
    "SessionEnd": [
      { "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-stop.sh\"" } ] }
    ]
  }
}
```

<!-- markdownlint-enable MD013 -->

**The file and the path form have to agree.** `$CLAUDE_PROJECT_DIR`
paths resolve to the active checkout, so in the user file every tool
call in every *other* repo would run a hook pointing at a path that
does not exist there. So: the project file
takes `$CLAUDE_PROJECT_DIR` (above), and the user file takes absolute
`~/.claude/scripts/…` paths after a global deploy (see "Deploying to
`~/.claude`" below). Pick one target per block; don't mix.

Hook changes only take effect in a **new session** — edit the file, then
start a fresh Claude Code session to pick them up.

## iTerm2 manual setup (can't be committed)

Some of this lives only in iTerm2's own preferences:

- **The attend shortcut.** Prefs → Keys → Key Bindings → add a binding whose
  action is **Run Coprocess…**, pointing at the **absolute path** of
  `iterm-attend.sh` in your deployed scripts dir (e.g.
  `~/.claude/scripts/iterm-attend.sh`). (A coprocess inherits
  `$ITERM_SESSION_ID`, which is why the attend script can resolve its tty from
  the registration in `session-secrets.md` → "Session→tty registration".) **This
  binding is a stored absolute path, so renaming or moving the script silently
  breaks it** — a coprocess aimed at a missing file throws an error on the
  keypress. If you migrated from an earlier script family (see "Deploying to
  `~/.claude`" below), **repoint this binding** to the new `iterm-attend.sh`; it
  is not updated by copying the new scripts in.
- **Drop the job-name title suffix.** Profiles → General → Title →
  uncheck **Job Name**, so the tab title stops showing the `(python)`
  suffix of the running process.
- **iTerm2 only.** The integration uses iTerm2's proprietary `SetColors`
  and `RequestAttention` escape sequences; they silently no-op in other
  terminals, so the coloring simply does nothing elsewhere (it doesn't
  break anything).
- **Bright tints are intentional.** iTerm mutes the color of an inactive
  tab and offers no setting to disable that, so the palette is picked
  bright enough to read while muted.

## Deploying to `~/.claude` (and migrating the script family)

The wiring above uses `$CLAUDE_PROJECT_DIR`, which resolves to the active
checkout — convenient, but it only colors sessions *inside a checkout
that has these scripts*. To get the coloring in **every** Claude Code
session regardless of directory, deploy the integration **globally**:
wire the hooks in `~/.claude/settings.json` using **absolute**
`~/.claude/scripts/…` paths instead of `$CLAUDE_PROJECT_DIR`, and make
those paths **symlinks into the base checkout**, never copies:

```sh
python3 .claude/tools/iterm_deploy.py          # report; exit 1 if not linked
python3 .claude/tools/iterm_deploy.py --apply  # link, then restart monitors
```

**The deploy is a pointer, the same shape as `init.zsh`.** The local config
holds only a link and the code is whatever the base checkout's `main` has, so a
fast-forward (which the upkeep pass does) *is* the deploy. A copy drifts: it
keeps running behind `main`, so a merged fix never reaches it. `--apply` moves
each copy into a timestamped `.pre-symlink-<stamp>/` backup beside it rather
than deleting it. It links `iterm-reorder.py` into iTerm2's `AutoLaunch/` folder
too, where that folder exists (the reorderer needs iTerm2's **Python Runtime** —
Scripts → Manage → Install Python Runtime — and the API enabled; it finds the
palette through the link, since it resolves its own path). The reorderer runs
**through the link** whether started from Scripts → AutoLaunch or auto-launched
by iTerm2 at startup; either way it starts from the AutoLaunch path, which
resolves into the checkout. So no launcher stub is needed, and a restart brings
it back unattended. Never fall back to a copy — that is the drift
`make hook-wiring` reports. Where the deploy directory is itself a link into the
checkout, every target reads `is-source` and is left untouched, since it already
runs the committed code.

Two long-lived processes keep running the code they started with, which
is why a link alone is not the whole deploy. `--apply` stops the per-tty
**monitors**. That is safe because the painter restarts a missing monitor on
its session's next hook (`ensure_monitor`), and it has to, since only a
monitor promotes a debounced yellow. It also stops the **reorderer**, which
iTerm does not relaunch, so start it again from Scripts → AutoLaunch. A
later fast-forward that changes either one needs the same restart, which
`iterm_deploy.py --restart` does without relinking anything; the hooks
themselves re-read the scripts on every event. `iterm-start.sh` skips its
reseed on a `compact` SessionStart, which is the same session carrying on.

Migrating from an **older, differently-named** script family (a rename,
e.g. an `iterm-bg-*` set) has four gotchas, none of which a plain
file-copy handles:

1. **Remove the old scripts** — a leftover family just confuses.
1. **Rewire `settings.json`** to the current single-painter shape (one
   `PreToolUse` `matcher: "*"` → `iterm-paint.sh`), not the old
   multi-matcher wiring — the painter derives the color from the event,
   so parallel matchers are a race (see "How the color is chosen").
1. **Hook changes load only in a new session** — the running session
   keeps the old wiring until you start a fresh one.
1. **Repoint the attend key binding.** The Cmd-Shift-A "Run Coprocess"
   binding stores an **absolute script path** in iTerm2's prefs; a
   rename leaves it aimed at the deleted script, so the keypress throws
   a coprocess error until you repoint it (see "The attend shortcut"
   above). Copying the new scripts does **not** fix it.

## Recovery

The monitor is long-lived but re-reads `iterm-colors.sh` on each state
change, so drift is rare. When it still
happens:

- `iterm-restart-monitors.sh` — stop every running monitor and drop its
  pid file. Each session's next hook starts a fresh one and repaints.
- `iterm-reset-windows.sh` — clear our coloring back to the profile
  default on every TTY with a leftover state file (e.g. a session that
  exited without its SessionEnd hook firing).

## Why bash, not Python

Skill *helpers* are Python under `.claude/tools/` (see
[skill-tooling](skill-tooling.md) → "Every tool or hook invoked by a
skill is written in Python"). These scripts are **not** skill
helpers — they are user shell-integration glue that runs from shell
hooks and an iTerm coprocess, where bash is the natural fit. So bash is
the deliberate call here, kept consistent by `shfmt` (format) and
`shellcheck` (lint), both wired into `cfg/pre-commit-lint.yml` scoped to
`.claude/scripts/`.

The one exception is `iterm-reorder.py`: tab reordering is only exposed
through iTerm2's **Python** API, so that file has to be Python. It is
linted by `ruff` like the rest of the repo's Python, and its ordering
logic is unit-tested under `make tools-tests` (the `.claude/scripts/`
discovery root).
