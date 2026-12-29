# The exit estimate

**Every launch prints its session's cost estimate when `claude`
returns**, whether by `/exit`, Ctrl+C or Ctrl+D. That covers
`_dropset_session` (`schedule`, `curate`, a plan agent, a chore),
a task's own
launch and every task reopen. The epilogue, `_dropset_exit_estimate`,
runs `session_metrics.py --brief --session-id <sid>` and prints the
session metrics block, the same one the closing message carried, now
with the final figures, closing turns included; on the terminal its
top line is bold, not a markdown header. Priced at Bedrock
rates on either substrate, unlabelled. A resumed session prints its
cumulative figure, since the transcript is the whole session.

The verbs that compute their id pass it, and so does a task reopen
that resumed by id. One that reached its session by `--continue`, or
through the tag picker, resolves the id after exit with
`resolve_session.py --tag <n> --last-session --since <launch>`. That
returns the newest transcript under the worktree's slugs written since
the launch, so it still answers once the session has removed its own
worktree. A `--continue` that finds nothing there falls back to the id
it resolved at launch. `--continue` keeps the id it resumes, so that id
still names the session when the worktree's slug directory is gone too.
The tag picker launches from the base checkout, so its session is
usually filed under the base's slug. That resolves to none and prints
the one warning line. The bare `issue resume` picker prints nothing.

**The sidecar.** The same call writes `sessions/<sid>.estimate` beside
the per-session substrate record. It holds JSON with `session_id`,
`substrate`, `cost_usd` (the rated models' total across main and
sub-agents, null when no billable model has a rate), `turns` and
`written_at`. The
daily digest compares its own figure against it, and
`prune_conversations.py` deletes a session's sidecars (this one, its
`.load` and `.class`) along with its transcript; a kept session's `.load`
and `.class` also go once it was quiet for 14 days.

**Best-effort.** A failure prints one warning line, naming the exit
code and the last line of stderr, and returns zero; a usage error adds
that the shell predates the tool. The launcher still returns `claude`'s
own status. A sidecar that cannot
be written is not a failure: the figure is already printed, and the
digest reads a missing sidecar as none recorded.

**Not a `SessionEnd` hook.** A hook's stdout goes to the debug log and
is never shown, its default budget is 1.5 seconds, and whether it fires
on a killed process is undocumented. The one case the epilogue misses,
a terminal closed outright, is covered by the next digest.
