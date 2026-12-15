---
name: linear-task
description: File a follow-up to-do into Linear (Engineering team, Dropset project, assigned to the configured assignee) via the Linear MCP. Use for deferring blockers and clean-ups uncovered during a PR to do after it merges.
user-invocable: true
---

# `linear-task`

**Deferred tools, loaded in one `ToolSearch` `select:` at entry:**
`mcp__linear__get_issue`, `mcp__linear__save_issue`.

File a deferred to-do into Linear via the
Linear MCP. The common case: while
working a PR you uncover a blocker, follow-up, or
clean-up that shouldn't hold up the current change —
capture it as its own issue to pick up later.

Every issue is filed into one fixed destination —
a single team, project, and assignee. Do **not**
hard-code the IDs and do **not** ask the user for
them: read them at run time from the dev config,
one bare `get` per key (`get` takes one key):

```sh
python3 .claude/tools/dev_config.py get linear.team_id
python3 .claude/tools/dev_config.py get linear.project_id
python3 .claude/tools/dev_config.py get linear.assignee_id
```

| Field    | Dev config key       |
| -------- | -------------------- |
| Team     | `linear.team_id`     |
| Project  | `linear.project_id`  |
| Assignee | `linear.assignee_id` |

Pass the **IDs** these print. If a call fails (the
key unset, or no `.claude/config/dev.toml` in the
base checkout), stop and tell the user to set it
there; don't guess the value.

Every issue is filed **into the Backlog, with no milestone
and no parent** (`state: "Backlog"`, no `parentId`; step 1
says who reviews it). There is
no umbrella issue. What gates what is recorded as
native Linear blocking edges, which a **human curates** —
this skill may propose one but never files one unasked
(per `CLAUDE.md` → "Blocking relations"). File overlap is
recorded nowhere at filing time — the automated collision
machinery is retired, and reconciling overlap is
scheduler work. So just file the to-do; don't
attach it to a parent, and file no relations.

<!-- render:begin task-scratch -->

