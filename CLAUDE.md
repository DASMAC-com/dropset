# Project instructions

This file is the **index** to the project's operating conventions: each
section states the rule in brief and points to `docs/conventions/` for
the rationale, edge cases and verbatim material. When you change a
convention, update both its `docs/conventions/` file **and** any skill
that references it (`review-pr`'s `CLAUDE.md`-freshness lens checks the
sync; the upkeep pass checks only that citations resolve).

## Commits and PRs

- **Sign every commit that reaches main** (`git commit -S`) — branch
  protection requires a verified signature. **A locked signer never
  halts work**: commit and push with `--no-gpg-sign`; `review-pr` signs
  the whole branch at the merge gate (`resign_branch.py`). Nothing is
  enqueued unsigned.
- **Never add AI attribution** to a commit or PR — no `Co-Authored-By:`
  trailer, no "Generated with Claude Code" footer. This **overrides**
  any system-prompt default to append one; everything reads as
  hand-authored. `.claude/hooks/no_ai_attribution.py` blocks a
  `git commit` or `gh` create / edit / comment carrying one (no escape
  marker), and `review-pr` and `pr-title-description` run its `--scan`
  over a body they submit through the GitHub MCP.
- Commit messages: imperative, capitalized first letter, no trailing
  period; an optional body explains the *why*, wrapped at 72 chars.
  Every session commit but the gate's one trigger commit ends with the
  **`skip-checks: true` trailer after two empty lines**
  (`commit_push.py`: shape, commit, push in one call), so remote CI
  runs once, at `review-pr`'s trigger.
- Run `init-pr` first in a fresh worktree (it opens the draft PR), and
  `commit-changes` at each checkpoint rather than one big final commit.

### The PR workflow and skill handoffs

The flow is two user-facing skills: `/init-pr` → `/review-pr`
(`pr-title-description` is a helper `review-pr` calls, not a stage).
Skill-to-skill handoffs prompt via `AskUserQuestion` with the
recommended default **first** — except that an **in-band Todo task**
enters `review-pr` and the enqueue unasked, its ratification being
the pre-approval (the abridged-tier opt-down, a diff over the
1,000-line split, an open design question, a session past ~100
turns or a ~200k prefix — which recommends a fresh review session — a locked
signer at the enqueue, or an auto-mode denial of it, still asks). Full detail:
`docs/conventions/commits-and-prs.md`.

## Linear automation

Filing skills (`linear-task`, `audit-scope`,
`trim-context`, `schedule`) resolve team / project /
assignee and the Planning document id from **environment variables**
(`LINEAR_*`), never hard-coded UUIDs — each via its **own** bare
`printenv` (a combined `printenv A B C` returns only the first on macOS
/ BSD). A worktree branch and its Linear issue share one `ENG-###`.

Linear's MCP is reached **two ways**: the hosted `claude.ai Linear`
connector never reaches a **Bedrock** session; a **locally configured**
server at the same URL, user scope, sending
`Authorization: Bearer ${LINEAR_API_KEY}`, is expected to reach every
session. The Python board tools take that key **bare** —
confusing the two forms gives a convincing false negative. Detail:
`docs/conventions/linear-automation.md`.

### Scheduler sessions

Dispatch — reading the board, launching the unblocked Todo by priority, keeping
the fleet moving — happens in a **scheduler session**, the complement to a
worktree implementation session. It runs in the base repo (started and resumed
with `schedule`, never a worktree), warm-boots from the state of play the
**curator's** start-of-day bootstrap writes to the "Planning" Linear document
(`LINEAR_PLANNING_DOC_ID`), and writes its checkpoint notes under the document's
`In-session notes`. It writes no edge, priority or body: what it needs changed
on the board it messages to the curator, which keeps the document. The
`schedule` skill is its method; the document is the state. Detail — the env var,
and where blocking edges are placed: `docs/conventions/linear-automation.md`. At
close-out it **winds the fleet down** (`fleet down`): In Review finishes only
while its path to merge is linear, the rest pauses, every session but the
curator stands down, and `fleet go` reopens them tomorrow:
`docs/conventions/fleet-winddown.md`.

### The architect session — the CEO hat

