---
name: post-merge
description: The session close once its PR lands — entered from review-pr's queue watch on merged, or typed for a RAGGED ending (talk or planning after the merge, off the review-pr rails, a PR closed unmerged, a no-PR session). One fixed sequence: what landed, held PR notifications answered, the clear-to-close checklist (tree clean and pushed, PR terminal, the issue honest with its ticks, every leftover filed, handed or dropped, cross-session obligations met), session metrics unprompted and the cost stated; then one "mark it Done?" whose yes runs the close tool, Done before the worktree goes. Never invents work or self-marks Done.
user-invocable: true
---

# `post-merge`

The close reads, in order: **here is what landed, here are the
follow-ups, here was the cost — mark it Done?** Everything before the
question is a checklist this skill works through itself; the
question is the only operator touch.

**Two entries.** `review-pr` hands over on its queue watch's `merged` verdict,
with the merged line read from the background command's output file (the exit
notification does not carry the command's stdout). Typed on its own, this verb
covers the **ragged endings** no happy path does: a session that kept talking
after its PR landed, one that coordinated with a scheduler post-merge, one that
ended off the `review-pr` rails, and a PR **closed and not merged**. A PR
**still in the merge queue is not here yet** — the queue watch is `review-pr`'s,
and its wait is never handed to the operator.

**It never invents work.** Every check passes or names something
concrete that already exists; an empty checklist goes straight to the
question. It does not re-run the review: work found unfinished is
`/review-pr`'s, so say so and stop.

**A diversion does not discharge it** — another skill, a peer session's message,
a fresh request or a long wait closes nothing (the Diverted tail entry in
`.claude/skills/review-pr/history.md`). Come back and finish, or say which item
is skipped and why. An unanswered `AskUserQuestion` is a deferral the operator
chose; an unasked one is a dropped step.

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

## The sequence

1. **Relay the merged line.** Print its
   `Today's merge count is now N.` sentence exactly (or its
   "unavailable" one; never count by hand). Say so only when the
   notification dismissal failed — the scheduler's repo-wide sweep is
   the fallback, so never dismiss by hand or `mark_all_notifications_read`.
   Typed on its own, read the PR's terminal state once:

   ```sh
   gh pr view <number> --repo DASMAC-com/dropset \
     --json state,mergedAt,mergeStateStatus
   ```

   A **closed-not-merged** PR is terminal only with its reason written
   on the issue or the PR; "closed, no explanation" is an item.

1. **Answer the held notifications.** The merged line names any
   thread held `for a reply` (a mention, a review request, an
   assignment, or a conversation whose latest comment is another
   human's; each is in `wait-for-queue-<pr>.json` →
   `notifications.held`). Typed on its own, list them with one dry run:

   ```sh
   python3 .claude/tools/pr_notifications.py dismiss --pr <number> \
     --hold-attention
   ```

   Read that PR's conversation once (`gh pr view <n> --json comments,reviews`;
   inline threads:
   `gh api repos/DASMAC-com/dropset/pulls/<n>/comments --jq '.[].body'`) and
   give each a disposition: an answer posted on the PR, or a leftover (step 4)
   when it asks for work. The close summary lists each with its disposition, and
   the close dismisses them; never leave one unread to it.

1. **Git safety.** Nothing uncommitted, nothing unpushed:

   ```sh
   git status --short
   ```

   ```sh
   git log --oneline origin/HEAD..HEAD
   ```

   **Only pushed work survives a removal.** A locked signer is no
   reason to leave work uncommitted — commit and push with
   `--no-gpg-sign` (`commit-changes`). Surface anything modified and
   decide where it goes; never report clear with a dirty tree. Nor is
   anything here **load-bearing for another open PR** — an unmerged
   sibling branch, or a file only this checkout has.

