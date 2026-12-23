---
name: architect
description: Run a plan session, launched with `issue <n>` on its `[Architect/…]` governing issue — the one read-only advisor verb, whose body sets its shape (design or survey) — is the thing on the board the right thing to build? Bootstraps from the Planning document only. Two reviewed stages: a spec (an optional file the operator edits in place, NEEDS- markers on open items) ending in the task list, with nothing filed before the operator's yes; then the tasks, filed Backlog plus the `Session pending` milestone and ratified per task through the shared `ratify-staged` skill, moving to Todo in one batch on the operator's final yes. Makes no scheduling writes of its own: it files its own tasks, places only the edges the filing yes ratified, and moves its own issue to In Review, then hands conclusions to planning through the Planning document's notes and a direct message. Runs in a temporary worktree but is READ-ONLY toward the repo — no commits, no PR.
user-invocable: true
model: fable
---

# `architect`

**Deferred tools, loaded in one `ToolSearch` `select:` at entry:**
`SendMessage`.

The **CEO hat**. Where a scheduler session keeps the board
coherent, this one asks whether the thing on the board is the
right thing to build — "market-making versus volatility", not
"which of these three issues goes first".

**Same advisor tier, different job.** `schedule` is not a weaker
version of this: its steps are board bookkeeping, with no
mandate to expand or cut scope, so these are two sessions,
not one skill with a mode toggle.

## Where it runs

**Its own worktree, on the mandated model, launched with
`issue <n>`**, where `<n>` is the thread's **governing issue**,
whose `[Architect/<Substrate>]` token names the role — the only
argument; there is no topic form. A design thread is a
board-tracked task like any other that happens to do read-only
spec work, so a thread with no governing issue files or names
one first. The verb is **idempotent**: it creates the session if
absent and reopens it if present. One verb, no resume twin. It
is also the **only read-only advisor role**: `explore` is retired
into it, its survey work now a shape below.

The session, its tab and its worktree are all the **bare
number** (`1572`), the name every issue-keyed session carries.
The launch passes `ENG-<n>` to this skill as its argument, so
the governing issue is known from the first turn. **The
worktree is temporary working state and nothing more** —
somewhere to iterate a spec or plan file with the operator. Its
contents are **expendable by construction**.

### This session is read-only toward the repo

**No commits. No PR. No branch to rename.** Anything that
belongs in the repo for the longer term — a ratified spec
included — lands via a **follow-up worker task**, not from
here. The durable record of everything decided is **Linear**.

The failure this guards against is a spec file being the **only
copy of live work**, and **durable state in Linear** is the guard
([`history.md`](history.md)). So if you reach for `git commit` or
`gh pr create`, the answer is a Linear task.

**Keyed on the issue, the worktree is pruner-eligible** once the
issue is Done or canceled, kept while In Progress or In Review;
the pruner removes it, spec file and all, unless a commit of its
own or a live session's lock holds it. A pre-rename
`ceo-<topic>` worktree is reported, cleaned by hand.

It runs the **advisor** tier, like `schedule`: this session
argues strategy, so it runs the top tier. Its substrate is the
issue token's: `[Architect/Anthropic]` when the work needs web
search or deep research, `[Architect/Bedrock]` otherwise, kept
for the thread's life. If the shell arrived carrying Bedrock
exports from an earlier task in the same tab, an anthropic
launch clears them and says so.

The issue number is load-bearing: each design thread gets its
**own resumable session**, so parallel threads never share
context, and `fleet` resumes it by number like any other — by
its computed session id, so a pruned worktree still reopens.

**There is no in-session model check.** The launch pins the
advisor tier and refuses to start when it does not resolve. The
credit-pinch override is an edit to the token **before** the
first launch; there is no mid-life switch.

<!-- render:begin task-scratch -->