Long-horizon **design** conversations run in their own session: `schedule` keeps
the board coherent, `architect` asks whether the thing on the board is the right
thing to build. Launched with **`issue <n>`** on an `[Architect/…]` title
(model-pinned, idempotent, one resumable session per governing issue, named
`<n>`), it bootstraps from the Planning document and `schedule`'s rulings only,
and makes **no scheduling writes**: it files its own tasks, moves its own issue
to In Review, places only operator-ratified edges, re-prioritizes nothing and
touches no other issue. It hands conclusions to the scheduler and the curator
(which executes any board consequence) through the Planning document's
`Notes for the next planning session` heading **and** a direct message. Detail:
the `architect` skill.

**Its worktree is TEMPORARY and the session is READ-ONLY toward the
repo: no commits, no PR.** Durable state goes to **Linear**; anything
repo-bound — a ratified spec included — lands via a **follow-up worker
task**. It is the **one read-only advisor verb** (`explore` is retired
into it): the issue body sets its shape — **design**, **survey** (a
findings record, posted to the issue) or **audit** (`audit-scope`
governs).

**Spec trees.** A design may file child designs (`[Architect/…]` sub-issues). A
parent's spec is presumptive; a parent that has filed children is Done, never
reopened, and a child **appends its findings** after the parent's spec, the one
exception to touching no other issue. The filing ask proposes by default that
**the parent blocks its children** and that **children inherit the parent's
blocked set**. **Done is not frozen**: frozen means no design beneath is open,
computed by `spec_tree.py status`. Detail: the `architect` skill → "Spec trees:
outline first, break down when due";
`docs/conventions/linear-automation.md` → "Spec trees: two default edge
proposals"; `schedule`'s rulings 12 and 39.

**A spec FILE is optional; ratification is not — nothing filed before
the operator's yes.** The spec loop is write → edits **in place** →
read back **once**, ending in the task list; then `ratify-staged` files
them under `Session pending` and moves the set to Todo in one batch on
the operator's ticks. Say where the design lives in plain text. Open
items carry greppable **`NEEDS-CONFIRM`** / **`NEEDS-FEEDBACK`**
markers indexed at the top; **settled text carries no marker**.

State is **In Progress** while drafting, **In Review** from the filing
ask (or handoff), **Done only on the operator's close yes** —
never self-marked; once gated, one close ask ends it (Done or park). With
durable state in Linear *before* the handoff, the worktree is
**expendable**: a spec file must never be the only copy of live work.
Mechanism and naming rule: `docs/conventions/local-integrations.md` →
"Architect sessions: temporary worktree, no PR".

### Three more verbs

**`/post-merge`** is the session close — `review-pr` enters it on a merged
verdict, and it is typed for the ragged endings: a checklist, the cost and one
Done question, never a self-marked Done. **`/harden`** turns a proven ad-hoc
command shape into a committed, tested tool, consuming the candidates the daily
digest already ranks; it refuses a shape with no measured recurrence.
**`/root-cause`** is systematic debugging under two hard rules: no fix before
the cause is investigated, and after three failed hypotheses the architecture is
what gets questioned.

### Structured filing fields

Every filed issue carries `**Fingerprint**: <domain-token>:<slug>`,
the dedup key. Its first token is a **dotless domain token, never a
bare `name.ext`** — Linear linkifies a hostname-valid basename and
corrupts the key (`feeds-http:…`, not `http.rs:…`). Two more
write-mangle rules bind every filed body: **never let an emphasis span
wrap a newline**, and **never start a machine-parsed field with a bare
hostname-valid `name.ext`**. A rotation folds coupled findings into the
**fewest coherent PRs** — one issue per set that would land as one PR
(same subsystem / crate / language-domain), each finding keeping its
fingerprint, never across apps / languages / deploy units — and **a set
larger than a short session splits into sequential PRs** of roughly 4–5
findings. Detail: `docs/conventions/linear-automation.md`.

### The Linear state tracks the session, not the PR

The Linear state is the state machine of the **session**; the PR's
merged/open state tracks the code. **In Review** covers PR-under-review
*and* merged-with-follow-up-outstanding; **Done** means
operator-ratified complete — never merely merged. Linear makes **no
state transition on merge** (a team setting), so the In Review state
`review-pr` writes at the enqueue handoff persists until an explicit
approval. Before a session, **Backlog** with no milestone awaits review
and **Todo** is approved. Since the state tracks the session, the
upkeep pass prunes a worktree on the
issue's **status type** (completed / canceled), never on PR-merged, and
fleet resume picks up In Progress **or** In Review. Detail:
`docs/conventions/linear-automation.md`.

