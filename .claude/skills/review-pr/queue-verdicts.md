# `review-pr`: the queue watch's non-merged verdicts

The dequeue and recovery branches of [`SKILL.md`](SKILL.md)'s
queue watch (the last step). Read this file when
`wait_for_checks.py --queue` ends on anything but `merged`, the
enqueue ends before the watch, a green PR is held behind another, or
the session has no background commands.

## Enqueue verdicts that never reached the watch

A `--enqueue` verdict with `mode: enqueue`: `refused` → re-review
`git range-diff <base> <step-17 head> HEAD` and pass its fingerprint;
`not_queued` re-runs once; `enqueue_failed` (report `attempts`) and
exit 2 hold. `queued`, `merged`, `auto_merge_pending` and
`probe_failed` go on into the watch, so the result is the watch's
verdict, the enqueue's nested under `enqueue`.

## Parking a held PR

A green PR held behind another (an overlap PR still in the queue) is
parked, not watched: issue In Progress, PR pushed and green, a brief
appended (`linear_issue.py append`: `Resume brief: PR #<N>`, the PR
awaited, gates owed), then the last call,
`close_session.py --park [--no-exit]`. Resume runs from step 2,
re-running no lens unless the rebase overlaps.

## The cron fallback

Without background commands, a session cron runs the watch every ~12
minutes with `--timeout 540` (`--since` left to its default), deleting
itself on a terminal verdict, silent on a `timeout`. Its firing's
result holds the stdout, so neither of the watch's reads applies. A
denied cron goes to the operator, never the wait.

## At a wind-down

A **terminal** session (`fleet-winddown.md` → "The terminal session") enqueues
unasked on green and treats every verdict below that needs work (`conflicting`,
`dequeued`, `timeout`, a red check) as a stand-down with a resume brief, never a
rebase or a fix; its park writes In Progress again.

## The watch's verdicts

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
