<!-- cspell:word basenames -->

# Linear filing: fields and edges

What a filer writes onto an issue beyond its prose: the fingerprint
field and the filing conventions, and the rule that no automated writer
files a blocking edge (one scheduler exception aside). Split out of
[`linear-automation.md`](linear-automation.md), which keeps the rest:
the destination, the access paths, the session state machine, the title
tokens and the PR-body tag rule.

## Structured filing fields

Every filed issue carries one machine-readable field the automation
reads back, on top of the human prose — `**Fingerprint**:` — and a
task that grows a size-limited file a second, `**Grows**:` (and an
optional `**Servers**:`). Keep the
field **names** stable: the filing skills emit them, the dedup probes
match on the first and the curator's review reads the second. Each has
its own section below.

**No `**Touches**:` field.** No filing emits a path-glob scope line; do
not reintroduce one or the collision machinery that consumed it. An old body's
`**Touches**:` line stays as inert history: `merge_tasks.py` carries it
through a fold (emitting the union only when given globs) and tolerates
its absence. Content-based judgement in a scheduler session
reconciles overlap; its coverage is unmeasured, an accepted trade since
a spurious edge costs more than a missing one.

## The fingerprint field

`**Fingerprint**: <domain-token>:<slug>` — the dedup key the filing
skills match on so a finding is never refiled. One line per finding (a
merged issue carries several).

**The first token is a dotless domain token, never a bare
`name.ext`.** Write `feeds-http:get-json-response-size-cap`, not
`http.rs:get-json-response-size-cap`. Linear's writer **linkifies a
hostname-valid basename**: a line beginning `http.rs` was stored as
`[http.rs](<http://http.rs>):…`, corrupting the key. Underscores are
invalid in DNS labels, which is why most multi-word snake_case
basenames survived by accident while short ones (`http.rs`, `app.rs`,
`main.rs`, anything ending `.io` / `.sh` / `.md`) are the hazard
class. Derive the token from the path instead of the basename — it is
more legible anyway, since `http.rs` alone does not say *whose*.

