# The cycle-due hook

(Also the home of the curator's discussion hook, below.)

The scheduler and the curator cycle when `daily_cycle.py check` reads
`due` (the `schedule` skill's "Cycling"). The skills once ran that
check only at an idle point, and a curator that went batch to batch
all day reached none: the check never ran and the harness compacted
the session instead. A compacted session works from a summary, where a
cycled one warm-boots from the Planning document and the board, and
afterwards `check` reads the shrunken prefix, so it cannot even show
the cycle it missed.

The check therefore lives in a hook, which a session that never idles
cannot skip (`.claude/hooks/cycle_due.py`). Prose would have to name
every busy-path point (before each batch ask, after each filing, at
each dispatch) and would still be skipped by a session that is not
reading its skill at that moment. It is user-local wiring like the
guards in [`guard-hooks.md`](guard-hooks.md) → "A committed guard is
inert until it is wired". The hook:

- After **every tool call** (`PostToolUse`) and **every arriving
  message** (`UserPromptSubmit`), runs `daily_cycle.nudge` — `check`
  without the whole-transcript session price — and on `due` hands the
  model a `cycle due` line as `additionalContext`, once per crossing:
  again one snooze step past it, re-armed by a snooze, and re-armed
  when the prefix falls back under the threshold (a compaction keeps
  the session id). Every filing and dispatch after the crossing comes
  after the line.
- **Before an ask** (`PreToolUse` on `AskUserQuestion`), withholds
  every ask while the session is due and has recorded no hold of its
  own (`daily_cycle.ask_gate`), the same line its reason. Context alone
  is not enough: the line can be spent on an earlier call, and the
  transcript only shows a crossing once the call that crossed has run,
  so a crossing call that *is* the batch ask would land a call late.
  The hold (`hold` bare when no sender is live) opens the gate for the
  cycle ask, and a snooze ends the due.
- On a **compacted start** (`SessionStart`, `source: compact`), hands
  the model the defect line: a cycling verb that compacted says so to
  the operator in that turn, then cycles. `SessionStart` does not say
  which kind of compaction it was, so `PreCompact` records its
  `trigger` for the start to read: a `manual` one is the operator's
  lever and gets no line, an `auto` one is the defect.
- On a **fresh start** (`startup` / `resume`) with senders held by
  another session — the replacement's first boot — hands the model the
  release line. The hold records the holding session's id, so a resume
  of that session itself (a crash before `cycle`, a refused relaunch)
  gets no release but the line to finish the procedure.

It skips a sub-agent's calls (a payload carrying `agent_id`), so a lens never
spends the main session's crossing. It acts only when `$DROPSET_DAILY_KIND` is
`schedule` or `curate`, set by the launchers, so every other session pays one
Python start per call and nothing else; `analyze` has no cycle loop. It fails
open: any error writes nothing. Launched with `DROPSET_CYCLE_HOOK_LOG=1`, it
logs each call's event, `agent_id` presence and whether a line fired to
`.claude/session-substrate/cycle-due-hook.log`.

## The threshold

`due` fires when the prefix reaches the role's threshold in tokens:
`cycle.scheduler_prefix_tokens` or `cycle.curator_prefix_tokens` in the
dev config, read through `dev_config`, each 250,000 by default. A key
that is absent, unreadable or not a positive integer falls back to
250,000, so a daily session never loses its check. A new daily role is a
manifest row and a branch in `prefix_threshold`. The check prints the dollar
cost per turn of replaying the prefix beside it, a figure and not a
trigger. A no to the cycle ask moves the line out by a fifth of the
role's threshold; that step has no key.

## The hold

On `due`, before the cycle ask (and on a typed `cycle`), the session
messages each live sender "Hold your messages. I'm not ready. I need
to cycle. Keep any hand-over and re-send it when my replacement says
ready." and records them with `daily_cycle.py hold NAME...` (session
names only, bare when none is live; a day-keyed list under
`.claude/session-substrate/` with the holding session's id, which
survives the cycle). The replacement runs `daily_cycle.py release` at
its first start and sends each name it prints "Ready: re-send what
you held."; a "No" to the ask does the same at once. A sender on a
hold keeps the hand-over and re-sends it to the replacement, never
drops it. Senders: for the scheduler, the curator and every live
worker; for the curator, the scheduler, the analyst and any session
that handed it a filing today.

## The discussion hook

`.claude/hooks/discussion_pending.py` reads the day's discussion for the
curator (`$DROPSET_DAILY_KIND` reading `curate`; a sub-agent's call skipped;
fail open; any other kind imports nothing):

- **`UserPromptSubmit`** hands the model one line per read discussion holding an
  open thread (`ratify_staged.py discussions --pending` is the same read).
- **`Stop`** holds the stop with that line as its reason, once.
- **Once per change**: each event keeps the thread token it announced in
  `ratify-discussion-hook.json`, so a comment is announced again only when its
  thread changes.
- **A floor of 60 seconds** between Linear reads, a failed one counted.

The reply, resolve and ledger steps are the curator's:
`linear-curator.md` → "The day's discussion".

## Wiring

The script carries a self-test
(`python3 .claude/hooks/cycle_due.py --self-test`); its unit tests sit
in `test_daily_cycle.py`, and `test_hook_wiring.py` holds the paste
block below to the fail-open spelling. Wire it in
`.claude/settings.json`:

<!-- markdownlint-disable MD013 -->

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "AskUserQuestion",
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\" || exit 0 ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\"",
            "timeout": 10
          }
        ]
      }
    ],
    "PostToolUse": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\" || exit 0 ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\"",
            "timeout": 10
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\" || exit 0 ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\"",
            "timeout": 10
          }
        ]
      }
    ],
    "PreCompact": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\" || exit 0 ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\"",
            "timeout": 10
          }
        ]
      }
    ],
    "SessionStart": [
      {
        "matcher": "startup|resume|compact",
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\" || exit 0 ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\"",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

<!-- markdownlint-enable MD013 -->

Until it is wired, `make hook-wiring` names it, and the skill's
fallback is the check by hand before every ask, filing and dispatch.

The discussion hook adds one entry (timeout 20) under each of `UserPromptSubmit`
and `Stop`, the block's fail-open command with `discussion_pending.py` for
`cycle_due.py`; `make hook-wiring` names it until wired. Unwired, the fallback
is `ratify_staged.py discussions` before each return.
