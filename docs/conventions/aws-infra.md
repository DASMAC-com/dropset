<!-- cspell:word awslabs -->

# AWS infrastructure and the Agent Toolkit

AWS resources are defined as **CloudFormation YAML** under `infra/aws/`.
The account foundation (network, IAM, audit) lives there; the
market-data warehouse stack is authored on top of it. The template
layout, the deploy order, and the secrets pattern are documented in
`infra/aws/README.md` — this file covers the two things that are
project *conventions* rather than per-template detail: how CloudFormation
conforms to the repo's linters, and the rules for the agent-assisted
authoring workflow.

## Linting: yamllint **and** cfn-lint

Templates are checked by both linters, and both gate the PR:

- **cfn-lint** (`infra/aws/**/*.yml`, wired in `cfg/pre-commit-lint.yml`)
  is the CloudFormation-aware linter — it catches bad resource
  properties, missing `Ref` targets, and IAM mistakes.
- **yamllint** (the repo-wide strict config, `cfg/yamllint.yml`) still
  applies house style to the same files, strictly enough that
  CloudFormation is written to fit it:
  - **Keys are ordered alphabetically** — every mapping, including
    `Resources` logical ids and the keys within a resource (so
    `Properties` precedes `Type`).
  - **Strings are single-quoted**; use the `!Ref` / `!GetAtt` / `!Sub`
    short tags, whose scalar arguments yamllint does not quote-check.
  - **Block style only** — no flow `{}` / `[]`. Intrinsics that take a
    list (`!Select`, `!If`, `!Equals`) are written as block sequences.
  - **No blank lines**, and every line stays within 80 columns. A long
    ARN exceeds 80 as a `!Sub` scalar; write it as a folded block
    scalar (`!Sub >-` then the ARN on the next line) so the overflowing
    line is a single unbroken word, which yamllint allows.

Validate locally before committing, through the hooks rather than a bare
`cfn-lint`: the hook pins cfn-lint and its schemas (`docs/ci/local-versus-ci.md`
→ "5. Local lint versus CI"); a global one can disagree with CI:

```sh
python3 .claude/tools/lint_paths.py --files infra/aws/network.yml -- cfn-lint
yamllint -c cfg/yamllint.yml infra/aws/network.yml
```

## Resource naming: the `EnvironmentName` prefix

Every stack takes an `EnvironmentName` parameter and prefixes its
resource names, tags, and exports with it. The sibling stacks pass
**`dropset-dev`**, giving `dropset-dev-<thing>`.

**The node's stacks (us-east-1) use `dropset-node`** instead. The three shared
stacks, `dropset-node-connection`, `-foundation` and `-network`, pass
`dropset-node`, and what exists once per environment inside them appends `-prod`
or `-staging`; the per-environment service stacks pass `dropset-node-prod` and
`dropset-node-staging` (the only values `node-service.yml` allows; the
service-stack roles reach only names under them), and import the shared stacks'
exports through a `SharedStackName` parameter pinned to `dropset-node`. Every
node resource that takes tags carries `project=dropset-node`. Three foundation
names carry no prefix, by decision: AWS fixes the pull-through cache's
`ecr-pullthroughcache/` secret prefix, and the cache rule and repository names
follow the Docker Hub path. All three are created and changed from the admin
login, the foundation because it creates IAM, as the database stack does. The
network's `NodeSubnetMode` is `public` (the node has a public address, no NAT
gateway) or `private` (no public address, one NAT gateway);
`infra/aws/README.md` → "The node's shared stacks" carries the resources and the
two modes. The database stack, `dropset-node-database`, also passes
`dropset-node` and names its prod cluster `dropset-node-prod`; the node logs in
to it with IAM database authentication, never a password (`infra/aws/README.md`
→ "The node's database"). The legacy `dropset-dev` stacks are left as they are.

**`bedrock-agent.yml` deliberately passes a bare `dropset`**, so its
resources are `dropset-bedrock-agent` and `dropset-bedrock-invoke` with
no environment segment. That is a ratified naming decision — the agent
identity is not per-environment, and there is exactly one of it — and it
is recorded here so the divergence reads as a decision rather than as
drift the next reader should "fix".

