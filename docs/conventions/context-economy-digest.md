# Context economy: the daily digest's sections

The section-by-section reference for the daily digest that
[`context-economy.md`](context-economy.md) → "The daily digest: the
telemetry check-in" introduces: what each part of
`digest-<YYYY-MM-DD>.md` holds, and how the digests are used.

## The digest's sections

- **It opens with rate calibration**: the last settled day's reconcile
  drift, then each configured rate priced against that day's
  `fleet_cost.py rates` read. A rate past tolerance is flagged; the true-up
  record's lines follow.
- **The window's figures follow, each next to its rolling median**:
  dollars per substrate and per model, the sub-agent share, and the cost
  of re-warming caches across days. A figure over twice its median is
  flagged.
- **A `## Wait` section follows the CI section.** It ranks the day's
  waiting in hours from every session's wait ledger: the pool lock by
  step (the make target or cargo verb), CI checks and the merge queue,
  the verify race, the operator, and idle. Beside that it shows the
  fleet log's build-queue profile by hour and the launch records'
  figures. Then come the ranked causes for the auditor, each with a
  `wait:<dimension>:<cause>` fingerprint. Wall clock is the same
  currency as tokens once translated: time per PR is session length.
- **A `## Flows` section follows the wait section.** It ranks the
  day's sessions together for repeated runs of judgment-free turns, by
  the prefix replay one tool run in their place would save — the top
  five (`--flows-full` lists every one), each with a
  `flow:<first>-to-<last>-<n>-<hash>` fingerprint (`flow_shapes.py`).
- **A `## Permission denials` section follows.** One line per UTC day
  counts permission-mode denials (error results only) by denied tool; a
  denied review tool names an owed attended probe, also flagged, for the
  curator. `--denials-full` adds per-session rows
  (`permission_denials.py`).
- **A `## Operator asks` section follows.** It counts the integrity
  asks the review run put (`operator_asks.py`) and ranks their shapes
  over the window and the last `asks.lever_digests` digests, each with
  its PRs, answers, ask days and an `ask:<kind>:<words>` fingerprint; a
  shape at `asks.lever_asks` asks over `asks.lever_prs` PRs is a
  lever. The asks ride `history.jsonl`; a hit run with no matched ask
  is flagged.
- **A `## Instruction load` section follows** (when
  present): one row per verb ("The instruction-load meter", below).
- **One block per session** (a trivial one excepted, below). Each block
  gives the session's per-UTC-day slices and its cumulative cost, the
  exit-time estimate when the session left one, its sinks, instruction
  load and hardening candidates, and its own `Session account` block (or
  "no account"). A session still running is marked `live` and digested
  again the next day. A session resumed across days shows up in each
  day's digest with only that window's slice, so no message is counted
  twice. The first request of each later day re-writes the cached
  prefix, and that cost gets its own line.
- **A trivial session is one row instead.** A finished session under
  five turns with no account, hardening candidate, resident-prose lever
  or private target dir goes into a closing `## Trivial sessions` table
  (issue, verb, cost, turns); `--digest-full` keeps its block, and the
  JSON twin carries it either way.
- **A `## Roles and models` section** prints the day's sessions and forced
  rebases by role and model, then the rollup over the stored digests: PRs by
  changed-lines band, and estimate against actual, each printed once per kind of
  task (Claude, product) with its own count, its own "too few" rule and its own
  planned size; a PR with no recorded kind is left out and counted. `--tokens`
  adds the token columns and `--rollup-days` sets the rollup's span (14 by
  default). The twin carries the rollup under `rollup` (a `kinds` record per
  kind), and each session record two more keys, `rebases_unknown_count` and
  `enqueues_unread` (`digest_tables.py`). One **cycling table** per daily role
  (schedule, curate) follows, over the same span: turns, cost per turn and share
  of cost by prefix band, the bootstrap cost, the prefix after it, the growth
  per turn, the cycle asks answered no, and the lowest-cost cycle point in
  tokens and in turns beside the role's `cycle.prefix.*` and `cycle.turns.*`
  values; under 5 sessions it prints the count and "not enough data yet". The
  point prices tokens only and assumes steady growth (`digest_cycling.py`). A
  daily session's record holds its per-turn rows
  under `turn_rows` (stored, never printed), and an auto-compaction prints a
  defect line at the digest's top, in no table.
  Three more tables follow (`digest_boot.py`): the bootstrap by role and
  model, its contents by role (tokens by kind: instructions, skills, Planning,
  issue, files, other; a call matching no kind is "other", and the system
  prompt, not in the transcript, is uncounted), and architect sessions by
  model, with cost per round, tick and task. A session's record holds
  `bootstrap_contents`, `planning_reads_after` (`planning_doc.py` calls after
  the bootstrap; a `patch` is no read) and, for an architect, `architect`:
  one round per `spec_markers.py fold` that printed its counts, with turns,
  cost, questions, ticks and spec lines, and the tasks filed
  (`boot_figures.py`). A fold without the check is no round and joins no rate.
  A **task-agent time-by-cause** table follows (`time_by_cause.py`): per kind
  and launch tier, each task session's wall time split into local checks, the
  tools' tests, remote checks, the merge queue, the lane lock, rebasing and
  the rest, in minutes with a share column; a session whose record has no
  `causes_s` is left out and counted, and `--cause-series` lists each session.
  The tools' tests' wall time is recorded per run by
  `gate_slots.py run --label tools-tests`. Under it, "Against last week"
  prints the last 7 days against the 7 before, a median per run, for the
  remote run, the local gate, the tools' tests and the merge queue wait, a
  line only when the median moved by a minute and a tenth and each side has 5
  runs.
