# Linear automation

Skills that **file** Linear issues (`linear-task`,
`trim-context`, `schedule`) resolve the
filing destination — team, project, assignee — from the **dev
config**, never hard-coded UUIDs. (Skills that only **update**
an existing issue by id — `init-pr`, `review-pr` — need no
destination.) Set them once in the base checkout's untracked
`.claude/config/dev.toml` (`dev.template.toml` beside it is the
template):

```toml
[linear]
team_id = "…"
project_id = "…"
assignee_id = "…"
# The "Planning" document the scheduler bootstraps from and the
# curator writes back into:
planning_doc_id = "…"
```

`DROPSET_LINEAR_API_KEY` is not set there: it is a secret, resolved from
1Password at session launch (`session-secrets.md` → "Launch-time
resolution"). The Python board tools talk to the GraphQL API
directly with the key sent **bare** in the Authorization header
("Reaching Linear: the API key" below).

**A tool reads the ids itself** (`linear_issue.py create`,
`planning_doc.py`), so a skill fetches an id only to type it into a
command, with one bare `get` per key, the one key `get` takes:
`python3 .claude/tools/dev_config.py get linear.team_id`. `get`
prints a knob, a toggle or a Linear id and refuses anything else. A
new Linear-filing skill follows the same pattern: reference the key
**names**, and keep the resolved UUIDs out of every committed file.

**The trim-lever pipeline runs on the daily digest.** Sessions **report**; the
auditor **judges**. A session ends by writing what it kept running into in its
own `Session account` block (the `session-metrics` tail) and the daily startup
pass's digest lifts each block verbatim beside that session's numbers
(`docs/conventions/context-economy.md` → "The daily digest"). `trim-context` is
the **fold auditor**: it reads the day's digest once, as its compact view
(`digest_view.py`: unflagged CI lines, unmarked ask shapes and quiet no-account
session blocks rolled into counts) — each flagged session's sinks, hardening
candidates and account, plus its flagged lines, `## Wait` causes, `## Flows`
shapes, `## Permission denials` and `## Operator asks` — and judges which levers
clear the reservoir bar (turn-eliminating, prose-subtracting or hardening,
roughly 3k per occurrence; a planning-derived lever must be quality-preserving).
A **wait lever** subtracts a recurring, named wait cause and files under its
`wait:` fingerprint; a cause-less wait is reported, never filed. Each candidate
is deduped twice: by fingerprint (`trim_levers.py probe` — a canceled match is a
recorded rejection), and against the open Backlog **by title**
(`linear_issue.py find`), since a near-duplicate under a different fingerprint
is the likelier miss. A near-match is **folded into the existing issue as a new
part** through the zero-echo append, never filed as a sibling, so the Backlog
does not accumulate similar trim tasks. The rest file as **small themed**
propose-only `Claude:` batches — roughly 4–5 parts each, one `**Fingerprint**:`
per part, composed by `trim_levers.py compose` — **straight into Backlog with no
milestone**: the fold runs in the **auditor**'s own tab each development session
(`.claude/skills/audit/SKILL.md`, or a by-hand run of it) and its output is
already folded, so the park-then-promote hop executor filings take does not
apply. The auditor hands the new batches, with the kill and merge candidates it
gathered, to the curator as its first message, and writes a fold stamp the
scheduler's bootstrap says (`startup.py fold-today`); the batches are reviewed
from the curator's pool like any other un-parked Backlog task. A candidate
rejected on judgment is filed `Canceled` with its reason, which suppresses it
permanently. The coherence floor still governs product filings, and the
meta-work fold is **size-bound too**, because session cost is roughly quadratic
in session length — see `docs/conventions/context-economy.md` → "Session length
is itself a cost lever".

**Trims are the auditor's, not a session's.** A session files deferred
*implementation* work into the curator's pool and files nothing that
is only a trim — those are what the digest surfaces. This is what keeps
a session from spending context on levers other sessions already
reported.

Every full `schedule` bootstrap spawns `trim-context` as a background sub-agent
— the way `review-pr` spawns its reviewers — gated on startup having written a
digest (no `failed` digest item), its brief a pointer to that file; its capped
report is the completion notification, and its reads never enter the planning
prefix. It also runs standalone.

`trim_levers.py` has three subcommands: `probe` (the fingerprint
dedup), `compose` (batch bodies from a parts file) and `skill-size`
(the cap-flagged files, as lever candidates). Filing goes through
`linear_issue.py`.

The auditor's fold also runs `db_levers.py`, the database-lever rules over the
daily readings. It dedups its `node-db:` fingerprints through
`trim_levers.probe_many`, and files `[Task/Bedrock]` product tasks (no
`Claude:`) into Backlog with no milestone at priority 3, at most three a day.
Its operator lines go to the curator in the hand-off.

The `session-metrics` skill drives its measurement tool via
`make session-metrics`, which reduces to a
`Bash(make session-metrics:*)` allow-rule. That tool needs **no**
`DROPSET_LINEAR_API_KEY` — it only parses the local transcript and makes no
network call.

**Nothing files a collision link**, at filing time or on a sweep. A
scheduler session reads the implementation specs into context anyway,
so it judges overlap on content. **Reconciling overlap is scheduler
work**, done from the ordinary board read, merge-group proposals
included. Relations already on the board stay as inert history:
nothing deletes a relation.

## Reaching Linear: the API key

Every session reaches Linear through the **board tools** (`linear_issue.py`,
`linear_patch.py`, `board_batch.py`, `planning_doc.py`), which send
`DROPSET_LINEAR_API_KEY` **bare** (`Authorization: <key>`) to Linear's
GraphQL API. The key resolves into every session from 1Password
(session-secrets.md → "The resolver"), whatever the model substrate, so a
Bedrock session reaches Linear as a subscription one does. No role loads a
Linear MCP server (`mcp-server-sets.md` → "MCP server sets"); the hosted
`claude.ai Linear` connector never reaches a Bedrock session.

To add the server for **one session**, register it once at user scope with
the key referenced by **variable**, never written into a committed file or
`~/.claude.json`, and name it in that session's set. The MCP endpoint takes
the key as `Bearer <key>`; the bare form draws an OAuth `invalid_token`
challenge, a convincing false negative:

```sh
claude mcp add --transport http --scope user linear \
  https://mcp.linear.app/mcp \
  --header 'Authorization: Bearer ${DROPSET_LINEAR_API_KEY}'
```

Comments are read with `linear_issue.py comments --out <path> ENG-###`
(count and size only), state with `linear_issue.py state ENG-### …` (one
line per issue) and relations with `linear_issue.py relations ENG-### …`.

## Filing fields and edges

The filing fields, the filing conventions and the edge rules live in
the filing doc: `linear-filing.md` → "The fingerprint field",
`linear-filing.md` → "The Grows field", `linear-filing.md` → "Overlap is
a cluster, never an ordering", `linear-filing.md` → "Fold coupled
findings into one issue", `linear-filing.md` → "Blocking relations",
`linear-filing.md` → "Proposals and human-placed edges" and
`linear-filing.md` → "Spec trees: two default edge proposals". The
write-mangle rules every
filed body obeys live in [`linear-patch.md`](linear-patch.md) →
"Write-mangle rules for every body you file".

## The Linear state tracks the SESSION, not the PR

A worktree branch and its Linear issue **share one `ENG-###`
number**: branch `eng-499` ↔ issue `ENG-499`. Skills resolve the
issue from the branch (or the PR title scope) on that basis —
`init-pr` moves it to In Progress at bootstrap, `review-pr` ticks the
delivered checklist items, and its merge gate (`ci_runs.py gate --ready`)
moves it to In Review at the local green, beside the ready flip.

This is the framing that makes the transitions above cohere, and it is
easy to get backwards. **The Linear state is the state machine of the
agentic programming session**; the PR's own merged/open state tracks the
*code*. They are different clocks.

So:

- **In Review** covers *both* PR-under-review **and**
  merged-with-follow-up-outstanding. For a PR session it is **terminal**: only
  waits and asks remain (remote checks, the enqueue, the queue, the merge, the
  Done question); a remote red, a conflict, a dequeue or a park writes In
  Progress again (`fleet-winddown.md` → "The linear-path rule"). A session still
  owes work after its merge — session metrics, post-merge tidy, feedback to hand
  to a scheduler session — and that work is invisible if the issue reads Done.
- **For a design, In Review covers the filing and the review of its
  tasks.** An `architect` design or survey whose spec ends in tasks to file
  writes In Review immediately before its filing ask and holds it
  while those tasks are ratified; In Progress is the spec drafting
  alone. The wind-down lists it as a finisher, and it keeps going
  to Done (`fleet-winddown.md` → "The parent's finisher rule").
- **Done means operator-ratified complete.** Never merely merged.

Before a session starts, **Backlog** and **Todo** are review states, not
session states: Backlog awaits the operator's review and Todo is
reviewed and dispatchable (see `linear-backlog.md` → "Backlog reviews, Todo
pulls").

**The team's Git workflow automation makes no state transition on
merge**, which states this reading natively: the **In Review** written
at the gate's local green is simply the state the issue keeps
through the merge and after it. `review-pr`'s outcome-watch step runs
its follow-up tail and moves to Done only on an explicit
`AskUserQuestion` approval. Two consequences elsewhere:

- **The startup pass prunes on the issue's status TYPE, not on
  PR-merged** — only `completed` or `canceled`. A merged PR whose issue
  reads In Review is a live session, and pruning its worktree is how
  work has been lost before.
- **The fleet-resume launcher resumes In Progress *or* In Review**, so a
  merged-but-unfinished session reopens on machine start.

Nothing writes a state back on merge, and nothing sets Done except an
explicit approval.

## Reading the Planning document from outside a scheduler session

A worktree session that wants to check itself against planning direction
is doing something worth **encouraging**, so the check has to be cheap.
Two rules, in order:

1. **Ask a live scheduler first.** `ListAgents` is the liveness
   check and `SendMessage` is already the documented channel in the
   other direction. A peer answers the *question* rather than the text:
   one session that read the document and then messaged the
   scheduler got the state of both blockers, the operator's posture, a ruling
   on the actual question, and an unprompted correction to a figure in
   the document that had gone stale. The read surfaced none of that,
   because **a stale line reads exactly like a current one.**

1. **Otherwise use the scoped reader**, never `get_document`:

   ```sh
   python3 .claude/tools/planning_doc.py --headings
   python3 .claude/tools/planning_doc.py --section 'Collision clusters'
   ```

   It fetches in its own process and prints only what was asked for,
   resolving `linear.planning_doc_id` itself so every form reduces to
   one allow-rule. `--out <file>` spills the whole content and prints a
   heading map, for when several sections are wanted.

The MCP `get_document` returns the entire content with **no slice
accessor**, and this document only grows between close-out rewrites, so
the cost rises over time. Measured: one such read was a session's
largest single main-loop result at **≈7.9k**, more than double the next
non-filing result, consumed for four short passages out of a document
also covering the board schema, four live tracks, the current phase,
feeds roster detail, migration numbering, the calendar track,
session-metrics state, standing decisions and verification debt.

## Backlog reviews

The state-and-milestone table and the approval and dispatch rules live
in `linear-backlog.md` → "Backlog reviews, Todo pulls", parking in
`linear-backlog.md` → "Parking an issue", and which milestones park in
`linear-backlog.md` → "Which milestones park, and which do not". The
curator's review lives in `linear-curator.md` →
"The curator owns review".

## The `Claude:` meta-work prefix

**Meta-work** is agent-infra change — work whose touched paths sit
**entirely** under `.claude/**`, `CLAUDE.md`, `docs/conventions/**`, or
`cfg/**`. Anything that also touches product / on-chain / SDK / frontend
code is **not** meta — including the shared build scripts under
`brand-assets/`, which are product-adjacent, not agent-infra.

**Why `cfg/**` is in the set.** It holds the lint hook config and the
cspell dictionary, which are what the agent material *drives*: a meta
batch that wires a guard hook or adds a spelling escape edits them
necessarily. Leaving them out made the definition exclude most real meta
batches — including the one that introduced this wording, which added a
hook to `cfg/pre-commit-lint.yml` and four words to `cfg/dictionary.txt`.
A definition that its own change fails is the wrong definition.

**One narrow allowance beyond that**, for the same reason: an
**incidental comment fix in product code**, where that comment names
agent material the batch just retired, does not disqualify. Retiring a
tool means scrubbing references to it, and a reference can sit in a
product file's header comment. The test is that the *substance* is
agent-infra — not that no product file is touched at all. A change with
real product content is not meta, however small.

Keep `META_BASES` in `.claude/tools/merge_tasks.py` in sync with this
list; that copy is what `is_meta_glob` reads when folding a legacy
body. Every meta-work Linear issue title
carries a leading **`Claude:`** token (capital C, colon, space) —
e.g. `Claude: Add a /merge-tasks skill` — so all agent-infra work
batches together and can be filtered, staged, and reviewed apart from
product code on the board.

- **Filing skills emit it.** `linear-task` and `schedule` prepend `Claude:` to a
  title when **every path the fix will edit** is on the meta surface above.
  `/merge-tasks` applies it when every issue it consolidates is meta, and the
  curator when it files a handed task.
- **The judgement is the filer's, not a field's.** The filer decides
  from what it already knows it is about to change: a filer composing
  an issue knows the surface it is describing.
- **It batches meta-work on the board.** The prefix is the signal a
  human filters and groups by in Linear to see all agent-infra work at
  once, apart from product code. It is applied at **filing time**, so
  the prefix and the work's actual surface stay consistent by
  construction. No tool re-derives or re-checks the bucket; there is no
  rendered `# Claude` heading to keep in sync.
- **It is a Linear-title signal only — never a PR title.** The prefix
  lives on the **issue** title for board recognition and batching. PR
  titles keep the standard `type(ENG-###): Subject` semantic-pr format
  (see "Keep Linear tags out of PR bodies and comments" below for the
  title-scope rule); the `Claude:` token is **not** added to a PR
  title, where the conventional type and `ENG-###` scope already apply.

## The issue token

**A Linear title says which role and substrate the issue runs on**, as
a bracket token at its head: `[<Verb>/<Substrate>] <title>`. Verb is
`Task`, `Chore` or `Architect`; Substrate is `Bedrock` or
`Anthropic`. **The token is required on every title**, and it is
everything `issue <n>` needs: the launcher reads the role and the
substrate from it, so `[Chore/Anthropic]` on 1234 starts a chore on
the subscription, and an architect thread titled
`[Architect/Bedrock] Linear orchestration flow` on its governing issue
starts a plan session on Bedrock — both typed as `issue <n>`.
`issue` refuses a title with no token (add one), an `[Operator]` mark,
a malformed bracket and an unreadable title; a reopen reads no title
at all. The verb table it reads against is in `session-helpers.md`
→ "The verb table". `issue` is the only typed verb for an issue: the
role-typed `task`, `chore` and `architect` are removed with no alias.

- **Written whole, never elided.** The filer writes `[Task/Bedrock]` by default
  (`linear_issue.py create` with neither `--verb` nor `--substrate`), unless the
  title already leads with a whole token or `[Operator]`, which it keeps. Every
  combination is written whole — a role's own default included
  (`[Architect/Bedrock]`) — because defaults move, and a half-token would
  silently change meaning when one does. There is no elision: a title with
  none refuses at launch, naming the fix, and a bare title filed by hand is
  the curator's to retoken.
- **A Task token may name its tier as a third part**
  (`[Task/Bedrock/Helper]`, or `Executor`), for a task with very little in it;
  on a chore or plan token, or unknown, it refuses at launch. `Helper` works
  on either substrate and wins over the default. Without one a new launch
  reads `tier.plan` (default `advisor`), `tier.chore` (`helper`),
  `tier.task.product` or `tier.task.claude` (`executor`; the latter's
  `helper` holds only on Bedrock, and it reads the old
  `models.claude_task_tier` too). The rationale is a `**Tier**: helper`
  line and its reason in the body, written by whoever proposes the
  override; the curator's `ratify_staged.py retoken --tier` writes or
  removes the part on the operator's tick, shows the line beside it and
  refuses a body without one. Filing tools never write the part.
- **It precedes `Claude:`**: `[Chore/Anthropic] Claude: Rotate the …`.
  The two are independent — one routes the launch, the other batches
  agent-infra work.
- **`[Operator]` takes no substrate.** It marks the rare item the operator
  does alone with no session's help (a chore is preferred), so it names no role.
  **An operator action is asked for when it binds**: the session that
  needs it asks in its own tab through `AskUserQuestion` (the scheduler
  for a Done that releases an edge or a login the gate needs, a worker
  for a ratification, the curator for a kill). One that cannot be done
  in the moment is filed at Urgent, Backlog, no milestone, and the
  curator surfaces it once in review: `[Operator]`, which lives in Todo,
  carried one per curator batch, until the operator's Done, or a chore
  when a session can do the surrounding
  work, which runs In Progress to Done like any chore. There is no third
  path — nothing recites an operator-actions list.
- **`[Discussion]` takes no substrate either.** It marks the operator's
  thread with the curator: never a launch line (the title guard refuses it
  wherever it sits among the leading brackets, or a bare `Discussion` title,
  "a discussion has no agent; reply on the issue"), kept verbatim by the
  filer, ahead of `Claude:`. It
  lives in Backlog with no milestone and no edge, the curator's
  `Curator pending` mark aside, and goes from Backlog to Done at the
  close, never through Todo, In Progress, In Review or Canceled. The loop
  is `linear-curator.md` → "The day's discussion".
- **A close never recites a captured operator action.** An operator
  action already held by an `[Operator]` task, a chore, or a ticked
  ask is never restated at close; one not yet captured is filed first
  (Urgent, Backlog, the curator messaged) and then named with its
  number as a smell — `uncaptured operator action, filed as N`. A
  session that cannot file names the action in full and says so —
  the one exception to the no-recital rule; silence is the only
  wrong answer.
- **The close question is the last word.** Nothing operator-facing
  follows the close yes: everything a session would have said there
  is filed or asked **before** the close question, and the only text
  after a yes is the close tool's own result (an exit-2 removal note
  included, since it is a result, not a reminder). A to-do that
  surfaces after the yes is a defect of the session's ordering. The
  operator reads Linear for what they must do, never a block of
  closing prose.
- **Every leftover has a disposition before the close.** Each
  warning, nit and "left for human review" item a session surfaced
  and did not do is **filed** as a follow-up (`linear-task`, the
  curator messaged), **handed** to a live session by message, or
  **dropped** with a reason, and the session does it itself: a close
  never ends by handing the operator a list to decide or file.
  A leftover too small for a PR of its own is **folded into an open
  task**, provided that task stays within the planned PR size, and is
  never filed alone. "Noted in the PR body" is a record, not a
  disposition. The ledger
  is mechanical: `close_session.py --leftovers-file` takes it as a
  JSON array of `{"item", "disposition", "ref"}` (`ref` the
  `ENG-###`, the session — never the operator — or the reason; `[]`
  when nothing was left over), a Done or Canceled close refuses
  without one or with any item undisposed, before any write, and
  `post-merge` runs it as a `--dry-run` before asking the close
  question. The order is load-bearing: once the
  close removes the worktree, guard wiring that predates
  `guard-hooks.md` → "Wiring fails open" blocks every Bash and file
  write, so nothing can be filed afterwards except through raw MCP.
  An In Review handoff keeps its leftovers on the live issue and
  needs no ledger.
- **A Linear-title signal only** — never a PR title, branch or worktree
  name, which keep their own forms.
- **The title is the authority.** The operator re-routes an issue by
  editing its token before the first launch, and whoever launches
  types `issue <n>`. No other field records the routing, so nothing can
  disagree with it; a reopen keeps the session's recorded role and
  substrate.

**The defaults are advisory at filing.** At filing, the
filer writes the verb's **default substrate** from the verb table
unless the issue states a reason to differ — web research (Bedrock has
no web search; web fetch works there) or subscription budget — so the
substrate judgment is made once, in the table, rather than re-argued
per issue.

**Who writes it.** `linear-task` asks for the verb and substrate, and the filer
writes `[Task/Bedrock]` for a default task; `schedule` and the curator write
`[Chore/Bedrock]` on work for the operator to do and `[Operator]` only on an
item done alone, its body saying why; `architect` files each task. Trim batches
and merge outputs are default tasks, and a filing through `linear_issue.py`
gives them `[Task/Bedrock]`. **The dispatcher reads it**: planning dispatches
`issue <n>` by number, and the dispatcher resolves the token through the title
guard (`verb_check.py`, as a library) before admission, refusing the batch on a
bare title, an `[Operator]` mark or an unreadable one; **the launcher reads it
too**, the same guard giving `issue <n>` its role and substrate.

## Keep Linear tags out of PR bodies and comments

**Do not put Linear issue tags (`ENG-###`, e.g. `ENG-513`) in PR
descriptions or PR comments.** Linear's GitHub integration auto-links
any `ENG-###` it finds in a PR's body or comments, which can attach the
PR to — and even auto-transition — issues it merely *mentions* (a
"follow-up to ENG-512" note wrongly pulls that issue into this PR's
lifecycle). The branch name already carries the tag and links the PR to
its own issue, so tags in the prose are redundant and risk spurious
cross-links. Refer to other work by **title** or a **plain GitHub
link**, never its Linear tag, in PR prose.

Two carve-outs:

- **The PR *title* keeps its scope.** `semantic-pr` requires the title
  to be `type(ENG-###): Subject`, and the branch ↔ issue convention
  depends on it, so the `ENG-###` in the **title scope** stays. The
  rule is about the **body and comments only**, never the title.
- **Terminal / TUI output is exempt.** `review-pr`'s `AskUserQuestion`
  prompts deliberately print the Linear tag + PR number so the human
  can pull up the PR. That's terminal chrome, not PR content, so it's
  unaffected.

The skills that author PR prose follow this: `pr-title-description`
(the PR body) and `review-pr` (any PR comment it posts, and the body
refresh) keep `ENG-###` in the title scope and omit it from
body/comments; `init-pr` seeds only the
`chore(<ENG-###>): Bootstrap the worktree` title + an empty body, so it
already complies.
