**The planned PR size is the dev config's `breakdown.pr_target_lines`**: read
it with `python3 .claude/tools/dev_config.py get breakdown.pr_target_lines`,
and plan each PR at or under it. It binds when work is planned, never on a PR
in flight, and no session asks about size at review or whether to review,
split or go on: a PR past it goes into the regular review. A task's
`**Estimate**` line past it is said to the curator, who decides whether it
splits before it starts.
