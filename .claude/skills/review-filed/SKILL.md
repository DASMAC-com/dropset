---
name: review-filed
description: Review agent-written text before it reaches the board — task briefs, a design spec, proposed edges — with two cold readers and one cross-check, then adjudicate and hand back what stands. A helper a filing skill invokes over a directory of body files; it asks the operator nothing itself.
user-invocable: true
---

# `review-filed`

Two readers and a cross-check read what is about to be filed. This skill
is a **helper**: it has no stage of its own, asks the operator nothing,
files nothing and edits no issue. Its caller does all of that with what
it hands back.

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

## What the caller passes

- A directory of `.md` body files, one per task to be filed.
- Optionally a spec file (a plan session's pass) and a file of proposed
  edges.

**Every run gets the full pass**: two readers and the cross-check, with
no size tier and no exemption, however short the text. The pass is per
run, not per body: one input directory, three sub-agents.

## The pass

`<input>` is a new, empty directory under `<scratch>`, one per pass.

1. **Compose** the input directory and the three briefs:

   ```sh
   python3 .claude/tools/filed_review.py compose --bodies <dir> --out <input>
   ```

   Add `--spec <file>`, `--edges <file>` and, only when this session has
   the Grep tool, `--grep-tool`.

1. **Spawn the two readers in one message**, both `general-purpose`, with
   no `model`. Each prompt is these two sentences and nothing else, with
   `direction` in place of `grounding` for the second:

   > Read `<input>/briefs/grounding.md` first and obey it. Write your full
   > report to `<input>/reports/grounding.md`.

   **A reviewer is never given the conversation**, a summary of it or
   your view of the texts. What it needs is in its brief.

1. **Parse** their reports:

   ```sh
   python3 .claude/tools/filed_review.py parse --input <input> \
     --grounding <input>/reports/grounding.md \
     --direction <input>/reports/direction.md
   ```

1. **Spawn the cross-check**, once, with the same two sentences naming
   `cross-check`, and even when the readers found nothing. Keep its agent
   id.

1. **Adjudicate.** Read `<input>/findings.json` and the cross-check's
   report. Answer every finding it upheld, downgraded, raised or added:
   accept it, or contest it with your evidence. Write the answers to
   `<input>/answers.json`, in the shape the tool's docstring gives. Set
   `operator_specified` on every finding against something the operator
   specified or ratified.

1. **Send contested findings back** to the same cross-check agent with
   `SendMessage`: their ids, your reasons, and the report path
   `<input>/reports/cross-check-2.md` (`-3` for the second round). It
   withdraws or maintains each. **Two rounds at most.** A finding you
   accept after it is maintained takes `accept`; one you still contest
   keeps `contest`, and so does a withdrawn one.

1. **Settle and record**, repeating `--rulings` for each later round, in
   order:

   ```sh
   python3 .claude/tools/filed_review.py verdicts --input <input> \
     --rulings <input>/reports/cross-check.md \
     --answers <input>/answers.json --full
   python3 .claude/tools/filed_review.py record --input <input>
   ```

## What the caller gets back

Report these three lists, with `<input>` so the caller can render from it:

- **Agreed changes.** Consensus is you and the cross-check agreeing, on
  taking the change or on dropping it.
- **Findings not agreed.**
- **Every finding against something the operator specified or ratified**,
  whatever the two of you concluded. Consensus never settles one: the
  operator's direction stands until they answer.

`filed_review.py render --input <input> --out <file>` writes out the
findings **still standing**: `--changes` for a plan session's change list,
`--body <name>` for one body's concern block (not agreed, or
operator-specified), which `--append` in place of `--out` adds to the end of
that body file. No render shows a refuted or withdrawn finding, so
name any of those against operator-specified text yourself.

**Every finding ends one of four ways**: applied; withdrawn by the
reviewer (a refuted one included); answered by the operator; or carried
on an open issue. The caller drops none.

## A failed pass

A sub-agent that fails, or returns no verdict (no report, no `findings`
block, no ruling on a finding), is a **failed pass**. Retry it once, with
the same brief. If it fails again, run `record`, then tell the caller the
pass did not complete. Never report a failed pass as a clear one.