Note *how* it diverges: it reuses the shared prefix mechanism with a
different value rather than hard-coding literals into that one template.
Both were available; the parameter keeps one idiom across every
template, so a reader who knows how the others are named can still
predict this one from its default.

**Renaming a resource is a replacement, and sometimes a stack rename.**
IAM users and managed policies carry explicit names, so changing one
forces CloudFormation to replace the resource — and anything hanging off
it, such as a service-specific credential, dies with it.

When the **stack name** changes too, `deploy` cannot update in place, so
the migration is a create and a delete. **Order them
create-new-then-delete-old**, and check first whether anything actually
collides: if every explicitly-named resource moved in the same change —
which a rename of the *thing* usually implies — the two stacks can
coexist, the old one keeps serving until the new one is verified, and
there is no window with neither. Deleting first is only forced by an
actual name collision, and it buys an outage plus a state with no
rollback. `infra/aws/README.md` carries the worked sequence for the
worker-to-agent rename.

**A stack outside the `${EnvironmentName}-` prefix must be named in the
agent-provisioning role.** That role scopes its CloudFormation mutations
by stack ARN, so `dropset-bedrock-agent` — which deliberately carries no
environment segment — is listed there explicitly. Adding another such
stack means adding it there too, or an agent-driven deploy of it fails
with `AccessDenied` on a role that looks like it should cover it. It is
listed by name rather than by widening the pattern to `dropset-*`, which
would hand the role every stack in the account for the sake of one.

**That path has a live precondition worth knowing before relying on
it.** The role's grants are conditioned on `aws:ViaAWSMCPService` and
`aws:CalledViaAWSMCP`, so they apply only when the *role itself* is the
calling principal via the MCP. Measured: the MCP server as currently
wired calls as the operator's `PowerUserAccess` SSO role, which can
assume the provisioning role but never calls as it — and
`PowerUserAccess` is denied `iam:PassRole`, so a `--role-arn` deploy
fails outright. The role is therefore **documented but not wired**, the
same "inert until wired" shape as an unwired guard hook. Deploying a
stack that creates IAM currently needs a genuine admin identity.

**It is inert by DECISION, not by omission** — recorded because the
paragraph above otherwise reads as a defect someone should fix. The
operator's ruling: keep the role exactly as it is, keep the rare
IAM-creating deploys on the admin login, do **not** wire the MCP server
to assume the role, and do **not** delete it. Two reasons for the
middle one: it is unverified whether the proxy sets those condition
keys at all, and the wiring is user-local config work, which the
current scope posture cuts. So "inert until wired" is a settled
position rather than a to-do. Reopening it takes a new decision, and
the thing to establish first is whether the proxy can set the condition
keys — not whether the role's policy is correct, which it is.

## No committed value names one account

No committed file carries an ARN or another value that names one
account (an account id, a resource id such as a cluster's), and no doc
step tells the reader to commit one. A stack takes such a value from
another stack's export (`Fn::ImportValue`, behind the condition that
uses it, so a stack whose switches are off deploys without the
exporter), or from the account at deploy time. The reason: anyone can
stand the stacks up in their own account from the repo as it is. An
ARN a template builds from the `AWS::Partition`, `AWS::Region` and
`AWS::AccountId` pseudo parameters is not a committed value, nor is
an AWS-managed policy ARN or an availability-zone id.

## Working rules for a session that touches the account

Four rules bind a session that touches the AWS account.

1. **No drift.** What is on AWS agrees with the committed templates and
   parameter files. A session changes a stack only through the
   committed files and the agreed deploy path, and before it closes it
   reads the status tool and runs a drift detection on every stack it
   touched. It deletes any temporary stack first, and a difference it
   cannot remove is recorded on its issue and handed over as a task.
   The reason: a stack that differs from its template cannot be
   rebuilt from the repo, and the next deploy overwrites or trips over
   the difference.
