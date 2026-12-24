<!-- cold-file: provenance only, never told to a session -->

# GitHub via MCP: evidence ledger

The measurements and incident narrative behind the rules in
[`github-mcp.md`](github-mcp.md), kept here so that file states each rule
once. Provenance only: nothing instructs a session to read this file, and
no rule lives here. Entries follow the order of the rules they support.

## The merge-queue probe

- **The GraphQL probe and the state read disagree both ways.** Measured
  on three PRs within an hour: one with GraphQL ahead of
  `gh pr view --json state,mergedAt`, one behind it, and one with both
  stale together. A rule naming either as the tiebreak is wrong half the
  time, which is why a terminal `MERGED` from any source is the
  invariant. `review-pr`'s history ledger carries the per-PR evidence.

## Inventory reads

- **An MCP list pays per PR, not per field.** Checking whether another
  open PR had claimed a migration number, measured twice in one session:
  `list_pull_requests` with `state: "open"`, `perPage: 20` and
  `minimal_output: true` cost **3.7k**; the
  `gh pr list --state open --json number,files --limit 30 --jq '…'`
  form filtered to the migrations directory returned two lines.
- **`head` / `base` re-embed the repository object.** The four scalars
  plus `head`, over 40 PRs, returned about 4.1k — a session's largest
  main-loop result — for one datum, the repository description repeated
  40 times; without `head` it is about a quarter of that.

## Notification reads and sweeps

- `list_notifications` once returned **3.7k tokens in a single call**
  for one thread id: it embeds the complete repository object (every
  `*_url` template) per notification.
- A 128-thread backlog at two calls per thread once ran 220 seconds,
  sequentially.
- The rejected per-session `--all` would put about twenty sessions
  racing on one inbox for what the shutdown sweep already gives.
- The REST `PUT …/issues/{n}/subscription` route `404`s on every PR,
  and a missing `notifications` scope also masks as a `404`.
- `gh pr create` prints only the PR's URL and the MCP
  `create_pull_request` only its numeric database id, hence the
  `gh pr view --json id` node-id lookup (`gh`'s `id` is the node id).

## Field selection

- **Single scalars.** `get_commit` cost about 1.3k to answer one
  boolean about signature verification; the same question through
  `gh api --jq` cost roughly five tokens. `get_latest_release`
  returned **60,413 characters**, overflowed the tool-result cap, and
  had to be redone.
- **Collection fields.** A `gh pr list --json number,files` paid about
  **4.0k** for a two-line answer across eleven PRs; the MCP file-list
  method with minimal output requested still returned **81,582
  characters**.
- **`get_files` with minimal output.** One call, made only to learn
  whether a PR carried a given migration, cost about **5.2k** — a
  136-line migration and a 211-line module inline — for a question the
  filenames answered.
- **The startup prune's read.** The list-every-closed-PR call it
  replaced cost about 104k tokens of full bodies.
- **Silent log fetches.** One 38-job log scan, every fetch refused for
  escape sequences, reported zero matches having inspected zero logs,
  and nearly became a wrong review finding.

## Authentication

- The locally configured server was confirmed on Bedrock on
  2026-09-10: a Bedrock worktree session received it along with the
  other eight locally configured servers and neither hosted connector.
- The OAuth refusal reads `does not support dynamic client registration`.

## Actions configuration

The rules these support now live in
[`github-actions.md`](github-actions.md) → "Secret vs variable vs committed
constant" and "Required status checks".

- The secret-versus-variable rule was first recorded only in a
  `frontend.yml` comment, and nothing governed Actions configuration
  before the section existed.
- The job-versus-step distinction bit in both directions: the
  token-icon liveness check was assumed to be a required check needing
  a ruleset edit to relax, when it was a step inside `Frontend`, and
  relaxing it was a workflow edit and nothing more.
- The fee-vault split, not yet built, was preferred over the fork guard
  because it would keep the gate's coverage on the merge path, where the
  motivating failure occurred, without making a required check
  unsatisfiable.
