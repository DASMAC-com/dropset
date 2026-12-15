<!-- cspell:word Toolsets -->

# GitHub via MCP

All GitHub operations — opening PRs, updating titles and bodies,
reading the diff, watching checks, pulling failing-job logs — go
through the **GitHub MCP server** (`mcp__github__*`), not the `gh`
CLI, **with the deliberate exceptions below**. The skills (`init-pr`,
`pr-title-description`, `review-pr`, `linear-task`)
are written against it. `gh` survives in the cases enumerated below
(count them from the list, never from a number here):

- **The merge-queue handoff** — the enqueue (a `gh pr merge` write,
  plain where the `merge_queue` rule is active and `--auto` otherwise
  or as its fallback, **no** strategy flag: this repo's merge queue
  sets the strategy, so a `--squash` only warns) and a read-only
  dequeue probe (a `gh api graphql … mergeQueueEntry` read), both made
  inside `wait_for_checks.py --enqueue`. The enqueue stays on
  `gh` because the server exposes no auto-merge / merge-queue tool
  (`merge_pull_request` does an *immediate* merge, which bypasses the
  queue); the probe stays on `gh` because the server's
  `pull_request_read` omits the merge-queue state — and on a
  merge-queue repo a still-queued PR reports `autoMergeRequest: null`,
  so the probe must read `mergeQueueEntry` (non-null while queued)
  over GraphQL to tell a still-queued PR from one that was dequeued.

  **The enqueue prints nothing under this harness, and its exit 0 is
  not proof.** `gh` emits its confirmation only to a TTY, and an
  `--auto` exit 0 shows only that auto-merge was enabled — a PR has
  exited 0 and never queued. So the tool probes `mergeQueueEntry`
  right after each attempt and returns one verdict.

  **An all-null probe is ambiguous, and the run list disambiguates
  it.** `mergeQueueEntry` and `autoMergeRequest` are *both* null during
  the registration window **and** after a dequeue, so the probe alone
  cannot tell a PR that has not registered yet from one that was kicked
  out. The queue branch settles it: a completed run set on
  `pr-<number>-…` proves the entry existed. The queue watch reads those
  runs itself, before concluding, and a `not_queued` verdict says
  whether any earlier cycle's run exists. **A set `autoMergeRequest`
  is not queued either**: beside a null `mergeQueueEntry` it means
  auto-merge is enabled and the PR has **not** entered the queue.
  Auto-merge waits for every pending check, required or not, so the
  head commit's check rollup usually names the one it is waiting on
  (an empty list puts the hold elsewhere, such as a review); with the
  `merge_queue` rule active, the plain `gh pr merge <n>` is the
  remedy, which `wait_for_checks.py --enqueue` runs first. The queue
  watch reports this state as `auto_merge_waiting`.

  **But rule out "already merged" first, and read that as an
  invariant rather than a lag direction.** The all-null probe has a
  *third* reading: the GraphQL probe and the PR-state read
  (`gh pr view --json state,mergedAt`, now a REST pull) disagree in
  **both** directions, so neither is a reliable tiebreak. What holds:
  **a terminal `MERGED` from any source is authoritative** — merge is
  terminal and no source reports it spuriously. Conclude "still
  queued" or "dequeued" only when **no** source says the PR is merged;
  when none does and the queue entry looks impossible for the run
  state, wait and re-probe. Every read runs inside
  `wait_for_checks.py --queue`, which applies the invariant on every
  poll (a merge writes a `removed_from_merge_queue` event too, so a
  removal never concludes a dequeue ahead of it), including the
  `AWAITING_CHECKS` one that otherwise polls a merged PR indefinitely
  ([evidence](github-mcp-evidence.md)).

- **The CI-wait and PR-state reads** — conditional `gh api -i` REST
  reads for the CI-wait and queue polls (an unchanged poll answers
  `304`, which the rate limit does not count), `gh pr checks --json`
  for the CI verdict, and `gh pr view <number> --json <fields>` for
  the one-shot `mergeable` / PR-lookup reads. These reads are
  **polled repeatedly**, and the MCP equivalents (`pull_request_read`
  `get` / `get_check_runs`) return the **full** PR object or check
  array on every poll, a payload replayed on every later turn.
  The polls run inside the
  tool and land in its log, never in context; `--json <fields>`
  selects only what the decision needs. `--json` / `--jq` are command
  **flags**, not shell pipes, so they reduce to `Bash(gh pr checks:*)`
  / `Bash(gh pr view:*)` allow-rules. This is the one place a `gh` read
  is preferred *over* the MCP: when the call repeats and the payload —
  not the transport — is the cost. `review-pr` issues them through
  `wait_for_checks.py` (`--pr`, `--mergeable`), which owns the pacing,
  never a shell `while … sleep` loop or a `jq` filter; its failure path
  names a per-step `next_command` (a `gh run view --log-failed` through
  the quiet runner) rather than `get_job_logs`.