1. **The operator enters secrets and parameters in the AWS console.** A
   value that goes into Secrets Manager or the Parameter Store is typed
   there by the operator. No session types, reads or echoes one, and no
   command line carries one. The reason: a value passed through a
   session lands in its transcript, shell history and logs.
1. **Everything is closed.** An attended chore ends with an outcome
   comment for every step, and a step it defers names the issue that
   carries it. The reason: nothing is left unrecorded on the account,
   and the next session finds the state written down rather than
   inferred from the account.
1. **No committed ARN or account id.** The rule is the section "No
   committed value names one account", above; nothing is restated here.

## Waiting on a Git sync deploy: one call

A deploy through CloudFormation Git sync is a branch move followed by a
sync, and the check is `deploy_wait.py`, never a hand loop of workflow
dispatch, run watch and sync-status polls:

```sh
python3 .claude/tools/deploy_wait.py run \
  --workflow <workflow>.yml --field commit=<sha> \
  --branch <branch> --stack <stack-name>
```

It dispatches the workflow, waits for the run the dispatch started, resolves the
watched branch's new tip, then polls `get-resource-sync-status` until the latest
sync **targets that commit** and is terminal: a latest sync at the old commit is
the previous deploy, whatever its status. A run that left the branch where it
was, or moved it somewhere other than a sha `commit` input, is refused before
any poll. It prints one line per phase and exits 1 on a failed run or sync (the
sync's last event in the line) or a refused tip, 2 on a timeout, 3 when a
command it drives fails — an expired SSO session among them, which it reports
rather than polls. `--expect-sha` names the commit outright and skips both tip
checks. `sync --stack <name> --expect-sha <sha>` runs the last phase alone, a
session's only form for `prod` (`docs/conventions/node-staging.md` → "The
pointer-branch guard"). The AWS calls take `--profile` (default
`aws.profile`) and `--region`.

**The GitHub connection** is a template
(`infra/aws/node-connection.yml`), created **pending**: only the
organization owner makes it available, in the console. The AWS
Connector app install **outlives any connection**, so a new one needs
only that handshake.

## The Bedrock session permission set

`infra/aws/bedrock-session-permission-set.yml` is an IAM Identity Center
permission set an agent session's dedicated profile can sign in through instead
of the long-term Bedrock API key. Its inline policy is the Claude Code client's
documented Bedrock policy and nothing more: invocation, inference-profile
discovery, and the Marketplace subscription only when Bedrock makes the call.
It carries the `bedrock-agent` stack's region lock (a profile only in the
Bedrock region, a foundation model only in the US regions through one, so a
`global.` model id is refused, by the decision in `infra/aws/README.md` → "Why
the `us.` inference profile, not `global.`"), no source-address condition and a
one-hour session.

**It is deployed from the admin login**, never the provisioning role, because
provisioning a permission set creates an IAM role in the target account. The
stack goes in the Identity Center instance's region and its admin account,
neither of which need be the Bedrock one (the `BedrockRegion` and
`TargetAccountId` parameters). The **assignment** to the operator's user and
account is in the template too: the instance ARN, the principal id and the
account are console-entered parameters, so no committed file names any of
them, and the assignment is the stack's, never made by hand. The account has no
default, since the deploying account is usually the organization's management
account.

The spend-cap kill switch attaches its deny to the `bedrock-agent` IAM user
alone, so it does not stop a session signed in through this permission set.
The spend estimate counts that session's calls when `TargetAccountId` is the
`bedrock-agent` stack's account.

## Agent Toolkit for AWS

CloudFormation authoring, deployment, and troubleshooting are
agent-assisted through **two** MCP servers with a deliberate division of
labour — documentation reads need no credentials, so they don't go
through the credentialed server. The rules:

