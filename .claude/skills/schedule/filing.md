# `schedule`: the one filing and a directed cancel

Step 4 of [`SKILL.md`](SKILL.md), read when the live day meets a chore,
defect or `[Operator]` item to file. This session files exactly one kind
of issue, created in Backlog with no milestone or edge, its number sent
to the curator; a ruling goes to the curator (step 1 of
`docs/conventions/linear-curator.md` → "Where a ruling or finding
goes"). A write to an issue on the board — a fold, a
re-scope, a retired framing swept, a split — is the curator's. Every
rule binding a filing skill binds it:

- **Dedup first** — search the open Backlog by title with
  `linear_issue.py find <words>` (zero echo). The parked listing
  (`board_batch.py list --include-milestoned`) is the daily meta
  review's, never a one-issue dedup check.

- **Fewest coherent PRs, each sized to a SHORT session**
  (`CLAUDE.md`), the `Claude:` class included (`history.md`).

- **State a scope posture when staging an issue** — **hold**
  (build what is specified), **expand** (under-scoped; here is
  what is missing), or **cut** (over-scoped; here is the smaller
  thing). Default it from context and **say which you took**: an
  unstated posture is hold by inertia, which silently endorses
  whatever the filer wrote. It is one issue at staging time; whether
  to build it is `architect`'s.

- **Count the declared parts against the planned PR size**
  (the task's kind value, `breakdown.pr_target_lines_*`) and stamp
  nothing beyond the filer's `**Estimate**` line: no cost is forecast on
  the issue. The only cost statement is the session's own block at its close
  (`docs/conventions/context-economy.md` → "Cost at close").

- **The Todo / Backlog split** (step 1), **the `Claude:` prefix**,
  **the mandatory `**Fingerprint**:` line** and a `**Grows**:` line
  where it applies, and a `**Servers**:` line on AWS work — as
  `CLAUDE.md` states them. **File no
  relations**: overlap is step 1's prose, an edge a proposal (step 3).

- **The issue token.** File operator-attended agent work (a key file, a local
  deploy) `[Chore/Bedrock]` — helper tier, no PR, In Progress to the operator's
  Done — and prefer it to `[Operator]`: something for the operator to do is a
  chore, which walks the operator through it. `[Operator]` is only the rare item
  the operator does alone with no session's help, and the body says why it is
  one.

## A cancel or Done the operator directs

Step 8 of [`SKILL.md`](SKILL.md): a cancel or Done the operator directs
first-hand in this session's tab is this session's write. Make it one
`board_batch.py fields --updates <file>` call, `--dry-run` first. A
cancel's entry carries `{"state": "Canceled", "reason": "<why>"}`; a
Done's carries `{"state": "Done", "reason": "<what landed>"}`, the
reason naming what the operator ratified as complete.
