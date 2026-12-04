---
name: architect
description: Run an architect session, launched with `issue <n>` on its `[Architect/…]` governing issue — the one read-only advisor verb, whose body sets its shape (design, survey or audit) — is the thing on the board the right thing to build? Bootstraps from the Planning document only. Two reviewed stages: a spec (an optional file the operator edits in place, NEEDS- markers on open items) ending in the task list, with nothing filed before the operator's yes; then the tasks, filed Backlog plus the `Session pending` milestone and ratified per task through the shared `ratify-staged` skill, moving to Todo in one batch on the operator's final yes. Makes no scheduling writes of its own: it files its own tasks, places only the edges the filing yes ratified, and moves its own issue to In Review, then hands conclusions to planning through the Planning document's notes and a direct message. Runs in a temporary worktree but is READ-ONLY toward the repo — no commits, no PR.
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
into it, its survey and audit work now the shapes below.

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
copy of live work**; an open PR protecting it was superseded on
2026-09-14 by **durable state in Linear**. So if you reach for
`git commit` or `gh pr create`, the answer is a Linear task.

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

<!-- render:begin board-tool-shapes -->

**Board-tool call shapes** — copy whole, never probe `--help`:

```sh
python3 .claude/tools/board_batch.py state --id ENG-<n> --state '<State>'
python3 .claude/tools/board_batch.py list --state Todo --compact
python3 .claude/tools/board_batch.py edges --pairs <file>
python3 .claude/tools/board_batch.py edges --blocker ENG-<a>[,…] \
  --blocked ENG-<b>[,…] [--remove]
python3 .claude/tools/board_batch.py inherit --from ENG-<n> \
  [--parent-children] [--strike-child ENG-<c>] [--strike-target ENG-<t>] \
  [--strike-pair ENG-<a> ENG-<b>] [--no-parent-edges]
python3 .claude/tools/linear_issue.py read ENG-<n> --out <file>
python3 .claude/tools/linear_issue.py comments ENG-<n> --out <file> \
  [--grep '<re>']
python3 .claude/tools/linear_issue.py append --id ENG-<n> --file <file>
python3 .claude/tools/linear_issue.py create --body-dir <dir> \
  --state Backlog [--milestone 'Session pending'] \
  [--parent ENG-<n>] [--claude-urgent]
python3 .claude/tools/linear_patch.py patch --ops <file> ENG-<n>
python3 .claude/tools/session_dispatch.py [--wait <min>] \
  [--kickoff <n>=<file>] issue <n>
```

`--compact` lists id, priority and title, no blocked-by lists: the
read for building an edge file. `--pairs`: a JSON list of
`{"blocker": "ENG-<a>", "blocked": …}`.
Comma-listed or repeated, `--blocker` / `--blocked` place their
product, existing edges skipped. `inherit` bare
prints the preview line; `--parent-children` places the set, every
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

Read **the Planning document** (`LINEAR_PLANNING_DOC_ID`) by section, plus the
architect slice of the committed rulings and standing decisions,
`python3 .claude/tools/rulings.py --verb architect` — never the whole file; a
ruling in question is `--ruling <n>`. This is the non-negotiable read — strategy
direction, settled decisions, the vocabulary the operator uses. Arguing
architecture without it re-derives settled ground.

```sh
python3 .claude/tools/planning_doc.py --section '^Current direction$'
python3 .claude/tools/planning_doc.py --grep '<n>|<parent>' \
  --within '^(In-session notes|Notes for the next planning session)'
```

The notes sections are read **only by that grep** (no parent:
`'<n>'` alone — an empty alternative matches every line); the
three-section read measured 69–89KB, spilled, for three or four
lines. Never `get_document` or the whole body; a board-state
section a design turns on is one `--section`.

The governing issue's **comments** are spilled, never listed. The
MCP comment list is not used for a governing issue: its whole
payload lands in context and is replayed every later turn
(measured 10–12.5k a session, up to about 75k characters on a long
thread). Spill them, then slice-read only what the work needs:

```sh
python3 .claude/tools/linear_issue.py comments --out <file> ENG-<n>
```

It prints the count and size alone; read the file only when the
count is non-zero, and then by `Grep` plus a slice.