### Claude: meta-work prefix

**Meta-work** issues — every edited path under `.claude/**`,
`CLAUDE.md`, `docs/conventions/**`, or `cfg/**`, plus at most an
incidental product-code comment fix naming retired agent material —
carry a leading **`Claude:`** token on their **Linear issue title**
(capital C, colon, space) so agent-infra work batches apart. Filing
skills (`linear-task`, `audit-scope`, `schedule`) emit it at filing time.
It is a **Linear-title signal only — never a PR title** (PR titles keep
`type(ENG-###): Subject`). Detail:
`docs/conventions/linear-automation.md`.

### The issue token

A Linear title's leading **`[<Verb>/<Substrate>]`** (`Task` / `Chore` /
`Architect`, `Bedrock` / `Anthropic`) is the **issue token**: the role and
substrate **`issue <n>`**, the one typed issue verb, gives the issue —
`[Chore/Anthropic]` on 1234 launches a chore on the subscription. **Every
launchable title carries one**, `[Task/Bedrock]` included; a bare title
refuses at launch, naming the fix. It precedes `Claude:`, `[Operator]`
marks hand-executed items, and the token never reaches a PR title. Detail:
same doc.

### Keep Linear tags out of PR bodies and comments

**Do not put `ENG-###` tags in PR descriptions or comments** — Linear
auto-links and can auto-transition issues merely mentioned. Refer to
other work by title or a plain GitHub link. The two carve-outs (the
`type(ENG-###):` title scope, terminal / TUI output):
`docs/conventions/linear-automation.md`.

### Partial edits — use `patch`, don't re-send the body

`save_issue` / `save_document` take a **`patch`** array (`append`,
`prepend`, `insert_before`, `insert_after`, `replace`, `replace_range`)
applied in order and atomically, so amending part of a body **never**
requires re-sending it. `patch` is **update-only**, never passed
alongside `description` / `content` (which replace wholesale), and
capped at 50 ops. Each op takes its **own** argument names (`append` /
`prepend` take `text`; `replace` takes `old_string` / `new_string`);
the table is in the convention doc. Every `save_issue` call echoes the
full body, `patch` or not, so a body **append** goes through the zero-echo
`.claude/tools/linear_issue.py append`, a checklist tick through
`linear_issue.py tick`, and a **fold**'s ops file through
`.claude/tools/linear_patch.py patch --ops <path> ENG-###` (same ops,
same atomic abort, no echo). Other **anchored** one-off edits stay on
the MCP `patch`, where the abort is worth the echo. Non-body field
writes go through `board_batch.py` (`state` is a single-issue alias).
Anchors must match the **stored** text exactly once; Linear rewrites an
`ENG-###` into a mention node, so never anchor on one. Detail:
`docs/conventions/linear-automation.md`.

### Backlog reviews, Todo pulls

**Backlog** with no milestone is a spec awaiting the operator's review; **Todo**
with no milestone is reviewed and dispatchable, body frozen. The operator's
Backlog → Todo move **is** the approval — the scheduler never makes it — and a
fold into a Todo body drops it back. The dispatch gate is **state Todo plus
unblocked**; the Next view shows the unblocked Todo. A **parking milestone** —
`Session pending` (and the legacy `Audit findings`, retired once empty) — parks
an issue in either state, so a filing skill sets **`Backlog` plus the milestone,
in the creating call**, and promotion is **one write, the milestone clear**.
`Follow-ups` is struck: filers land in Backlog and message the curator, or hand
it the leftover to file. Every full bootstrap says each parked count **out
loud**; a genuinely urgent stray (a broken guard) is promoted on the spot.

**The curator owns review** — `curate`, a daily advisor-tier base-repo
session the `schedule` pre-launch opens. It runs the start-of-day
bootstrap (ending in `state of play written`), rules on irreconcilable
rebases, walks the operator through the un-parked Backlog
(`[Operator]` items included) four at a time in ascending issue
order, and moves each ticked, uncommented task to Todo one at a time,
the tick being the operator's move. It files only what it is handed
and changes an issue token only on a tick (or an `attended chore`
comment). It is the **one writer** of issues already on the board —
edges, priorities, Todo bodies — and owns the Planning document,
morning and evening: the last session of the day, it writes the
close-out on the scheduler's `closed out, notes written`. Detail:
`docs/conventions/linear-automation.md` → "The curator owns review".

