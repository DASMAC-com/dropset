# Vocabulary: tokens, roles, agents and briefs

Three vocabularies name one thing from three sides. The **token** on an issue
title names the kind of work, the **agent** names who does it, and the **tier**
names the model it runs on. This doc is their one table and the one place the
definitions are written; other docs cite it.

## The table

| Token   | Agent       | Goes in     | Comes out            | Tier               |
| ------- | ----------- | ----------- | -------------------- | ------------------ |
| `Plan`  | plan agent  | plan brief  | design spec, tasks   | advisor            |
| `Task`  | task agent  | task brief  | a PR                 | executor or helper |
| `Chore` | chore agent | chore brief | the job done, no PR  | helper             |
| (none)  | curator     | the board   | reviewed Todo        | advisor            |
| (none)  | scheduler   | the board   | dispatch             | advisor            |
| (none)  | auditor     | the digest  | trim batches, purges | executor           |

A task agent runs on the executor tier by default. It runs on the helper tier
where the tier keys say so (`tier.task.product`, `tier.task.claude`) or where
its own token names `Helper` as a third part (`[Task/Bedrock/Helper]`), the
**tier part**, which is for a task with very little in it and carries a
`**Tier**:` rationale line in the brief. The auditor is the session the
`audit` skill runs.

## Role

A role is what a session is launched to do. There are two kinds:

- **Issue roles** — plan, task and chore. Each is the first word of the issue
  token, and the agent is that word plus "agent". The three issue-keyed sessions
  are the plan session, the task session and the chore session.
- **Board roles** — curator, scheduler and auditor. They work the board, not
  an issue.

**Tier** (advisor, executor, helper, background) names the model, and
**substrate** (Bedrock, Anthropic) names where it runs; neither is a role.
Executor is a tier only, never a name for a session.

## Brief and spec

The body of an issue is its **brief**: a plan brief, a task brief, a chore
brief. A plan brief is the input to a plan session, which outputs a design
spec. The one **spec** is the design spec, the output of a plan session, under
its `# Design spec` heading; every other issue body is a brief. A spec is
declarative (what will exist); a brief is imperative (what to look into or do).
Prose never says a bare "the spec" where it could mean something else.

## Chore and operator item

A chore is a job that leaves the repo untouched, run with the operator present
wherever it needs them. There is only a chore: "attended chore" is retired, and
the `chore` comment keyword turns an `[Operator]` item into a
`[Chore/Bedrock]`.

A filer prefers a chore to an operator item: something for the operator to do
is filed as a chore, which walks the operator through it. `[Operator]` stays
for the rare item the operator does alone with no session's help, and the filer
says why it is one.

## Retired words

- **Builder** — say task agent, or PR session where having a PR is the point.

- **Daily role, daily session, daily verb** — say board role, board session,
  board verb. A development session runs when the operator starts one, not
  every day.

- **Analyst, `analyze`, upkeep** — say auditor, `audit`, startup. The old names
  survive only as aliases marked `REMOVE-ALIAS(ENG-2989)`, kept while a session
  launched before the rename is live.

- **Architect** — say plan (the token and the role), `plan-session` (the
  skill) and plan agent.
  `[Architect/…]` titles, the `/architect` skill and sessions created under
  the old seed are still read, marked `REMOVE-ALIAS(ENG-2989)`.

A separate task sweeps the first two entries across the other docs and the
tools; this doc only defines them.
