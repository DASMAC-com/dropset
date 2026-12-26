# AWS infrastructure (CloudFormation)

Account foundation for Dropset's AWS work. These templates stand up the
network and identity baseline a service stack attaches to. The node's
stacks stand apart, with their own network and roles in us-east-1: see
"The node's shared stacks" below.

Templates are CloudFormation YAML. They are deliberately plain and
parameterized — no CDK, no hard-coded account ids, regions, or CIDRs.

## Layout

```text
infra/aws/
  network.yml         VPC, public/private subnets (2 AZs), NAT, routing
  iam-baseline.yml    CFN deployment role, agent role, secrets policy
  cloudtrail.yml      multi-region audit trail + private log bucket
  bedrock-agent.yml   Bedrock agent IAM user, invoke policy, spend cap
                      and kill switch, monthly spend alert
  bedrock-session-permission-set.yml
                      the Bedrock-only Identity Center permission set agent
                      sessions sign in through, and its assignment
  node-connection.yml the node's GitHub connection, which the deploy
                      watcher's repository link reads
  node-foundation.yml the node's Docker Hub pull-through cache and image
                      repository, its secrets and settings parameters,
                      its task roles (prod and staging)
  node-network.yml    the node's VPC, subnets, routing, security groups
  node-database.yml   the node's prod Aurora PostgreSQL Serverless v2
                      cluster, its parameter group, subnet group and
                      instance, the read-only database role node_read,
                      the statistics role node_stats and the extensions
  node-service.yml    the node's service stack (prod or staging): log group,
                      and with an image tag the cluster, task definition
                      and service
  deploy/             Git sync deployment files (node-prod.yml, the node's
                      prod service stack)
  params/             per-stack example parameter files (<stack>.<env>.json)
  sql/                a database stack's SQL (sql/<stack>/NN-<name>.sql)
                      and render.py, which renders it into the template
```

## Conventions

- **Parameterized, not hard-coded.** Environment name, CIDRs, sizes,
  and retention are `Parameters` with sensible defaults. Override per
  environment with a file under `params/` — except `bedrock-agent.yml`,
  which has no parameter file: its values are edited in the console.
- **Exports as the seam.** Each stack exports its outputs (`VpcId`,
  subnet ids, role ARNs, …) namespaced by `EnvironmentName`. Later
  stacks consume them with `Fn::ImportValue` rather than re-declaring
  resources.
- **Linted twice.** Every template is checked by `yamllint` (the
  repo-wide strict config) and by `cfn-lint` (the pre-commit hook,
  scoped to `infra/aws/**` minus the Git sync deployment files,
  `*.deploy.yml` and `deploy/**`, which are not templates). Keys are
  ordered alphabetically to satisfy `yamllint`; this is cosmetic —
  CloudFormation is key-order agnostic.