### An audit is a board issue, not a directive

**No upkeep pass runs an audit.** An audit runs only when someone
files an **audit issue** by hand — a Backlog task naming **one**
audit-registry target, with scope, rationale and sequencing — and the
session that pulls it runs exactly that as one scoped `audit-scope`
run. Findings land **staged** (`Backlog` plus `Session pending`) and
are ratified in the audit session's own tab through `ratify-staged`,
never promoted by planning.

The random rotation survives only as an explicit
`audit-scope --rotation N`. The **adversarial sub-agent fan-out is
authorized by the invocation itself**: never substitute an inline pass
or silently skip it; if the tooling is absent, stop and ask. Detail:
the `audit-scope` skill and `docs/conventions/linear-automation.md`.

### Trims are the analyst's, not a session's

A session files **nothing that is only a trim**: what it kept running
into goes in its `Session account` block, which the daily digest
lifts. `trim-context`, the **fold analyst**, judges the whole day at
once, dedups by fingerprint and Backlog title (folding a near-match
into the existing issue), and files **small themed `Claude:` batches
of ~4–5 parts** into Backlog, no milestone. A rejection filed Canceled
with its reason is permanent. The **analyst** (`analyze`, its own tab)
runs that fold each morning beside the curator, hands it the kill and
merge candidates, opens the scheduler on the curator's
`state of play written`, and asks
the day's **one destructive question**. Detail:
`docs/conventions/linear-automation.md`, `trim-context` and `analyze`.

### Blocking relations

