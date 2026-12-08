# Checking a node deploy

GitHub holds no AWS identity, so it cannot see whether a move of the
`prod` or `staging` branch reached the running node.
`.claude/tools/node_deploy.py` answers that from your own AWS login, and
also runs a node command on the deployed task. It holds no credential of
its own: every call is made as whoever runs it, so AWS decides who may
look and who may act. The profile comes from `--profile`, else the
optional `DS_AWS_PROFILE`; `--region` overrides the profile's region.

## `status`

```sh
python3 .claude/tools/node_deploy.py status prod
```

It prints one line per fact, then a verdict. `--json` prints every read
in full instead.

| Line      | What it reads                                                                                                   |
| --------- | --------------------------------------------------------------------------------------------------------------- |
| `branch`  | The commit the branch points at, and the `ImageTag` that `infra/aws/deploy/node-<env>.yml` names at that commit |
| `sync`    | The latest Git sync of the service stack: its status, its commit and when it started                            |
| `stack`   | The status of `dropset-node-<env>-service` and its `ImageTag` parameter                                         |
| `task`    | The running task's status, health and image digest, and the version and commit from its start line              |
| `door`    | The count of inbound rules on the node's security groups, which must be zero                                    |
| `verdict` | `AGREE`, `DISAGREE` naming the first pair that differs, or `UNKNOWN` naming a read that was denied or failed    |

The start line is read in either form, so a task of any node release
reads ([`node.md`](node.md), "What it prints"): a JSON object whose
`msg` is `started`, its `version` and `build` fields, or the plain
`dropset-node <version> <build> started`.

**Who may run it.** `status` needs only the read policy
`dropset-node-deploy-read` ([`infra/aws/README.md`](../infra/aws/README.md)),
which the agent identity holds, so a session may run it.

### Reading `DISAGREE`

The pairs are checked in the order a deploy moves through them, and the
first that differs is named:

| Verdict                | Meaning                                                                                                                                     |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `DISAGREE branch/sync` | The latest sync is still running or failed, or a watched file (the deploy file or the template it names) changed since the commit it synced |
| `DISAGREE sync/stack`  | The sync succeeded, but the stack is not settled (`CREATE_COMPLETE` or `UPDATE_COMPLETE`), or its `ImageTag` is not the one the file names  |
| `DISAGREE stack/task`  | No task is running, two are (the service is still rolling), it is not `RUNNING` or is `UNHEALTHY`, or its image or version is not the tag   |
| `DISAGREE door`        | A security group of the node has an inbound rule. The node takes none, so one was added by hand                                             |

Git sync starts a sync only when a watched file changes, so a branch
moved over other commits leaves the latest sync at an older commit. That
agrees as long as both watched files read the same at both commits.

A pair whose read is missing is a disagreement too: `staging` has no
deploy file until the staging branch carries one. A pair whose read was
denied or failed, an AWS login that needs renewing included, is
`UNKNOWN` rather than `DISAGREE`, since the chain was not seen.

## `exec`

```sh
python3 .claude/tools/node_deploy.py exec prod -- manifest
```

It runs one `dropset-node` subcommand inside the running task through
ECS Exec and prints its output. Everything after `--` belongs to the
node; a leading `dropset-node` may be written or left out.

- Only the node's own subcommands pass (`manifest` and `reload`, named in
  the tool's `NODE_SUBCOMMANDS`), and no argument may carry a shell
  character. This is the manifest and reload path, not a general shell.
  The guard is the tool's, not a security boundary: AWS cannot limit
  which command an exec runs.
- The node binary does not take those subcommands yet. Until it does, it
  ignores its arguments and starts a second node in the task, so do not
  run `exec` before the node release that adds them.
- It needs AWS's Session Manager plugin installed locally, and says so
  when it is missing.
- Its exit is the session's, not the node command's: read the output to
  learn whether the command succeeded.
- The node knows nothing of AWS. The tool is only the way to reach this
  deployment; the subcommands run the same on any machine.

**Who may run it.** `exec` needs `ecs:ExecuteCommand`, which is granted
to nobody by design. The operator's admin login has it and the agent
identity does not, so on prod a session asks the operator to run the
command. The tool reports the denial as such, never as a failure of the
node.

## Exit codes

| Exit | Meaning                                                  |
| ---- | -------------------------------------------------------- |
| 0    | `AGREE`, or the exec session ran                         |
| 1    | `DISAGREE`, or not exactly one task to exec into         |
| 2    | The exec command was refused, or a usage error           |
| 3    | A read, a tool, the login, the plugin or the exec failed |
| 4    | AWS denied a call                                        |