- **Any INVENTORY read** — a few fields across many PRs: which PRs are
  open, what files they touch, what their heads are. The carve-out above
  reads as being about *CI polling*, so an open-PR inventory question
  routes to the MCP by default, and the cost there does not scale with
  the fields wanted but with the **number of PRs**: an MCP list response
  carries a full repository object per item, and `minimal_output: true`
  does **not** remove it (3.7k against a two-line `gh` result). So take
  the field-selected form, and take `--jq` with it, since that is what
  makes it cheap and is the part most easily left off:

  ```sh
  gh pr list --state open --json number,files --limit 30 --jq '<filter>'
  ```

  `--jq` is a command **flag**, not a shell pipe, so this stays a single
  bare command under the existing `Bash(gh pr list:*)` rule. (A tool
  that needs this inventory should do the read **in its own process**
  instead — see `migration_collisions.py --others-from-gh` and
  `review_diff.py --overlap`, which exist so the per-PR file lists never
  reach a transcript at all.)

  When the MCP list is the right call anyway, select **scalar fields
  only** (`number`, `title`, `merged_at`, `closed_at`) and leave out
  `head` and `base` unless the branch name is the question: each one
  embeds the full repository object (name, description, URL templates)
  again per PR, roughly quadrupling the call.

- **The queue-exit notification dismissal** (`review-pr`) — done **inside**
  `wait_for_checks.py --queue`, which on every exit but `probe_failed` calls
  `pr_notifications.py`'s `--pr` path in its own process, before it exits: every
  thread on the PR is marked done (`DELETE /notifications/threads/{id}`). **It
  unsubscribes only on merge** — on a `merged` verdict each thread is first
  ignored (`PUT /notifications/threads/{id}/subscription`, `ignored=true`) so a
  later bot comment cannot re-create it; a PR still open keeps its subscription,
  which is what brings its thread back on new activity. That leaves no turn
  between the outcome and the dismissal, and no list payload in any transcript
  (`list_notifications` embeds the full repository object per notification). The
  dismissal is best-effort — a failure is reported in the verdict's
  `notifications` field, and the repo-wide sweep below is the fallback. **On a
  merge, a thread that wants a reply is held, not dismissed**
  (`--hold-attention`: a mention, a review request, an assignment, or a
  conversation whose latest comment is another human's — read once per `author`
  / `comment` thread, since a reviewer's comment on this account's own PR
  arrives as `author`), listed in `notifications.held` and counted on the merged
  line; `post-merge` answers each, and its `close_session.py` run dismisses
  every remaining thread.

- **The PR notification sweep** (`pr_notifications.py`) — the one rule every
  caller applies, so **no PR notification is left showing**, for an open PR as
  much as a merged one. `dismiss --all` selects every PR thread on the repo
  **whatever the PR's state and its issue's Linear state**; `dismiss --pr N`
  selects every thread on the named PRs, unsubscribing unless
  `--keep-subscription` says they are not merged. **Unsubscribe only on merge,
  on the `--pr` and `--all` paths**: a merged PR's thread is two calls, never
  mark-all — ignore it, then mark it done — while any other (open, closed, or a
  PR whose state did not resolve) is marked done with its subscription kept, so
  new activity re-creates it; dry run unless `--apply`. The ignore is a `PUT`
  with `ignored=true`, never a `DELETE` on the subscription, which GitHub
  documents as not holding for a watcher of the repository. **A 404 on the
  mark-done counts as dismissed**, never failed: a stand-down and the shutdown
  sweep can race on one thread. Only a thread whose subject is a PR on the repo
  is selected; the list is paged to 500 threads, a larger backlog draining over
  successive runs; an unreadable list is a note, never a failed gate.

  **The callers.** The two repo-wide sweeps are the scheduler's: the upkeep
  pass's `notifications` step runs `--all` armed at startup, and the planning
  close-out runs it at shutdown, so a missed shutdown is cleared by the next
  startup. A session clears its own PR's threads three ways, each `--pr`
  in-process: the queue watch's exit (above), `close_session.py` before removing
  the worktree (having already refused an open PR), and a park's stand-down
  (`close_session.py --park`), which keeps the open PR's subscription. A thread
  that arrives mid-day on an open PR therefore shows until its session stands
  down, its PR leaves the queue, or the shutdown sweep — accepted. `--settled`
  (merged or closed PRs only, one mark-done per thread) remains for a by-hand
  run; no caller uses it. The per-thread cost is sequential, so `--all`'s
  ignore-then-done on a merged thread is bounded by the sweeps running daily:
  the merge tail has already ignored most merged threads. **Rejected**: an
  `--all` from every session at every tool touch, a call per commit or a push
  hook, and ignoring an open PR's threads — the next step only if threads still
  show.

