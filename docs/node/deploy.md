# Checking a node deploy

GitHub holds no AWS identity, so it cannot see whether a move of the
`prod` or `staging` branch reached the running node.
`.claude/tools/node_deploy.py` answers that from your own AWS login,
follows a release to the running task, runs a node command on it, and takes the schema back past
a migration before a rollback. It holds no credential of
its own: every call is made as whoever runs it, so AWS decides who may
look and who may act. The profile comes from `--profile`, else the
optional `aws.profile` in the dev config (an unreadable file refuses
before any call); `--admin` selects the optional `aws.admin_profile`
instead, for a call that creates IAM (refused when unset; `--profile`
still wins); `--region` overrides the profile's region.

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
reads ([`running.md`](running.md), "What it prints"): a JSON object whose
`msg` is `started`, its `version` and `build` fields, or the plain
`dropset-node <version> <build> started`.

**Who may run it.** `status` needs only the read policy
`dropset-node-deploy-read` ([`infra/aws/README.md`](../../infra/aws/README.md)),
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

### The notes after the verdict

Three `note:` lines follow the verdict when they apply, and change
neither the verdict nor the exit:

- The stack is in `UPDATE_ROLLBACK_FAILED`: the note prints the one AWS
  CLI line that continues the rollback
  (`aws cloudformation continue-update-rollback --stack-name …`).
- No task is running healthy, and the newest stopped task of the service
  refused the schema: the note prints the whole `revert` line to run,
  with the image tag the branch's deploy file names and the version the
  refusing binary knows. Until the rollback run moves the branch it
  names the newer image; once it names the refusing image itself, which
  holds no down files, the note prints `<newer tag>` instead.
- `status prod` reads `AGREE` while the dev config's `node.deployed` is
  still false: the note says to set `deployed = true` under `[node]` in
  the base checkout's dev config, which makes the rehearse-revert check
  bind (below). A dev config that cannot be read gets a note saying so.

## `watch`

```sh
python3 .claude/tools/node_deploy.py watch prod
```

`status` answers once; `watch` follows a release from the merge to the
running task and ends on one line. It only reads, with the policy `status`
needs and `gh`, so a session may run it. It never approves a run. When a
release merges and who watches it: [`release.md`](release.md), "After the
merge".

The target is the `ImageTag` that `infra/aws/deploy/node-prod.yml` names on
main when the watch starts, or for `staging` the one its deploy file names on
the `staging` branch. `--expect <version>` names another, as for a rollback.

| Step        | What it waits for                                                                                                              | Limit                                             |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------- |
| `image run` | The `Node image` run of the release's commit, or the one started by hand for the target, to build the image                    | 60 minutes                                        |
| `approval`  | The operator's approval in `node-prod`. It prints the run's address, and the commit and version that approving moves `prod` to | 60 minutes                                        |
| `pointer`   | The branch to name the target                                                                                                  | `--timeout` (20 minutes), shared with the rollout |
| `rollout`   | `status` to read `AGREE` and the task's start line to state the target. It prints the pair it waits on, each time that changes | The rest of `--timeout`                           |

`staging` has no approval, so it starts at `pointer`. The watch keeps no
state: started at any moment it begins at the step that is true now, so it can
be stopped and run again, or run in the background.

It ends on one of these:

- `LIVE <env> dropset-node <version> <commit>, digest …, health …`: the
  target is running. The notes `status` prints after a verdict follow.
- `STOPPED …`: waiting cannot help. The image run failed, its approval was
  rejected or it ended without asking for one; the Git sync of the target's
  commit reads `FAILED`; the stack is rolling back; the node refused the
  schema (the `revert` line follows); the branch moved on to another version;
  or the deploy file names no `ImageTag`, as on free staging. A failure an
  earlier deploy left behind does not count, except a stack stuck in
  `UPDATE_ROLLBACK_FAILED`, which no deploy passes (the line that continues
  its rollback follows). An image run already over when the watch first sees it
  stops it only if no other run for the target appears within three minutes.
- `TIMED OUT …`: a limit passed, with the last verdict. When the branch moved
  and no sync of its commit started, it says so: the repair is the GitHub
  connection ([`infra/aws/README.md`](../../infra/aws/README.md)).
- `STOPPED …` and a `run:` line: a read was denied or failed, an AWS login
  that needs renewing included.

