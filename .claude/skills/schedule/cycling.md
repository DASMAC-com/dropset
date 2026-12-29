# `schedule`: the cycle procedure

Read from the entry's "Cycling" stub when the operator types `cycle` or
the hook's `cycle due` line arrives. The same procedure serves `curate`,
with its own senders.

- **The operator types `cycle`** → the hold, then the procedure,
  no ask.

- **The trigger is a hook, not an idle point.** `.claude/hooks/cycle_due.py`
  runs the busy-path check (`daily_cycle.nudge`) after every tool call and
  arriving message, and withholds every ask while due until the hold is
  recorded; its `cycle due` line comes once per crossing, and whatever is
  mid-flight, the hold and the ask come next. `due` fires on whichever limit is
  reached first, the role's `cycle.prefix.*` (250k tokens by default) or
  `cycle.turns.*` (unset by default), and the line names it. Unwired
  (`make hook-wiring`; wiring in `docs/conventions/cycle-due-hook.md`), run
  `daily_cycle.py check` by hand before every ask, filing and dispatch.

- **The hold, then the ask.** Message each live sender the hold line, "Hold
  your messages. I'm not ready. I need to cycle. Keep any hand-over until my
  replacement says ready.", and `daily_cycle.py hold NAME...` (bare when none is
  live). Senders: here the curator and every live worker; for `curate` the
  scheduler, the auditor and any session that handed it a filing today. Then ask
  once: cycle now? — yes recommended. On no, `daily_cycle.py snooze`, then the
  release.

- **The procedure.** Step 6's checkpoint, every buffered decision,
  open proposal and open peer matter (an edge cross-check, a hand-over,
  each with its sender) landed under `In-session notes` and verified;
  then `daily_cycle.py cycle`, which leaves the marker and ends
  the client.

- **The release.** `daily_cycle.py release`, then send each name it
  prints "Ready. Send what you held back, and anything unanswered that my
  list leaves out. Neither: reply "nothing held".", followed by
  "I have: …", naming what you hold from that sender, or `nothing`. After
  a relaunch, read `In-session notes` first and name what they and the
  board hold; after a no, name what this session holds. The hook prompts
  the release on the relaunch's first start while any sender is held.

- **An automatic compaction is a defect.** The hook flags it at the
  compacted start: tell the operator in that turn, then cycle
  (`check` reads the shrunken prefix, so it cannot show the miss).

- **Every bootstrap is warm.** The curator's opening
  bootstrap writes the `Bootstrap stamp: <YYYY-MM-DD>` line with
  the state of play, so a first launch and a cycle relaunch boot
  alike: step 1. A relaunch asks the start trigger alone, and only
  when `In-session notes` carries no `Fleet start:` line for today
  or `ListAgents` shows no worker session (`task`, `chore`,
  `architect`) live (a machine restart; step 5).