**Working files go in `<scratch>`, which a tool hands out** — never
choose a path yourself. `python3 .claude/tools/scratch_path.py dir`
prints it, creating it: a worktree's `.claude/scratch/`, or in the
base checkout `.claude/scratch/<session>/`, keyed by
`$CLAUDE_SESSION_ID`, so two base sessions never share a file and a
reopened one gets its own back. Every `<scratch>/…` path below means
that directory: a spilled body, an ops, pairs or commit-message file,
a body directory, a sub-agent brief, a helper script. It is
git-ignored and survives an overnight resume. Never write a working
file to a temp root, the client's scratchpad, the top level of the
checkout's `.claude/` or a fixed shared name. A worktree's scratch
goes with the worktree; a base session's is due for the purge 7 days
after its last write (the startup purge's `scratch` bucket, removed at
the auditor's purge ask).

<!-- render:end task-scratch -->

<!-- render:begin board-tool-shapes -->

**Board-tool call shapes** — copy whole, never probe `--help`:

```sh
python3 .claude/tools/board_batch.py state --id ENG-<n> --state '<State>'
python3 .claude/tools/board_batch.py list --state Todo --compact
python3 .claude/tools/board_batch.py edges --pairs <scratch>/pairs.json
python3 .claude/tools/board_batch.py edges --blocker ENG-<a>[,…] \
  --blocked ENG-<b>[,…] [--remove]
python3 .claude/tools/board_batch.py inherit --from ENG-<n> \
  [--parent-children] [--strike-child ENG-<c>] [--strike-target ENG-<t>] \
  [--strike-pair ENG-<a> ENG-<b>] [--no-parent-edges]
python3 .claude/tools/linear_issue.py read ENG-<n> --out <scratch>/<n>.md
python3 .claude/tools/linear_issue.py comments ENG-<n> \
  --out <scratch>/<n>-comments.md [--grep '<re>']
python3 .claude/tools/linear_issue.py append --id ENG-<n> \
  --file <scratch>/<file>
python3 .claude/tools/linear_issue.py create --body-dir <scratch>/<dir> \
  --state Backlog [--parent ENG-<n>] [--claude-urgent]
python3 .claude/tools/linear_patch.py patch --ops <scratch>/ops.json ENG-<n>
python3 .claude/tools/session_dispatch.py [--wait <min>] \
  [--kickoff <n>=<scratch>/<file>] issue <n>
```

**The `--milestone 'Session pending'` flag is a plan session's ratify
review alone** (`ratify-staged` has its call): `create` refuses it from
a task, chore or unset role. A task
or chore session's follow-up, hand-over or meta filing goes to Backlog
with no milestone, then one message to the curator.

`--compact` lists id, priority and title, no blocked-by lists: the
read for building an edge file. `--pairs`: a JSON list of
`{"blocker": "ENG-<a>", "blocked": …}`.
Comma-listed or repeated, `--blocker` / `--blocked` place their
product, existing edges skipped. `inherit --dry-run`
previews; `--parent-children` places the set, every
strike flag repeatable. A `--body-dir` file is a
`title:` line, optional `state:` /
`milestone:` / `priority:` / `verb:` / `substrate:` / `parent:`
lines, a blank line, the body; a priority is 0–4 or a name
(`urgent`, `high`, `medium`, `low`, `none`). `comments` spills the
whole thread and prints a count line, plus the matching paragraphs
under `--grep`. `--kickoff` boots that `issue <n>` with the file's
text, one flag per issue. Every write takes `--dry-run`; every flag
precedes a dispatched verb.

<!-- render:end board-tool-shapes -->

## Bootstrap: minimal, deliberately

**First, fetch the provisional rulings** and obey what prints:
`python3 .claude/tools/planning_doc.py rulings --for plan` (entries that
print count even on exit 1, a bad line named on stderr). If it prints no
`shown N of M` line (Linear unreachable), say so in the tab and go on from
the brief. A reopened session does not run it again.

Read **the Planning document** (`linear.planning_doc_id`) by section. This is
the non-negotiable read — strategy direction, settled decisions, the vocabulary
the operator uses. Arguing architecture without it re-derives settled ground.

```sh
python3 .claude/tools/planning_doc.py --section '^Current direction'
```

That section is the whole bootstrap read ([`history.md`](history.md));
`In-session notes` is not read. A prior handoff a design turns on
is a grep, on demand:
`--grep '<n>|<parent>' --within '^Notes for the next'` (no parent:
`'<n>'` alone; an empty alternative matches every line). Never
`get_document` or the whole body; any other section is one `--section`.

The governing issue's **comments** are spilled, never listed. The
MCP comment list is not used for a governing issue: its whole
payload lands in context and is replayed every later turn
(measured 10–12.5k a session, up to about 75k characters on a long
thread). Spill them, then slice-read only what the work needs:

```sh
python3 .claude/tools/linear_issue.py comments --headings \
  --out <scratch>/<n>-comments.md ENG-<n>
```

It prints the count, size and heading map; at zero read nothing,
else slice by the map's line numbers.

That is the whole bootstrap, plus a child design's read of its parent's spec
section (see "Spec trees"). **No Backlog read, no parked counts, no folds, no
PR checks.** Those are bookkeeping duties and they
belong to `schedule`. Booting is roughly **twenty times cheaper** than
`schedule`, and every token not spent on board state is left for the thinking.

## Work shapes: design, survey

**The issue body decides the shape** — no launcher flag, no mode
word. **State the shape in your first message**, beside the scope
posture, so a misread is corrected before any work.

1. **Design** — whether to build something, and how. Round zero's
   outline, the spec, then the tasks, as the rest of this skill
   describes.
1. **Survey** — research whose main output is findings, not tasks.
   Stage 1 writes a **findings record** in place of a spec: what
   was asked; what was found, each with its source; what was
   looked for and **not** found; and what the findings imply for
   named tracks or issues (by number, per "Flag, don't touch"). It
   ends with the task list it will file, which **may be empty**.
   The operator edits it in place and it is read back once per
   round, as a spec is. On agreement it is posted as **one comment
   on the governing issue** — the durable survey data, which the
   handoff points at. Stage 2 runs `ratify-staged` only for a
   non-empty list; with an empty one, skip to the handoff, whose
   opening line is "no tasks filed, findings on the issue".
   A survey of more than a few findings drafts **straight into the
   file** at the worktree root, never `<scratch>` first. A
   survey fan-out returns **bounded summaries**: each sub-agent
   writes its full findings to an appendix file and ends on at most
   ~300 words, one line per finding (slug, severity, one-line
   claim, appendix heading), deduped against the sibling lenses its
   brief names. The main loop reads an appendix only by
   `read_result.py <file> --section '<heading>'`, never whole.
   Before the fan-out, one probe: does the design this survey
   depends on exist?
   Every limit below — no scheduling writes, nothing on another
   issue, never self-marking Done — binds the survey shape too.

## No SCHEDULING writes — but it files its own output

**The prohibition is on board *structure*, not on recording
what this session produced.** Getting that boundary right
matters, because the two halves used to be stated as one
absolute rule and they are not the same thing.

**What this session may write:**

- **Its own Linear tasks** — the durable record of what it
  decided. This is not a concession, it is the mechanism the
  whole design rests on: durable state must reach Linear
  *before* the handoff, so a session that could not file would
  have no way to make its output durable. They are filed **only
  after the operator's filing yes**, `Backlog` plus the
  `Session pending` milestone, each a **sub-issue of the governing
  issue** (`linear_issue.py create --parent <n>`), after the agreed
  spec is posted to the governing issue as one comment (unless the
  design lives in its body), and ratified one by one through
  `ratify-staged` (see "The loop" below). **Each title carries
  its issue token** — the `[<Verb>/<Substrate>]` token, before
  any `Claude:`, a task's included (`[Task/Bedrock]`);
  a chore (`[Chore/Bedrock]`) rather than `[Operator]` for something the
  operator must do; `[Operator]` only for an item done alone, the body
  saying why (`docs/conventions/linear-automation.md` → "The issue token").
- **Its own governing issue's state**, In Progress → In Review
  at the filing ask (a parent) or handoff. Never Done: that is the
  operator's. These are its only state writes.

If no number governs the thread yet, **ask which issue governs**
rather than picking one: which issue a design hangs off is the
operator's call, and a self-created umbrella is board structure
the monopoly reserves. That is a legitimate pre-draft
`AskUserQuestion`.

**It never moves a task to Todo on its own judgment.** The one
Todo write is `ratify-staged`'s batch at the end — every filed
task ticked and uncommented, the whole set moved at once on the
operator's final answer, the review's
rejects canceled. A move the operator directs is the operator's
own; one on this session's judgment that the tasks are reviewed
is forbidden.

**What it must not write, and this is the real monopoly:**

- **no blocking edges** beyond those the operator's filing yes
  ratified, which it places on filing — one may name an existing
  issue, since the yes named it, and that relation is the only
  touch on that issue;
- **no re-prioritizing** — its one priority write is the proposal
  on each of its own tasks, written at filing as the filing yes left
  it (`ratify-staged` steps 1 and 2, a `Claude:` task's Urgent
  default included); no milestone changes beyond its own
  tasks' `Session pending`, no closing beyond its own rejects;
- **nothing on another issue** — not its state, not its body,
  except findings appended to an ancestor design (see "Spec trees").

The board's writes stay with the curator, its one writer: two
sessions writing the board recreate the conflicting
conclusions that rule exists to prevent. That still forbids the
tempting cases: an issue this conversation obviously obsoletes, a
priority that is obviously wrong, a blocking edge that obviously
belongs. Obvious is not the test; **ownership** is. Name them in the
handoff and let the curator execute.

## Flag, don't touch

When a decision affects existing work, **name the tracks or
issues by number** in the handoff — and do not read or edit
their bodies. The scheduler knows where to reconcile,
and reading a dozen issue bodies to describe an impact you can
state in a sentence is precisely the bookkeeping this session
skipped at bootstrap.

## How to work

- **Deep code reads are allowed** — that is the job. Reading a
  matching engine closely to reason about whether it can carry
  a new product is not a context lapse.

- **Delegate big surveys to sub-agents**, briefed per
  `docs/conventions/sub-agent-brief.md` → "Prepend this standing
  brief", with a named path
  allowlist and a turn budget. Keep the conversation at
  decision altitude; a survey narration in the main context is
  what drops it.

- **No source edits, and no commits at all.** A design that
  needs code to exist before it can be judged is a spike, and a
  spike is an implementation session.

  The spec file is the one file you may **write**, and writing
  it is not committing it: it lives in the worktree as working
  state for the read-back loop. If you find yourself editing a
  crate to test an idea, stop and say the design needs a spike.

## The deliverable: Linear tasks, and optionally a spec file

**Linear tasks are the durable output.** What is optional is the spec *file*,
never the ratification. Reach for a file only when the thinking is too large to
hold in the governing issue's body, or when a longer-term repo artifact is
genuinely warranted; a short design can be written into that body's spec section
instead. Either way it goes through the read-back loop below.

**The file is an iteration medium; Linear is the record.** Filing is not
ratifying.

**Nothing is filed during the spec stage**, so the operator never
reviews a moving set. The spec ends with the task list it will
file, and the tasks are filed only on the filing yes, parked
under `Session pending` so the review inbox never sees them
before the operator has. Both incidents: [`history.md`](history.md).

When you do write one, it goes at the **worktree root**, never
under a repo-shaped path, named
`<issue-number>-<topic>.md` — a bare number; the literal token
`ENG-` is not part of the filename.

**You do not commit it.** If the operator decides the ratified
spec should live in the repo for the longer term, that commit
is a **follow-up worker task** — file it in Linear like any
other repo-bound work.

Two things follow from the file being working state rather than
an artifact:

- **Say its path in plain text the moment it exists**, so the
  operator can open it in a real editor. This is a hard
  requirement of the process, not a courtesy — the whole gain
  is that they edit faster than they answer questions, and they
  cannot edit a path they were never told.
- **Nothing is lost when the worktree goes.** Whatever mattered
  is in Linear by then. If that is not true, the fix is to
  write the Linear task, not to protect the file.

### The loop: two stages, spec then tasks

Both stages are **mandatory** for a design, file or no file (a
survey's empty list skips stage 2).

**Stage 1, the spec:**

1. **Write the design** — for a design, round zero's outline first
   (see "Spec trees"), then, once its altitude is answered, the spec file or
   the governing issue's spec section (below) — **ending with the
   task list it will file**, under the heading **Tasks this session will
   file**, sequenced so the fleet stays up and naming any task that changes a
   file under every live session, with how it avoids an interruption
   (`plan-sessions-and-gates.md` → "The fleet stays up"). **Every write to a
   spec or outline file, the first outline's too, ends in
   `spec_markers.py fold <spec> --issue ENG-<n>`** (no `--answered`), so the
   first read-back is a diff, not a whole read; a design with no file writes
   through `linear_issue.py spec`. Say where it is, in plain text, the moment it
   exists: in this tab **and** in a message to the live scheduler and curator,
   each if running.

1. **The operator edits it directly**, in a real editor or as
   comments on the issue, between turns.

1. **Read it back exactly once** per round and fold their edits
   and comments in place; repeat until the operator says the
   spec is agreed. A spec **file** is read back as a **diff** (a
   design in the issue body is read with the issue, as before).
   Their comments on the issue come through the same zero-echo
   spill as at bootstrap, with `--since-file <scratch>/<spec>.seen`
   so a round reads only the new ones (`no new comments` otherwise),
   then a slice read, never the MCP comment list.
   Fold their inline notes by id: `spec_markers.py comments <spec>`,
   then `resolve <spec> --drop <id> --pairs <file>`, never a rewrite.
   The pairs file is JSON `{id: replacement}`, `""` dropping the
   marker: `{"c9f2a1e": "Use the cache.", "c4b07d3": ""}`.
   Since every agent write ends in `fold`, the diff is only their
   edits. After folding, one call strips the answered markers (by
   inline or index line), checks, snapshots and replaces the spec
   section (below). A changed-on-disk notice after it is `fold`'s own
   strip, snapshotted once the check is clear; a failed check says
   `snapshot NOT taken`, so fix it and fold again.

   ```sh
   python3 .claude/tools/spec_markers.py diff <spec>
   python3 .claude/tools/spec_markers.py fold <spec> --answered <line> \
     --issue ENG-<n>
   ```

   **Pass no `--store`**: the snapshot then lands in `<scratch>`,
   which survives a park.
   **On a resume, the first read-back is the same `diff`**, never a
   whole read or a modified-time guess.

**One durable copy, replaced in place.** The design's Linear copy
— a spec file's, or the design itself when there is no file — is
**one** `# Design spec` section of the governing issue's body,
which each round's `fold --issue` replaces whole, zero echo, only
from a clear check (a design with no file: `linear_issue.py spec`).
The first call appends the section; every later one replaces it, so
at agreement it *is* the agreed spec and nothing else is posted —
no comment, no second copy. **Never append a draft** to the body
(`append` is for notes): appended drafts plus an agreed-spec comment
left three copies on one issue and grew another body to 74k, each
paid again on every later read or echo.

**Stage 2, the tasks: run `ratify-staged`** — first cross-check the
proposed edges with the curator (`linear-filing.md` → "Proposals and
human-placed edges"); a task that adds a Postgres test is written to
`ci-checks.md` → "What each place proves about Postgres". Then the filing
ask with the proposed edges, the filing into `Session pending`, the
checkbox review rounds, the one batch to Todo and the close gate.
A no to the filing ask returns to stage 1. (A survey's empty list
skips this stage; see "Work shapes".)

**A session that cannot reach the operator parks** at In Progress
before the filing ask, In Review after it, the spec written to the
issue first (`closeout.md`).

**One read-back per round is the budget.** Re-reading the file
to check whether it changed is the failure mode: a spec is
consulted many times across a session, and each full read buys
it again. Grep it, or read the section you are amending.

**In stage 1, `AskUserQuestion` is reserved for calls that must
be answered before the spec can be drafted at all** — a fork where both
branches produce entirely different documents. Everything else
goes in the file as a marked open item, because **the operator
edits faster than they answer serialized questions**. That is
the whole reason this process exists, and **turns are the
cost**: four file rounds are far cheaper than forty questions.
The altitude is not such a call: it is round zero's marked item.

### Mark open items so they are greppable

Every open item carries an explicit marker, and **settled text
carries no marker at all**:

| Marker           | Means                              |
| ---------------- | ---------------------------------- |
| `NEEDS-CONFIRM`  | a decision to ratify or overrule   |
| `NEEDS-FEEDBACK` | input wanted, no decision proposed |

Each open item is **listed and inline, both**: an **index of
the open items at the top of the file**, pointing at the marked
sections, so the operator sees the whole ask before reading
anything, **and** the marker itself where the input is wanted.
Searching for `NEEDS-` then walks every one of them in order.
An entry's `§N` or `#anchor` must name the section the
marker's **own line** sits in (or one enclosing it): a real
reference binds, so one naming a sibling fails the check
even when the entry's text matches. An index names sections,
one entry per marker, never a bare item number:

```markdown
- §3 Rollout order — NEEDS-CONFIRM AUD first
- §5 Pricing — NEEDS-FEEDBACK which basis source?
```

A spec or outline file's section heading is two pound signs, a
space, the **bare number**, a full stop and the title
(`## 3. Rollout order`), never a section sign, so the operator can
jump to a section in the editor by typing the pounds and the number;
in the tab and in messages point at one as `§3`, as the index above
does.

A spec or outline file is **wrapped at 80 columns**, a code
span never split (`rewrap.py <spec> --line N`). **Before
announcing any draft** — in this tab or by message — run the
check (markers and wrap), and fix what it names first:

```sh
python3 .claude/tools/spec_markers.py <spec-file>
```

**The no-marker-on-settled-text rule is the substantive half**:
a first read-back once tagged edited regions, and a marker
meaning "I changed this" hid the ones meaning "I need you here".

### One round's asks: questions first, then ticks

A round asks two kinds of thing, each capped for **one round**, never
the whole spec: **questions**, the inline markers
(`spec.max_open_items`), and **ticks**, the unticked `- [ ]` boxes
outside fences and the index (`spec.max_ticks`); a ticked box asks
nothing. Over either cap the check fails, naming the count and the cap;
at the cap is clear.

- **Questions first.** A design's early rounds are its questions; a
  section's boxes appear the round after its questions are answered.
  The check fails a section holding a marker and an unticked box both.
- **What earns a tick**: one box per concrete detail the operator could
  overrule alone (a type's shape, one enum variant, one method's
  contract). Boxes are never merged to pass the count, and a decision is
  never demoted to unboxed prose to pass it; only a restated consequence
  of a ticked item goes unboxed.
- **Over the cap, hold sections back.** The round carries boxes for as
  many sections as fit, in dependency order. Each held section keeps its
  decision paragraph and the line `Ticks: a later round`; a section
  larger than the cap splits at a sub-heading. Nothing is cut.
- **The task boxes get a round of their own, the last.** A round carries
  spec boxes or task boxes, never both: the section headed **Tasks this
  session will file** (a spec under the old "Tasks this spec will file"
  heading is still read) is asked only once every other box is ticked and
  every comment folded, since the tasks memorialize the rest of the spec.
  A fold that changes the spec after the task round re-opens the task
  round. The check refuses a mixed round; task boxes count toward
  `spec.max_ticks` like any other.
- **A ticked box the session later changes** is unticked again and named
  in the announcement.
- **A design with any box uses a spec file**, never the issue body
  alone, since the check reads only a file.

### A message mid-review restates the state

Assume the operator has not looked at the session since last giving
feedback: they tend other sessions while a round waits. So **every
message from another session that makes you print to the terminal or
update a file** ends in a full printout, unasked, in this order:

1. **One line** naming the sender and what it changed.
1. **Where the round stands.**
1. **What is new** since the operator's last feedback (before any
   feedback, since the session began), each item marked `(new)`.
1. **What the operator must look at or do now.**

The printout **stands alone**: it replaces every earlier review request
(an announcement, a tick ask, an `AskUserQuestion`) and never points
back to one for the list. A message that changes nothing and prints
nothing triggers none, and the kinds that change nothing in the spec
are answered in **one line, no printout**: a peer's cycle notice or
new address, a hold or ready that does not touch the spec, a relay of
a ruling already applied. This binds plan sessions only.

### Spec trees: outline first, break down when due

**Round zero.** A design's first round is an **outline, not a spec**: its
sections with one paragraph of intent each, a proposed **altitude** (one
item-level spec, or an overview plus named child designs) and the open-items
index with inline markers, the altitude among them. It is a file at the worktree
root, about a page; announce its path and stop, with no question dialog for the
altitude. Outline rounds edit it in place and are not counted. Once the altitude
is answered the same file becomes the spec and the count starts
(`spec_markers.py reset-rounds <spec>`); an unanswered altitude is asked again,
never assumed. An overview stays at decision level, its task list mostly child
designs. A survey is unchanged.

**Break-down, reading down, writing up and freeze** are in
[`spec-trees.md`](spec-trees.md): read it on `BREAK-DOWN DUE`, in a
child design, or before appending findings to a parent.

## Required artifacts

These belong in the **deliverable** — the Linear tasks, the
spec file, or the findings record — never only in the
conversation. **A design** carries
all three below. **A survey** requires its **sources** and its
**not-found list**, and carries the three below only where it
recommends something.

- **The gap between current and intended state** — stated
  plainly, in the system's own terms.
- **An explicit enumeration of failure paths** — how this
  goes wrong, not only how it goes right. A design conclusion
  without one is an opinion.
- **The rejected alternatives, with the reason each was
  rejected**, so the next session to raise one finds it
  already argued.

## Scope posture

<!-- render:begin pr-target -->

**The planned PR size is the dev config's, one value per kind of task**: read
the first for a Claude task (a title carrying the `Claude:` token), the second
for any other, and plan each PR at or under it:

```sh
python3 .claude/tools/dev_config.py get breakdown.pr_target_lines_claude
python3 .claude/tools/dev_config.py get breakdown.pr_target_lines_product
```

It binds when work is planned, never on a PR in flight, and no session asks
about size at review or whether to review, split or go on: a PR past it goes
into the regular review. A task's `**Estimate**` line past its value is said to
the curator, who decides whether it splits before it starts.

<!-- render:end pr-target -->

State one, and commit to it, at the top of the conversation:
**hold**, **expand**, or **cut**. Default it from context —
what the operator asked for and the board's current direction
— and say which you took.

An unstated posture defaults to hold by inertia, which is how a
design conversation becomes a status review. (Per-issue scope
challenge at staging time is `schedule`'s.)

## Close-out

**The close-out is its own branch: read [`closeout.md`](closeout.md) whole,
once** (a close uses all three headings): "four states" for a state write or a
filing / review / close yes (never self-marked Done); "hand off through two
channels" for the handoff, the close ask, a park and a wind-down message;
"Lifecycle" for the close tool, the spec line and the leftovers ledger, whether
the close ask ends in Done or a park.

## A note on the shared substrate

`schedule` and this skill share most machinery — the model tier,
the document conventions, the write-mangle rules, context
economy — and differ in the **briefing** (the duty list and
what each may write) and the **launch directory** (`schedule` the
base repo, this a temporary worktree). Verbatim overlap lives
in `make render-skills` regions; the launchers are one helper
(`_dropset_session`), differing in session name, initial prompt and
worktree tag.