That is the whole bootstrap, plus a child design's read of its parent's spec
section (see "Spec trees"). **No Backlog read, no parked counts, no audit
heartbeat, no folds, no PR checks.** Those are bookkeeping duties and they
belong to `schedule`. Booting is roughly **twenty times cheaper** than
`schedule`, and every token not spent on board state is left for the thinking.

## Work shapes: design, survey, audit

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
   file** at the worktree root, never the scratchpad first. A
   survey fan-out returns **bounded summaries**: each sub-agent
   writes its full findings to an appendix file and ends on at most
   ~300 words, one line per finding (slug, severity, one-line
   claim, appendix heading), deduped against the sibling lenses its
   brief names; slice an appendix only by that heading.
1. **Audit** — the body names one audit-registry target. Run
   `audit-scope`, which **governs wholesale**: no spec loop, the
   findings filed staged, the issue held In Progress while the
   findings loop is open, entry to `ratify-staged` at the review
   rounds. The audit shape may skip the rulings read at bootstrap.

A body naming an audit-registry target is always an audit. Every
limit below — no scheduling writes, nothing on another issue,
never self-marking Done — binds the survey and audit shapes too.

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
  `[Operator]` for an item the operator executes by hand
  (`docs/conventions/linear-automation.md` → "The issue token").
- **Its own governing issue's state**, In Progress → In Review
  at handoff. Never Done — that is the operator's. This is the
  only state write the session makes on its own judgment.

If no number governs the thread yet, **ask which issue governs**
rather than picking one: which issue a design hangs off is the
operator's call, and a self-created umbrella is board structure
the monopoly reserves. That is a legitimate pre-draft
`AskUserQuestion`.

**It never moves a task to Todo on its own judgment.** The one
Todo write is `ratify-staged`'s batch at the end — every filed
task ticked and uncommented, the whole set moved at once on the
operator's final answer (ruling 12's carve-out), the review's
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

The board's writes stay with the curator, its one writer (`schedule`
ruling 2): two sessions writing the board recreate the conflicting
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
  `docs/conventions/sub-agent-brief.md`, with a named path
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
ratifying: on 2026-10-19 a session filed seven tasks and handed
off without the operator ever seeing the design.

**Nothing is filed during the spec stage.** The 2102 shape filed
tasks as the design settled; it retired because the operator then
reviewed a moving set. Now the spec ends with the task list it
will file, and the tasks are filed only on the filing yes, parked
under `Session pending` so the review inbox never sees them
before the operator has.

When you do write one, it goes at the **worktree root**, never
under a repo-shaped path (ruling 12), named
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
survey's empty list skips stage 2; an audit follows `audit-scope`).

**Stage 1, the spec:**

1. **Write the design** — for a design, round zero's outline first
   (see "Spec trees"), then, once its altitude is answered, the spec file or
   the governing issue's spec section (below) — **ending with the
   task list it will file**.
   Say where it is, in plain text, the moment it exists: in
   this tab **and** in a message to the live scheduler and curator, each
   if running.
   A task that adds or changes a model rate carries its verified list
   prices and their source (`docs/conventions/linear-automation.md` →
   "A rate-change task carries its verified prices").

1. **The operator edits it directly**, in a real editor or as
   comments on the issue, between turns.

1. **Read it back exactly once** per round and fold their edits
   and comments in place; repeat until the operator says the
   spec is agreed. A spec **file** is read back as a **diff** (a
   design in the issue body is read with the issue, as before).
   Their comments on the issue come through the same zero-echo
   spill as at bootstrap (`linear_issue.py comments --out`), then
   a slice read, never the MCP comment list.
   The order is **write, then snapshot, then diff**: snapshot after
   every write of your own, so the diff is only their edits — a
   diff before the snapshot counts your own write as a round:

   ```sh
   python3 .claude/tools/spec_markers.py snapshot <spec>
   python3 .claude/tools/spec_markers.py diff <spec>
   ```

   The diff never advances the snapshot; fold, then snapshot again.
   A whole read-back measured about 15k a round on a 1,000-line spec.

   **Pass no `--store`**: the snapshot then lands in the worktree's
   git-ignored `.claude/scratch/`, which survives a park, as must the
   sub-agent brief and any helper script — never the scratchpad,
   lost at a park by three sessions.
   **On a resume, the first read-back is the same `diff`**, never a
   whole read or a modified-time guess.

