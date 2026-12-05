# `review-pr`: the queue watch's non-merged verdicts

The dequeue and recovery branches of [`SKILL.md`](SKILL.md)'s
queue watch (the last step). Read this file when
`wait_for_checks.py --queue` ends on anything but `merged`.

- **`closed`** → `/post-merge`'s closed-not-merged branch.
- **`not_queued`**, once (a second holds) → with a `classification`,
  branch on its `cause` as `dequeued` does unless already fixed;
  else re-run step 20's `--enqueue`, then the watch.
- **`auto_merge_waiting`** → re-enqueue once; with `pending_checks`
  empty and `merge_state_status` `BLOCKED`, report the hold and stop.
- **`queued_no_group`** → report, then restart the watch (any cron
  too) with `--await-group-seconds` at twice the bound that
  concluded (default 1200): it counts from the enqueue.
- **`conflicting`** (or `merge_conflict`) → step 2's rebase from
  `dequeue.base_gained`, then re-run; on `dequeue.error`, read by
  hand only what is `null`.
- **`dequeued`** → `classification.cause`: `transient`
  re-enqueue, saying why; `integration` never — blocking,
  re-draft, rebase, fix, re-run from step 2; `unknown` read
  `next_command` first, else `ci_runs.py job --pr <number>`, which
  reads the newest queue run (never main's push runs, which skip the
  job). Name the job.
- **`timeout`** / `probe_failed` → report `last` and `error`,
  restart; never "queued and fine". `stopped` → act on it.
