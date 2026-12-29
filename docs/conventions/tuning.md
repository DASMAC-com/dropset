# Tuning

The dev config's knobs and toggles are the values the operator and the
auditor can move to tune the factory. The section below is **guidance, not a
limit**: the auditor may suggest a value for any key in the dev config, look
into anything else it finds, and propose a new lever or tuning parameter. The
task that adds a key writes its line.

Every key is read at its next use, save those a session fixes at launch, which
reach a session only at its next launch: the three `cargo_pool` keys
(`cargo_pool.lanes`, `cargo_pool.build_jobs` and `cargo_pool.enabled`, all read
by the shell init file), `session.autocompact_window`, `bedrock.region`,
the four `tier` keys and the `fleet.n_agents` keys.

`dev_config.py check` fails when a live knob or toggle row has no line in the
section, and when a line names a key the manifest no longer lists, so a key
cannot be added without one. A line reads: the key, what it moves, then the
figure that decides it and where that figure prints (a daily question or a
digest table), or "no figure" when none does.

## What can be tuned

- `asks.lever_asks`: asks of one integrity shape that make it a lever; the
  asks per shape; the digest's `## Operator asks` table.
- `asks.lever_digests`: digests the asks are counted over; the same count;
  the `## Operator asks` table.
- `asks.lever_prs`: PRs the asks must span; the same count; the
  `## Operator asks` table.
- `aws.admin_profile`: the profile an IAM-creating deploy runs under, chosen
  with `--admin`; no figure.
- `aws.profile`: the profile the scheduler's login gate checks; no figure.
- `bedrock.region`: the region Bedrock launches use; no figure.
- `breakdown.pr_target_lines_claude`: planned size of a Claude task's PR; the
  merged PR size against it; the daily question on the best PR size.
- `breakdown.pr_target_lines_product`: planned size of a product task's PR;
  the same size; the daily question on the best PR size.
- `cargo_pool.build_jobs`: compiler processes per cargo build; build wall
  time against machine load; no figure.
- `cargo_pool.enabled`: whether sessions share the lane pool; no figure.
- `cargo_pool.lanes`: build lanes in the pool; the wait for a lane; the
  machine-load reading.
- `cycle.prefix.curator`: prefix size at which the curator's cycle check is
  due; the lowest-cost cycle point; the daily question on the curator's cycle
  point.
- `cycle.prefix.scheduler`: the same for the scheduler; the daily question on
  the scheduler's cycle point.
- `cycle.turns.curator`: billed turns at which the curator's cycle check is
  due; the lowest-cost turn limit; the daily question on the curator's turn
  limit.
- `cycle.turns.scheduler`: the same for the scheduler; the daily question on
  the scheduler's turn limit.
- `fleet.build_wait_s`: seconds a builder waits for a lane; the longest wait
  against it; the machine-load reading.
- `fleet.cpu_load_max`: load above which no builder starts; the one-minute
  load average; the machine-load reading.
- `fleet.n_agents.plan`: plan agents kept live; ready designs waiting; no
  figure.
- `fleet.n_agents.task`: task agents kept live; forced rebases per PR at each
  live level; the daily questions on batching and fewer executors.
- `fleet.pull_debug`: prints why a fast-forward ran or not; no figure.
- `fleet.reserve_gb`: memory kept free before a launch is refused; free
  memory at refusals; the machine-load reading.
- `fleet.secrets_handoff`: whether a dispatched tab is handed its secrets;
  no figure.
- `fleet.secrets_verify`: whether launch secrets are probed first; no figure.
- `fleet.total`: top-level sessions at once; forced rebases per PR at each
  live level; the daily questions on batching and fewer executors.
- `gate.max_queued_remote_runs`: queued CI runs at which the gate checks
  locally first; the queue depth; the digest's gate tuning block.
- `gate.pr_poll_s`: seconds between PR and queue polls; no figure.
- `gate.slots`: heavy checks at once; gate wait against load; the digest's
  gate tuning block.
- `gate.start_together`: whether remote CI starts with the local gate; CI
  time against gate time; the digest's gate tuning block.
- `iterm.board_tabs_last`: whether the board tabs stay last; no figure.
- `iterm.disabled`: turns off all tab driving; no figure.
- `iterm.perm_debounce_seconds`: seconds before a permission tab turns
  yellow; no figure.
- `iterm.tab_promote_minutes`: minutes a tab waits before promotion; no
  figure.
- `node.deployed`: set after the node's first deploy so the revert check
  binds; no figure.
- `planning.section_max_bytes`: bytes at which a Planning section is marked
  over; the section sizes; the daily question on the Planning read size.
- `planning.todo_age_bump_days`: days a Todo ages before its priority rises;
  no figure.
- `planning.total_max_bytes`: bytes at which the Planning document is marked
  over; its total size; the daily question on the Planning read size.
- `review.opening_rebase`: whether review starts with a rebase; the rebases
  it would price; the daily question on whether the opening rebase pays.
- `session.autocompact_window`: the auto-compaction window in tokens; no
  figure.
- `spec.max_lines`: spec lines at which a break-down is advised; cost per
  round and per tick; the daily question on plan session rounds.
- `spec.max_open_items`: open questions one spec round may ask; the same
  figure and question.
- `spec.max_rounds`: read-back rounds at which a break-down is advised; the
  same figure and question.
- `spec.max_ticks`: unticked boxes one spec round may ask; the same figure
  and question.
- `substrate.audit`: the auditor's default substrate (required); no figure.
- `substrate.curate`: the curator's default substrate (required); no figure.
- `substrate.schedule`: the scheduler's default substrate (required); no
  figure.
- `tier.audit`: the tier the auditor launches on (required); the digest's
  tier tables.
- `tier.chore`: the tier a chore launches on; the cost per chore; the
  digest's tier tables.
- `tier.curate`: the tier the curator launches on (required); the digest's
  tier tables.
- `tier.plan`: the tier a plan agent launches on; the cost per plan session;
  the digest's tier tables.
- `tier.schedule`: the tier the scheduler launches on (required); the
  digest's tier tables.
- `tier.task.claude`: the tier of a Claude task whose token names none (the
  old `models.claude_task_tier` reads as its alias); the cost per Claude task;
  the digest's Claude share table.
- `tier.task.product`: the tier of a product task whose token names none; the
  cost per product task; the digest's tier tables.
- `timeouts.handoff_read_s`: seconds a tab waits for its secrets; no figure.
- `timeouts.op_read_s`: seconds a launch-time 1Password read may wait; no
  figure.