- **Unsubscribing from a new PR's notifications** (`init-pr`) — right
  after the draft PR is created, so its lifecycle (CI, assignment,
  merge) doesn't ping the author in this solo / agent-driven flow. No
  MCP tool covers a per-PR subscription —
  `manage_notification_subscription` needs an existing thread and
  `manage_repository_notification_subscription` is repo-wide — so `gh`
  is the only path. The plausible **REST**
  `PUT …/issues/{n}/subscription` route **does not exist** (it `404`s,
  as a missing `notifications` scope also does);
  the working path is the GraphQL `updateSubscription` mutation, keyed
  by the PR's GraphQL **node id**:

  ```text
  gh api graphql -F id=<node_id> -f query='
    mutation($id: ID!) {
      updateSubscription(
        input: { subscribableId: $id, state: IGNORED }
      ) { subscribable { viewerSubscription } }
    }'
  ```

  The bootstrap first resolves the node id with `gh pr view <number> --json id`
  (`gh pr create` prints only the URL). A success reads back
  `viewerSubscription: "IGNORED"` (formerly `"UNSUBSCRIBED"`; either passes).
  The mutation needs the `gh` token's **`notifications`** OAuth scope, one of
  the needed set in `gh_scopes.py`; the upkeep auth preflight runs the refresh
  on a terminal when one is missing, else names it as an operator item. Without
  it the call fails with `INSUFFICIENT_SCOPES`. It's **best-effort**: `init-pr`
  continues if it errors, and the upkeep pass's notification sweep is the
  catch-all. Both commands run inside `init_pr_bootstrap.py`'s own process,
  under the tools-directory rule, so no new permission is needed.

- **The draft PR at bootstrap** (`init_pr_bootstrap.py`) and **the
  ready flip at the merge gate** (`ci_runs.py gate --ready`) —
  `gh pr create --draft` and `gh pr ready`. Each is one tool run so
  that none of its deterministic acts costs a turn, and a tool process
  cannot call the MCP. The flip runs after the gate's trigger lands,
  never ahead of it. Both touch only the PR's own title, body and
  draft state, the low blast radius of `create_pull_request`.

- **The credential pre-check** (`init_pr_bootstrap.py`'s `auth`
  step) — `gh auth status --active`, run before anything that mutates the
  worktree. The question *is* whether the `gh` CLI holds a working
  credential; the server carries its own PAT ("Authentication" below)
  and stays connected while `gh`'s token is expired, so an MCP call
  would give a **false all-clear**. The same output
  reports the **scope set**, checked against `gh_scopes.py`'s needed
  set. Run in-process, as is the bootstrap's next read.

- **The merged-PR pre-check** (`init_pr_bootstrap.py`'s
  `merged_check` step) — `gh pr list --search <ENG-###> --state all`
  with a `--json` field selection, a few rows. Same reasoning as the
  `upkeep.py` read below (only the fields the decision needs), and
  in-process for the same reason as the draft PR: a tool cannot call
  the MCP.

- **The field-selected `gh pr list --json` read** (`upkeep.py`) — it
  replaces a list-every-closed-PR call of full bodies *plus* the per-PR
  body fetches it would otherwise need. The worktree-prune reads
  `gh pr list --state closed` and `--state open`, each selecting only
  `number,headRefName,state`, **once** apiece: the closed set ties a
  finished branch to its PR, and the open set is the open-PR survival
  test. It reduces to the `Bash(gh pr list:*)` allow-rule.

- **A single-scalar commit or metadata lookup, field-selected through
  `gh api --jq`.** When the answer is one field, an MCP getter that
  returns the whole object is the wrong transport by two orders of
  magnitude (a release payload embeds every asset object and can
  overflow the tool-result cap). So for a version, a tag, a SHA, a
  timestamp or a single boolean, use the field-selected form:

  ```sh
  gh api repos/DASMAC-com/dropset/commits/<sha> \
    --jq '.commit.verification.verified'
  ```

  This is a **narrowness** exception, not a capability one: the MCP call
  would work, it just costs the whole object. Reach for the MCP getter
  when you genuinely want several fields. `--jq` is a flag rather than a
  pipe, so this stays inside the shell rules and reduces to a
  `Bash(gh api:*)` allow-rule.