1. **Every leftover has a disposition.** Each warning, nit and
   left-for-you item from the review summary and the PR body is
   **filed** (`linear-task`), **handed** to a live session by message,
   or **dropped** with a reason — by this session, never listed for
   the operator to decide; the PR body is a record, not a disposition
   (`docs/conventions/linear-automation.md` → "Every leftover has a
   disposition before the close"). A filing is Backlog with **no milestone**
   (`Session pending` is a plan session's). Message each filing to the curator
   (`curate-<day>`, via `ListAgents`; else the scheduler). Write the
   ledger the close takes, `[]` when empty:
   `<scratch>/leftovers.json`, one `{"item", "disposition", "ref"}`
   each (`"dropped — <reason>"` fills an empty `ref`). A captured
   operator action is never restated; an uncaptured
   one is filed first (same doc → "A close never recites a captured
   operator action").

1. **The Linear issue is honest.** It sits **In Review** (the state
   tracks the session, `docs/conventions/linear-automation.md`), never
   Done before the question. Deferred checklist ticks ride one
   `linear_issue.py tick` write, never a `save_issue`; a disposition
   note — what landed, what did not, and why — goes through
   `linear_issue.py append`.

1. **Cross-session obligations.** Every message this session promised
   is sent; every question it asked another session is answered or
   **explicitly abandoned** (`ListAgents` shows what is live).

1. **The one question.** Dry-run the close, which re-checks the
   ledger, git safety, the PR and the worktree lock without writing,
   and carries the session's metrics block, so there is no separate
   `session_metrics.py --brief` call:

   ```sh
   python3 .claude/tools/close_session.py --state Done \
     --leftovers-file <scratch>/leftovers.json --dry-run --mark-done-ask
   ```

   A clean dry run also marks the tab as asking the Done question, so it is
   the last call before the ask (a re-run for a null `brief` re-marks; a
   chore's Done question omits the flag).

   A `refused` line is an item: fix it, then re-run; print nothing
   until it passes. A `null` `brief` is an unpriced session: run
   `/session-metrics` step 2 for the id and re-run the dry run with
   `--session-id <uuid>`. The session id defaults to
   `CLAUDE_SESSION_ID`, so there is no `printenv` turn; pass
   `--session-id <uuid>` only when `session-metrics` had to derive it.

   Then, **in the same turn as the ask**, so the operator answers with
   the figure in front of them: the close summary, which a tool prints
   and you relay **unchanged**, never a sentence of your own — one fixed
   first line (the issue, its PR, the merge count from the queue verdict's
   `todays_merge_count`, the state), then one bullet each for the checklist,
   leftovers, notifications, tree and metrics, a bullet with nothing to say
   kept and saying none:

   ```sh
   python3 .claude/tools/close_summary.py --issue ENG-### --pr <number> \
     --state "<state as read>" --verdict-file <wait-for-queue-<pr>.json> \
     --leftovers-file <scratch>/leftovers.json \
     --checklist "<state>" --tree "<state>" --metrics captured
   ```

   Add `--outcome closed` for a PR closed unmerged; omit `--pr` for a
   session with no PR. Either ending prints its own first line and **no
   merge count**. Then its `brief`
   block verbatim (already markdown; never fence it), and last the
   `Session account` block
   (`/session-metrics` step 3), written unprompted. The figure excludes
   that turn and the close call after it, which the close's cost line
   and the exit print count. Ask via
   `AskUserQuestion`, the tab already marked by the dry run, and clear
   the mark once answered, either way, with
   `python3 .claude/tools/iterm_api.py done-clear` before the close
   call — *"N leftovers disposed, metrics captured —
   move it and mark it Done? Either yes ends this session; removing
   the worktree also ends its shell."* — with **"Mark Done and remove the
   worktree (Recommended)"**, **"Mark Done, keep the worktree"** and
   **"Not yet"**. Only this approval moves the issue to Done, and the
   question is the last word: nothing is recited after it.

## The close

Either yes runs one tool as the session's **last** tool call — the
same command without `--dry-run`, plus `--keep-worktree` for the
second option and `--issue ENG-###` on a branch that is not
`eng-###`. **The state write lands before any removal, never the
reverse**: a worktree removed while its issue reads In Review strands
the session. On either yes the tool then dismisses the PR's
notification threads (held ones included); on the removal path it runs
`make clean`, so the build trees free their disk now, and removes the
tree. Never
remove a worktree any other way. Last, the session **ends itself**:
the tab goes green and first and the client exits; the
operator closes the tab, and the outcome is on the tab and in the
close log (`docs/conventions/fleet-winddown.md` → "The day's end
order"). Exit 2 means Done landed and the removal did not; relay
its note (the client stays).

**"Not yet"** leaves the issue In Review and says what remains in one
line. When a check cannot pass, the verdict is that list instead of
the question — each item handled or handed off before re-answering,
since a close that reports the same list twice has become a status
printer.

**At a fleet wind-down** a merged finisher runs this whole close, the question
included, never parking before it. On either yes it sends the scheduler
`Closed Done; nothing to resume.` before the close call, only if `ListAgents`
still lists the scheduler (a terminal session sends only to a listed one:
`fleet-winddown.md` → "The terminal session"); a "Not yet", a `refused` dry-run
line (fixing it is local work, so tomorrow's) or a refused close (exit 1, not 2)
parks instead (`docs/conventions/fleet-winddown.md` → "The stand-down (read this
when messaged)").

## A session with no PR

`architect` and `chore` open no PR by design, so step 1's
PR read and step 2 are **skipped, not failed**. Git safety shrinks to:
nothing committed beyond `origin/main`, and any untracked spec already
captured in Linear. The resting state is **In Review** (an
`architect`; a `chore` stays In Progress) with the
durable state on the issue, and the close is unchanged for `architect`.
A **`chore`** runs in the base checkout, which `schedule` and
other chores share: git safety is `git status --short` there (dirt
this session made is an item; other dirt is reported unattributed),
and a yes is the close tool's no-worktree end — Done, the cost line,
the tab signal and the client's exit — whose `--dry-run` carries the
brief into the ask's turn (`chore`'s hand-off step):

```sh
python3 .claude/tools/close_session.py --end --state Done --issue ENG-###
```

## Landed content

If you want landed content anyway — a merge resolution, say — slice
it with `python3 .claude/tools/show_at_ref.py <ref> <path>`; **never
`git show <ref>:<path>`**, which prints the whole blob. This restates
a general rule **at the call site on purpose** — a rule stated in one
phase of a long session has repeatedly failed to fire in another — so
a later de-duplication pass must leave it.