**One durable copy, replaced in place.** The design's Linear copy
— a spec file's, or the design itself when there is no file — is
**one** `# Design spec` section of the governing issue's body,
which each round replaces whole, zero echo:

```sh
python3 .claude/tools/linear_issue.py spec --id ENG-<n> --file <spec>
```

The first call appends the section; every later one replaces it, so
at agreement it *is* the agreed spec and nothing else is posted —
no comment, no second copy. **Never append a draft** to the body
(`append` is for notes): appended drafts plus an agreed-spec comment
left three copies on one issue and grew another body to 74k, each
paid again on every later read or echo.

**Stage 2, the tasks: run `ratify-staged`** — the filing ask with
the proposed edges, the filing into `Session pending`, the
checkbox review rounds, the one batch to Todo and the close gate.
A no to the filing ask returns to stage 1. (A survey's empty list
skips this stage; see "Work shapes".)

**A session that cannot reach the operator stops at In Review**,
its tasks not yet filed or still parked, the design written to the
governing issue's spec section first (`linear_issue.py spec`) so a
spec file is never the only copy.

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
designs. A survey and an audit are unchanged.

**Break-down.** The marker check reports lines, open items and
rounds against three runtime knobs (`DS_SPEC_MAX_*`). On
`BREAK-DOWN DUE`, the next announcement leads with a
`NEEDS-CONFIRM` break-down proposal atop the spec: which
sections become child designs, and the decision paragraph each
leaves behind. On the operator's yes, cut each to that
paragraph, make its full text a child design's brief in the
task list, snapshot, and reset the count. On a no, record one
line in the spec (declined, date, counts) and propose again only
when a different knob trips. The limits bind every level.

**Reading down.** A child (or a task built from the parent)
reads the parent's `# Design spec` section, then every findings
block after it (`linear_issue.py read --out`, then slices, never
the whole body), no higher ancestor unless a question turns on
it. A finding beats the spec, a later finding an earlier one.

**Writing up.** A parent's spec is presumptive; a parent that has filed children
is Done, never reopened, and a child never edits its spec text. Once the child's
spec is agreed, `linear_issue.py append --id ENG-<parent> --file <findings>`:
one block headed `# Findings from child design <n>, <date>`, each finding a line
or two naming the part of the spec it refines or changes and the sibling designs
or filed tasks it touches, by number, bodies unread. It lands after
`End of design spec.`, beyond a `spec` replace, and `spec` refuses a closed
issue. A higher ancestor's change is appended to that ancestor the same way;
name the numbers in the handoff. It is the one write on another issue, never its
state, title or edges. Findings outgrowing the spec call for a new design that
rewrites it.

**Freeze.** Frozen is computed, never written, and Done is not
frozen: `spec_tree.py status ENG-<n>` prints frozen or open.

## Required artifacts

These belong in the **deliverable** — the Linear tasks, the
spec file, or the findings record — never only in the
conversation. **A design** carries
all three below. **A survey** requires its **sources** and its
**not-found list**, and carries the three below only where it
recommends something. **An audit** carries what `audit-scope`
requires.

- **The gap between current and intended state** — stated
  plainly, in the system's own terms.
- **An explicit enumeration of failure paths** — how this
  goes wrong, not only how it goes right. A design conclusion
  without one is an opinion.
- **The rejected alternatives, with the reason each was
  rejected**, so the next session to raise one finds it
  already argued.

## Scope posture

State one, and commit to it, at the top of the conversation:
**hold**, **expand**, or **cut**. Default it from context —
what the operator asked for and the board's current direction
— and say which you took.

An unstated posture defaults to hold by inertia, which is how a
design conversation becomes a status review. (Per-issue scope
challenge at staging time is `schedule`'s.)

## Close-out

**The close-out is its own branch: read [`closeout.md`](closeout.md)
before you hand off** — the governing issue's three states (never
self-marked Done), the close tool and the two-channel handoff.

## A note on the shared substrate

`schedule` and this skill share most machinery — the model tier,
the document conventions, the write-mangle rules, context
economy — and differ in the **briefing** (the duty list and
what each may write) and the **launch directory** (`schedule` the
base repo, this a temporary worktree). Verbatim overlap lives
in `make render-skills` regions; the launchers are one helper
(`_ds_session`), differing in session name, initial prompt and
worktree tag.
