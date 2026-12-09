# `schedule`: the one filing

Step 4 of [`SKILL.md`](SKILL.md), read when the live day meets a chore,
defect or `[Operator]` item to file. This session files exactly one kind
of issue, created in Backlog with no milestone or edge, its number sent
to the curator; a ruling goes to the curator (step 1 of "Where a ruling
or finding goes"). A write to an issue on the board — a fold, a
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

- **Count the declared parts against the scope band** and stamp
  nothing: no cost or size is forecast on the issue. The only cost
  statement is the session's own block at its close
  (`docs/conventions/context-economy.md` → "Cost at close").

- **The Todo / Backlog split** (step 1), **the `Claude:` prefix**,
  **the mandatory `**Fingerprint**:` line** and a `**Grows**:` line
  where it applies — as `CLAUDE.md` states them. **File no
  relations**: overlap is step 1's prose, an edge a proposal (step 3).
