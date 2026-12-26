# Node staging

The node has two pointer branches that AWS watches, `prod` and `staging`. Only
workflows move them: `node-image.yml`, on main, moves `prod` and rolls it back
behind the operator's approval in the `node-prod` environment; a PR's
`node-staging.yml` moves `staging`. A session takes staging by itself, one PR at
a time, once it has agreed its turn with the scheduler.

## Vocabulary

- A PR **asks for staging** with the `staging` label, after committing a
  **candidate tag** (`<node version>-rc.<N>`) to
  `infra/aws/deploy/node-staging.yml`. It **gives staging back** by
  emptying that tag; removing the label or closing the PR also releases.
- A **force-release** is a hand run of `node-staging.yml`, the
  operator's alone.
- A **release PR** is any PR that changes the version in
  `node/Cargo.toml`, whatever else it carries.
- The **node's inputs** are `docs/node/release.md`'s ("The version"). The
  version check's `--inputs-changed` mode says whether a PR changes them.

## Which PRs take a turn

A **release PR**, or one **adding a node migration**, is staged before it
merges: the version check holds the first (the wall, below), and
`rehearse_revert_check.py` wants the second's `REHEARSE-REVERT PASS` line.
Other PRs merge without a turn unless their issue calls for one (candidate tag:
the head's version plus `-rc.N`).

**Until the node's first deploy** no clone exists to rehearse: while the dev
config's `node.deployed` is false the check reports `skipped`, and a migration
PR merges unstaged, its description saying so. **The rule binds** once the
operator sets it true in the base checkout's `dev.toml`, after the first deploy.

## Releases

**The operator calls a release** by an issue that says so. No session
raises the version on its own judgment, and there is no cadence. The
**release issue** states:

- the new version;
- the target date;
- the issues the release is to contain;
- the tests to run on staging.

The release session starts once every listed issue has merged. Its PR
changes three things together, all made by
`python3 .claude/tools/node_release_bump.py <version>`: the crate
version, the crate's entry in `Cargo.lock` and `ImageTag` in
`infra/aws/deploy/node-prod.yml`. The tool refuses a version that is not
a plain `MAJOR.MINOR.PATCH` greater than the current one; it edits the
files only, and the session commits.

The release procedure:

1. Agree the turn with the scheduler ("Taking a turn").
1. Commit the bump and the candidate tag `<new version>-rc.1`; stage.
1. Run the issue's tests on staging; state the results in the PR.
1. Give staging back ("Taking a turn": empty the tag, wait for the
   staging release run to end green), then enqueue.
1. Message the scheduler that the turn is over only once the PR merges
   or is given up: a release's turn outlives giving staging back.

**The wall**: the version check fails a release PR, on the PR and in the
merge queue, when it was never staged or when the node's inputs differ
between the staged commit and what would merge. After such a failure:
rebase on main, commit the next candidate (`rc.N+1`), stage, run the
whole test list again, give staging back and enqueue. The one turn covers
every candidate, so the scheduler gives no other PR staging meanwhile.

After the merge the image workflow builds the release image, tags the
commit `dropset-node-v<version>` and waits for the operator's approval,
which moves prod. No session creates, moves or deletes such a tag, or
approves the run. The release session watches it to the running task:
`docs/node/release.md`, "After the merge".

## The soft hold

From the moment the scheduler gives a release its turn until that PR
merges or is given up, the scheduler enqueues and lets through **no PR
that changes the node's inputs**. A session with such a PR ready asks the
scheduler and waits for its word before enqueuing. An exception is the
scheduler's or the curator's choice, made knowing the release then
stages again. There is no queue freeze: a PR that leaves the node's
inputs alone merges throughout.

## Taking a turn

1. **Agree the turn with the scheduler first**, by message, naming the
   PR. With no scheduler running, the operator gives the turn in the
   session's own tab. A turn covers every candidate of that PR until its
   release.
1. Commit the candidate tag with `commit_push.py --no-skip-trailer` (the
   trailer would start no run), then ask:
   `python3 .claude/tools/node_staging.py request`.
1. On staging a session may run the deploy tool's `exec` itself; on prod
   only the operator's admin login can.
1. **Give staging back**: empty the tag (also `--no-skip-trailer`, which
   pushes), wait for the release run to end green, then enqueue; then message
   the scheduler that the turn is over (a release PR: on its merge, "Releases").
   `node_staging.py withdraw` removes the label when the PR leaves staging
   without that run.

A **refused** session (no turn, a lease held by another PR, a failed
run) stops and reports, never retrying in a loop.

A session never releases a lease it does not hold, never force-releases,
never approves a prod run and never moves either branch.

## The label tool

`.claude/tools/node_staging.py` is the one way a session changes the
`staging` label. `request` adds it and `withdraw` removes it, both on
the PR whose head is the current branch only: a `--pr` naming another
branch's PR is refused, as is a branch with no open PR, and a label
already in the asked-for state is a no-op. Exit 0 is done or already
so, 1 refused, 2 a git or gh failure.

## The pointer-branch guard

`.claude/hooks/no_pointer_branch_access.py` is a `PreToolUse` guard
with **no escape marker**. It refuses, in a Bash command or a GitHub MCP
tool call:

- a push to `prod` or `staging`, a deletion of either, a mirror or
  all-branches push, and any write to either branch's ref through the
  API (a ref update, a merge into it, a rename);
- a file, branch or PR-base write naming either branch;
- an approval of a waiting deployment;
- a hand run of `node-staging.yml` or `node-image.yml`;
- any change of the `staging` label other than through
  `node_staging.py`, including an MCP `issue_write` that replaces a
  whole label set.

Reads pass: a fetch, a log or a ref read of either branch, a push to an
ordinary branch, and `node_staging.py`. A `gh api` path or MCP workflow
id is percent-decoded first, as GitHub decodes it (`node-staging%2Eyml`
names the workflow).

**Its limit, plainly:** it reads command text, so it guards sessions that follow
the rules, not a determined bypass. A script file, the fields of an `--input`
request body, a workflow named by numeric id, a merge or rerun whose target it
cannot see, and a push whose destination is implicit all pass it. A careful
session could hit the last: a bare `git push` (or `git push origin HEAD`) from a
local `staging` or `prod` checkout updates that branch, so never check either
one out; read them as `origin/staging` and `origin/prod`. **The wall for prod is
the operator's approval** in the `node-prod` environment, not this hook.

### Wiring the pointer-branch guard

The script is committed with a self-test
(`python3 .claude/hooks/no_pointer_branch_access.py --self-test`); the
wiring is not. It needs both the `Bash` matcher and the GitHub MCP's,
and `make hook-wiring` reports it `MISMATCHED` when only one selects
it. One matcher selecting both, as below, is enough; so is its entry
filed under each of `Bash` and `mcp__github__.*`:

<!-- markdownlint-disable MD013 -->

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash|mcp__github__.*",
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_pointer_branch_access.py\" || { echo 'guard script missing: failing open' >&2 ; exit 0 ; } ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_pointer_branch_access.py\"",
            "statusMessage": "Checking for pointer-branch access",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

<!-- markdownlint-enable MD013 -->

The fail-open prefix follows `guard-hooks.md` → "Wiring fails open".