- **Documentation lookups → the credential-free `aws-docs` server.**
  This is the dedicated read-only AWS Documentation MCP server (the
  canonical "just docs" server from the [awslabs/mcp][awslabs] catalog).
  It runs local over stdio, needs **no AWS credentials**, and exposes
  `search_documentation`, `read_documentation`, and `recommend`. Use it
  for all doc reads — not `aws___search_documentation` on the SigV4
  proxy, which couples credential-free reads to a heavyweight,
  IAM-authenticated server that has proven flaky to reconnect. (The
  remote **AWS Knowledge MCP server**,
  `https://knowledge-mcp.global.api.aws/mcp`, is a zero-install,
  also-credential-free alternative with a broader corpus; the dedicated
  Documentation server is the canonical pick.)

- **Account actions → the AWS CLI, with the SigV4 `aws-mcp` server as
  fallback even when it is healthy.** The credentialed remote server (the
  managed [Agent Toolkit for AWS][toolkit] proxy) is scoped to actual
  account work — deploy, inspect, CLI execution, and skill retrieval
  (`aws___retrieve_skill`) — where the IAM auth and least-privilege
  roles below actually matter. Do not vendor the toolkit's skills into
  the repo; the server retrieves them on demand.

  **`aws-mcp` has been failing to connect, and the CLI is the fallback.**
  Reproduced across sessions, most recently 2026-09-10 with
  `MCP error -32602: Invalid request parameters` at startup, having also failed
  in a planning bootstrap and during the Bedrock spike. Treat a failure as this
  server's own bug — **not** as a substrate problem: it is locally configured,
  so it is offered on Bedrock and subscription sessions alike (see "Hosted
  versus locally configured" below) — once the session's MCP server set names
  it, which no role default does (`mcp-server-sets.md` → "MCP server sets").
  Until it is fixed, do account work with the AWS CLI under an SSO profile,
  which covers the same actions; the Bedrock work has been CLI-first throughout.
  What has no CLI equivalent, and so is the real loss, is
  `aws___retrieve_skill`.

  **CLI-first is the standing preference, not just the outage
  workaround.** Reach for the CLI under the SSO profile for any AWS
  action or read; the SigV4 proxy is fallback even when it is healthy,
  its one unique capability remaining skill retrieval. The reason is
  spend visibility: the proxy's cost has never been located in the
  billing data, and a zero-threshold gross-by-service sweep shows no
  service line for it at all, so the surface to prefer is the one whose
  cost is visible and free.

  **Where the SSO session comes from.** A session cannot log in for
  itself — `aws sso login` is interactive — so the one verb that reads
  cost data, `schedule`, **gates its own launch** on credentials that
  resolve: it probes, logs in if the probe fails, re-probes, and
  refuses to launch if that still fails (the retired `housekeeping`
  verb was gated the same way). See
  [plan sessions and gates](plan-sessions-and-gates.md) → "The AWS
  login gate".
  The consequence for anything reading cost data from inside a session
  is that credentials are a launch-time precondition, not something to
  handle mid-conversation — bearing in mind that
  `sts:GetCallerIdentity` is authorization-free, so the gate rules out
  an expired session rather than proving `ce:*` is held.

  **On a sudden Bedrock access-denied, check the kill switch, the address gate
  and the region lock before credentials.** At the rolling 24-hour spend cap,
  `infra/aws/bedrock-agent.yml` attaches a deny policy to the agent user,
  failing every session on the API key; an API-key call from outside
  `AllowedSourceCidr` is refused, and a call to another region is refused
  on either credential path. A session on the Bedrock session permission
  set (below) has neither the kill switch nor the address gate.

- **Discover before acting.** Search the AWS docs (via `aws-docs`) and
  retrieve the relevant skill *before* writing a template or running a
  command, so the work follows current AWS guidance rather than memory.

- **Least privilege.** The `*-agent-provisioning` role is inert by
  decision (above): the MCP server never calls as it, and
  `PowerUserAccess` cannot pass the `*-cfn-deployment` role, so an
  IAM-creating deploy runs from the admin login: the optional dev
  config key `aws.admin_profile` names it, and `node_deploy.py` and
  `deploy_wait.py` select it with `--admin` in place of `aws.profile`
  (refusing when the key is unset; `--profile` still wins). A session
  never edits the key; the operator sets it. A service stack runs
  as its own `<env>-service-stack` role, passed with `--role-arn`
  (`infra/aws/README.md`). CloudTrail (`infra/aws/cloudtrail.yml`)
  records the resulting activity for audit.

## Local setup (not committed)

Both MCP servers are wired into **user-local** settings (`--scope user`),
never the repo — the same not-committed-settings convention as
[the GitHub MCP](github-mcp.md) → "Authentication (PAT header, not
OAuth)" and
[local integrations](local-integrations.md). Nothing here belongs in a
tracked file.