- **The Git sync deploy wait** (`deploy_wait.py`) — a
  `gh workflow run` dispatch, then the polled `gh run list` /
  `gh run view` reads and one `gh api --jq .sha` branch-tip lookup,
  all inside the tool's own process, for the CI wait's reason
  (`docs/conventions/aws-infra.md` → "Waiting on a Git sync deploy").
  The dispatch is an **actions write** that moves a deploy branch, and
  the Bash prompt on `deploy_wait.py run` is its gate: never
  pre-approve the `run` subcommand (the read-only `sync` subcommand may
  be).

**Field-selecting is necessary but not sufficient: a
collection-valued field reintroduces the payload.** The rules above
read as "name your fields and the cost goes away", and that is false for
any field which is itself a per-item list — `files`, `commits`,
`comments`, `reviews`. Selecting one of those across N items multiplies
rather than narrows, on both transports.

So when you field-select, ask what shape each field returns:

- A **scalar** field (`number`, `mergeable`, `headRefName`, a SHA, a
  timestamp) is the cheap case these rules are written for.
- A **collection** field is not. If you need it, either bound it
  (one PR rather than a list) or compute over it **inside a tool** and
  return only the conclusion — which is what `review_diff.py --overlap`
  does for the "which open PRs touch my files" question: it fetches the
  per-PR file lists in its own process and prints only the
  intersection.

The one carve-out worth naming: a **path-only** file list for a single
PR is small and legitimately useful (`--json files --jq '.files[].path'`
for one PR), because the per-file additions/deletions/patch objects are
what make the full form expensive. Take it **instead of**
`pull_request_read` `get_files`, whose `minimal_output: true` reads as
protection and is not: it still returns every file's full **patch
text**.

**A `gh api` log fetch needs the escape-sequences flag, and silence
here is dangerous.** `gh api` refuses a response carrying terminal
escape sequences unless the allow flag is passed, and Actions job logs
are colorized — so every log fetch fails with **empty stdout**, and a
scanner that reads that as "no matches" silently measures nothing. Two
rules follow, and the second is the general one:

- Pass the flag when fetching a job log through `gh api`. (The path
  that works without special-casing is `gh run view --log-failed`
  wrapped in `run_quiet.py`, then `Grep` the captured log — see
  `review-pr`'s CI-failure branch.)
- **Never fold a transport failure into a zero count.** A log scanner
  must distinguish *fetch failed* from *fetched and found nothing*, and
  report the first as an error rather than a result. This applies to any
  scan-and-count over a fallible fetch, not only to logs.

Everything else stays MCP-first; `gh` is not a general-purpose escape
hatch.

Every tool takes `owner` and `repo`. This repo is
`DASMAC-com/dropset`, so pass `owner: "DASMAC-com"`, `repo: "dropset"`
on every call. The server collapses most reads into a single tool
dispatched by a `method` enum — `pull_request_read` covers `get` /
`get_diff` / `get_files` / `get_check_runs` / …, and `actions_list` /
`actions_get` do the same for Actions — so one tool name covers many
reads.

## Authentication (PAT header, not OAuth)

**Remote, but locally configured — which is what makes it usable on either
substrate.** The server runs at a GitHub URL, yet it is registered in user-local
settings with our own credential rather than riding claude.ai account auth. That
distinction, not MCP-vs-CLI, is the one that determines availability: a locally
configured MCP server is offered to a **Bedrock** session and a subscription
session alike whenever the session's MCP server set names it (`github` is in the
task and `analyze` sets: `session-helpers.md` → "MCP server sets"), while a
claude.ai-hosted connector is structurally absent on Bedrock.