**No automated writer files a blocking edge — ever**, semantic ones
included; a human places them — by a ticked curator proposal, or by an
advisor session's filing yes on its own new tasks. **The curator is the
board's one writer**: every edge and priority on an issue already on
the board is its write (a filer's ratified creation-time edge excepted);
the scheduler proposes by message, writing one
only in the pinch (`schedule` ruling 2). A spurious edge
(dropping an issue out of
the available set) costs more than a missing one (a rebase). A filer
that believes a real dependency exists **proposes** it via
`AskUserQuestion` with the concrete evidence and writes it only on an
explicit yes; in an autonomous run the default is **no edge**, the
suspicion recorded as prose. Human-placed edges are authoritative and
never rewritten (a split's re-point to the chain's tail preserves
them). **No exception**: the
`Claude:` batches carry **no edge** and are **not serialized**. File
overlap is **not** a dependency and records no collision link;
reconciling it is the scheduler's work, judged on content. Detail:
`docs/conventions/linear-automation.md`.

## GitHub via MCP

All GitHub operations go through the **GitHub MCP** (`mcp__github__*`),
passing `owner: "DASMAC-com"`, `repo: "dropset"`. The deliberate `gh`
exceptions (the merge-queue enqueue + dequeue probe, and the polled
CI / PR-state reads `gh api` / `gh pr checks` / `gh pr view --json`), the
PAT-not-OAuth auth setup, and the read/write permission split all live
in `docs/conventions/github-mcp.md`.

**Actions configuration lives there too**: the secrets inventory; the
rule that a value is **a secret when it must be masked in logs**
(Actions masks only secrets), else a variable or constant; the required
status checks, where the **ruleset** is the gate and the doc's list
only a mirror; the **job-vs-step distinction** deciding whether a
workflow change needs a ruleset edit; and that **a fork `pull_request`
run receives no secrets**, so a required check with a secret dependency
cannot pass on a fork PR. Judge the next secret or required check
against those, not per-PR.

## AWS infrastructure

AWS resources are **CloudFormation YAML** under `infra/aws/`. Templates
pass **both** `cfn-lint` and the repo's strict `yamllint`, so they are
written to fit the latter — alphabetical keys, single-quoted strings,
block style, folded block scalars for long ARNs. Documentation lookups
go to the credential-free `aws-docs` MCP server; account actions go to
the **AWS CLI** under an SSO profile, with the SigV4 `aws-mcp` server a
**fallback even when healthy** — its one unique capability is
`aws___retrieve_skill`, and its connection failures are **its own bug,
not a substrate one**. Search the AWS docs before acting and keep to
least privilege (deploys via the passed `*-cfn-deployment` role). The
`*-agent-provisioning` role is **inert by decision**, so IAM-creating
deploys run from the admin login; wiring the MCP to assume it is ruled
out.

**A session cannot log itself in** (`aws sso login` is interactive), so
`schedule`, the one verb reading cost data, **gates its own launch** on
credentials that resolve (probe, log in, re-probe, refuse); `architect`
deliberately does not. The profile is an **optional** `DS_AWS_PROFILE`
in the untracked runtime config. The gate's `sts:GetCallerIdentity` is
authorization-free: it rules out an **expired** session, not a live one
lacking `ce:*`. AWS publishes **no** propagation bound for an IAM
change — verify by retrying the call. Detail:
`docs/conventions/aws-infra.md` and
`docs/conventions/local-integrations.md` → "The AWS login gate".

## Skill tooling

A skill's deterministic helper is **Python under `.claude/tools/`**
(stdlib, `unittest`-covered), **never** a Cargo workspace member. MCP
is for prototyping and fallback; a repeated workflow is hardened into a
Python tool — **`/harden` is the verb**. **Repeated skill *prose*** gets
one source under `.claude/shared/`, filled into marked regions by
`make render-skills` and gated by `make render-check` (which fails on a
dangling marker); extract only genuinely verbatim repetition. Detail:
`docs/conventions/skill-tooling.md`.

## Context economy

Every tool result is **replayed as input on every later turn**, so a
fat early payload is paid many times over, and **session length is the
largest cost lever** — cost is roughly **quadratic** in it. **Stage
work so a session stays short** (~4–5 levers or findings per PR, target
**300–800 changed lines**, floor ~150 unless trivially mechanical, split
at 1,000), preferring an occasional **rebase** to a serial chain; this
binds at *breakdown* time. **Smaller is not monotonically cheaper** (a
per-PR overhead floor), but the upper bound is **absolute**. Lines
proxy turns; the metric is **dollars**, and **every session states its
own cost at close**. **Sonnet-tier task workers are rejected.** Detail:
`docs/conventions/context-economy.md` → "Session length is itself a
cost lever".

**Resident size is capped**: the `skill-size` lint hook caps skill entry
files and this file at 32,000 bytes, descriptions at 1,024, with no
exceptions: split an over-cap file or tool it. Convention docs, skill
side files and shared prose carry the same cap (cold and closed files
skipped), those over it at its start frozen in a closed baseline whose
ceilings only fall. Same doc → "Resident size has a hard cap".

Per call, request the narrowest thing that answers the question, read
large files by slice (Grep, then `Read` with `offset`/`limit`), route
verbose logs through `run_quiet.py` (**any** repeated
verbose-on-success runner, `pnpm` included), and never re-fetch what's
in context. A whole-file read needs any **one** of four licenses
(edit-plus-brief, a planned multi-region read, an exemplar imitated N
times, proving an absence that is the answer); **citing a file is not
one**. The test is **reuse, not size**. Slice a harness-persisted
result with `.claude/tools/read_result.py` and a file at another ref
with `.claude/tools/show_at_ref.py`, never whole. A **script you write
is a tool-result generator** — default it to a ranked summary, the full
series behind a flag. Track wasteful payloads for `/session-metrics`.
Detail: `docs/conventions/context-economy.md`.

## Shell commands

**Every Bash invocation must reduce to a reusable allow-rule**
(`Bash(prefix:*)`). One bare command per call — no `&&` / `;` / pipes,
no `$(…)` / backticks, no redirects or heredocs, no `cd`. Prefer the
Read / Grep / Glob tools over `cat` / `grep` / `find`; never
`git grep`. When the Grep tool is absent, the fallback — main loop
included — is `python3 .claude/tools/search_source.py '<pattern>'`
(it prunes generated and never-search trees), else a bare, single
`grep` **scoped to source directories** (it ignores gitignore). Ask
for a search's narrowest form (`-l` for existence, never a recursive
`-c`) and narrow its **scope** (`--dir` / `--glob`); `--context`
scales with match *density*, so clustered matches want `--files-only`
plus a slice-read. Keep a stable command + subcommand prefix. Never
sweep `.claude/` bare — it holds the worktrees and their `target/`;
scope to `skills` / `tools` / `hooks`. A multi-URL `curl` status probe
must repeat `-o /dev/null` **per URL** or use `-I`. This holds for shell
you **author** in skills, scripts and Makefile targets, and for work
you hand a sub-agent. Three opt-in `PreToolUse` guards enforce it:
`.claude/hooks/no_compound_bash.py` (escape marker `#compound-ok`),
`.claude/hooks/no_git_grep.py` (no escape hatch), and
`.claude/hooks/no_destructive_bash.py` (an overridable ask via
`#destructive-ok`, plus a catastrophic deny no marker lifts). Detail:
`docs/conventions/shell-commands.md`.

