**Task scratch is `.claude/scratch/` in this worktree** — every
`<scratchpad>` path below means that directory. It is per-worktree,
git-ignored and durable across an overnight resume, which
`/private/tmp` and the harness scratchpad are not: a resumed session
finds its spec, facts, briefs, verdicts and body files where it left
them, rather than re-authoring each one. Never write a task artifact
to a shared temp root or the harness scratchpad. The directory goes
with the worktree when the upkeep prune removes it, so nothing there
outlives the issue.