So **this server stays as-is**, and an operator-reported failure of it on
a Bedrock session should be diagnosed against that split before anyone
edits config ([aws-infra](aws-infra.md) → "Hosted versus locally
configured").

The server is added at **user scope** with a PAT in an `Authorization`
header, read from `DROPSET_GITHUB_MCP_PAT` — never a committed file or
`~/.claude.json`. Unlike the plain `LINEAR_*` ids, the token is a
**secret**, so it is not written into `~/.zshrc` either: a
`_ds_secrets` helper resolves it from 1Password at session launch (see
`session-secrets.md` → "Launch-time resolution"), and
the registration below only references the variable, expanded when a
session starts. So a rotated token needs no config edit: replace the
value in the same 1Password item, and every launch's secrets gate
verifies it and re-reads a stale one (same section → "Rotating a
session secret").

```sh
claude mcp add --transport http --scope user github \
  https://api.githubcopilot.com/mcp/ \
  --header 'Authorization: Bearer ${DROPSET_GITHUB_MCP_PAT}' \
  --header 'X-MCP-Toolsets: all'
```

Two gotchas:

- **OAuth doesn't work.** Claude Code's built-in OAuth needs dynamic
  client registration, which this server doesn't support. The PAT
  header is the only path; a classic `repo` token already covers PRs
  and Actions read+write.
- **A newly added or reconfigured server loads on the next
  conversation, not mid-session.** After `claude mcp add` (or any
  header change), relaunch and start a fresh chat before the
  `mcp__github__*` tools appear.

**This pattern generalizes — reach for it before building around a
server.** Linear is registered the same way (`linear-automation.md` →
"Two ways to reach Linear's MCP"). Both **MCP** endpoints take
`Bearer <credential>`; Linear's GraphQL API takes the key bare, and
that bare form sent to its MCP endpoint returns an OAuth challenge
indistinguishable from OAuth-only. So try both shapes before concluding
a server has no key-based path.

The `X-MCP-Toolsets: all` header exposes the `actions` toolset (check
runs, job logs) alongside the defaults. The tradeoff: it also surfaces
write tools across every toolset (Dependabot, secret-scanning,
notifications, …); per-tool permission prompts are the backstop.

## Permission rules

Pre-approve the **reads** *and* the routine **PR-authoring writes** so
they don't re-prompt, and leave the genuinely destructive / irreversible
writes to confirm-on-use:

- **Pre-approve (reads):** `pull_request_read`, `list_pull_requests`,
  `actions_list`, `actions_get`, `get_job_logs`, `get_me`, and the
  `search_*` family.

- **Pre-approve (the companion `gh` reads, as `Bash(…)` rules):**
  `Bash(gh pr checks:*)`, `Bash(gh pr view:*)`,
  `Bash(gh api graphql:*)`, and `Bash(gh pr list:*)` — the polled /
  field-selected reads used in place of the full-object MCP calls
  (above). `init-pr`'s bootstrap makes its `gh` calls inside its own
  process, under the tools-directory rule, so it needs none of these.
  They're pre-approved on the same rationale (routine,
  low-blast-radius calls).

- **Pre-approve (the `gh api` REST reads):** `Bash(gh api repos/:*)` —
  a third `gh` shape, distinct from `gh api graphql` above and easy to
  miss because the two share a verb. `review-pr` uses it for the branch
  ruleset's check list (`repos/{owner}/{repo}/rules/branches/main`);
  the failing job's step conclusions
  (`actions/jobs/<id>`, or a run's `actions/runs/<id>/jobs`) are read
  inside `wait_for_checks.py`, which filters in Python. Reads only — the
  `gh api` **writes** are the bootstrap's `updateSubscription`
  mutation and the notification-thread `DELETE`s of
  `wait_for_checks.py --queue` and `upkeep.py`, each made in its own
  tool's process.

  The ruleset call site passes a `--jq` filter containing a `|`, a command
  **flag** the compound guard does not fire on ([shell
  commands](shell-commands.md) → "The guard hooks"). If it re-prompts on every
  run, move the filtering into the consuming tool rather than drop the
  carve-out.

- **Pre-approve (routine PR-authoring writes):** `create_pull_request`
  (`init-pr`'s fallback when the bootstrap's `pr` step stops twice —
  its `stopped_at` table) and `update_pull_request`
  (pr-title-description, review-pr). They touch only the PR's own
  title / body / draft-state, so a confirm prompt each run buys no
  safety. Pre-approving them is deliberate.

- **Confirm-on-use (merges, deletes, pushes, issue/actions
  mutations):** `merge_pull_request`, `delete_file`, `push_files`,
  `create_or_update_file`, `issue_write`, `actions_run_trigger`. These
  either land code, delete content, or mutate issues/workflows — the
  irreversible or far-reaching writes that warrant a per-use confirm.

The split, in one line: **pre-approve reads + the routine PR-authoring
writes; confirm-on-use for merges, deletes, pushes, and issue/actions
mutations.**

The MCP entries are `mcp__github__<tool>` permission strings, and one
allow-rule per read tool covers all of its methods. They go in
`settings.local.json`, **one shared file resolved through worktrees to
the main checkout**, so firming one makes it live in every worktree
(`guard-hooks.md` → "How settings files resolve across
worktrees"). Write one with
`python3 .claude/tools/allowlist.py add '<rule>'`.

## Actions: secrets, variables, and required checks

The secrets inventory, the secret-versus-variable rule, the required
status checks mirror, token permissions and the fork caveat live in
[`github-actions.md`](github-actions.md).