An image run that cannot be found or read for three minutes is said and passed
over, and the watch goes on from `pointer`, whose limit then starts at once:
raise `--timeout` if the approval is still to come. A failed read of the branch
is also ridden out for three minutes before the pointer moves; any other failed
read stops the watch. A run started by hand names its commit only in its first
job's log; until that can be read, the approval line says to check the commit
on the run's page.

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
- The node binary takes `reload` and `manifest` from the releases that add
  them (`manifest help` lists its commands; `docs/node/manifest.md`, "The
  manifest commands"). A command line it does not know prints its usage
  line and exits 3, starting nothing, so do not run `exec` against a node
  released before the command.
- It needs AWS's Session Manager plugin installed locally, and says so
  when it is missing.
- Its exit is the session's, not the node command's: read the output to
  learn whether the command succeeded.
- The subcommands do not depend on ECS. The tool is only the way to
  reach this deployment; they run the same on any machine.

**Who may run it.** `exec` needs `ecs:ExecuteCommand`, which is granted
to nobody by design. The operator's admin login has it and the agent
identity does not, so on prod a session asks the operator to run the
command. The tool reports the denial as such, never as a failure of the
node.

## Rolling back past a migration

An older image refuses a database that holds a migration it does not
know ([`records.md`](records.md), "The database"), so when a
version that carried a migration has to go back, the schema goes back
first, on the newer image, the only one holding the down files. Three
steps:

1. **The revert line**, below.
1. **The rollback run**, as it exists: the `Node image` workflow run by
   hand with the last good commit, then its approval. Its deploy file
   says desired count 1 and the older tag, so the older image starts
   against the reverted schema.
1. **The check**: `status` says `AGREE`, the task is healthy, and the
   database version is the older one.

The node is stopped first, so nothing migrates again between the steps
and the older image is never started against a schema it refuses. A
rollback run with the node still on the newer schema fails, and ECS
restores the newer image.

### `revert`

```sh
python3 .claude/tools/node_deploy.py revert prod --image <newer tag> --to <n>
```

In order, it:

1. **Guards.** Refuses an environment word that is missing or unknown,
   a tag that is not a plain tag, and a tag with no image in the
   service's image repository. Nothing is changed yet.
1. **Stops the node.** Sets the service's desired count to 0 on ECS and
   waits until no task of the service runs, going no further while one
   does. It never sets the count back: the rollback run does, so the
   service cannot restart on the newer image and migrate again.
1. **Prints the restore point**: the current time in UTC, and when it
   expires, from the cluster's backup retention (1 day when the cluster
   names none). On staging it says the clone is disposable instead.
1. **Shows the plan.** Registers a one-off task definition in its own
   family, `dropset-node-<env>-revert`: a copy of the service's current
   one with the image set to the newer tag, the command
   `dropset-node db revert --to <n>`, and no health check. It first runs
   it once as `dropset-node db status`, the release check below, then as
   the plan, waits, and prints its output: each version to undo and its
   down file's text.
1. **Asks for `<n>` to be typed.** Anything else stops here, nothing
   applied and the node left stopped.
1. **Applies.** Runs the same definition with
   `dropset-node db revert --to <n> --apply`, waits, and prints its
   output and exit code.
1. **Prints the database version** (a one-off `dropset-node db status`
   on the newer image) and the next step: the rollback run, then
   `status`. That read must exit 4, the database behind the newer
   image; an exit 0 means the database is still at the newer version,
   so the revert did not take.

A failed one-off task is reported with its exit code, or ECS's stop
reason when the container never ran, and the node is left stopped; a
failure while the apply task runs says it may have applied, and one
after it says the revert applied. A plan whose output could not be read
is not offered for confirmation. Every such failure exits 3.

The one-off task copies the service's **current** task definition, its
environment included, but drops every container secret: the `db` commands read
only the database settings, plain environment values, and their login is IAM
through the task role, never a secret. On staging it also swaps the execution
role for the revert family's own (`dropset-node-staging-revert-execution`, pull
and log only), read from the `dropset-node-foundation` stack's outputs; prod
keeps the service's. After a stack rollback the copied definition may be the
older version's: a newer version that needs a new setting fails its plan, and is
run by hand (below) with that setting added.

