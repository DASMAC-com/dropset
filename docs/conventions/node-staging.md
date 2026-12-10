# Node staging

The node has two pointer branches that AWS watches, `prod` and `staging`.
Only workflows on main move them: `node-image.yml` moves `prod` and rolls
it back, behind the operator's approval in the `node-prod` environment,
and `node-staging.yml` moves `staging`. A session takes staging by
itself, one PR at a time, once it has agreed its turn with the scheduler;
prod moves only on the operator's approval.

## Vocabulary

- A PR **asks for staging** with the `staging` label, after committing a
  **candidate tag** (`<node version>-rc.<N>`) to
  `infra/aws/deploy/node-staging.yml`. It **gives staging back** by
  emptying that tag; removing the label or closing the PR also releases.
- A **force-release** is a hand run of `node-staging.yml`. It is the
  operator's alone.
- The **node code paths** are `node/**`, `Cargo.lock`, the root
  `Cargo.toml` and `rust-toolchain.toml`.

## Which PRs need a turn

A PR must be staged before it merges if it changes the node code paths
or `infra/aws/node-service.yml`. No other PR needs a turn. A dependency
bump anywhere in the Rust workspace changes the lockfile, so it counts.
"Staged before it merges" is a rule, not yet a required check.

## Taking a turn

1. **Agree the turn with the scheduler first**, by message, naming the
   PR. With no scheduler running, the operator gives the turn in the
   session's own tab. A turn covers every candidate of that PR until its
   release.
1. Commit the candidate tag, push, then ask:
   `python3 .claude/tools/node_staging.py request`.
1. On staging a session may run the deploy tool's `exec` itself; on prod
   only the operator's admin login can.
1. **Give staging back**: empty the tag, push, wait for the release run
   to end green, then enqueue; then message the scheduler that the turn
   is over. `node_staging.py withdraw` removes the label when the PR
   leaves staging without that run.

A **refused** session (no turn, a lease held by another PR, a failed
run) stops and reports. It does not retry in a loop.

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
  whole label set. No session writes PR labels that way today.

Reads pass: a fetch, a log or a ref read of either branch, a push to an
ordinary branch, and `node_staging.py` itself. A `gh api` path is
percent-decoded before it is matched, since GitHub decodes it
(`node-staging%2Eyml` names the workflow).

**Its limit, plainly:** it reads command text, so it guards sessions
that follow the rules, not a determined bypass. A script file, the fields
of an `--input` request body, a workflow named by numeric id, a merge
or rerun whose target it cannot see, and a push whose destination is
implicit all pass it. The last is the one a careful
session could hit: a bare `git push` (or `git push origin HEAD`) from a
local `staging` or `prod` checkout updates that branch, so never check
either one out; read them as `origin/staging` and `origin/prod`. **The
wall for prod is the operator's approval** in the `node-prod`
environment, not this hook.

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