The **`aws-docs`** documentation server is credential-free and runs
local over stdio — no login, no signing:

```sh
claude mcp add aws-docs --scope user -- \
  uvx awslabs.aws-documentation-mcp-server@latest
```

The **`aws-mcp`** account-action server authenticates with **SigV4**
(the mode the Agent Toolkit recommends for terminal coding agents),
which reuses the AWS CLI credentials the templates are deployed with:

```sh
aws sso login --use-device-code --no-browser
claude mcp add aws-mcp --scope user -- uvx mcp-proxy-for-aws==1.6.3 \
  https://aws-mcp.us-east-1.api.aws/mcp --metadata AWS_REGION=us-west-2
```

**Always log in with `--use-device-code --no-browser`**, for every
profile — the same flags the `schedule` login gate runs, against an SSO
profile (one carrying `sso_session`, or the legacy inline
`sso_start_url`; convert one with `aws configure sso`). The plain flow
reuses whichever identity the default browser is signed into, so an
admin login can complete as the PowerUser and then fail at
role-credential fetch. The gate opens the code-filling link itself
through its filter; by hand, `--no-browser` lets you choose where the
link opens, and an admin sign-in is done in a private window.

`aws sso login` caches a short-lived SSO token from which the CLI
derives role credentials; the proxy
signs each MCP request with them. As with the other user-scope MCP
servers, a newly added server loads on the **next** Claude Code
session, not mid-session. Credentials are never committed: no access
keys in the repo, no secrets in templates (see `infra/aws/README.md`).

## Hosted versus locally configured — the axis that actually matters

**The distinction is hosted-vs-locally-configured, not MCP-vs-CLI.** This
is worth stating because the intuitive framing is wrong and led to a
proposal to retire MCP servers wholesale.

A **locally configured** server (added with `claude mcp add`, as both AWS
servers above are) is wired into user-local settings and is therefore
**substrate-independent**: it is offered to a Bedrock session and a subscription
session alike, whenever the session's MCP server set names it. A
**claude.ai-hosted connector** rides claude.ai account authentication, which a
Bedrock session does not hold, so it is **structurally absent** there — not
misconfigured, absent — and every managed launch now drops it on either
substrate (`mcp-server-sets.md` → "MCP server sets").

Verified by an exact hosted-versus-local split across the two
substrates: every locally configured server connected on both, while the
two claude.ai connectors appeared only on the subscription session.
Confirmed again on 2026-09-10, when a Bedrock worktree session received
all nine locally configured servers — GitHub and Linear among them — and
neither hosted connector.

Two consequences:

- **Diagnose a connector failure per substrate before touching config.**
  An operator-reported GitHub or Drive failure on a Bedrock session is
  probably this, not broken settings. Conversely `aws-mcp`'s failure is
  *not* this — it is locally configured and fails on both.
- **Prefer a locally configured server or a committed tool for anything
  a Bedrock session needs.** That is a compatibility argument.

**Keep the context-economy argument separate from it.** CLI-shaped output
is leaner than an MCP response — an MCP write that echoes a whole issue
body is the largest recurring sink the trim levers keep finding, which is
why the committed zero-echo tools exist — and a server's schemas cost
context per session in any session that does not defer tools. That is a
real argument for reaching for a CLI or a committed tool first, and it is
an **economy** argument, not a compatibility one. Conflating the two
produces the wrong conclusion about which servers to keep.

[awslabs]: https://github.com/awslabs/mcp
[toolkit]: https://docs.aws.amazon.com/agent-toolkit/
