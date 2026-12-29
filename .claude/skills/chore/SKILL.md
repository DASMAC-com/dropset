---
name: chore
description: Bootstrap a chore session from its Linear issue — the prompt `issue <n>` types for a `[Chore/…]` title. Reads the issue as the whole spec, restates the deliverable and where it lands, marks the issue In Progress, does the work READ-ONLY toward the repo (the session runs in the base checkout with no worktree, branch or PR), files anything repo-bound as a follow-up task, and stays In Progress to its end (no In Review), appends a terminal brief, then asks once in the tab whether to mark it Done. Never runs init-pr; Done lands only on the operator's yes.
user-invocable: true
---

# `chore`

The bootstrap for a **chore** — a minor job whose deliverable lands
**outside the repo** (a key file, a local deploy, a one-off probe) or
on the issue itself. `issue <n>` on a `[Chore/<Substrate>]` title
launches the helper tier with `/chore <n>` as its only prompt; the
Linear issue is the whole brief, and this skill only kicks it off.
The launch's shape — substrate, marker, the model probe — is
`docs/conventions/plan-sessions-and-gates.md` → "Chore sessions: no
worktree".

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

## The posture

- **No worktree, no branch, no PR, no `init-pr`.** The session runs in
  the **base checkout**, which other sessions share: never edit, stage,
  commit, check out or stash anything there. Scratch files go in
  `<scratch>` (above), never a scratch worktree (`EnterWorktree`
  included), which names no issue the pruner can resolve.
- **Anything repo-bound is a follow-up task**, filed with
  `linear-task`, never a local edit: Backlog, **no milestone**, one message to
  the curator, which takes it over (`Session pending` is a plan session's
  alone, and `create` refuses it here).
- **In Progress to the end, Done only on the operator's word** — asked
  for once, in this tab, at the close. A chore has no In Review.
- **A peer's cycle** (a hold or ready line): send only what you held back,
  or what is unanswered and its list leaves out; with neither, answer in
  one line.

## Steps

1. **Validate the argument.** It is an issue number (`1843`) or tag
   (`eng-1843`); anything else, stop and ask.

1. **Fetch the provisional rulings first**, before any work, and obey
   what prints: `python3 .claude/tools/planning_doc.py rulings --for chore`
   (entries that print count even on exit 1, a bad line named on stderr).
   If it prints no `shown N of M` line (Linear unreachable), say so in the
   tab and go on from the brief. A reopened session does not run it again.

1. **Mark the issue In Progress, then read the spec**, both zero-echo
   — never through `save_issue`, which echoes the whole body:

   ```sh
   python3 .claude/tools/board_batch.py state --id ENG-<n> \
     --state 'In Progress'
   ```

   ```sh
   python3 .claude/tools/linear_patch.py read \
     --out <scratch>/spec.md ENG-<n>
   ```

   Read that file once, whole. Then spill the comments once —
   acceptance criteria sometimes live in one — with
   `linear_issue.py comments --out <scratch>/comments.md ENG-<n>`,
   never `list_comments`; read the file only when it reports N > 0.
   Treat any `file:line` or "already landed" claim as a snapshot of its
   filing day and verify it before acting; a sibling's state is
   `linear_issue.py state ENG-<a> …`, one line each, never its body.

1. **Restate the job in three lines** before doing it: the
   deliverable, where it lands (outside the repo, or on the issue),
   and what would make it done. If the issue implies a repo edit, say
   so and ask whether to file it as a follow-up rather than starting.

1. **Do the work.** Decisions go through `AskUserQuestion`, the
   recommended option first.

1. **Hand off: summary, record, then the metrics in one Done ask** —
   `review-pr`'s post-merge shape, so the operator answers Done in this
   tab, with the figure in front of them, rather than finding the issue
   on the board.

   1. **Say what was done and where it landed**, in a few lines.

   1. **Record the outcome on the issue** with a zero-echo append —
      what was produced, where it is, anything left over, and last the
      cost block from `session_metrics.py --cost-line` (the id
      defaults to `CLAUDE_SESSION_ID`, so no `printenv` turn). The
      issue stays **In Progress**: a chore has no In Review. Left over
      is a filed number, never a restated operator action
      (`docs/conventions/linear-automation.md` → "A close never
      recites a captured operator action"):

      ```sh
      python3 .claude/tools/linear_issue.py append --id ENG-<n> \
        --file <note>
      ```

   1. **Append the terminal brief** when every checklist item is done
      and nothing is open: a `**Resume brief**` paragraph whose last
      line is exactly `Only the Done question is left`, the same zero-echo
      append. It is how the wind-down listing reads the chore as
      `awaiting Done` and sends it no message.

   1. **Ask once, carrying the metrics.** Ask only when every
      checklist item is done and nothing is left open; an open
      follow-up or an unticked item skips the ask and ends as on a
      no, below (a real next-step brief, no terminal one), naming why,
      after the `/session-metrics` steps. Otherwise
      dry-run the end, which re-checks its gates and carries the
      `brief`, so there is no separate `session_metrics.py` call:

      ```sh
      python3 .claude/tools/close_session.py --end --state Done \
        --issue ENG-<n> --dry-run
      ```

      A `refused` line is an item: fix it and re-run, or end In
      Progress naming why, after the tail as above, as on a no.
      A `null` `brief` is
      an unpriced session: run `/session-metrics` step 2 for the id and
      re-run the dry run with `--session-id <uuid>`.

      Then, **in one turn**: a close summary of what was produced
      (no cost line), its `brief` block verbatim (already markdown;
      never fence it), the `Session account` block (`/session-metrics`
      step 3), and ask via
      `AskUserQuestion` — *"Everything on the checklist is done: mark
      Done and close?"* — **"Mark Done (Recommended)"** first, **"Leave
      In Progress"** second. A chore that cannot put the ask ends In
      Progress on the terminal brief; the fleet resume reopens it and
      its first act is this ask, any other work first replacing the terminal
      brief's last line. The figure excludes that turn and the close
      call after it; the close's cost line and the exit estimate count
      them. On the yes, the session's **last** tool call
      **ends** it: Done, the cost line, the tab marked green and moved
      first, then its own client; the operator closes the tab, the
      outcome on it and in the close log (a failed write or append
      keeps the client alive, saying why):

      ```sh
      python3 .claude/tools/close_session.py --end --state Done \
        --issue ENG-<n>
      ```

   1. **On a no**, **replace the terminal brief** with the real next
      step (a `linear_patch.py patch` `replace` op on its last line, so
      no body is re-sent); **on a skipped ask** none was appended, so
      append a real resume brief instead. Then end the same way
      with no state written, the issue In Progress — the cost line, the
      tab green and first, then the client (a pause whose body does
      not end in a brief is refused):

      ```sh
      python3 .claude/tools/close_session.py --end --issue ENG-<n>
      ```

   Done stays the operator's word — the ask is the mechanism, never a
   self-marked Done. A no leaves In Progress. There is no worktree, so the end
   is `--end`, the close tool's no-worktree mode. **Every pause ends through
   that call too** — a fleet wind-down message, or a stand-down blocked on
   another task: append the next step as a resume brief, print and message the
   scheduler "Standing down; ready to resume tomorrow.", then the stateless
   `--end` above as the last call (a refusal keeps the client: say why, fix it
   and re-run). A tab signal alone is repainted by the live session's own hooks
   (`docs/conventions/fleet-winddown.md` → "The stand-down (read this when
   messaged)").
