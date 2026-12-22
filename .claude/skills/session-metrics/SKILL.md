---
name: session-metrics
description: The shared closing tail every session runs immediately before its close question or final state write — post-merge, `schedule`'s close-out, and the architect and chore handoffs. Prints the `session_metrics.py --brief` block verbatim between the close summary and the session's own `Session account` block, which it writes (three to six lines on what was waste and what it kept having to do). Judges no lever, files nothing, asks nothing; the daily digest lifts the block and `trim-context`, the fold analyst, files across every session.
disable-model-invocation: false
user-invocable: true
---

# `session-metrics`

The tail every closing path shares. **The session makes no judgment
about its own metrics**: the tool prices the session, the session
says in its own words what it kept running into, and the fold
analyst (`trim-context`) judges across the whole day's digest. The
cost block on the issue is the close tool's write, not this skill's.

**The closing message reads, in order:** the close summary (what
landed), the metrics block, then the `Session account`. The summary
restates no cost, turn count or changed-line count: the block carries
them. The launcher prints the same block again once the client exits,
with the final figures, closing turns included.

## Steps

**1. Run the brief and print its block verbatim** — never
restated, rounded or summarized, and never wrapped in a fence of your
own: it is already markdown, a bold header over a `text` fence — under
one line naming the path that resolved the id. One bare call, no
`printenv` first:

```sh
python3 .claude/tools/session_metrics.py --brief
```

The id defaults to `CLAUDE_SESSION_ID`, which every launch verb
exports, and the tool names it on stderr as
`session id: <uuid> (via env)` — that is the line to print. After a
`--continue` or picker resume the variable is empty, so the tool falls
back to the one transcript the cwd's project wrote in the last few
minutes, the running session's own, and names it
`session id: <uuid> (via newest)`.

**A close through `close_session.py` skips this call**: its result
carries the same block as `brief`, and the `post-merge` and
`chore` dry runs print that field instead, then go to step 3, in the
turn of the Done ask; a `null` field takes step 2 first, and a second
`null` prints `session id: unresolved`.

**2. Only on its `no session id` refusal** (the variable is empty and
the fallback found no fresh transcript, or more than one), derive the id by
the first path that answers, never listing the projects directory,
and re-run with `--session-id <uuid>`, naming the path:

1. **`scratchpad`** — the directory name immediately above
   `scratchpad` in your scratchpad path, a bare UUID.

1. **`daily-id`** — computed from the verb: `--daily-id plan`,
   `curate` or `analyze` for a daily role, `--daily-id chore --tag <n>`
   for a chore:

   ```sh
   python3 .claude/tools/resolve_session.py --daily-id plan
   ```

When no path answers, print `session id: unresolved` in its place
and still write the account — never nothing.

It reads the transcripts in its own process, so nothing but the
block enters context. It prices every substrate at Bedrock rates,
unlabelled. The block is a pure table, one figure per row
(`docs/conventions/context-economy.md` → "The session metrics block").

**3. Write the account**, ending the message with:

```text
## Session account

- <the thing>
```

Three to six lines, in the session's own words, on **what was waste
and what it kept having to do** — name the thing, not the fix
("re-read the review-pr step 22 tail three times", not "split
step 22"). These are ideas, not filings: nothing goes to Linear, no
lever is judged or ranked, no question is asked. The heading is
fixed because the digest finds it deterministically, from the
heading through the next one, at most 40 lines. Name a payload
by tool and target, never a raw command or URL, since a label can
carry a credential into the digest.

**A Claude build on the helper tier states its figures** (ruling of
2026-12-17, for the tier review chore): when the session is a Claude
task whose launch tier is the helper tier (the launch's
`<n>.task-tier` marker, the tier its verb pinned), the account's first
line is
`Helper-tier close: wall <Wall time>, cost <Cost>, <Turns> turns`,
each read off the block above, never recomputed. Any other session
writes no such line.

That is the whole skill.

## Where the cost block goes

- **A close through the tool** resolves the same id from the same
  variable, and the block lands after the state write, zero-echo:
  `python3 .claude/tools/close_session.py --state <state>`. Pass
  `--session-id <uuid>` only when step 2 had to derive it.
- **A chore** may stop In Progress, short of the close tool: print
  `session_metrics.py --cost-line`, `Write` the block into the handoff
  note, and append that with `linear_issue.py append`.
- **A scheduler session** has no issue: its last checkpoint carries
  the block under `In-session notes`, and the curator's close-out
  rewrite moves it under `Session-metrics state`.

The block is a headline, `**Cost actual**: $<usd> estimate, <day>`
(`, excluding <model>, no rate` after the figure for each unrated model;
`withheld, no rate for <model>` when no model is rated), then a blank line and
one fact per list row: `at Bedrock rates` (`at Bedrock rates, not billed` on the
subscription) with each priced model's standing in the true-up record, turns and
cache-hit, the cold reloads (priced when every model in them has a rate), and,
for a session with a branch, the lines changed against main
(`docs/conventions/context-economy.md` → "Cost at close"). A cold reload is a
turn after a gap past the one-hour cache TTL that re-wrote at least half its
prefix. Peak prefix is the full report's. An id that resolves to no transcript
skips the block and says so.

## Notes

- **An estimate, tuned daily.** The brief and the launcher's exit
  epilogue price through the same `models.rates` entries, which the
  digest calibrates daily against the previous day's Bedrock bill; a
  flagged entry is the operator's edit to the dev config, never a repo
  task.
- **The full report** — `make session-metrics SESSION=<uuid>`
  (`ARGS=--json`) — is for mining a session by hand and is not part
  of the tail; the tool's docstring documents each line. `/harden`
  reads its candidates from the digest.