It reads nothing from the service stack, so it works while that stack
is stuck in a failed rollback. Continue that rollback after the
revert and **before** the rollback run, since a stuck stack takes no
update (`status` prints the line). An update rollback goes back to the
stack's prior settings, the older image, so the older node starts
against the reverted schema; the branch still names the newer tag, and
`status` disagrees until the rollback run moves it.

Whether the rollback run (or a continued rollback) sets a desired count
written outside the stack back to 1 is for the staging rehearsal of the
whole procedure (this `revert` on staging, then the rollback run) to
prove; `rehearse-revert` sets the count back itself, so it proves
nothing here. The template's count is 1 on both sides, so CloudFormation
may see no change to make. If the service stays at 0 after it, set it by
hand:

```sh
aws ecs update-service --cluster dropset-node-prod-cluster \
  --service dropset-node-prod-node --desired-count 1
```

**What a revert deletes.** Whatever the migrations above `<n>` added,
rows included. Those rows can be had back for the retention window only
by a point-in-time restore into a new cluster and a copy by hand; the
restore point the tool prints is the time to restore to.

**Who may run it.** On prod, the operator's admin login, as for `exec`.
The tool grants nothing.

**Which node release it needs.** The plan step runs `db revert --to <n>`
without `--apply` and expects it to change nothing. A node release whose
`db revert` applies at once, with no `--apply` flag, would apply there,
so before the plan the tool runs `db status` once on the newer image and
stops, nothing reverted, unless it exits 0 or 4: a node that takes
`db status` takes the plan-then-apply revert with it.

**Changing the revert path.** A PR that changes the revert path (this
tool's `revert` or `rehearse-revert`, the node's `db revert` or
`db status`, or the parts of the task definition the one-off task
copies) repeats the staging rehearsal of the whole procedure before it
merges and carries the result in its description, and its session hands
the curator a repeat of the prod run to file.

### `rehearse-revert`

```sh
python3 .claude/tools/node_deploy.py rehearse-revert staging
```

Proves a candidate's revert against real rows before it reaches prod.
Staging runs the candidate on a fresh clone of the prod database, which
the candidate migrated at start; the rehearsal takes that clone back to
prod's version and lets the candidate migrate it again. It refuses
`prod`. In order, it:

1. **Reads the two tags**: the candidate's from the staging service's
   task definition, prod's from the `prod` branch's deploy file.
1. **Probes**, read-only, with the candidate still running: a one-off
   `dropset-node db status` on prod's image. `match` means the
   candidate adds no migration: it prints `REHEARSE-REVERT SKIP` and
   changes nothing. Otherwise the clone must read `database-ahead`, and
   prod's binary version is `<n>`.
1. **Stops the node**: desired count 0 on ECS, waiting until no task
   runs.
1. **Reverts** on the candidate's image,
   `dropset-node db revert --to <n> --apply`, with no typed
   confirmation (the clone is disposable), timing it.
1. **Accepts**: `db status` on prod's image must exit 0 and read
   `match`, the proof that the older image takes the reverted schema.
1. **Restarts**: desired count 1, waiting for a healthy task; the
   candidate migrates the clone again.

It ends with one line, `REHEARSE-REVERT PASS`, `SKIP`, or `FAIL at <step>`
(`read`, `probe`, `stop`, `revert`, `accept`, `restart`), with the candidate
tag, prod's tag, both versions and the seconds the revert took. A failure, an
interrupt included, still sets the desired count back to 1 and says where the
clone is; when even that fails, it prints the `aws ecs update-service` line to
run by hand. A failure while the revert task runs is the exception: that task
may outlive its wait, and a restarted candidate would migrate against it, so
the count stays at 0 and the line says to wait until no revert-family task runs
first.