**Do not escape it with backticks instead.** A code span dodges the
linkifier but reintroduces two worse problems: it is a poor `patch`
anchor, and it can come back corrupted from a wholesale document
rewrite (see `linear-patch.md` → "Anchors must match the *stored*
text"). One prescribed form keeps the dedup search single-shaped;
two would not.

**What actually breaks is search, not a parser.** Dedup is done by a
filing skill **searching issues** for the key, so a mangled
fingerprint degrades that search rather than crashing anything. The
rule stands regardless: a key that cannot be found is a key that does
not dedup. (`trim_levers.py` now refuses a dotted domain token
outright, so at least that pipeline cannot store a corrupted key.)

**The fingerprint search *is* the dedup probe — don't read bodies.**
Measured: a fingerprint search answers "does an issue already cover
this?" for ~200 tokens against **8.4k** to read the body, and answers
it more reliably, since skimming a long issue for a half-remembered
claim is exactly where a duplicate slips through. Two sessions instead
paid ≈5.6k and ≈3.0k for dedup searches returning full issue objects
— truncated descriptions, project / team / assignee ids, timestamps —
to settle a yes/no. So: search the key, cap `limit` at what a human
would actually scan (~5), request the narrowest field set, and read a
body only when the decision genuinely turns on surrounding text.

**Search resolved and archived issues too, not just open ones.** A
lever or finding that was **rejected** is closed *with its reason*,
and dedup-against-resolved is what makes that rejection stick. Nine of
thirteen mined session entries carried an explicit "do not mine this
as waste" note, several written only because an earlier pass had
re-proposed the very thing on intuition. An open-only dedup search
re-opens every one of those arguments.

**Locate a sibling issue by identifier or fingerprint — never by a
broad listing.** Making the narrow lookup possible is what this field
is *for*, so falling back to a wide list throws the field away: one
session returned **ten full bodies** to find two siblings. Search the
key, not the topic.

**And never re-fetch a body that has already been echoed.** The same
session followed that listing with a `get_issue` for a body the
listing had just returned — paying twice for one payload. The zero-echo
writers print one line, never the body (`linear-patch.md` → "Partial
edits — the `patch` argument"), so hold the copy already spilled.
For a long body, spill it once with
`linear_patch.py read --out <file>` and slice the file thereafter
rather than re-reading the field.

## The Grows field

`**Grows**: <path> +~<bytes>` — written only on a task that adds text
to a **size-limited file**: `CLAUDE.md`, a skill entry file
(`SKILL.md`), or a bounded file (every `.md` under `docs/`, every other
markdown file under `.claude/skills/*/`, `.claude/shared/*.md`), each
capped at 32,000 bytes (a frozen product doc at its ceiling, so any
growth there fails). One entry
per file, comma-separated; a task that only moves or removes text
omits it. In review the curator runs `skill_size.py --utilization`
and names, beside the task, any file the stated bytes would leave
above 95% of its cap. The operator's tick decides; filing refuses only a
malformed line. The shape's one source is `grows_field.py`:
`linear_issue.py create` checks it, and a fold batch and a merged
survivor sum it per path. The write-mangle rule binds it: each path
holds a directory, never a bare hostname-valid `name.ext`
(`./CLAUDE.md`).

## The Estimate field

`**Estimate**: ~<n> changed lines` — one line on every filed task, written by
whoever files it, beside the fingerprint. It records how large the task is
expected to be, so the planned PR size for its kind
(`breakdown.pr_target_lines_claude` for a `Claude:` title, else `_product`;
`context-economy.md` → "The line band") can be checked before the task starts.
Whoever appends a part to a task updates the line in the same write. The filing
tools write it too: a trim batch (its `**Part estimate**:` lines; 40 for a
lone part with no size) and a
dependency-bump task (10 per advisory) end in one summed line, and a merge fold
sums the bodies' lines into the survivor's. A later advisory appended to a
dependency-bump task is the exception, since that append is text only and leaves
the line as filed. An estimate past the target is said to the curator, who
decides whether the task splits before it starts; the target is its kind's value
and does not change per task. Filing refuses a malformed line
(`linear_issue.py` `check_estimate`) and a multi-part body's missing per-part
sizes (below), never a large one.

**Size each part, then sum.** A task of two or more parts (one
`**Fingerprint**:` each) sizes **every part** before the total: each carries
`**Part estimate**: ~<n> changed lines, ~<t> in tests`, `n` counting the tests
and `t` their share, and the `**Estimate**` line is the sum of the `n`. A
whole-task guess drifts (the 12-21 digest measured +102% over 21 PRs, the
split ruled after the code). Estimate each part from its own edit list, new
Rust at formatted size. The `linear_issue.py create` command, on a
`--body-file` or each `--body-dir` file (a ratify-staged filing step too),
refuses a multi-part body with a missing part line, a `t` over its `n`, or a
total that is not the sum (`estimate_field.check_parts`); `append`, and the
bump and trim writers, which size their own parts, are not held to it.

## The Servers field

`**Servers**: <name>, <name>` — optional, written when a task plainly needs
a documentation server its role's default set lacks. A name is a configured
MCP server name with no dot (`aws-docs`, `kraken-docs`); a first launch
copies the line into the session's record (`mcp-server-sets.md` → "MCP
server sets"). **A task or design touching the AWS templates, the deploy
tools or the AWS conventions carries `**Servers**: aws-docs`**: no role
default names an AWS server, so the filing skills add the line at filing
time. Like the other fields it never starts with a bare `name.ext`.

## The Reviewer concerns block

A filing with nobody to ask runs a review pass first (the `review-filed`
skill, from `linear-task` and `trim-context`). What the pass cannot settle
travels on the new Backlog issue under `## Reviewer concerns`, whose first
line says it is a reviewer's record for the operator and that the task agent
does not act on it. Each rendered entry has three parts: the finding, its
evidence line and the session's answer, with the proposed replacement when
there is one. A pass that did not complete, or a brief both would drop, gets a
hand-written line instead.

**The author never changes a reviewer's entry.** The curator's ask prints the
block in that task's checkbox, cut to fit with a pointer to the body, and the
operator answers it there: a tick sends the task to Todo as written, a comment
holds it as usual. There is no second gate. Text added to such a body later
goes in under its own heading, so it never reads as part of the block.

Only those two call sites run the pass. A part folded into an existing issue,
a duplicate's amend and every other `create` do not, the auditor's direct ones
(`audit`'s own, `trim-context`'s recorded rejections) included.

## Dependency bump tasks

The auditor files them daily with `deps_bumps.py`, from the advisory list the
startup pass writes; it bumps nothing itself. Only a live **high** or
**critical** advisory with a patched release files: one with no fix is listed as
awaiting a fix, and lower bands stay a count. **One task per ecosystem** (Rust,
JavaScript and the pinned GitHub Actions, the three scanned; Python takes its
own once a scanner exists), never across them: Backlog, no milestone, High, or
Urgent when it holds a critical, under a `[Task/Bedrock]` title with no
`Claude:`. Each advisory is a part carrying
`**Fingerprint**: deps-<ecosystem>:<advisory id>`; a repeat files nothing, and a
new one is appended to the ecosystem's Backlog task, or filed as a fresh task
when the open one is past Backlog (its body is frozen). A critical joining a
task below Urgent goes to the curator as a proposal, never a write. An ignore
entry (in the audit's local ignore store) carries `until YYYY-MM-DD: reason`,
both required by the tool at load; past that date it is due and files like any
other. **Declining a bump is an ignore entry, never a canceled task**: a closed
one does not count for dedup, so the next development session refiles it. An
ignore still needed at its expiry is renewed by re-dating it, on the operator's
word.

## Overlap is a cluster, never an ordering

When a scheduler session judges that two issues will edit the same code,
the conclusion it records is a **cluster** — the issues that collide on
one shared area — never an ordering (the scheduler's overlap edge
aside: "Blocking relations"). A cluster is the candidate set for
"these would land as one PR", which is what the merge-group proposal
step consumes.

Group **per shared area, not by connected component.** Coupling chains
through shared files, so the transitive reading is worthless (computed
that way, it once collapsed 25 of 27 open issues into one cluster).
Clusters therefore overlap — an issue appears under every area it
touches.

And a cluster is **not** a chain of edges: overlap turned into `blocks`
edges grows giant serial chains with an arbitrary orientation. A
cluster carries the same information without asserting an order nobody
decided.

## Fold coupled findings into one issue

A filing should yield the **fewest coherent PRs**, not one issue per
finding — subject to the session bound below. When a run turns up
multiple findings, fold together every set that would sensibly land as
**one PR** and file each set as a single issue — *before* the dedup check
and the `save_issue`.

**"Fewest" is bounded by what a SHORT session can carry** (roughly 4–5
findings, and the line band in
`docs/conventions/context-economy.md` → "Session length is itself a cost
lever"). A coherent set larger than that splits into **sequential** PRs
rather than one oversized issue; coherence governs what may be
*separated*, never how large one unit may grow.

The bar is **same-PR coherence**, not same-file: fold findings that
share a subsystem, crate, or language-domain and that a reviewer would
naturally review and land together. So every doc-/comment-freshness fix
across the run → one issue; every low-risk refactor within one crate →
one issue. This is wider than "same file or symbol" and spans **every
finding a run turns up**, not only findings in one file.

A folded issue keeps **every** finding's own `**Fingerprint**:` line
(one per line, so per-finding dedup still matches).

**The coherence floor — do not fold across deploy units.** Never merge
findings a single PR can't sensibly review or land as a whole: different
apps, languages, or deploy units stay apart. A TUI Rust rendering fix, a
frontend TS hook fix, and an on-chain program refactor are **three** PRs,
not one — even though all three are "cleanup from the same run".
Fold *within* a coherent PR boundary; never across one. "Aggressive"
means minimize PR count up to that floor **and up to the session bound
above** — never build a mega-PR past either, incoherent or not.

**The `Claude:` meta class is size-bound too** (operator rule,
2026-09-11). Claude meta work folds into **small themed batches of
roughly 4–5 parts**, and several may be open and worked at once. So
`merge-tasks`' oversized-survivor warning fires on this class exactly as
on any other, and the `schedule` skill's fold doctrine states the form:
small themed batches, no edge, **no in-flight gate**. Meta batches
contend on the same skill files, but serializing them into one
unbounded batch buys the quadratic session cost to avoid a rebase that
costs cents in a short session.

The **coherence floor** is untouched and still binds: meta work never
folds together with product code, and a set that must land as one PR is
never scattered — it splits into *sequential* PRs rather than growing
past a short session. The split recommendation likewise stays in force
for **product** issues.

## Blocking relations

**No automated writer files a blocking edge**, semantic ones
included: not a filing skill (`linear-task`, `trim-context`,
`merge-tasks`, `schedule`). The one exception is the scheduler's
overlap edge on an Urgent `Claude:` task (below).

**Where they *are* placed: where a human ticks or says yes.** A
blocking edge expresses semantic rollout ordering, so it is placed only
where the operator is actually deciding it. That is the whole of the
exception: not "a skill that is allowed to", but "the place a human
does it". **Two such places** carry the human-placed form:

- **An advisor session's filing ask** (`ratify-staged`): the operator's
  in-tab yes to a named chain of proposed edges, each with its reason,
  ratifies them with the tasks, and the session places exactly those —
  an edge the answer strikes is not placed. These are creation-time
  edges on the session's own new tasks (or onto an existing issue the
  yes named), ratified in the tab that holds the design.
- **The curator's in-tab tick** (`curate`): each proposed edge is one
  checkbox with its reason, and the curator places exactly the ticked
  ones. An unticked proposal is not placed, and not
  re-asked unless its evidence changes.

Each is the human-placed form executed, never an automated filer
deciding one.

**One edge writer on the live board: the curator** (2026-12-02). Every
edge on an issue already on the board — placed, re-pointed or removed —
is the curator's write, on the operator's tick. Its one edge write with
no tick is a mid-flight split's re-point to the chain's tail
(`linear-curator-procedures.md` → "The curator's branch procedures"),
which preserves the meaning of edges a human already placed.
The scheduler writes no edge, save the pinch and its overlap edge: it
**proposes** one by message (`linear-curator.md` → "The scheduler's
proposals").

**A dispatch hold is an edge too** (operator ruling, 2026-10-08). The
Next view means *dispatchable right now*, so an unblocked Todo issue
held behind an in-flight surface, recorded only in the Planning
document, is a lie in it. A hold is a blocking edge on the in-flight
blocker, and the held issue shows as Blocked. An edge may mean semantic
ordering **or** a dispatch hold. The scheduler proposes a hold and
withholds the row; the curator places it on the operator's tick, and
removes one the same way (a completed blocker stops blocking on its
own, so only a re-sequence needs it).

**The scheduler's overlap edge** (operator, 2026-12-07) is the one unticked edge
an automated session writes that adds a new ordering. Unblocked Urgent `Claude:`
tasks launch oldest first (`board_batch.py launch`), and an unseen hold breaks
that order: when launching one would force a rebase on a live session, the
scheduler places the edge from that session's issue onto it, notes it and
messages the curator, and removes none by hand. What Next shows is what will
launch. Every other row's overlap, a real dependency and a spec tree's edges
stay as above.

**An overlap edge is released by issue state alone**, never by its blocker's PR
merging: the held row waits for the blocker's Done.

**There is no standing edge class.** Small meta batches may be in
flight together: **no relation** is placed on a batch for being one,
nothing gates one on another meta issue's state, and Backlog alone
keeps a filing out of the pull queue.

**Where both states still matter is the fold, not a gate.** An In
Review meta issue is a session that has merged its code but still owes
follow-up, and the fleet-resume launcher treats it as live (it resumes on
state type `started`, which covers both). So a fold still declines to
swallow an issue in either state — the "never fold a live spec" rule.

So, the overlap edge aside, a human places every edge, through the
curator's tick or an advisor's filing ask; a filing skill that notices
a new meta issue neither chains it nor queues it.

The reason is that the board's **available-vs-blocked view is a
scheduling instrument the human drives**: a hand-built blocking queue
expressing intended order of attack, from which the *available* set is
then sorted by priority. An auto-filed edge silently makes that view
untrustworthy, and a wrongly-blocked issue drops out of the available
set altogether — so a spurious edge is strictly worse than a missing
one. A missing edge costs at most a rebase; a spurious one costs
scheduling.

## What slows merging goes first

CI, testing, cargo build and trim work lands before product work, and whoever
files it files it at Urgent. The reason is lean development as in
manufacturing: the factory is treated as the product and is made to work well
first. The scheduler's dispatch order follows the priority, so this work
launches ahead of product work.

## The edge mechanism

**The mechanism is `board_batch.py edges`**, and it changes none of the
rules in "Blocking relations". There is no MCP path for relations at
all, so the curator
needs *some* tool to execute the operator's decision:

```sh
python3 .claude/tools/board_batch.py edges --pairs <file>
python3 .claude/tools/board_batch.py edges --blocker ENG-<a>,ENG-<b> \
  --blocked ENG-<c>,ENG-<d>
```

The second form is the **set form**: every named blocker blocks every
named blocked issue (each flag repeatable or comma-listed), placed in
chunks with existing edges skipped and one summary line printed. It
serves one blocker over many blocked, or a set times a set, without a
hand-authored pair file — the operator named both sets, so the product
is their decision, not a derived one.

Add `--remove` to delete the named edges instead — retiring an edge is
the same human decision in reverse, and it is the other half of what
the curator does to the blocking graph. Rehearse either direction
with `--dry-run` first (accepted in either position): a blocking edge
drops an issue out of the operator's available set, so a wrong one
costs more than the rehearsal.

Read it as the human's hands, not as a new writer. It takes an
**explicit pair list** (or two explicit sets whose product the
operator named), has **no discovery mode**, and **refuses an empty
list** — so it cannot originate an edge, only carry one out. It is
never called by any automated pass. `board_batch.py` is the **only**
relation writer in the repo, and `edges` writes nothing it was not
handed.

**`board_batch.py inherit` is the one rule-derived form**, and it too places
only what the operator ratified. An advisor filing ask carries two default
rules, each open to a strike: the governing issue blocks each task it files, and
each task blocks every open issue the governing issue blocks. The ask shows the
inherited set as one preview line (`inherit --from ENG-### --dry-run`, never
bare: auto mode denies it); after the yes, `ratify-staged` step 2 runs
`inherit --from ENG-### --parent-children` once, the strikes as flags. It
computes the pairs from Linear, writes in chunks, skips any edge already present
(a re-run resumes a partial failure), ignores closed targets, and only creates —
the governing issue's own edges are never removed or rewritten.

## Proposals and human-placed edges

**Propose, don't file.** Where a filer believes a real dependency
exists, it proposes at filing time via `AskUserQuestion` — naming the
candidate blocker and the **concrete evidence** ("this consumes the
output of X — should it be blocked by it?") — and writes the edge only
on an explicit yes. The default, **including in any non-interactive or
autonomous run where nobody can answer, is no edge**; the suspected
dependency is recorded as prose in the issue body instead, so the
reasoning is never lost.

**A plan agent cross-checks its proposed edges with the curator.** Before it
puts them to the operator, the plan agent messages the curator each edge it
means to propose, with the evidence; the curator, which knows the sequencing,
answers the plan agent. The plan agent then puts the edges to the operator in
its own filing ask (`ratify-staged` → "The filing ask"); the curator does not
ask the operator about them. Every other statement of this rule points here.

**Human-placed edges are authoritative.** The automation never
rewrites, redirects, or removes one — with **no** exception. Hand-placed
blocking edges collide on files too, and no mechanical rule
distinguishes them from artifacts.

The mechanics, for when a human does ask for an edge:
`board_batch.py edges --blocker ENG-<a> --blocked ENG-<b>` (or `--pairs <file>`)
places it, and `--remove` drops one. When the blocker is filed in the same run,
file it first so its `ENG-###` exists, then reference it.

Two things that are **not** blocking edges:

- **File overlap.** Two issues that will edit the same code are
  reconciled by the scheduler and recorded as a cluster (see
  "Overlap is a cluster, never an ordering"). It becomes an edge only
  as a ticked hold or the scheduler's overlap edge, above: the
  decision is the edge, not the overlap.
- **Coupling that belongs in one PR.** That is handled by combining
  into a single issue (see "Fold coupled findings into one issue"),
  not a relation.

So every blocking edge on the board *is* a scheduling decision, and
the blocked set *is* the intended order of attack. Read it that way.

### Spec trees: two default edge proposals

When a design files children (sub-issues, child designs and tasks
alike), its filing ask proposes two edge sets by default. Both are
proposals, placed only on the operator's yes like every edge above;
the operator strikes any child, target or single pair. The mechanism
that previews and places them is `board_batch.py inherit`, above.

- **The parent blocks its children.** One edge from the governing issue onto
  each child, so a child is dispatchable only on the parent's Done, when its
  spec section is the agreed record. That spec is **presumptive**: the best
  statement at filing time, which the designs beneath it refine. The parent is
  **In Review from its filing ask** through the filing and the review of its
  children, then closes to Done on the operator's yes and is never reopened
  (`architect` → `closeout.md`). A child never edits the parent's spec text: it
  appends a `# Findings from child design <n>, <date>` block after the
  `End of design spec.` line (`linear_issue.py append`), a finding that changes
  part of the spec included (a higher ancestor's change is appended to that
  ancestor), and a reader takes the spec then every findings block, a finding
  winning over the spec and a later finding over an earlier one. Findings that
  outgrow the spec call for a new design, on its own issue, to rewrite it.
  `linear_issue.py spec` refuses a completed or canceled issue, dry run
  included, with no override.
- **Children inherit the parent's blocked set.** Each child blocks
  every open issue the parent blocks, read at filing time. The
  parent's own edges stay and release on its Done.

**Done is not frozen.** Done means the parent's session is closed; its
spec is **frozen** only once no design beneath it, at any depth, is
open (neither Done nor Canceled). A design is a sub-issue titled with
the `[Architect/<Substrate>]` token; a task never holds a freeze.
Frozen is computed, never written:
`python3 .claude/tools/spec_tree.py status ENG-<n>` prints it in one
line (`--tree` for the whole tree, `--root` from the top ancestor).
So an implementation task that must wait for part of a tree takes an
**ordinary proposed edge from the child design it waits on**: the
parent's Done alone does not settle that part.
