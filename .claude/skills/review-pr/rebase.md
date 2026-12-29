# `review-pr` step 2: conflicts and the triage's `rerun` block

Step 2 of [`SKILL.md`](SKILL.md), read when the rebase exits non-zero
or the triage prints a `rerun` block to act on.

## Exit codes

- **1**: git failed or refused, nothing in progress.
- **3**, **held** (a predicted WASM-binary conflict, nothing moved): do
  its `next`.
- **4**, stopped mid-rebase, a predicted conflict included: resolve,
  `git rebase --continue`, then run its `next` (the `--audit` merge
  check; add `--verify` at a re-rebase), never a hand rebase first.
- **5**, rebased, but an overlap file's merge lost a line one side added
  (`completeness`): read it; the rebase is kept, unpushed. A drop made on
  purpose is cleared by re-running the `--audit` its `next` names with
  `--verify` and `--acknowledge '<line>'` (repeatable). A `reworded?`
  segment in the summary is not this exit: a line replaced by the other
  side's wording of it, exit 0, confirmed by reading.
- **6**, `--verify` not green: the rebase is kept, unpushed.
- **7**, rebased (and verified) but the push failed: its `push:` segment
  names the fix; a diverged remote is reconciled by hand, never forced.

## Resolving a conflict

- **Resolve conflicts here; the operator never rebases.**
  Mechanical (generated, lock, formatting, union-merge files,
  the sorted dictionary): silently. Semantic: toward both
  intents, from the sibling's commit and issue; step 5's lenses
  re-run over those hunks, the summary reporting it. Irreconcilable:
  `SendMessage` the live `curate` session both intents and a
  proposal; with none or no reply within a turn, append the question
  to the issue and park. The stop's block lists the conflicted files;
  size each one's hunks before reading
  (`merge_completeness.py --path <file> --inspect`; an empty side
  prints the surviving diff to carry, never read the block). Format
  each resolution before `git rebase --continue`
  (`lint_paths.py --files <files>`, quietly), re-staging rewrites; a
  checker red stops. Then run the stop's `next`, the `--audit` of
  every overlap file's merge (sorted lists above all) in one call.
- **Never hand-resolve the WASM binary**
  (`sdk/ts/src/wasm/dropset_interface_bg.wasm`), which has its own
  `Rebuild WASM bindings` commit: on a base move drop it
  (`git rebase --onto <wasm-commit>~1 <wasm-commit>`, any stopped
  rebase aborted first), rebase, and step 9 rebuilds — never a
  `reset --soft`. In a source commit,
  take either side.
- **A clean rebase can hide a semantic conflict**: flag it for
  steps 5 and 11. Step 12 force-pushes with lease after any
  rebase-forced fix commit lands.

## Acting on the `rerun` block

Each field's `run` and `reason` say what to do; their meanings are
`rebase_overlap.py`'s docstring, never restated here. What the
docstring leaves to the session:

- On `lint: false`, say "base moved to `<sha>`; overlap empty; results
  from `<sha>` still stand" in the summary.
- A `warning` on a rebase not triaged first re-runs the triage with its
  `--from`; after one triaged here it is noise.
- On `program` or `frontend_install`, run `make program` or
  `pnpm --dir frontend install` quietly, before any suite (pnpm off PATH:
  `npx --yes pnpm@<pin>`, the version in `frontend/package.json`'s
  `packageManager`).
- A hot surface advises a narrower next PR.