**Firming has three homes and no per-session sweep**: `allowlist.py add`
ad hoc (the dominant path), `fewer-permission-prompts` on demand, and
the upkeep pass's roughly **monthly** refresh gate — the only periodic
adder, which proposes for the analyst's one ask and reports cruft to
prune. Do not reinstate a per-session pass. **An interpreter or
command-runner wildcard is never firmed** (`python3 *`, `bash -c:*`,
`env:*`): `add` refuses it and `cruft` flags it, with no
ratified-exception mechanism; never answer "don't ask again" on an
interpreter prompt (`docs/conventions/shell-commands.md`).

## Local integrations and guard hooks

The **user-local Claude Code configuration** the repo documents but
does **not** commit: the compound-shell, **git-grep** (absolute;
revision-scoped search is `show_at_ref.py`), destructive-command
(best-effort advisory, not a policy boundary) and AI-attribution
(inspects only message/body *values*) guards above; the **worktree
edit-path guard** (blocks a file-mutating tool targeting a base-repo
absolute path from a worktree session, and advises on a `Read` there);
and the **private-key guard**
with its `permissions.deny` rules (no agent session or sub-agent
touches the mainnet keys or runs a mainnet operation; no escape
marker), beside them the **inline-code deny rules** (the literal
`python3 -c`, `sh -c`, `node -e` and kin: a backstop under a blanket
interpreter allow, not a boundary). The daily upkeep pass names every
`over-broad` allow rule in the shared project-local and user-level
settings. Also the **cycle-due hook** (the daily roles' cycle check
after every call, not only at idle points; an auto-compaction is a defect:
`docs/conventions/cycle-due-hook.md`),
the iTerm2 tab-color integration and the shell setup,
including the **session secrets**, resolved from 1Password at launch
(a dispatched tab is handed its dispatcher's over a one-shot pipe),
never written to a config file, the CLI signed out after the reads. A
1Password SSH prompt for a private key from anything but the cockpit
(the mainnet cockpit TUI, its prompts biometric-approved; defined
under the private-key guard in the detail doc below) is refused,
commit signing excepted. Both settings files are git-ignored, so all
of it is opt-in; `settings.local.json` is **one shared file resolved
through worktrees to the main checkout**. A committed guard is **inert
until wired**:
`make hook-wiring` (also run by the daily upkeep pass) names every
guard that cannot fire and writes nothing. The **session helpers**
(`cdds`, `fleet` and the session verbs) *are* committed, at
`.claude/shell/init.zsh`, sourced by one guarded shell-profile line;
only the runtime config (model ids, 1Password coordinates, Linear ids,
fleet knobs and the like) stays untracked, in the shell profile, its
shape the committed
`.claude/shell/runtime-config.manifest.json`, held to the code by
`runtime_config_check.py`. Detail: `docs/conventions/local-integrations.md`
→ each guard's own section, "The inline-code deny rules", "iTerm2
tab-color integration", "Shell setup", "Session secrets" and "Session
helpers".

### Session substrate: capability, not attendance

A session runs on **Bedrock** unless it needs something Bedrock lacks —
web search or deep research (web fetch works there); sub-agents are not
a differentiator. An issue-keyed session (`issue <n>`) takes **the
token's substrate** (`[Architect/Anthropic]` for that need), kept for the
session's life. The daily verbs default to Bedrock, with `anthropic` the
escape (`schedule anthropic` puts planning back on the subscription).
Models are named by
**role tier** — advisor, executor, helper, background — each set in the
untracked runtime config (`DS_MODEL_<TIER>[_SUBSTRATE]`); each verb
pins its tier at launch and refuses an unresolved one, so no skill
checks its own model. `docs/conventions/local-integrations.md` → "The
verb table" maps each verb to its tier and default substrate.

A launch **records its substrate** in an untracked marker that a reopen
re-exports (re-pinning the tier); an absent marker reads as
**anthropic**, and an anthropic launch **clears** inherited Bedrock
exports.

A scheduler session may **dispatch** a ready task — `session_dispatch.py`
opens a **tab in the dispatching session's own window** (never a new
window) and types the
verb (`issue <n>` for an issue, by number, never by role), authorized by
the operator's yes as `fleet go` is; several verbs
go in one call, separated by a bare `+`. iTerm is driven only via
`.claude/tools/iterm_api.py`; **AppleScript is retired**.