- **A `## Daily questions` section follows it**: the standing cost questions
  (best planned PR size, whether the opening rebase pays, estimate drift, the
  task-agent target against waiting and forced rebases, the gate's slots, the
  build lanes, starting local and remote together, the load limit and the memory
  reserve, each daily role's lowest-cost cycle point and turn limit, what each
  role's bootstrap loads most, how large the Planning read is beside the
  later-reads count, and whether architect rounds are sized well; the size and
  the drift are asked once per kind of task, each bearing on that kind's own
  key; of the last three only the Planning one suggests, and only while the
  later reads have not risen, with a sentence that the saving is measured and
  its cost in later research is not), each printing its figure, the knob it
  bears on and its sample (PRs; gates for the slots and start-together
  questions, launches held for the load and memory ones, sessions for the cycle
  points and the last three), or "not enough data yet" under 5 of them. The six
  CI and machine questions print nothing when the stored knobs lack their key or
  hold no value (the reserve excepted: unset is legal), and `gate.pr_poll_s` has
  none (a quota setting, no figure). The merge queue's times print as a fact
  line under the task-agent question, and the lock wait by build command under
  the lanes question. An answer that differs from the knob's value in force adds
  a suggestion line (knob, current, suggested, figure, sample); the digest
  writes nothing, and the auditor shows each line as a tick (`audit` step 4).
  Two questions may suggest different values for one knob. The twin's
  `questions` key holds them. A question is one function registered in
  `digest_questions.py`.
- **The allowlist-refresh mining reads the digests** instead of
  re-running the metrics tool once per session. The purge ages the
  `digest-*` files out with the transcripts. The medians' `history.jsonl`
  is never pruned.

## The instruction-load meter

File size is a proxy. What a session pays is what its verb loads at
entry and what each pointer leads it to read, so each session gets one
measured figure, the **instruction load**, in bytes, from its main
transcript (`instruction_load.py`; sub-agent transcripts are not
counted). It sums four terms:

- **Resident prose**: every resident line the session report
  records (the project file, each invoked skill's entry file, the
  skills listing).
- **Reads of a bounded file**: the result bytes of the first `Read` of
  each `docs/conventions/*.md`, markdown file under `.claude/skills/*/`
  other than `SKILL.md`, or `.claude/shared/*.md`.
- **The connected servers**: each server tool's deferred-listing line
  and each server's instructions block.
- **The Planning document**: the result bytes of every
  `planning_doc.py` run, and of every `Read` of the file a run's
  `--out` spilled the document to. A command that only names the tool
  (a diff of it, its tests) is not a run. The document has no bound,
  on read or write; its bytes are counted only so its growth shows in
  the trend.

Two side counts ride beside it, each naming the files behind it. A
**whole read** is a `Read` of a bounded file with no offset or limit
whose result is over 8,000 bytes (the architect `closeout.md` is
exempt). A **cold read** is any `Read` of a **cold file**: a markdown
file no session is told to read, declared by a `<!-- cold-file -->`
comment in its first five lines.

**Where it shows.** `session_metrics.py --brief` prints the figure in
KB; the digest's session row adds the servers' share and count and
the side counts; the JSON carries every term. The
daily digest prints one row per verb per day: sessions, median,
maximum, and the trailing median over the last seven digests that
recorded the verb (n/a below three). It writes the per-verb medians to
`history.jsonl`. A session resumed across days is counted in each
day's row with its figure so far.

**Who acts.** The digest flags a verb whose median is more than 20%
over its trailing median, and every session with a nonzero side count;
a day with no change flags nothing. The auditor's daily fold
(`trim-context`) reads each flag as a candidate under its existing
rules. The meter is reported and trended, **never a gate**: no session
files a trim from it, and it adds no ask.

**The two constants are lowered only by a ratified task.** The
32,000-byte resident cap (`context-economy.md` → "Resident size has a
hard cap") and the 8,000-byte whole-read threshold come down only
through a task the operator ratifies, with the trend as its evidence.
