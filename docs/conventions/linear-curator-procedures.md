# Linear curator: the branch procedures

The step-by-step procedures that
[`linear-curator.md`](linear-curator.md) → "The curator's branch
procedures" indexes, split out because a curator reads each only when
its branch fires.

## The curator's branch procedures

The `curate` skill keeps the rule for each of these and points here for the
steps, since a curator reads them only when the branch fires.

**Executing a ticked kill.** Cancel every ticked kill first, in one call that
keeps the pool guard
(`ratify_staged.py approve --pool inbox --cancel <id> <id> …`). The guard
refuses the **whole** call, writing nothing, when any id is out of the pool, or
holds an open thread with no `--reply-file`: drop the ids it names and re-run.
Then append every killed issue's evidence in **one**
`board_batch.py fields --updates <file>` call, each entry
`{"state": "Canceled", "reason": "<evidence>"}` (the state re-write is a no-op;
the reasons land after it, zero-echo), never an append per issue. **That call
has no pool guard and writes the cancel itself**, so build its file only from
the ids `approve` reported canceled. A kill the guard refused is not executed:
no reason, and the batch message hands it to the scheduler.

**Executing a ticked merge.** Only when every id is in the last pool
listing — a merge never closes a Todo or dispatched issue from the
curator's tab. Run `merge-tasks` over its ids; the label names the
survivor. A merge reaching outside the pool is handed to the scheduler like
a refused kill.

**Filing a handed task.** No operator yes comes before the filing; the
operator reviews it in the pool like any spec. For each hand-over:

1. Check the fingerprints and the Backlog titles first; a near-match is
   folded into that issue as a new part rather than filed beside it.
1. **A small leftover joins an open task of the same kind.** Small is a
   few lines to about fifty with no design in it; one with its own tests,
   or larger, is filed alone. The same kind is the same tool, skill, doc,
   workflow or crate directory, deploy unit and language. Look in Backlog
   first, then Todo, never at a task In Progress or in a dispatch. A match
   takes it as a new part with its own fingerprint: a Todo task in place
   when the part is inside its ratified scope, else dropped back to
   Backlog, its next ask line opening `(carried)` and naming the fold. A
   `Claude:` task takes only a part whose paths are all meta paths. With
   no match the leftover waits in hand for the day's others of its kind;
   what is still alone at the close is filed as one grab-bag task per
   kind, never one issue per leftover.
1. Otherwise, file it with a `**Fingerprint**:`, the source and the
   handed text verbatim in the body's first lines, and its issue token,
   in Backlog with no milestone and **no edge**.
1. Acknowledge the sender in the same turn with the new number, the
   issue and part that took the leftover, or `held for a grab-bag` (an
   acknowledgement, so the hand-over stands), then the grab-bag's issue
   and part once it is filed.
1. Write its priority in the creating call — the curator's own, a
   Backlog write, so not messaged.
1. In the batch that carries it, open its commentary line
   `curator-filed, from <source>`.

**A mid-flight split.** A worker that finds its issue too big
for one PR finishes the first, self-contained PR and messages the curator
the remainder as pullable units, copying the scheduler. The curator:

1. **Files each unit** as a handed task (above), **sized by its parts,
   never as a fraction of the parent**: a write-path half is its
   transaction builder, status hook, UI wiring and tests, so sum those,
   and split a half whose honest sum passes the band at the seam before
   filing. One half filed at ≈400 lines landed at ≈1,300 and 154 turns.
1. **Chains them** and **re-points the dependents' blocking edges to the
   chain's tail**, so the operator's Done on the first issue does not
   release work that needs the whole — **with no tick**: the chain and the
   re-point preserve the meaning of edges a human already placed and add
   no new ordering. This is the curator's one edge write without a tick.
   Rehearse with `board_batch.py edges --pairs <file> --dry-run` first.
1. **Messages the scheduler** that the re-point landed. The scheduler
   holds the dependents until then, since the board briefly shows them
   free.

**The legacy `Audit findings` drain**, in the curator's first ask (moved
from the scheduler's consolidated ask on 2026-12-02). List the pool
**field-selected** (title, priority); promote a finding by **clearing the
milestone** in one `board_batch.py fields` write, never by closing and
refiling, or offer it for a kill by the necessity gate as a checkbox in
the review batch's question 2. Every kill on the operator's tick is one
`board_batch.py fields --updates <file>` call whose entries carry
`{"state": "Canceled", "reason": "<why>"}` (`--dry-run` first names the
reason per issue). **Do not re-adjudicate a finding** — it was
cross-checked before filing. The milestone leaves the parking set once
empty.

**Rebase adjudication.** An executor rebasing onto main can meet two
intents that cannot both stand — its issue's and a landed sibling's — where
a mechanical merge would silently drop one. It messages the curator the two
intents and its proposed resolution, and the curator rules in the same
turn, the batch in flight notwithstanding:

1. Read the state of play's `Collision clusters` section
   (`planning_doc.py --section 'Collision clusters'`) and the two issues'
   bodies.
1. Rule: which intent stands, or the combined form both survive as, with
   the reason in a line. Accepting the executor's proposal is a ruling too.
1. Reply to the executor with the ruling.
1. **Message the scheduler** when the ruling changes an in-flight issue's
   scope — what is built, not only how the conflict resolves — since the
   live picture and any re-sequencing are its. The message is the
   reconciliation point when a ruling and a dispatch cross.

The ruling is never a body write: the executor carries it in its own PR,
and a scope change that needs a follow-up is filed by whoever owns it,
messaged like any filing.

**The architecture spin-off.** When a spec cannot be ratified because the
design under it is open, the curator:

1. **Drafts the architect task's brief with the operator, in the tab**:
   the question; what is known; the open items, each with its
   `NEEDS-CONFIRM` / `NEEDS-FEEDBACK` marker, indexed at the top and
   inline; the tasks it should produce; and its **proposed priority** with
   its reason in a word (Urgent by default, since an open design holds a
   spec back).

1. **Files it** with the `Architect/Bedrock` token, the priority the draft
   settled, Backlog, no milestone, and messages the scheduler the id and
   priority in the same turn:

   ```sh
   python3 .claude/tools/linear_issue.py create --verb architect \
     --substrate bedrock --priority <1-4> --state Backlog \
     --title <title> --body-file <scratchpad>/brief.md
   ```

1. **Asks once** whether to launch it now; on yes,
   `python3 .claude/tools/session_dispatch.py issue <n>` — the role and
   substrate are the `[Architect/Bedrock]` off the title it was just
   filed with. The fleet bound lives in the dispatcher, so this
   launch is gated like any other.

1. **Leaves the displaced spec in the pool** with a thread naming the
   design task, listed as "awaiting design" in later batches.

The architect task itself sits in the pool like any spec (Urgent, so it
leads the next ranking); a tick moves it to Todo.
