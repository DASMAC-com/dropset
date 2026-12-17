# `schedule` close-out

The close-out branch of [`SKILL.md`](SKILL.md) step 6, its step 7
tail and the closing line. Read this file when the close-out is
offered; the in-session write rules stay in the skill. The
close-out **rewrite** is the curator's: this session
winds the day down, lands its last notes and hands over.

## Gate the close-out; don't wait to be told

When the operator signals wrap-up, or the conversation lulls after
significant decisions, offer via `AskUserQuestion` — "close out
now? (winds the fleet down and hands the curator the Planning
doc)" — recommended first.

**On the yes, wind the fleet down** (`docs/conventions/fleet-winddown.md` → "The
listing" and the sections after it): run `fleet down`, send each open-tab
session but the curator its one-line message verbatim from the listing (its
finish, finish-on-green or pause verdict and a pointer to the doc's stand-down
section, which it reads itself; never paste the rule), and count the stand-down
replies (re-running the listing on each) until every **paused** session has
stood down, closed or gone unreachable. A row the listing marks `TERMINAL` is
not counted and not waited on: it carries its merge and its own Done ask
through alone (`fleet-winddown.md` → "The terminal session"), so none is named
to the operator. A chore listed `awaiting Done` is sent no message and counted
accounted for, waiting only on the operator; the close goes on without it,
naming each in the last checkpoint. The curator is never stood down here: it is
the last session of the day.

**Then dismiss every PR's notifications** (below); then, with the roll-call
complete, wipe the cargo lanes unasked
(`python3 .claude/tools/cargo_lanes.py --apply`, a cache clean whose build probe
holds any busy lane); then run step 7's tail, and land the **last checkpoint**
under `In-session notes` (step 6's `append-under`, which needs no read of the
document: one close-out read an 8.8k dump twice): the day report's figures — PRs
merged today as `N merged, M queued at close`, spend since the previous
close-out from the tail's cost block, and the wipe's one-line summary plus each
held entry named from the tool's per-entry rows — each terminal session still
open (issue, PR, `queued` or `on checks`), every proposal still unanswered, and
every decision not yet in a checkpoint. The curator writes the close-out from
these notes and the board, so what is not here is lost.

**Then hand over.** With every paused session stood down (a terminal one is not
waited on), one `SendMessage` to `curate-<day>`: "closed out, notes written".
The brief is the notes section, not the message, so it survives either session
dying. No curator live: report `curator: not live` — the notes stand and the
next bootstrap consolidates them.

**A `cycle` skips the gate, the wind-down and the hand-over** —
the day goes on under the relaunched session — and lands only the
checkpoint (`SKILL.md` → "Cycling").

## The stop-dispatching word

On `stop dispatching` the scheduler launches nothing more and prints the
read-only `fleet down` listing once, so the operator sees which sessions would
finish and which would pause. It then asks once via `AskUserQuestion`: "keep
dispatching Claude tasks?" On a yes, only unblocked `Claude:` tasks launch from
then to the close-out, oldest first as ever; architect sessions and every other
row do not. On a no, or no answer, nothing launches.
`stop dispatching except Claude` is that yes without the ask.

## Dismiss every PR's notifications

One bare call, the shutdown sweep, so the day leaves no PR thread
showing, an open PR's included:

```sh
python3 .claude/tools/pr_notifications.py dismiss --all --apply
```

It selects every PR thread, whatever the PR's or its issue's
state, ignores a merged PR's thread before marking it done, and
marks any other done with its subscription kept. It prints
counts, not threads; say its `summary` line in the close-out
report. A failure is that line, never a blocker.

## Step 7: `/session-metrics`

Run `/session-metrics`, the shared tail, before the last
checkpoint. Its id comes from
`resolve_session.py --daily-id plan` (`--date YYYYMMDD`,
`--cycle N` for an earlier one; [`history.md`](history.md)), and
the checkpoint carries its `session_metrics.py --cost-line` output,
the cost block (a headline over a list), which the curator's rewrite moves under
`Session-metrics state`.

## The last line: today's progress

After the hand-over message to the curator, the session's last
output before its end is one bare call, its line said verbatim:

```sh
python3 .claude/tools/day_totals.py
```

It prints `Today's progress:` with three counts since local
midnight: PRs merged (squash subjects on `origin/main`), specs
drafted (architect-token issues moved to In Review or Done) and
chores completed (chore-token issues moved to Done), each followed
by its `Claude:` share, `(7 Claude)`. The day report already lists
the merged PRs; this is the spoken summary, not a second report. A
count it cannot take prints `?` with its reason on stderr, a share
whose title read failed `(Claude n/a)`; say the line anyway. A
`cycle` skips it: the day goes on.

## The end: `--end`, unasked

**Once the wind-down is complete** (every paused session has stood down; a
terminal one is never waited on), the session's last tool call ends it, unasked,
after the hand-over message and the `day_totals.py` line; the close-out yes
covers it:

```sh
python3 .claude/tools/close_session.py --end
```

No issue and no state: the cost line is only printed. The tab
stays, green and first, and the operator closes it; the
outcome is on the tab and in the close log
(`docs/conventions/fleet-winddown.md` → "The day's end order").
**A paused session that went unreachable or has not stood down** keeps it
open: print which, then ask "end this session?" via
`AskUserQuestion` instead. A `cycle` ends nothing.