## What a skill may decide alone

Three tiers, and every skill's autonomy boundary is one of them.
**Mechanical** — a defensible default with no real alternative — is
decided silently. **Taste** — a real alternative, bounded and
reversible cost — is decided, then surfaced at a gate the human already
reads, naming the road not taken. **User challenge** — overriding
something the operator *explicitly specified* — is never decided: the
operator's direction is the default, and the case for changing it is
put through `AskUserQuestion` with evidence, silence meaning no. The
canonical instance is the blocking-edge prohibition. The test for which
tier applies is **the asymmetry of the two errors**. Note that
"propose, don't act" is the third tier only — invoking
`audit-scope` / the review fan-out **is** their authorization. Full
detail: `docs/conventions/decision-classification.md`.

## Briefing sub-agents

A spawned `Agent` does **not** inherit this file, so it will reach for
forbidden compounds unless told otherwise. Prepend the **canonical
sub-agent brief** — read-only framing, Read / Grep / Glob over shell,
slice-read large files, one bare globbable command per Bash call,
material passed inline — to **every** `Agent` prompt, **by pointer**:
`lens_preamble.py --out <path> --no-facts` writes it once (add
`--no-grep-tool` in a session without Grep), and each prompt opens
"Read `<path>` first and obey it". Paste it verbatim
only to an agent without Read. Source:
`docs/conventions/sub-agent-brief.md`; a skill may narrow its subject
scope but never loosen the shell rules.

## Docs and skills prose

Refer to users in the abstract, never by name, in any committed doc or skill.
**No roadmap in the repo**: roadmap checkpoints and milestones, dated plans and
commercial reasoning live in Linear and the Planning document; committed text
states what exists or is about to be coded (process vocabulary excepted). **Rust
intra-doc links are gated** by the `rustdoc` hook (workspace doc build,
`-D warnings`). Two authoring rules follow, both because the failure surfaces
somewhere other than the file you edit: a doc comment on an **IDL-captured**
item takes a code span, never a link (Codama copies it verbatim into
`sdk/rs/src/generated/`, where the path resolves to nothing), and **never widen
an item's visibility** to make a link resolve — degrade it to a code span, or
re-path it. **Spelling (cspell):** `cfg/dictionary.txt` is for terms in **≥ 2
files**; a word in just one file gets a top-of-file inline `cspell:word` escape
(one word per directive). The dictionary carries `merge=union`, so **never
hand-resolve a conflict in it** — the `--unique` sorter hook re-sorts and
de-duplicates at the next `make lint`, not at commit time (a deleted word it
resurrects does not heal). A sorted list generates merge conflicts, so each
Makefile target declares its own `.PHONY` beside its rule, never in one central
sorted block. **Never copy a claim out of an applied migration into prose** —
the runner hashes the raw bytes, so a shipped migration (comments included) can
never be corrected. Reference the migration and state the *current* claim in the
mutable doc; a shipped comment that proves wrong gets its correction recorded
elsewhere with a back-reference. Immutability makes a migration the **least**
authoritative statement of current behavior (`audit-scope`'s doc-freshness
lens). Full detail: `docs/conventions/docs-and-style.md`.

## Audit registry

The audit coverage map — the **subsystems**, **inter-subsystem
interfaces**, and **skip-globs** that a rotation
ranges over and `review-pr` refreshes on the PR path — lives in
`docs/conventions/audit-registry.md`. Read and append it there.