**When it runs.** In a candidate's staging turn
(`docs/conventions/node-staging.md`), once the candidate is healthy,
for a PR that adds a file under `node/migrations/`, before it merges.
The `PASS` line goes in the PR description; `review-pr` reports a PR
adding a node migration without one (`rehearse_revert_check.py`). It is
a session duty, not a required check: GitHub Actions hold no AWS
identity. Every PR adding a migration takes a staging turn, release or
not. Until the node's first deploy there is no clone to rehearse
against, so the check reports `skipped` and the PR says it merges under
the skip (`docs/conventions/node-staging.md`, "Which PRs take a
turn"). The skip ends when `node.deployed` is set after that deploy,
which `status prod` reminds of on every `AGREE` until it is.

**Who may run it.** The agent identity, through the
`dropset-node-staging-rehearse` policy in `node-foundation.yml`: the
staging service's desired count, one-off tasks in the staging revert
family with the revert execution role and the staging task role, the
foundation stack's outputs, and the image check. Nothing on prod.

### `revert` without the tool

For the day the tool is broken, these are the AWS CLI lines it issues,
for prod (`staging` in each name for staging). List the running tasks
first, stop the service, wait on those tasks, and list again to see
none:

```sh
aws ecs list-tasks --cluster dropset-node-prod-cluster \
  --service-name dropset-node-prod-node --desired-status RUNNING
aws ecs update-service --cluster dropset-node-prod-cluster \
  --service dropset-node-prod-node --desired-count 0
aws ecs wait tasks-stopped --cluster dropset-node-prod-cluster \
  --tasks <each task arn listed>
aws ecs list-tasks --cluster dropset-node-prod-cluster \
  --service-name dropset-node-prod-node --desired-status RUNNING
aws rds describe-db-clusters --db-cluster-identifier dropset-node-prod \
  --query 'DBClusters[0].BackupRetentionPeriod'
aws ecs describe-task-definition --task-definition \
  "$(aws ecs describe-services --cluster dropset-node-prod-cluster \
  --services dropset-node-prod-node --query 'services[0].taskDefinition' \
  --output text)" --query taskDefinition > revert.json
```

Edit `revert.json`: keep only the fields the tool's `REGISTER_KEYS`
names, those a registration takes (`containerDefinitions`, `cpu`,
`ephemeralStorage`, `executionRoleArn`, `ipcMode`, `memory`,
`networkMode`, `pidMode`, `placementConstraints`, `proxyConfiguration`,
`requiresCompatibilities`, `runtimePlatform`, `taskRoleArn`, `volumes`,
each where present), set `family` to `dropset-node-prod-revert`, and in
the `node` container set `image` to the newer tag, `command` to
`["dropset-node", "db", "revert", "--to", "<n>"]`, and delete
`healthCheck` and `secrets`. For staging, set `family` to
`dropset-node-staging-revert` and `executionRoleArn` to the foundation
stack's `StagingRevertExecutionRoleArn` output. Register it,
then run each one-off task this way, with
its command in the override, waiting and reading its log:

```sh
aws ecs register-task-definition --cli-input-json file://revert.json
aws ecs run-task --cluster dropset-node-prod-cluster \
  --task-definition dropset-node-prod-revert --launch-type FARGATE \
  --network-configuration '<the service networkConfiguration, as JSON>' \
  --overrides '{"containerOverrides": [{"name": "node",
  "command": <the command>}]}'
aws ecs wait tasks-stopped --cluster dropset-node-prod-cluster \
  --tasks <task arn>
aws ecs describe-tasks --cluster dropset-node-prod-cluster \
  --tasks <task arn> --query 'tasks[0].containers[0].exitCode'
aws logs get-log-events --log-group-name /dropset-node/dropset-node-prod \
  --log-stream-name node/node/<task id> --start-from-head
```

The commands, in order:

1. `["dropset-node", "db", "status"]`, the release check: go on only
   when it exits 0 or 4, since a node without it may apply at the plan.
1. `["dropset-node", "db", "revert", "--to", "<n>"]`, the plan. Read it.
1. `["dropset-node", "db", "revert", "--to", "<n>", "--apply"]`.
1. `["dropset-node", "db", "status"]`, the database version: it must
   exit 4, the database now behind the newer image.

Then the rollback run.

## Exit codes

| Exit | Meaning                                                                                           |
| ---- | ------------------------------------------------------------------------------------------------- |
| 0    | `AGREE`, `LIVE`, the exec session ran, the revert applied, or a rehearsal's `PASS` or `SKIP`      |
| 1    | `DISAGREE`, a watch that stopped on a fact or timed out, or not exactly one task to exec into     |
| 2    | The exec command, the revert or a `prod` rehearsal was refused, a usage error, or `<n>` not typed |
| 3    | A read, a tool, the login, the plugin, the exec, a one-off task or a rehearsal step failed        |
| 4    | AWS denied a call                                                                                 |