- **No credentials in templates.** Secrets live in Secrets Manager and
  SSM Parameter Store; templates only reference them by ARN. A plain
  setting that is no secret (the node's) is created with its value.

## Deploy order and identities

`PowerUserAccess` (the day-to-day permission set) can create the
network and audit resources directly, but it intentionally cannot
create IAM roles, and it cannot pass a role to CloudFormation
(`iam:PassRole` is denied). That determines who deploys what.

1. **IAM baseline — admin, once.** Deploy `iam-baseline.yml` from an
   administrator identity (an `AdministratorAccess` permission set). It
   creates the `*-cfn-deployment` role, the MCP-gated
   `*-agent-provisioning` role, and the secrets-read policy.

   ```sh
   aws cloudformation deploy \
     --template-file infra/aws/iam-baseline.yml \
     --stack-name dropset-dev-iam-baseline \
     --parameter-overrides file://infra/aws/params/iam-baseline.dev.json \
     --capabilities CAPABILITY_NAMED_IAM
   ```

1. **Network and audit — PowerUser, directly.** Neither template
   creates IAM resources, so a PowerUser deploys them without
   role-passing.

   ```sh
   aws cloudformation deploy \
     --template-file infra/aws/network.yml \
     --stack-name dropset-dev-network \
     --parameter-overrides file://infra/aws/params/network.dev.json

   aws cloudformation deploy \
     --template-file infra/aws/cloudtrail.yml \
     --stack-name dropset-dev-cloudtrail \
     --parameter-overrides file://infra/aws/params/cloudtrail.dev.json
   ```

1. **Bedrock agent — admin.** Creates an IAM user and the spend guard's
   Lambda and Scheduler roles, so it needs the same named-IAM capability
   as the baseline. See "Bedrock agent identity" below for the two
   out-of-band steps that follow it.

   ```sh
   aws cloudformation deploy \
     --region us-west-2 \
     --template-file infra/aws/bedrock-agent.yml \
     --stack-name dropset-bedrock-agent \
     --capabilities CAPABILITY_NAMED_IAM
   ```

   It passes **no parameter override**, and there is no parameter file:
   every parameter not overridden keeps its live value, so a routine
   deploy changes only the template. Parameter values are edited in the
   console (see "Daily spend cap"). The four `TokenRate*` parameters have
   no default, so the stack's very first create also needs
   `--parameter-overrides` naming the four, typed at the prompt.

   **Migrating from the old `dropset-dev-bedrock-workers` stack.** The
   stack, the IAM user, the managed policy and all three exports were
   renamed together when the identity noun became *agent*. Because the
   **stack name** itself changed, the new stack is created rather than
   updated — but **create the new one first and delete the old one
   last**, which is safe here and gives the migration no downtime at
   all:

   1. Redeploy `iam-baseline.yml` (above), so the live baseline matches
      its template, which names `dropset-bedrock-agent` in the
      agent-provisioning role's stack scope. No deploy goes through that
      role (below): the agent stack deploys from the admin login.
   1. Deploy `dropset-bedrock-agent` with the command above.
   1. Mint the key against the **new** user and confirm a real Bedrock
      call (see "Bedrock agent identity" below).
   1. Delete the **old** user's API key. This step is not optional and
      not deferrable: an out-of-band service-specific credential blocks
      `iam:DeleteUser` with `DeleteConflict`, CloudFormation does not
      know it exists, and the stack delete below fails **part-way**
      without it. Note the user name here is the **old** one:

   ```sh
   aws iam list-service-specific-credentials \
     --user-name dropset-dev-bedrock-worker \
     --service-name bedrock.amazonaws.com
   ```

   ```sh
   aws iam delete-service-specific-credential \
     --user-name dropset-dev-bedrock-worker \
     --service-specific-credential-id <id>
   ```

   1. Only then retire the old stack:

   ```sh
   aws cloudformation delete-stack --stack-name dropset-dev-bedrock-workers
   ```

   **Nothing collides, which is what makes that ordering available.**
   Every name moved in the same deploy — user
   `dropset-dev-bedrock-worker` → `dropset-bedrock-agent`, policy
   `dropset-dev-bedrock-invoke` → `dropset-bedrock-invoke`, and all
   three exports — so the two stacks can coexist, and the old key keeps
   working right up until its user is deleted. Deleting first would
   instead open a window with no Bedrock identity at all, and no
   rollback if the mint then failed.

   The old API key does not survive the old user, so a new one is minted
   against the new user either way: the mint is part of this migration
   and not merely of the first install. Note the credential does not die
   *automatically* — the step above is what removes it, and until it
   does the user cannot be deleted at all. Nothing imports the old
   exports — verified before the rename — which is what made it free to
   take now rather than later.

A stack that creates IAM (a service stack's task roles), or that
passes a role when created (the node service stacks), deploys from the
admin login, as the baseline does; `PowerUserAccess` deploys the rest
directly. The `*-agent-provisioning` role is inert by decision: no
deploy goes through it (`docs/conventions/aws-infra.md` → "inert by
DECISION").

Validate a template without deploying. Run cfn-lint through its hook, which
pins the release and its bundled schemas; a global `cfn-lint` can read a
different cached schema set and disagree with CI:

```sh
python3 .claude/tools/lint_paths.py --files infra/aws/network.yml -- cfn-lint
aws cloudformation validate-template \
  --template-body file://infra/aws/network.yml
```

### The node's shared stacks

The node runs in **us-east-1**, and three shared stacks sit under its
service stacks: `dropset-node-connection` (`node-connection.yml`),
`dropset-node-foundation` (`node-foundation.yml`) and
`dropset-node-network` (`node-network.yml`). All three pass
`EnvironmentName` `dropset-node`; the resources that exist once per
environment inside them append `-prod` or `-staging` (the role
`dropset-node-prod-task`, the secret `dropset-node-prod/rpc/solana`).
Every node resource that takes tags carries `project=dropset-node`.

**All three are created and changed from the admin login**, in the
attended stack chore, and touched again only when their design changes.
The foundation creates IAM, so it takes the named-IAM capability. The
other two create none and a PowerUser could deploy them, but they go
from the same login so that the chore runs under one identity.

**The connection comes first, and its handshake is a console step.**
The connection is `dropset-node`, provider GitHub, in its own stack so
that no foundation change, IAM included, can touch it: a change to any
of its properties but its tags needs a replacement, which CloudFormation
refuses under a fixed name, and a renamed connection comes back under a
new ARN with the handshake to redo. A connection name is unique in the
account, so delete any connection already named `dropset-node` (one made
by hand in the console) before the first deploy, once nothing uses it:
the live foundation's `ProdSyncEnabled` and `StagingSyncEnabled` both
`false` (then no repository link exists) and
`aws codestar-connections list-repository-links --region us-east-1`
naming no link to it. CloudFormation creates the connection **pending**;
the organization owner then makes it available in the console
(Developer Tools → Settings → Connections → `dropset-node` → Update
pending connection), choosing the AWS Connector for GitHub app already
installed on the organization. The app install outlives any one
connection, so a replaced connection needs only the handshake, not a
new install, once both sync switches are `false` (below). The stack
exports the connection's ARN as `dropset-node-connection-arn`
(`<EnvironmentName>-connection-arn`), and the foundation imports that
export when a sync switch is `true`, so no ARN is written into a
parameter file. With both switches `false` the foundation reads no
export and deploys in an account without this stack. A `true` switch
with no export fails the deploy; nothing checks that the connection
reads `AVAILABLE`, so set a switch `true` only once it does. While the
foundation imports the export, the connection stack cannot be deleted
and its output cannot change: turn both switches `false` first, which
removes only the repository link, the sync role and the sync
configurations. The deploy:

```sh
aws cloudformation deploy \
  --region us-east-1 \
  --template-file infra/aws/node-connection.yml \
  --stack-name dropset-node-connection
```

Then the network and the foundation:

```sh
aws cloudformation deploy \
  --region us-east-1 \
  --template-file infra/aws/node-network.yml \
  --stack-name dropset-node-network \
  --parameter-overrides file://infra/aws/params/node-network.prod.json

aws cloudformation deploy \
  --region us-east-1 \
  --template-file infra/aws/node-foundation.yml \
  --stack-name dropset-node-foundation \
  --parameter-overrides file://infra/aws/params/node-foundation.prod.json \
  --capabilities CAPABILITY_NAMED_IAM
```

What each holds:

- **Foundation.** The Docker Hub pull-through cache rule (prefix
  `docker-hub`), its credential secret `ecr-pullthroughcache/docker-hub`,
  and the cache repository `docker-hub/dasmac/dropset-node`, created
  ahead of the first pull so that it is immutable and keeps the newest 50
  images. The node's seven secrets, per environment, under the names the
  service template reads: `<env>/rpc/solana`, `<env>/rpc/ethereum` and
  `<env>/rpc/base`, and `<env>/kraken/key-id`, `<env>/kraken/secret`,
  `<env>/coinbase/key-id` and `<env>/coinbase/secret`. The node reads no
  other secret: the service template names only these. The node's five plain
  settings in Parameter Store, per environment, each at the node's own
  default (`docs/node/settings.md`): `/<env>/enable` `ingest,record`,
  `/<env>/queue-mb` `256`, `/<env>/fee-refresh-secs` `3600`,
  `/<env>/heartbeat-secs` `60` and `/<env>/sample-secs` `10`. A value
  changes by a commit and a foundation deploy, never a `put-parameter`,
  so the stack never drifts; ECS reads it only when a task starts, so a
  running node takes it at its next task (a new tag or a forced new
  deployment). A create fails on a parameter that already exists, so
  delete any of the ten made by hand before the deploy that creates
  them, while no task is starting, carrying first into the template any
  hand value that differs from its default. A task execution role and a
  task role per environment: the first pulls the image, writes the
  environment's log group (`/dropset-node/<env>`) and reads its seven
  secrets, each by its own ARN, and its parameters; the second carries the
  ECS Exec channel. A service
  stack role per environment (`<env>-service-stack`, trusted by
  CloudFormation only), described with the service stacks
  below. The deploy watcher, behind two switches, `ProdSyncEnabled` and
  `StagingSyncEnabled`, both `false` by default: the repository link to
  `DASMAC-com/dropset` exists when either is `true`, and each
  environment's sync configuration only when its own is. The link
  imports the GitHub connection's ARN from the
  `dropset-node-connection-arn` export of its own
  `dropset-node-connection` stack, read only while a switch is `true`.
  The Git sync role `dropset-node-git-sync` exists with the
  link, trusted by the Git sync service for that connection only, and
  may open and run change sets on the two service stacks only, beside
  the account-wide stack listing and template check and the EventBridge
  rule Git sync manages; it holds no `iam:PassRole`, since a synced
  update runs as the stack's own role.
  The managed policy `dropset-node-deploy-read`, attached to the agent
  user `dropset-bedrock-agent`, reads the deploy: the two service stacks
  and their events, the two services and their tasks, and the two log
  groups, each by name; the sync status and the security groups are
  account-wide, since those reads define no resource type. It carries no
  write and no read of a secret or a parameter. A second managed policy,
  `dropset-node-staging-exec`, gives the same user ECS Exec
  (`ecs:ExecuteCommand`) on the staging cluster and its tasks only, the
  grant ECS Exec documents beside the `ecs:DescribeTasks` the read
  policy holds; nothing for prod. A third,
  `dropset-node-staging-rehearse`, runs the revert rehearsal
  (`node_deploy.py rehearse-revert staging`): the staging service's
  desired count, task definitions in the `dropset-node-staging-revert`
  family registered and run on the staging cluster, `iam:PassRole` to
  ECS tasks on the staging task role and the revert family's own
  execution role (`dropset-node-staging-revert-execution`: image pull
  and log write, no secret or parameter), `cloudformation:DescribeStacks`
  on this stack, whose `StagingRevertExecutionRoleArn` output names that
  role, and `ecr:DescribeImages` on the node's repository;
  `ecs:DescribeTaskDefinition` is account-wide, since it defines no
  resource type. Nothing for prod.
  `ProdDatabaseEnabled` (`false` until the prod database exists) adds
  the prod task role's `database` policy once `true`: `rds-db:connect`
  as the database user `node`, on that cluster only
  (`dbuser:<resource-id>/node`, the id imported from the database
  stack's `dropset-node-prod-database-resource-id` export). Three
  names carry no `dropset-node` prefix: AWS fixes the
  `ecr-pullthroughcache/` secret prefix, and the cache rule's
  `docker-hub` prefix and the repository name follow the Docker Hub
  path.
- **Network.** VPC `10.20.0.0/16`; public subnet A and private subnet A
  in `HostZoneId` (`use1-az4`), private subnet B in `SecondZoneId`. The
  private route table has no default route, so the database subnets
  cannot reach the internet; past the VPC's own range, its one route is
  the S3 gateway endpoint (no charge), for the telemetry job's export,
  whose policy admits only an upload to a bucket in this account.
  Security groups: `prod` and `staging`, the node groups (no inbound
  rule, all outbound; exports `dropset-node-prod-sg-id` and
  `dropset-node-staging-sg-id`), and `database` and `database-staging`
  (5432 from the matching node group only; `database` sends HTTPS out,
  which outside the VPC only the S3 endpoint can carry, and
  `database-staging` nothing).

**Every secret is created empty.** After the foundation's first deploy,
fill them by hand: the credential secret takes the JSON object
`{"username": "<docker-hub-user>", "accessToken": "<read-only token>"}`,
the shape ECR's Docker Hub cache reads, and the node's secrets take
their RPC endpoints and exchange keys. A new container whose listed
secret is empty does not start, so each stays unlisted, behind its
service switch, until it is filled.
The AWS docs do not say whether the cache rule's create accepts a secret
with no value yet, and a failed create rolls the stack back, deleting
the secret with it. So run the foundation's **first** deploy with
`--disable-rollback`: if the rule fails, the secret survives, and filling
it and re-running the deploy finishes the stack. Because the repository
is immutable, a tag re-pushed upstream never refreshes in the cache, so
the tag the service stack names is one image for good.

**`NodeSubnetMode` has two values.** `public`, the default and the
setting in use, runs the node in public subnet A with a public address:
no NAT gateway, no per-gigabyte processing charge on the market data it
receives, and still nothing can connect in, because the node groups have
no inbound rule. `private` adds private subnet C (`10.20.32.0/24`), one
NAT gateway with a fixed address in public subnet A and a route to it,
so the node has no public address and a fixed outbound one, at the NAT
gateway's hourly and per-gigabyte charge. The network exports the
subnet and the `AssignPublicIp` value for the mode it is set to
(`dropset-node-container-subnet-id`,
`dropset-node-container-assign-public-ip`).
CloudFormation refuses to change an export another stack imports, so
switching the mode is a sequenced change: first stop the service stacks
importing those two exports, then update the network, then point the
service stacks back at them.

### The node's database

`node-database.yml` is the prod database, the stack
`dropset-node-database` (`EnvironmentName` `dropset-node`), deployed after
the network, whose private subnets and `database` group it imports, from
the same admin login, which it needs since it creates IAM (the role of the
function declaring `node_read`, `node_stats` and the extensions, the policy a
reader logs in with, and the telemetry job's export role and read policy). The
network deploys first: the telemetry export reaches S3 through its endpoint.

```sh
aws cloudformation deploy \
  --region us-east-1 \
  --template-file infra/aws/node-database.yml \
  --stack-name dropset-node-database \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides file://infra/aws/params/node-database.prod.json
```

It holds the subnet group `dropset-node-prod` over private subnets A and
B; the Aurora PostgreSQL cluster `dropset-node-prod` (engine version
`EngineVersion`, 18.6 or later, default 18.6), encrypted, on Standard
storage, with 7-day backups, deletion protection, the `database` group
and IAM database authentication on; and one serverless instance
`dropset-node-prod-1`, not public, with Performance Insights at the
free 7-day retention. Capacity runs from `MinCapacity` 0.5 to
`MaxCapacity` 4 ACUs. RDS generates the master password (user
`postgres`) and keeps it in its own secret, exported as
`dropset-node-prod-database-master-secret-arn`; the Data API is on,
for a query from the console or the CLI with no network path to the
cluster.

**The data survives a delete.** Deletion protection refuses a stack
delete until it is turned off, and the delete then snapshots the
cluster first. A change that would replace the cluster fails instead,
since the cluster is named. While the foundation's `ProdDatabaseEnabled`
is `true` it imports the cluster's resource id, so the stack delete
also needs that switch `false` first, which removes the prod node's
database login. A major version upgrade (18 to 19) is a
template change too: the cluster does not set `AllowMajorVersionUpgrade`,
so a major `EngineVersion` alone fails the update, and it replaces the cluster
parameter group (below), whose family follows the major version. Before that
upgrade, drop the event trigger `node_read_select` (below) through the Data API:
AWS asks for event triggers to be deleted before a major version upgrade of RDS
for PostgreSQL. After it, deploy once more with `RoleRevision` raised by one,
which re-runs the role's statements and so declares the trigger again; a
prefixed table created in between gets its grant at that deploy. The extensions
`pg_stat_statements`, `pg_cron`, `aws_s3` and `aws_commons` stay in place
through the upgrade but keep their old versions, since the statements only make
a missing one: after it, run `ALTER EXTENSION <name> UPDATE` on each through the
Data API. RDS applies minor upgrades itself, so the running version can be ahead
of `EngineVersion`.

**The statement statistics need a restart.** The cluster parameter group
`ProdClusterParameterGroup` preloads `pg_stat_statements` and `pg_cron` (the
list replaces Aurora's default, `pg_stat_statements` alone), turns
`track_io_timing` on and `pg_stat_statements.track_utility` off, so a day
partition's drop is not recorded as a new statement each day, and sets
`cron.database_name` to `DatabaseName`, so `pg_cron` keeps its metadata, and
runs its jobs, in the node's database. The preload list and `cron.database_name`
take effect only when the instance restarts, a short outage; the prod database
is not relied on yet, so the restart costs nothing today, but it will once the
node writes to it. If `SHOW shared_preload_libraries` does not name both
libraries after the deploy that attaches or changes the group (the parameter
group's status reads `pending-reboot`), reboot the writer
(`aws rds reboot-db-instance --db-instance-identifier dropset-node-prod-1`),
then deploy again with `RoleRevision` raised by one: `pg_cron` can be made only
once its library is loaded and only in the database the running
`cron.database_name` names, so until the restart the statements skip it with a
notice and make the other two extensions. A changed `DatabaseName` takes the
same restart and redeploy, and leaves `pg_cron` and its metadata in the old
database, where its jobs no longer run: drop it there by hand.

**The node has no database password.** It logs in as the database user `node`
with its task role: the foundation's `database` policy, present once
`ProdDatabaseEnabled` is `true`. After the database's first deploy, create the
`node` user (granted `rds_iam`), set `ProdDatabaseEnabled` to `true` in the
foundation's parameter file, and redeploy the foundation, which imports the
cluster's resource id from the export `dropset-node-prod-database-resource-id`.
A login token lasts 15 minutes and is checked only when a connection opens, so
the node's pool asks the AWS SDK for a fresh token for each new connection. In
`prod` mode the service stack imports the writer endpoint from the export
`dropset-node-prod-database-endpoint`, so no file holds the hostname. The import
lives in the task definition, so it is read only once `ImageTag` is set. While
imported, the database stack cannot change or drop that export; a service stack
update that sets `DatabaseMode` back to `none`, or empties `ImageTag`, releases
it. The service stack's `DatabaseName` is the database the `node` user is set up
in, `postgres` until another is created (the template creates none).

**`node_read` is declared, not created by hand.** Readers of the node's history
log in as the database user `node_read`, never as `node`, which inserts. The
stack declares it through the custom resource `NodeReadRole`: a function runs
its statements through the Data API as the master user, in one transaction, on
the stack's create and on every update that changes them. Each deploy that runs
them sets the role to exactly the declared state, so a hand edit is put back at
the next one (raising the `RoleRevision` parameter by one re-runs them with no
other change): a login with no password and no other role attribute, a member of
`rds_iam` (without admin option) and of nothing else, `statement_timeout` 30 s
and `idle_in_transaction_session_timeout` 60 s with no other setting in any
database, `USAGE` on the `ReaderSchema` schema (default `public`) and `SELECT`
on each table there named `record_*` or `manifest_*`. Every other grant an
object's owner made to it on a schema, table, column, sequence, routine or this
database (a `CONNECT` aside), and every default privilege naming it, is revoked,
as is every membership, by its grantor; what `PUBLIC` holds (`CONNECT` and
`TEMPORARY` on the database, `USAGE` on the schema, types and languages,
`EXECUTE` on a routine granted to `PUBLIC`) it keeps.

The same statements declare the role `node_stats`, which the statistics job
runs as, and the extensions `pg_stat_statements`, `pg_cron` and `aws_s3` (with
`aws_commons`), each made when missing. `node_stats` cannot log in (no `LOGIN`,
no password, no `rds_iam`), has no setting in any database, is a member of
`pg_read_all_stats` alone, so it reads every role's statement text in
`pg_stat_statements`, and is granted to no role but the master (which holds it
with admin option from creating it, and with `SET` but not inherit for the
telemetry job, below). Every grant an object's owner made to it on a schema,
table, column, sequence, routine or this database, and every default privilege
naming it, is revoked, save on what it owns and the export's grants (below):
nothing on a `record_*` or `manifest_*` table.
`node_read` gains no grant of its own; as `PUBLIC`, it can read the
`pg_stat_statements` view's counts and timings for every role, though the text
only of its own statements.

The set-up function connects as the master user, since only the master may
create the roles and grant on others' tables, but it runs only the statements it
holds in its own code. Of the event it reads only the request type and the
reply fields; the database and schema come from its environment, which only the
stack sets. So an invoke, the stack's or any other, can do one of two things:
as a `Create` or `Update`, re-run the declaration above, which puts the role
back to exactly the declared state, or, as any other request type, run nothing.
Either way it sends its outcome (a failure's error text included) to the
response URL the event names. It cannot run SQL of its own, and no committed
policy grants the invoke. The resource carries the code's digest
(`CodeDigest`), so a change to the statements re-runs them at the next deploy;
`.claude/tools/tests/test_node_read_function.py` fails while the digest is
stale, and covers an event carrying its own SQL.

**The statements live in `sql/node-database/`, not in the template.** Each
`NN-<name>.sql` file there holds a piece of the declaration, applied in
file-name order, and is linted by `sqlfluff` with the migrations' settings. The
region of the function's code between `# BEGIN GENERATED` and `# END GENERATED`
is generated from them: never edit it by hand. After changing a file, run

```sh
python3 infra/aws/sql/render.py render
```

which rewrites the region (one Python string per statement, its `;` dropped,
its indentation stripped for yamllint) and sets `CodeDigest`. Its `check` form,
the `stack-sql-render` hook, fails `make lint` while the template is stale.

Since the statements are rendered into the function's code, a rollback re-runs
the old ones only if CloudFormation restores the function's code before it rolls
back `NodeReadRole`. If a deploy lands in `UPDATE_ROLLBACK_FAILED` on
`NodeReadRole`, continue the rollback skipping it (`continue-update-rollback`
with `--resources-to-skip NodeReadRole`), then deploy again with `RoleRevision`
raised by one. Each run is one transaction, so the role is in the old or the new
declared state, never between; the re-run sets it to the template's.

A table a migration creates later is covered without a deploy: the event trigger
`node_read_select` (its function is in the schema `node_read_trigger`) grants
`SELECT` on a new prefixed table in that schema as its creator. It does nothing
while `node_read` does not exist, and turns any failure into a warning, so it
never fails a migration; a table renamed onto a prefix gets its grant at the
next deploy. `DatabaseName` (default `postgres`) and `ReaderSchema` must match
the database and schema the `node` user's migrations run in. A stack delete
leaves the role in place, and says so; dropping it is a separate, deliberate
act. A reader's stack attaches the managed policy exported as
`dropset-node-prod-database-node-read-policy-arn`, which allows `rds-db:connect`
as `node_read` on this cluster only.

After a deploy, `infra/aws/checks/node-read.sql` is the acceptance check: run it
through the Data API in `DatabaseName` (`aws rds-data execute-statement` with
the cluster ARN, the master secret's ARN and `--sql file://…`). It reads only
the catalog and returns one row per departure from the declaration above
(table or column privileges, role attributes, settings, memberships, `CREATE`
on the schema or the database, default privileges, the event trigger), so an
empty result is a pass. It assumes the default `ReaderSchema`, `public`.
`infra/aws/checks/node-stats.sql`, run the same way, checks the statement
statistics: the preload list, the two tracking settings, `cron.database_name`,
the four extensions, `node_stats` (unable to log in, a member of
`pg_read_all_stats` alone, granted to no other role, no setting and none of the
grants above) and the telemetry schema and functions (below).

**The database measures itself once a day.**
`sql/node-database/70-telemetry.sql` declares the schema `telemetry`, owned by
`node_stats` and holding functions only; no other role, `node` and `node_read`
included, holds a right in it. Two functions build the day's readings as JSON
from Postgres's running counters, `telemetry.statements_reading()` (the 200
statements of this database with the greatest total time, then one sum of the
rest) and `telemetry.sizes_reading()` (the database, each table and day
partition of `ReaderSchema`, and each index with its use count). They need
nothing from AWS. `telemetry.collect()` writes each with
`aws_s3.query_export_to_s3` to `<kind>/<YYYY-MM-DD>.json` (the day in UTC) in
the readings bucket, with its caller's rights. A kind that fails leaves no
object for its day and does not stop the other; once both are tried, the call
fails naming each failed kind's error, so the job's run reads failed. Where
`aws_s3` is absent it writes nothing and says so, without an error. Every
reading carries `version`, `taken_at` and `sql_hash`, the SHA-256
of the SQL files, which `render.py` writes into the SQL and prints as
`python3 infra/aws/sql/render.py hash`. Nothing here resets the statement
counters. A sample of each reading, from a local run, is in
`sql/node-database/samples/`.

Two `pg_cron` jobs, owned by the master, run in `DatabaseName`:
`telemetry-collect` at 00:10 UTC, which switches to `node_stats` and calls
`telemetry.collect()` (a `pg_cron` job runs as a background worker, which a
role that cannot log in may not open), and `telemetry-trim-cron-history` at
00:20, which keeps 30 days of the master's jobs' runs in
`cron.job_run_details` (pg_cron's row security shows it no other role's). Each
deploy that runs the statements sets both to their declared schedule and
command, and puts back a hand change to the schema or its grants; until
`pg_cron` is made, it skips them with a notice. After a deploy, `cron.job` lists
both with their schedules and commands, and after 00:10 UTC,
`cron.job_run_details` shows whether the collect succeeded, and if not, each
failed kind's error.

The readings bucket is private, generated in name and exported as
`dropset-node-prod-database-readings-bucket`. Its objects expire after 400 days,
by its lifecycle rule; it refuses a request not over TLS; and it is kept on a
stack delete. The export refuses a bucket under S3's own keys (SSE-S3), so it is
encrypted with the AWS managed key `aws/s3` (SSE-KMS). The cluster's `s3Export`
role, `ReadingsExportRole`, which only this cluster may assume, may upload to
that bucket and do nothing else. The managed policy exported as
`dropset-node-prod-database-readings-read-policy-arn` lists and reads the
bucket: attaching it to the login the auditor's tools run under is the
operator's step (`aws iam attach-user-policy` or `attach-role-policy` with its
ARN).

The `node` user is still created by hand, by the database-creation chore,
which also makes it owner of its schema and picks the database it lives in.
Declaring it here would change that step, so it stays as it is.

### The node's service stacks

`node-service.yml` is the one template for both environments:
`dropset-node-prod-service` and `dropset-node-staging-service`. Git sync deploys
the prod stack from `deploy/node-prod.yml` on the `prod` branch, which only the
`Node image` workflow moves, on the operator's approval
(`docs/ci/node-and-releases.md`, "11. The node image"), and the staging stack
from `deploy/node-staging.yml` on the `staging` pointer branch, which the
`Node staging` workflow moves (`docs/node/release.md`, "Staging"). The prod
stack is first created from the admin login with
`params/node-service.prod.json`, which runs no task. Nothing in it creates IAM
or a security group: the task roles come from the foundation's exports and the
node's group, subnet and public-address setting from the network's.

**Each service stack runs as its own role**, the foundation's
`<env>-service-stack` (exported as `<env>-service-stack-role-arn`), passed with
`--role-arn` when the stack is created; every later update, a synced one
included, runs as it. The
role holds what CloudFormation needs to create, update and delete the stack's
four resources, each by its `<env>` name: the cluster, the log group, the task
definition and the service. Its `iam:PassRole` names only that environment's
task role and execution role, passed to ECS tasks only, which is what keeps a
prod stack off the staging roles. Five actions that AWS defines on no resource
type are on `*`: the task definition's describe and deregister, and three
read-only log describes. Once the stack and its branch exist, set the
environment's sync switch on the foundation to `true`.

**After prod's first deploy, switch on the revert check.** Once
`python3 .claude/tools/node_deploy.py status prod` first reads `AGREE`, set
`deployed = true` under `[node]` in the base checkout's dev config. Until then
the rehearse-revert check skips every PR adding a node migration
(`docs/node/deploy.md`, "`rehearse-revert`"), and `status prod` prints a note
saying so on each `AGREE`.

**With `ImageTag` empty the stack holds only the log group**
(`/dropset-node/<env>`, 30-day retention). A set tag adds the cluster
(`<env>-cluster`), the task definition (`<env>-node`) and the service
(`<env>-node`); setting the tag back to empty removes those three and
leaves the stack standing. The service runs one Fargate task on Linux
ARM64 with ECS Exec on, replaces it in place (minimum healthy 0, maximum
100 percent), and the deployment circuit breaker rolls a failed rollout
back. The container runs the image from the cache repository by tag,
checks health with `dropset-node health` every 60 seconds (timeout 5,
3 retries, start period 60), has 30 seconds to stop, runs under an init
process, and logs through `awslogs` in non-blocking mode.

| Parameter         | Default                | Meaning                                                                 |
| ----------------- | ---------------------- | ----------------------------------------------------------------------- |
| `EnvironmentName` | `dropset-node-staging` | `dropset-node-prod` or `dropset-node-staging`: every name's prefix      |
| `ImageTag`        | empty                  | the version (`-rc.N` on staging); empty: no cluster, task def, service  |
| `DesiredCount`    | `0`                    | 0 or 1 tasks; the prod deployment file sets 1                           |
| `Cpu`, `Memory`   | `256`, `512`           | the task's size                                                         |
| `DatabaseMode`    | `none`                 | `none`, `prod` (prod only) or `clone` (staging only, resources to come) |
| `DatabaseName`    | empty                  | `DROPSET_NODE_DB_NAME` in `prod` mode, required there                   |
| `SharedStackName` | `dropset-node`         | the shared stacks' `EnvironmentName`, whose exports are imported        |
| five switches     | `false`                | one per secret group, below                                             |

**Where each variable comes from.** `DROPSET_NODE_RUN_DIR` is `/tmp`. In `none`
mode `DROPSET_NODE_DB_MODE` is `none`, so the node starts with no database
(`docs/node/settings.md`, "Settings"); in `prod` mode the database host and name
are plain values. The five plain settings (`DROPSET_NODE_ENABLE`, `_QUEUE_MB`,
`_FEE_REFRESH_SECS`, `_HEARTBEAT_SECS`, `_SAMPLE_SECS`) are read from Parameter
Store at `/<env>/enable`, `/<env>/queue-mb`, `/<env>/fee-refresh-secs`,
`/<env>/heartbeat-secs` and `/<env>/sample-secs`, which the foundation creates
for each environment (above); this template only names them, and ECS does not
start a container that names a missing one. The secrets come from Secrets
Manager, each behind a switch that stays `false` until the secret is filled,
since an empty listed secret also stops the container: `SolanaRpcSecret`,
`EthereumRpcSecret` and `BaseRpcSecret` (`<env>/rpc/<chain>`, as
`DROPSET_NODE_RPC_<CHAIN>`), `KrakenSecrets` and `CoinbaseSecrets`
(`<env>/<exchange>/key-id` and `<env>/<exchange>/secret`, as the pair's two
variables). `AWS_REGION` is provided by ECS.

## Tearing down

Most stacks delete cleanly and recreate from the templates:

```sh
aws cloudformation delete-stack --stack-name dropset-dev-network
aws cloudformation delete-stack --stack-name dropset-dev-cloudtrail
```

**Two stacks have a resource CloudFormation will not clean up for you —
and they fail in opposite ways.** The CloudTrail log bucket is retained
on purpose, so that stack's delete **succeeds** and simply leaves the
bucket behind (below). The Bedrock agent user carries an out-of-band API
key that blocks `DeleteUser` with `DeleteConflict`, so that stack's
delete **fails part-way** until the credential is deleted first, per
"Bedrock agent identity" below.

The CloudTrail **log bucket is deliberately kept** when its stack is
deleted: it carries `DeletionPolicy: Retain` so an accidental stack
deletion cannot destroy the audit logs. Its name is deterministic
(`${EnvironmentName}-cloudtrail-${AWS::AccountId}`), so a later redeploy
collides with the retained bucket. A *full* teardown — e.g. to recreate
the trail from scratch — is therefore a deliberate extra step: empty and
delete the retained bucket first, then redeploy.

```sh
aws s3 rb s3://dropset-dev-cloudtrail-ACCOUNT_ID --force
```

Because the one deterministic name is reused each cycle, this never
accumulates orphan buckets; `Retain` only makes the delete explicit
rather than automatic.

**The node's connection stack deletes cleanly but never recreates the
same connection.** A deleted connection's ARN is never reused, so a
redeploy of `dropset-node-connection` makes a new, pending connection:
the organization owner redoes the handshake, and the foundation is
redeployed with the new ARN, per "The node's shared stacks". Delete it
only with both sync switches `false`, since the foundation's repository
link and Git sync role read its ARN.

## Bedrock agent identity

`bedrock-agent.yml` stands up the identity that Bedrock agent sessions
authenticate as: an IAM user, a managed policy scoped to model invocation from
one source address through inference profiles in the stack's region, a daily
spend cap (see "Daily spend cap" below), and an optional monthly spend alert. No
alert address is committed: you enter `BudgetAlertEmail` in the console, and it
never reaches the repo. Without it there is no monthly budget, since a budget
with an undeliverable subscriber is a tripwire that silently never fires, and
the spend-cap alarms email nobody — though the cap's kill switch still works.
Operator-attended sessions are unaffected — they keep using the subscription and
never touch this stack.

Two steps cannot be expressed in CloudFormation and follow the deploy
by hand. Both are one-time as deploy steps — but note that step 1's
policy detach recurs on every key rotation, as that step explains.

### 1. Mint the API key (out of band, on purpose)

A long-term Bedrock API key is an IAM **service-specific credential**
for `bedrock.amazonaws.com`, and there is no CloudFormation resource
type for one — `AWS::IAM::ServiceLinkedRole` is the only related type
CFN exposes. That absence is convenient rather than limiting: a custom
resource that minted the key would have to surface the secret through
stack outputs or events, which is strictly worse custody than never
letting CloudFormation see it at all.

So the template creates the *user*, and the key is minted against that
user in the IAM console, by hand.

**The cost of that split shows up at teardown, not at create.** A
service-specific credential is a child of the user that CloudFormation
does not know exists, and `iam:DeleteUser` refuses with `DeleteConflict`
while one is attached — so deleting or replacing this stack fails
part-way unless the credential is removed first. Measured during the
worker-to-agent migration. Do this before any delete or rename of the
stack:

```sh
aws iam list-service-specific-credentials \
  --user-name dropset-bedrock-agent \
  --service-name bedrock.amazonaws.com
```

```sh
aws iam delete-service-specific-credential \
  --user-name dropset-bedrock-agent \
  --service-specific-credential-id <id>
```

**This is not an argument for moving the key into the template**, which
is the natural next thought. It cannot go there — there is no resource
type for it, and a custom resource would have to surface the secret
through stack outputs or events, which is the worse-custody trade the
paragraph above rejects. It is also **not drift**: the template declares
no credential, so nothing has diverged from it. It is an ordering
requirement, and documenting it is the whole fix.

**The key is operator-only.** It is generated in the console, copied
once, and pasted into 1Password by a person. No tool, script, or agent
session ever reads, prints, or handles the value — which is why this is
a console procedure rather than a command this repo could run for you.

In the IAM console: **Users** → `dropset-bedrock-agent` →
**Security credentials** → **API keys** → **Generate API key** → choose
**Amazon Bedrock** as the service → pick an expiration → **Generate**,
then copy the value.

**Rotation is yearly: mint with a 365-day expiry.** The expiry is the
schedule, and a reminder fires about two months before it lands.
Leak exposure on this key is bounded to credit burn rather than data,
and the daily spend cap (below) emails as that burn climbs and, while
armed, bounds it. Those two controls are why a year-long key is
acceptable here.
Monthly rotation was the rule before the cap existed.

Two things to know about that dialog:

- The value is shown **once**. There is no way to read it back later, so
  a lost key is re-minted and the old one deactivated, never recovered.

- Generating the key is **reported** to auto-attach the
  `AmazonBedrockLimitedAccess` managed policy to the user. That would be
  broader than this stack intends, so check the user's **Permissions**
  tab afterwards and detach anything beyond
  `dropset-bedrock-invoke` — Claude Code needs nothing the invoke policy
  does not already grant.

  **Treat that as a check, not as a known fact.** The CloudTrail record
  does not corroborate it, across **three** mints:

  - **2026-09-04 00:37:16 UTC** (the first). Over the 90-day window
    there is **no `AttachUserPolicy` for `AmazonBedrockLimitedAccess` at
    all**, and no attach of any kind follows the mint. The only two
    attaches are the template's own — one 36 seconds after `CreateUser`,
    one in the later policy rename.
  - **2026-09-09 00:34:09 UTC** (the worker-to-agent re-mint), and this
    one is a **true before/after on the same user**: attached policies
    were `{dropset-bedrock-invoke}` immediately before the mint and
    `{dropset-bedrock-invoke}` immediately after. The only attach in
    that window is CloudFormation's, 2.5 minutes *before* the mint; the
    only detach is the old stack's teardown, 12 minutes after.
  - **2026-10-13 00:36:04 UTC** (the first rotation, minted in the
    console as `dev-admin`). Attached policies were
    `{dropset-bedrock-invoke}` before and after. There was no
    `AttachUserPolicy`, `DetachUserPolicy` or `PutUserPolicy` in the
    window, though the mint's own `CreateServiceSpecificCredential` is
    present. The previous key was deliberately left Active to expire on
    its own (2026-12-08), so sessions that already held it kept working.
    Two Active keys until then is intended.

  Read the bound on that honestly before acting on it. Three mints is
  still a small n, and an absent event is weaker evidence than a present
  one, since the console could in principle attach through an API that
  logs under another name or under an AWS-internal principal this trail
  does not capture. Every window shows management events *were* being
  recorded: the first two hold `CreateUser`, `CreatePolicy`,
  `CreateServiceSpecificCredential` and both attach/detach pairs, and
  the third holds the mint's own `CreateServiceSpecificCredential`. So a
  silent trail is not the explanation.

  Hence: keep the step, drop the certainty. Detaching a policy that was
  never attached costs one glance at a tab; skipping a check that turns
  out to be needed silently re-widens the identity.

  **The lookups must target `us-east-1`.** IAM is a global service and
  its events land there, not in the stack's `us-west-2` — the same query
  against `us-west-2` returns zero events for every one of these names
  and reads exactly like "it never happened".

**Rotating it.** Rotate yearly, before the key's expiry. Expiry is
silent from this repo's side. Nothing here warns you, and the launcher
only makes the first failed call readable instead of opaque. The
warning is a dated Linear reminder filed at each mint. IAM holds at
most **two** Bedrock keys per user, and an expired key may still count
toward that limit. So when two are already listed, first delete the one
that is expired, or that has been replaced and is no longer used by any
running session. Never delete the key the 1Password field currently
holds: it goes only after its replacement works (step 4 below). List
the current
credentials, their status and their expiry dates with:

```sh
aws iam list-service-specific-credentials \
  --user-name dropset-bedrock-agent \
  --service-name bedrock.amazonaws.com
```

That returns metadata only — never the secret — including the
`ServiceSpecificCredentialId` the delete step needs.

Rotate by generating *before* revoking, so there is no window with no
working key:

1. Generate a new key the same way, in the IAM console.
1. Update the existing 1Password field in place. Launching resolves the
   reference fresh each time, so nothing else has to change: no redeploy,
   no edit to this repo, no change to the runtime config.
1. Launch an agent session and confirm it makes a real call.
1. Only then deactivate or delete the old credential, by its
   `ServiceSpecificCredentialId`.

**Re-check the attached policies after every mint**, not just the first
— the check above is part of every rotation. The user's Permissions tab
should list only `dropset-bedrock-invoke` — plus, after a spend-cap
trip, `dropset-bedrock-spend-cap-deny` (see "Daily spend cap" below).
That one is the expected exception: it only removes access, and its
`AttachUserPolicy` event in CloudTrail is made by an assumed role whose
generated name contains `SpendKillFunctionRole`, not by a person. A
rotation that skips the check would leave a re-widened identity out of
step with what this template declares, and nothing else would report it.

Verify it from the command line with the same two reads, remembering the
region:

```sh
aws iam list-attached-user-policies --user-name dropset-bedrock-agent
```

```sh
aws cloudtrail lookup-events --region us-east-1 \
  --lookup-attributes AttributeKey=EventName,AttributeValue=AttachUserPolicy
```

**The first needs an IAM-capable identity; the second does not.**
`cloudtrail:LookupEvents` is not an IAM action, so `PowerUserAccess` can
run the lookup — but it is denied `iam:ListAttachedUserPolicies` and
`iam:ListServiceSpecificCredentials` outright, so an agent session on
the usual SSO role cannot run the direct permissions read at all. On
that role, CloudTrail is the only one of the two checks available.

Store it in 1Password as one item per provider with a named field per
credential, giving a reference of the shape
`op://<vault>/<item>/credential` — the same shape the other session
secrets use, and a valid Secrets Manager id under the `dropset/` prefix
if one is ever needed there (see
`infra/localnet/secrets.local.env.example`). Only the placeholder shape
belongs in tracked files: the real vault and item names stay in the
untracked runtime config, because committing them would publish the
layout of a personal secret store into permanent git history.

### 2. Opt the account into `aws_review` retention

**Done on 2026-09-03**, in all three routed regions; recorded here
because it is invisible in the console. Claude Fable 5 and 5.1 require
human review as a condition of access, so a region left at the default
`inherit` mode resolves to `default` and blocks every request to them.

**The setting is PER-REGION, despite being called account-wide, and this
is the trap.** `PutAccountDataRetention` writes only the region it is
called in. Retention follows the *destination* region, and the `us.`
inference profile routes across three of them, so all three need it —
setting only one leaves the others at `inherit`, and a request that
routes to a missed region fails with

```text
400 data retention mode 'default' is not available for this model
```

which names neither a region nor the setting, and looks nothing like a
retention problem. This was hit for real: the opt-in was made in
us-east-1 while inference ran in us-west-2. Set it in every region the
chosen profile routes to, and read each one back.

Review is carried out **by AWS, inside the AWS boundary**. Content is
not shared with the model provider — `provider_data_share` is a legacy
mode that grants a permission AWS does not exercise today, and new
configurations use `aws_review`.

There is no console UI for this, and no `aws bedrock` CLI subcommand
either — it is an API-only setting. It was set here through the Bedrock
control-plane operations `GetAccountDataRetention` and
`PutAccountDataRetention` (`GET` and `PUT /data-retention`, body
`{"mode": "aws_review"}`) signed with SigV4, which is what let it be
done before any API key existed. Any SigV4 client works; with `boto3`:

```python
for region in ('us-east-1', 'us-east-2', 'us-west-2'):
    boto3.client('bedrock', region_name=region).put_account_data_retention(
        mode='aws_review')
```

Read each region back with `get_account_data_retention` rather than
trusting the write: a region still reporting `inherit` is the one that
will fail, and it fails only when a request happens to route there.

The user guide documents an equivalent bearer-token form, useful once a
key exists. It is quoted verbatim below — including its single hardcoded
region, which is exactly the trap above: run it once per routed region,
not once. Note also that the user guide's example omits `-X PUT`, so as
written `curl` sends POST, while the API reference documents the
operation as `PUT /data-retention`; the `boto3` form above is the one
this account was actually configured with.

```sh
curl https://bedrock-mantle.us-east-1.api.aws/v1/data_retention \
  -H "x-api-key: $BEDROCK_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{ "mode": "aws_review" }'
```

Models whose `allowed_modes` include `none` are unaffected by the
account setting — a more permissive account mode does not cause their
content to be retained, which is what keeps executor-tier traffic out of
review while its model allows `none`. The opt-in dates from when
Fable 5.1 was the ratified agent model, and it is kept because a
Fable-class model has to keep working without an infrastructure
change — `schedule`, whose default is the advisor tier on Bedrock, and
an `[Architect/Bedrock]` issue depend on it. So read the opt-in as removing a
constraint on which models are selectable, not as a statement about
what happens to executor-tier traffic.

**It cannot be narrowed to spare Fable traffic.** The opt-in is a
condition of Fable access, not a dial on it: a region whose mode is
not `aws_review` refuses Fable outright (the `400` above), and the
mode is per-region rather than per-model or per-identity. So a Bedrock
Fable session is a retained session, and the operator has accepted that
for the pinch case.

### Why the `us.` inference profile, not `global.`

Both profiles exist and are `ACTIVE` for Fable 5.1. They differ in the
foundation-model ARNs they route to, which is what settles it:

| Profile                             | Routes to                             |
| ----------------------------------- | ------------------------------------- |
| `us.anthropic.claude-fable-5-1`     | `us-east-1`, `us-east-2`, `us-west-2` |
| `global.anthropic.claude-fable-5-1` | a region-less ARN, i.e. anywhere      |

The global profile's region-less ARN cannot be pinned in an IAM policy,
so residency could only be asserted, never enforced. The `us.` set is
three named regions, which the invoke policy approximates with a `us-*`
resource wildcard — a prefix match, so it also admits `us-west-1` and
any future `us-` region. That is wider than the set opted into
retention, and still US-only, which is the property at issue
here. Retention follows the destination region, and this account has
just opted into having that content retained for human review — so
keeping it inside US regions is the conservative pairing. Revisit only
if throughput headroom ever justifies it.

### Launching an agent session

**The `issue <n>` verb does this for you** — `.claude/shell/init.zsh` exports
the set below, resolves the key from 1Password at launch, and hands the
model to `claude` for that one command rather than exporting it. See
`docs/conventions/session-helpers.md` → "The verb table" for it and
the substrate rule that decides which verbs get these
exports at all. What follows is the equivalent by hand, for debugging a
launch that misbehaves:

```sh
export CLAUDE_CODE_USE_BEDROCK=1
export AWS_REGION=us-west-2
export ANTHROPIC_DEFAULT_HAIKU_MODEL="$DROPSET_MODEL_BACKGROUND"  # if set
export ENABLE_PROMPT_CACHING_1H=1
export AWS_BEARER_TOKEN_BEDROCK="$(op read \
  --account "$DROPSET_OP_ACCOUNT" "$DROPSET_OP_BEDROCK_REF")"
ANTHROPIC_MODEL="$DROPSET_MODEL_EXECUTOR" claude
```

`DROPSET_OP_BEDROCK_REF` is the `op://` coordinate, defined alongside the
other `DROPSET_OP_*` coordinates in the untracked runtime config — the same
split the committed shell helpers already use, where anything tracked
carries placeholder shapes only. Resolving it at launch rather than
exporting the key into a long-lived shell keeps the value out of every
process that does not need it.

**The model string is runtime config, not code, and not a stack
value.** The launcher reads a role-named tier from that same untracked
file (`DROPSET_MODEL_EXECUTOR` for a task; the full table is in the
session-helpers convention) and uses it verbatim, window suffix
included; **no model id is pinned anywhere in the repo**, so a new
model is a runtime-config edit only. A first-party id
(`claude-<family>-<version>`) is portable: Claude Code maps it to the
`us.anthropic.` profile on Bedrock (measured), so the same string
serves both substrates. Give it a `[1m]` suffix: Bedrock defaults an
unsuffixed id to the 200k window and nothing reports it, so a string
without one draws a launch-time warning. This stack used to publish a
default model id as an export; nothing read it, so it was retired —
the identity here is model-agnostic.

`ANTHROPIC_DEFAULT_HAIKU_MODEL` pins the background tier
(`DROPSET_MODEL_BACKGROUND`) so background sub-turns bill to credits
alongside the primary model, rather than falling back to the
subscription. Claude Code maps a first-party id in this slot to its
`us.anthropic.` profile, as it does the primary model's (measured from
its request log), so a first-party id is portable; a
Bedrock-form id must be the exact profile id, since Bedrock rejects any
other spelling as an invalid model identifier. A
`ResourceNotFoundException` saying model use case details have not been
submitted means the account has not filed Anthropic's use-case form for
that model — an operator step.

Setting `ANTHROPIC_MODEL` does more than pick the primary model: on
Bedrock it also routes background tasks (session titles and the like) to
that same model. That matters for cost attribution, not for permissions
— the invoke policy grants any foundation model in the US regions
reached through a stack-region profile, so nothing fails for want of a
grant. The Sonnet auto-mode classifier is
the case in point: Claude Code invokes it regardless of the model
selected here, and the policy covers it. Switching models needs no
template edit and no redeploy.

`ENABLE_PROMPT_CACHING_1H` requests the 1-hour cache TTL in place of the
5-minute default, billed at a higher write rate. If cache token counts
stay at zero, the cause is regional cache support rather than this flag.

**Enabling a model the account has never used.** Serverless foundation
models activate on first invocation, but a model served through AWS
Marketplace additionally needs one invocation by a principal holding
`aws-marketplace:Subscribe` and `ViewSubscriptions` — which the agent
deliberately does not have. So a model new to the account is enabled by
invoking it once as an administrator; afterwards every principal can use
it. The console's model-access page has been retired and no longer does
this.

The first such call fails with an `AccessDeniedException` naming the
Marketplace actions, even for an administrator who demonstrably holds
them. That first call is what starts the subscription; retrying a few
minutes later succeeds. Treat the initial denial as expected rather than
as a permissions fault, and confirm with
`get-foundation-model-availability`, whose `agreementAvailability` flips
from `NOT_AVAILABLE` to `AVAILABLE`.

**The `[1m]` suffix is not decoration.** Opus 5.5 supports a 1M-token
context window, but on a third-party provider the window defaults to
**200k** and the suffix is how you opt in. Claude Code strips it before
calling Bedrock, so it never reaches the provider as part of the model
id — which is also why its absence fails silently rather than erroring:
the session simply runs with a fifth of the context. Confirm it with
`/context`, which prints the window it actually got.

### Daily spend cap

The threat is someone holding the Bedrock key — or a runaway agent
loop — spending the credits overnight. The guard has four parts: a
spend estimate with a cut-off, an address gate, a region lock and a
daily email.

**The estimate.** The stack estimates Bedrock spend over a **rolling 24
hours** from CloudWatch's Bedrock token metrics — input, output, cache
read and cache write, summed across every model — priced at the four
`TokenRate*` parameters. Those hold the **ceiling** rates: for each
token kind, the dearest rate of any model the fleet runs. So the
estimate over-counts a fleet running any cheaper model, never
under-counts it. No price is committed to the repo; the rates exist only
as stack parameter values entered in the console.

| Estimate vs. `SpendCapUsd` (default 2500) | What happens                                        |
| ----------------------------------------- | --------------------------------------------------- |
| Under 100%                                | Nothing; the daily email reports it                 |
| 100%                                      | Email, and the deny policy is attached (when armed) |

That single cut-off is the `dropset-bedrock-spend-cap` alarm. A second
alarm, `dropset-bedrock-spend-kill-errors`, emails when the kill
function itself fails, since a failed attach otherwise leaves the cap
tripped and nothing blocked. The trigger is CloudWatch rather than AWS
Budgets because billing data refreshes only about once a day, too late
against an overnight loop. The metrics carry **no identity**, so any
Bedrock use in that account and region counts toward the cap, not only
the agent user's. That errs on the safe side.

**The region lock.** The metrics are **per region**, so the estimate
counts only invocations made in the stack's region (us-west-2, the
session launcher's default). The invoke policy therefore lets the agent
name only an inference profile in that region, and allows a foundation
model in any US region only when it is reached through such a profile.
A session pointed at another region is refused rather than spending
uncounted.

**The address gate.** `AllowedSourceCidr` is the one CIDR the agent
identity may call Bedrock from. An explicit deny in the invoke policy
refuses the invoke actions and both bearer-token auth gates from any
other source address; a call AWS forwards between regions on the
caller's behalf is exempt (`aws:ViaAWSService`). The default,
`0.0.0.0/0`, is the open value and removes the deny altogether. To
change the address, edit the parameter in the console (below). A wrong
value refuses every launch; recover by setting the open value. The
address is never committed.

**The daily email.** Just after midnight in `ReportTimeZone` (an IANA
name, default `America/Los_Angeles`), an EventBridge Scheduler schedule
runs `dropset-bedrock-spend-report`. It prices the four token sums for
the 24 hours just ended at the deployed rates and mails one line to the
alert topic: that day's estimate and the cap. Its role may read metrics
and publish to that topic, nothing else, so it writes no logs; a failed
run shows only in its Lambda `Errors` metric.

**Editing the parameters.** The cap, the rates, the address, the time
zone and the kill switch are all edited in the CloudFormation console:
the stack → *Update* → *Use current template* → change the value →
submit. Every parameter left alone keeps its value, and a later routine
deploy, which passes no override, keeps the new one.

**Entering the alert address.** Set `BudgetAlertEmail` once, the same
way — typed in the console, never committed. AWS then mails a
subscription confirmation. **Click it**, because until you do, the topic
delivers nothing. Confirmation only catches future crossings; an alarm
already in ALARM stays silent until its next transition.

**Resuming after a trip.** When the cut-off alarm fires, a small Lambda
attaches `dropset-bedrock-spend-cap-deny` to `dropset-bedrock-agent`,
and every agent call fails with an access-denied error. The alarm email
is not proof the block landed — a failed attach is retried twice, and
the kill-errors alarm catches a function error but not a throttle or a
broken invoke permission — so confirm with
`aws iam list-attached-user-policies --user-name dropset-bedrock-agent`.

Look at what tripped it before anything else. Right after a trip the
rolling window still holds the spend that tripped it, so the estimate is
**still over the cap for up to 24 hours**. That decides how to resume:

1. **To wait it out**, do nothing; agents stay blocked. Once the
   estimate has dropped back under the cap, detach and re-arm (both
   commands below).

1. **To resume now, while still over the cap**, raise the cap
   (`SpendCapUsd`) or disarm (below) first, then detach. Detaching
   without one of those is not a resume: re-arming re-trips within about
   a minute, and *not* re-arming leaves the cap off (next point).

Detach:

```sh
aws iam detach-user-policy \
  --user-name dropset-bedrock-agent \
  --policy-arn arn:aws:iam::<account-id>:policy/dropset-bedrock-spend-cap-deny
```

**When the kill-errors alarm fires**, the cap tripped but the block may
not have landed. Confirm with `list-attached-user-policies`, and if the
deny is absent, attach it by hand:

```sh
aws iam attach-user-policy \
  --user-name dropset-bedrock-agent \
  --policy-arn arn:aws:iam::<account-id>:policy/dropset-bedrock-spend-cap-deny
```

Re-arm:

```sh
aws cloudwatch set-alarm-state --alarm-name dropset-bedrock-spend-cap \
  --state-value OK --state-reason 'Re-armed after a manual resume'
```

**A detach without the re-arm leaves the cap OFF.** The alarm is still
in ALARM, and alarm actions fire only on a transition into ALARM. So
while it stays there nothing re-blocks and no alarm emails, and at a
steady rate at or above the cap it never leaves. The re-arm forces the
transition: the next evaluation, within about a minute, re-trips if the
estimate is over the cap and otherwise stays armed.

**Disarming.** Set `SpendKillSwitchEnabled` to `false` in the console.
The cut-off alarm keeps emailing, but the cap blocks nothing; a routine
deploy keeps it disarmed. A deny policy that is already attached stays
attached; detach it as above. Re-arming by setting the value back to
`true` takes effect only on the alarm's next transition, so once the
estimate is under the cap, follow it with the re-arm call above. Before
deleting the stack, or changing `EnvironmentName` (which renames the
policy), detach the policy by hand, since CloudFormation cannot delete
an attached managed policy.

**Re-seeding the rates.** When the fleet takes up a model dearer than
the ceiling, enter the new ceiling in the four `TokenRate*` parameters
in the console, as the startup report's walk-through prints them
(`python3 .claude/tools/fleet_cost.py rates <day>` for a day that billed
the model).

**Running cost.** The two alarms read five metrics, inside CloudWatch's
free allowance of ten alarm metrics; add no other alarm here without
pricing it. The token metrics are free, the kill function runs only on
a trip, and the report runs once a day.

### Verifying the spend guard

Run this after a fleet down, and again after any later change to the
stack:

1. Deploy the stack from the admin login (the command in "Deploy order
   and identities"). A routine deploy keeps the live stack's parameter
   values, so in the console then enter the four ceiling rates the
   startup report's walk-through prints and set `SpendCapUsd` to 2500.
1. Set `AllowedSourceCidr` to the real address. Launch one short
   session; it must work. If it does not, set the open value and stop.
1. Read the cut-off alarm's current estimate in the CloudWatch console.
   Set `SpendCapUsd` a few cents above it. Run one short session on a
   cheap model. Within a minute or two the alarm trips and the next call
   is refused.
1. Confirm the deny policy is attached to the agent user
   (`list-attached-user-policies`, above), and that no other allow
   policy is: the region lock narrows an allow, so a second one, such
   as `AmazonBedrockLimitedAccess`, would undo it.
1. Detach the deny policy, restore `SpendCapUsd` to 2500, re-arm the
   alarm (both commands above).
1. Set `AllowedSourceCidr` to a bogus address. A launch must be refused.
   Set the real one back.
1. Confirm a session launches, and that the next morning's email
   arrived.

**The quick variant** of steps 3 to 5 forces the trip instead of
spending toward it. `set-alarm-state` runs the alarm's actions, so the
kill function attaches the deny just as a real trip would; confirm,
then detach and re-arm as above:

```sh
aws cloudwatch set-alarm-state --alarm-name dropset-bedrock-spend-cap \
  --state-value ALARM --state-reason 'Forced trip test'
```

## Where to see spend

Credits cover the whole bill, so every **net** cost view reads \$0. To
see what is actually being spent, exclude the **Credit** charge type.

**The view.** Billing and Cost Management → *Dashboards* → **Actual
daily costs** (bookmark it). Its one widget is a stacked daily bar over
the last 7 days: *Unblended costs*, grouped by *Service*, with the
*Charge type* filter excluding *Credit*. Each Claude model is its own
service (`Claude Opus 5.5 (Amazon Bedrock Edition)`), so the bars split
by model. No service is filtered out, so anything that starts charging
shows up: a new service such as a database as its own bar, and a second
CloudTrail trail as a CloudTrail bar. Whether the chart folds small
services into an *Others* bar once there are many is unverified.
Cost Explorer lags up to a day, so today's bar fills in late.

Two settings make the difference between this view and a misleading
one:

- **A cost metric, not *Usage quantity*.** Usage counts free units too,
  so CloudTrail's tens of thousands of free events dwarf every model.
- **Credit excluded.** With credits included, every bar nets to zero.

The dashboard is account-scoped, so every login with
`bcm-dashboards:GetDashboard` and Cost Explorer read access sees it.
PowerUser and the admin login both do. It cannot be put on Console
Home: the Console Home docs allow adding, removing, moving and resizing
AWS's own widgets, but give no way to reconfigure one or embed a
dashboard.

**The widget definition is committed** at
`dashboards/actual-daily-costs.widgets.json`, and it is the source of
truth. CloudFormation cannot create dashboards, so apply it with the
CLI, never by editing in the console (a console edit is drift; if one
happens, read it back with `get-dashboard` and commit it). From the
repo root:

```sh
aws bcm-dashboards update-dashboard --region us-east-1 \
  --arn <dashboard-arn> --name 'Actual daily costs' \
  --description 'Last 7 days of cost by service, credits excluded' \
  --widgets file://infra/aws/dashboards/actual-daily-costs.widgets.json
```

`aws bcm-dashboards list-dashboards --region us-east-1` gives the ARN.
To rebuild it from scratch, use `create-dashboard` with the same three
flags. The update replaces every field, so leaving out `--description`
clears it, and the description rejects parentheses.

### Where alerts go

All three go to the operator's one alert address, which is set in AWS
and never committed. Only the daily cap ever cuts anything off, and only
while `SpendKillSwitchEnabled` is armed. The other two only email.

| Alert                                                            | Fires on                                                                  | Effect                                                |
| ---------------------------------------------------------------- | ------------------------------------------------------------------------- | ----------------------------------------------------- |
| `dropset-bedrock-spend-alerts` SNS topic (two CloudWatch alarms) | Estimate at 100% of `SpendCapUsd`; a kill error; the daily estimate email | Email; at 100%, when armed, the deny blocks every key |
| `dropset-bedrock-agent-spend` budget                             | Monthly cost **before credits** past 80% actual or 100% forecast of limit | Email only                                            |
| Cost Anomaly Detection `Default-Services-Subscription`           | Daily; an anomaly of at least \$100 **and** 40% on any service            | Email only                                            |

The budget counts the dashboard's before-credits cost across every
service, ignoring refunds, so free usage counts as \$0 and credits do
not hide spend. It fires only at 80% of `BudgetLimitUsd` (default
\$10,000) in actual spend, or when the month's forecast passes that
limit. Anomaly detection also sees spend before credits: it flagged
the 2026-09-10 Opus 5 spike. That makes it the only alert likely to
catch a sizable new charge on a non-Bedrock service. A charge of a few
dollars a day is unlikely to fire any of the three, and may show up
only on the dashboard.

All three are template-managed in `dropset-bedrock-agent`, the anomaly
monitor and its subscription included (`CostAnomalyMonitor`,
`CostAnomalySubscription`), and all three take their address from
`BudgetAlertEmail`. Check the anomaly subscriber with
`aws ce get-anomaly-subscriptions --region us-east-1`. An email
subscriber that reads anything but `CONFIRMED`, or an SNS subscription
whose ARN reads `PendingConfirmation`, delivers nothing.

**Importing the anomaly resources.** Both were made in the console and
are imported, not created: an account holds one AWS-services monitor,
so a create fails while it exists. An import change set must change
nothing else, so run it on a template that otherwise matches the
deployed one, keep every parameter at its previous value, and keep
`BudgetAlertEmail` non-empty, or the subscription drops out of the
template and the import fails. Write the two identifiers to
`import.json` outside the repo (the ARNs carry the account id), from
`aws ce get-anomaly-monitors` and `get-anomaly-subscriptions`:

```json
[
  {
    "LogicalResourceId": "CostAnomalyMonitor",
    "ResourceIdentifier": {"MonitorArn": "<monitor ARN>"},
    "ResourceType": "AWS::CE::AnomalyMonitor"
  },
  {
    "LogicalResourceId": "CostAnomalySubscription",
    "ResourceIdentifier": {"SubscriptionArn": "<subscription ARN>"},
    "ResourceType": "AWS::CE::AnomalySubscription"
  }
]
```

Then create the change set, read it, and execute it, all from the
admin login like the stack's deploy:

```sh
aws cloudformation create-change-set \
  --region us-west-2 \
  --stack-name dropset-bedrock-agent \
  --change-set-name import-cost-anomaly \
  --change-set-type IMPORT \
  --template-body file://infra/aws/bedrock-agent.yml \
  --resources-to-import file://<path>/import.json \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameters ParameterKey=AllowedSourceCidr,UsePreviousValue=true \
    ParameterKey=BudgetAlertEmail,UsePreviousValue=true \
    ParameterKey=BudgetLimitUsd,UsePreviousValue=true \
    ParameterKey=EnvironmentName,UsePreviousValue=true \
    ParameterKey=ReportTimeZone,UsePreviousValue=true \
    ParameterKey=SpendCapUsd,UsePreviousValue=true \
    ParameterKey=SpendKillSwitchEnabled,UsePreviousValue=true \
    ParameterKey=TokenRateCacheRead,UsePreviousValue=true \
    ParameterKey=TokenRateCacheWrite,UsePreviousValue=true \
    ParameterKey=TokenRateInput,UsePreviousValue=true \
    ParameterKey=TokenRateOutput,UsePreviousValue=true
aws cloudformation wait change-set-create-complete \
  --region us-west-2 \
  --stack-name dropset-bedrock-agent \
  --change-set-name import-cost-anomaly
aws cloudformation describe-change-set \
  --region us-west-2 \
  --stack-name dropset-bedrock-agent \
  --change-set-name import-cost-anomaly
aws cloudformation execute-change-set \
  --region us-west-2 \
  --stack-name dropset-bedrock-agent \
  --change-set-name import-cost-anomaly
aws cloudformation wait stack-import-complete \
  --region us-west-2 \
  --stack-name dropset-bedrock-agent
```

The change set must list exactly two `Import` actions; execute it only then.
Afterward, run `aws cloudformation detect-stack-drift` with
`--logical-resource-ids CostAnomalyMonitor CostAnomalySubscription`, wait for
`describe-stack-drift-detection-status` to read `DETECTION_COMPLETE`, and
`describe-stack-resource-drifts` should then read `IN_SYNC` for both. A template
edit that differs from the console values surfaces there, not at import time.

## Secrets

Application secrets (database passwords, API keys) go in Secrets
Manager under the `${EnvironmentName}/` prefix; non-secret configuration
goes in SSM Parameter Store under the same prefix. Service roles attach
the `*-secrets-read` managed policy (from `iam-baseline.yml`) to read
only their environment's entries. No secret value is ever committed to
a template or a parameter file.

## Agent-assisted authoring

CloudFormation authoring, deployment, and troubleshooting here are
agent-assisted through the AWS MCP Server and the Agent Toolkit for
AWS. The rules an agent follows — prefer the MCP server, discover
skills and search the AWS docs before acting, and keep to least
privilege — are documented in `docs/conventions/aws-infra.md`, along
with the local (not committed) MCP setup.
