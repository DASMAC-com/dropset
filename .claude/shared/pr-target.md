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