**Working files go in `<scratch>`, which a tool hands out** — never
choose a path yourself. `python3 .claude/tools/scratch_path.py dir`
prints it, creating it: a worktree's `.claude/scratch/`, or in the
base checkout `.claude/scratch/<session>/`, keyed by
`$CLAUDE_SESSION_ID`, so two base sessions never share a file and a
reopened one gets its own back. Every `<scratch>/…` path below means
that directory: a spilled body, an ops, pairs or commit-message file,
a body directory, a sub-agent brief, a helper script. It is
git-ignored and survives an overnight resume. Never write a working
file to a temp root, the client's scratchpad, the top level of the
checkout's `.claude/` or a fixed shared name. A worktree's scratch
goes with the worktree; a base session's is due for the purge 7 days
after its last write (the upkeep purge's `scratch` bucket, removed at
the analyst's purge ask).

<!-- render:end task-scratch -->

## Input

<!-- render:begin pr-target -->

**The planned PR size is the dev config's `breakdown.pr_target_lines`**: read
it with `python3 .claude/tools/dev_config.py get breakdown.pr_target_lines`,
and plan each PR at or under it. It binds when work is planned, never on a PR
in flight, and no session asks about size at review or whether to review,
split or go on: a PR past it goes into the regular review. A task's
`**Estimate**` line past it is said to the curator, who decides whether it
splits before it starts.

<!-- render:end pr-target -->

Free-text describing the to-do. If invoked with no
argument, infer the task from the current
conversation (the blocker just discussed) and
confirm the drafted title/description with the user
before filing. If there's no obvious context, ask
what to file.

## Steps

1. Draft the issue:

   - **Title** — concise, imperative, no trailing
     period (e.g. "Harden vault swap against
     partial fills"). If the to-do is **meta-work** —
     every path the fix will edit sits under
     `.claude/**`, `CLAUDE.md`, `docs/conventions/**`,
     or `cfg/**` — prepend the **`Claude:`** prefix (e.g. "Claude:
     Harden the filing dedup key"), per `CLAUDE.md` →
     "Claude: meta-work prefix". Anything also touching
     product / on-chain / SDK / frontend code gets no
     prefix, with one narrow allowance: an incidental
     product-code comment fix naming agent material the
     batch retires does not disqualify.

     **Every filing lands in the inbox** — state
     **Backlog, no milestone**, meta or not; the
     `Follow-ups` milestone is no longer written. The
     curator is its reviewer: step 4 messages it.

     **Ask the verb and substrate** with the
     `AskUserQuestion` selector, the default — Task on
     Bedrock — first. A default task carries **no**
     token; anything else gets a leading
     `[<Verb>/<Substrate>]` (Verb `Task`, `Chore` or
     `Architect`; Substrate `Bedrock` or
     `Anthropic`), written whole even when it names the
     verb's own default substrate, and **before**
     `Claude:` (e.g. `[Chore/Anthropic] Claude: …`).
     Offer the verb's default substrate unless the to-do
     states a reason to differ (web research, Claude subscription
     budget). Per `docs/conventions/linear-automation.md`
     → "The issue token".

   - **Description** — Markdown. Capture *why* this
     is deferred and enough context to act on it
     cold: what was uncovered, where in the code,
     and what the fix likely involves. Name the
     files in that prose — an implementer needs to
     know where to look. Pass literal newlines, not
     `\n` escapes.

     **No `**Touches**:` line.** The declared-scope
     glob field is retired: nothing consumed it once
     the collision machinery went, so composing one
     is filing overhead. See
     `docs/conventions/linear-filing.md` →
     "Structured filing fields".

     **A task that adds text to a size-limited file
     carries a `**Grows**:` line** — which files, the
     shape and the rule per
     `docs/conventions/linear-filing.md` → "The Grows
     field". `save_issue` never checks it, so run
     \`python3 .claude/tools/grows_field.py check --file

     <body>` on the written body first. The curator reads
     it in review.

     **Two shapes Linear's writer mangles**, so keep them
     out of the body:

     - **No emphasis span may wrap a newline** — a bolded
       run crossing a line break stores garbled.
     - **No machine-parsed field may start with a bare
       hostname-valid `name.ext`** — it gets linkified
       (`http.rs` stores as a link), which corrupts a key a
       later search has to match. Use a dotless domain
       token instead.

   - If the to-do came out of an open PR or branch,
     add a `links` entry to that PR so the issue
     traces back to where the blocker surfaced. Resolve
     the PR's URL with `gh`:

     ```sh
     gh pr list --head <branch> --state open --json url --jq '.[0].url'
     ```

     Skip the link if it prints nothing (no PR for the
     branch).

   - **Dependencies** — a blocking edge is
     **human-curated** (per `CLAUDE.md` → "Blocking
     relations"), so there are exactly two ways one
     gets set here. Either **the user stated it** — they
     named the `ENG-###` that must land first, or that
     this one gates — in which case pass it. Or you
     believe one exists from what you saw: then
     **propose** it via `AskUserQuestion`, naming the
     candidate blocker and the concrete evidence, and
     pass it only on an explicit yes. Never infer one
     silently, and when nobody can answer, file **no
     edge** and write the suspicion into the description
     as prose instead — the reasoning is kept either way,
     and a spurious edge drops an issue out of the board's
     available set.

   - **Priority** — the filer's **proposal**, written in
     the creating call: default to 3 (Medium), 2 (High)
     only if the user calls it urgent; an `[Operator]`
     item stays fixed at 1 (Urgent), and a `Claude:`
     title is proposed at 1 (Urgent). After filing,
     message the live curator alone the id, the priority
     with its reason in a word, and any edge the yes
     placed; it confirms by silence or rewrites, as the
     board's one priority writer
     (`docs/conventions/linear-curator.md` →
     "Priorities: the curator writes them"). With no
     curator live, the proposal stands and the report
     names it.

1. **Check the Backlog for a duplicate first — cheaply.**
   This step exists because its absence filed a real
   duplicate; it stays because the check is worth one small
   call. Search the open Backlog for the issue's subject
   before creating anything.

   Ask for **titles**, not bodies. A dedup question is a
   yes/no, and the MCP's response shape answers it at
   thousands of tokens: one measured call returned 8 full
   issue objects — each with a long truncated description —
   for ≈3.0k, the 4th-costliest tool of that session, and
   another spent ≈5.6k on a 15-result query.

   **Capping `limit` is not enough, because nothing bounds the
   row WIDTH.** A fully compliant probe — distinctive phrase,
   project and state filters, `limit: 5` — still cost ≈1.9k:
   five complete issue objects, each carrying a truncated
   description plus the full scalar set (`slaBreachesAt`,
   `gitBranchName`, `createdById`, team and project ids), to
   answer a question the five **titles** answered alone. So
   ≈1.9k is the floor for a careful call, not the price of a
   careless one.

   So use the title-only projection, which the MCP does not
   offer:

   ```sh
   python3 .claude/tools/linear_issue.py find \
     --query '<the distinctive noun phrase>' \
     --project '<linear.project_id>' --state Backlog --limit 5
   ```

   It prints `identifier  title` lines and nothing else; with
   several candidate titles, repeat `--query` (or pass
   `--queries-file`) for one grouped block per query in one call.
   Every other filing skill's dedup step runs this same probe
   and should use it too.

   Treat a **title** match as sufficient to investigate and
   a title mismatch as sufficient to proceed — only
   `get_issue` a candidate that actually looks like the same
   work. If one is a genuine duplicate, stop and amend that
   issue (or hand off to `/merge-tasks`) instead of filing a
   second.

1. Create the issue with `save_issue` (do **not**
   pass `id` — that's for updates only):

   ```txt
   mcp__linear__save_issue(
     team: "<linear.team_id>",
     project: "<linear.project_id>",
     assignee: "<linear.assignee_id>",
     state: "Backlog",  // no milestone (step 1)
     title: "<title>",
     description: "<markdown body>",
     priority: 3,  // 1 for a Claude: title; 2 if the user calls it urgent
     links: [{ url: "<pr-url>", title: "<pr-title>" }],  // omit if no PR
     blockedBy: ["<ENG-###>"],  // ONLY if the user stated it or approved it
     blocks: ["<ENG-###>"]      // ONLY if the user stated it or approved it
   )
   ```

   **File no relations at all.** There is no
   collision-recording step: the automated file-overlap
   machinery is retired, so `save_issue` is the whole
   write. If the to-do looks like a real dependency of
   another issue rather than incidental co-location, that
   is the moment to `AskUserQuestion` about a blocking
   edge — never to file one, and never to record the
   overlap as a `related` link instead. Reconciling
   overlap is scheduler work.

1. Print the new issue's identifier (e.g. ENG-123)
   and URL so the user can jump to it, then **message the
   curator** (`curate-<day>`, found with `ListAgents`) the
   identifier and title. With no curator live, message the
   scheduler (`schedule-<day>`): its first filer message of the
   day dispatches one.
