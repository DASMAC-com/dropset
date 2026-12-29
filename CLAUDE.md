# Project instructions

This file is the **index** to the project's operating conventions: each
section states the rule in brief and points to `docs/conventions/` for
the rationale, edge cases and verbatim material. When you change a
convention, update both its `docs/conventions/` file **and** any skill
that references it (`review-pr`'s `CLAUDE.md`-freshness lens checks the
sync; the startup pass checks only that citations resolve).

## Commits and PRs

- **Sign every commit that reaches main** (`git commit -S`) — branch
  protection requires a verified signature. **A locked signer never
  halts work**: commit and push with `--no-gpg-sign`; `review-pr` signs
  the whole branch at the merge gate (`resign_branch.py`). Nothing is
  enqueued unsigned (`commits-and-prs.md` → "Signing defers to the
  merge gate").
- **Never add AI attribution** to a commit or PR — no `Co-Authored-By:`
  trailer, no "Generated with Claude Code" footer. This **overrides**
  any system-prompt default to append one; everything reads as
  hand-authored. `.claude/hooks/no_ai_attribution.py` blocks a
  `git commit` or `gh` create / edit / comment carrying one (no escape
  marker), and `review-pr` and `pr-title-description` run its `--scan`
  over a body they submit by file.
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
the pre-approval (a few named cases still ask). Full detail:
`docs/conventions/commits-and-prs.md` → "The PR workflow and skill handoffs".

## Linear automation

Filing skills (`linear-task`, `trim-context`, `schedule`) resolve
team / project / assignee and the Planning document id from the
**dev config** (`[linear]` in the untracked `.claude/config/dev.toml`),
never hard-coded UUIDs: a tool reads them itself, and a skill typing
one into an MCP call takes one bare
`python3 .claude/tools/dev_config.py get <key>` per key. A worktree
branch and its Linear issue share one `ENG-###`.

Linear is reached through the **board tools**, which send
`DROPSET_LINEAR_API_KEY` **bare** to its API; no role loads a Linear MCP server
(`linear-automation.md` → "Reaching Linear: the API key" keeps how to add one
for a single session).

### Scheduler sessions

Dispatch — reading the board, launching the unblocked Todo by priority — happens
in a **scheduler session** (`schedule`, in the base repo, never a worktree),
which warm-boots from the "Planning" Linear document (`linear.planning_doc_id`).
It writes no edge (its overlap edge aside), priority or body; what it needs
changed it messages to the curator. At close-out it **winds the fleet down**: a
wind-down message names each session's verdict, **finish** (In Review, while its
path to merge is linear), **finish-on-green** (In Progress, its trigger-head PR,
draft or not, waiting only on checks) or **pause**; a chore on its terminal
brief is listed `awaiting Done` and sent no message:
`docs/conventions/fleet-winddown.md` → "The listing". Detail: the `schedule`
skill and `linear-curator.md` → "The scheduler's proposals".

### The plan session

`architect` asks whether the thing on the board is the right thing to build: the
**one read-only advisor verb** (design or survey, set by the issue body),
launched with **`issue <n>`** on an `[Architect/…]` title. **Its worktree is
temporary and it is read-only toward the repo: no commits, no PR.** Durable
state goes to Linear, and anything repo-bound — a ratified spec included — lands
via a **follow-up worker task**. It makes **no scheduling writes**: it files its
own tasks on the operator's yes, places only ratified edges, re-prioritizes
nothing and touches no issue but its own (a spec-tree child appending findings
to its parent excepted). Its spec loop, spec trees, markers and close: the
`architect` skill; the worktree mechanism:
`docs/conventions/plan-sessions-and-gates.md` → "Plan sessions:
temporary worktree, no PR" on; the spec-tree edge defaults:
`docs/conventions/linear-filing.md` → "Spec trees: two default edge
proposals".

### Structured filing fields

Every filed issue carries `**Fingerprint**: <domain-token>:<slug>`,
the dedup key, and **`**Estimate**: ~<n> changed lines`**, its expected size
(`linear-filing.md` → "The Estimate field"). The fingerprint's first token is a
**dotless domain token, never a bare `name.ext`** — Linear linkifies a
hostname-valid basename and
corrupts the key (`feeds-http:…`, not `http.rs:…`). A task adding
text to a size-limited file also carries `**Grows**: <path> +~<bytes>`
(a path with a directory), which the curator's review checks against
the 95% mark. Two more
write-mangle rules bind every filed body: **never let an emphasis span
wrap a newline**, and **never start a machine-parsed field with a bare
hostname-valid `name.ext`**. A filer folds coupled findings into the
**fewest coherent PRs** — one issue per set that would land as one PR, each
finding keeping its fingerprint, never across apps / languages / deploy
units — and **a set larger than a short session splits
into sequential PRs**. Detail: `linear-filing.md` → "The fingerprint field",
`linear-filing.md` → "The Grows field" and `linear-filing.md` → "Fold coupled
findings"; the write-mangle rules: `linear-patch.md` → "Write-mangle rules for
every body you file".

### The Linear state tracks the session, not the PR

The Linear state is the state machine of the **session**; the PR's
merged/open state tracks the code. **In Review** covers PR-under-review
*and* merged-with-follow-up-outstanding; **Done** means
operator-ratified complete — never merely merged. Linear makes **no
state transition on merge** (a team setting), so the In Review state
`review-pr`'s gate writes at the local green persists until an explicit
approval, and a worktree is pruned on the issue's **status type**, never
on PR-merged. Detail: `linear-automation.md`.

### Claude: meta-work prefix

**Meta-work** issues — every edited path under `.claude/**`,
`CLAUDE.md`, `docs/conventions/**`, or `cfg/**`, plus at most an
incidental product-code comment fix naming retired agent material —
carry a leading **`Claude:`** token on their **Linear issue title**
(capital C, colon, space) so agent-infra work batches apart. Filing
skills (`linear-task`, `schedule`) emit it at filing time.
It is a **Linear-title signal only — never a PR title** (PR titles keep
`type(ENG-###): Subject`). Detail:
`linear-automation.md`.

### The issue token

A Linear title's leading **`[<Verb>/<Substrate>]`** (`Task` / `Chore` /
`Architect`, `Bedrock` / `Anthropic`) is the **issue token**: the role and
substrate **`issue <n>`**, the one typed issue verb, gives the issue —
`[Chore/Anthropic]` on 1234 launches a chore on the subscription. **Every
launchable title carries one**, `[Task/Bedrock]` included; a bare title
refuses at launch, naming the fix. A **Task** token may carry a third part,
`Helper` or `Executor` (`[Task/Bedrock/Helper]`), a ticked per-task tier
override the curator's retoken writes beside a `**Tier**:` rationale line;
without one the `tier.*` dev-config keys set a launch's tier. It precedes
`Claude:`, `[Operator]` marks hand-executed items, and the token never
reaches a PR title. Detail:
same doc; the names (token, agent, role, brief) and the retired words:
`docs/conventions/vocabulary.md`.

### Keep Linear tags out of PR bodies and comments

**Do not put `ENG-###` tags in PR descriptions or comments** — Linear
auto-links and can auto-transition issues merely mentioned. Refer to
other work by title or a plain GitHub link. The two carve-outs (the
`type(ENG-###):` title scope, terminal / TUI output):
`linear-automation.md`.

### Partial edits — use a patch ops file, don't re-send the body

A body is amended with an ops file (`append`, `prepend`, `insert_before`,
`insert_after`, `replace`, `replace_range`), applied in order and atomically,
capped at 50 ops, so amending part of a body **never** requires re-sending it;
each op's argument names are tabled in the convention doc. A body **append**
goes through the zero-echo `.claude/tools/linear_issue.py append`, a checklist
tick through `linear_issue.py tick`, and any **anchored** edit, a fold
included, through `linear_patch.py patch --ops <path> ENG-###` (the Planning
document: `planning_doc.py patch`). Non-body field writes go through
`board_batch.py` (`state` is a single-issue alias). Anchors must match the
**stored** text exactly once; Linear rewrites an `ENG-###` into a mention node,
so never anchor on one. Detail: `linear-patch.md` → "Partial edits",
`linear-echo.md` → "Field-only".

### Backlog reviews, Todo pulls

**Backlog** with no milestone is a spec awaiting the operator's review; **Todo**
with no milestone is reviewed and dispatchable, body frozen. The operator's
Backlog → Todo move **is** the approval — the scheduler never makes it — and a
fold into a Todo body drops it back. The dispatch gate is **state Todo plus
unblocked**. A **parking milestone** — `Session pending` — parks an
issue in either state, and only a **plan session's ratify review** sets it
(**`Backlog` plus the milestone, in the creating call**; `create` refuses
any other role); promotion is **one write, the milestone clear**. A task or
chore session's follow-up, hand-over or meta filing lands in Backlog with **no
milestone**, messaged to the curator, or the leftover handed over to file.

**The curator** (`curate`, a daily advisor-tier base-repo session) owns review:
it moves each ticked, uncommented Backlog task to Todo and changes an issue
token only on a tick (or a `chore` comment). It is the **one writer**
of issues already on the board — edges (the scheduler's overlap edge aside),
priorities, Todo bodies — and owns the
Planning document; what a session needs changed on the board it messages to the
curator. Detail: `linear-backlog.md` → "Backlog reviews, Todo pulls",
`linear-backlog.md` → "Parking an issue" and `linear-backlog.md` → "Which
milestones park", `curate` and `linear-curator.md` → "The curator owns review".

### Trims are the auditor's, not a session's

A session files **nothing that is only a trim**: what it kept running into goes
in its `Session account` block, which the daily digest lifts for `trim-context`,
the **fold auditor** (`audit`) runs each development session.
Detail:
`linear-automation.md`, `trim-context` and `audit`.

### What slows merging goes first

CI, testing, cargo build and trim work is filed at Urgent and lands before
product work: `linear-filing.md` → "What slows merging goes first".

### Blocking relations

**No automated writer files a blocking edge**, semantic ones included; a human
places them — by a ticked curator proposal, or by an advisor session's filing
yes on its own new tasks. **The curator is the board's one writer**: every edge
and priority on an issue already on the board is its write (a filer's ratified
creation-time edge excepted); the scheduler proposes by message, writing one
only in the pinch — and the **single exception**, its **overlap edge**:
unblocked Urgent `Claude:` tasks launch **oldest first** by creation date (an
operator-named task first), never passed over for a non-Claude row save a limit
the scheduler names, and one
whose launch would force a rebase on a live session gets an edge from that
session's issue, placed unticked, noted and messaged to the curator. A spurious
edge (dropping an issue out of the available set) costs more than a missing one
(a rebase). A filer that believes a real dependency exists **proposes** it via
`AskUserQuestion` with the concrete evidence and writes it only on an explicit
yes; in an autonomous run the default is **no edge**, the suspicion recorded as
prose. Human-placed edges are authoritative and never rewritten (a split's
re-point to the chain's tail preserves them). The `Claude:` batches carry no
edge for being one. File overlap is **not** a dependency and records no
collision link, save the overlap edge; reconciling it is the scheduler's work,
judged on content. Detail: `docs/conventions/linear-filing.md` → "Blocking
relations" and `linear-filing.md` → "Proposals and human-placed edges".

## GitHub via gh

All GitHub operations go through **`gh`**, never a default MCP server. Every
read names its `--json` fields (`--jq` a flag, not a pipe); a title or body goes
by file, the attribution `--scan` run first. The forms live in
`docs/conventions/github-mcp.md` → "The CI-wait and PR-state reads" and the
read-allow rules in `github-mcp.md` → "Permission rules". `gh` keeps its own
login in the system keychain, so **no session key carries a GitHub token**, and
the destructive-command guard refuses `gh auth token` and `--show-token`. A
PR-triggered workflow that is not required must be green by construction or
start only for the PRs it concerns: `docs/conventions/ci-checks.md` → "The rule
for a non-required check".

**Actions configuration lives in the Actions convention doc**: the
secrets inventory, `docs/conventions/github-actions.md` → "Repository
secrets"; the rule that a value is **a secret when it must be masked in
logs** (Actions masks only secrets), else a variable or constant,
`docs/conventions/github-actions.md` → "Secret vs variable vs committed
constant"; the required status checks, where the **ruleset** is the gate
and the doc's list only a mirror, with the **job-vs-step distinction**
deciding whether a workflow change needs a ruleset edit,
`docs/conventions/github-actions.md` → "Required status checks"; and
that **a fork `pull_request` run receives no secrets**, so a required
check with a secret dependency cannot pass on a fork PR,
`docs/conventions/github-actions.md` → "Forks get no secrets". Judge the
next secret or required check against those, not per-PR.

## AWS infrastructure

AWS resources are **CloudFormation YAML** under `infra/aws/`. Templates pass
`cfn-lint` and the strict `yamllint`, so they fit the latter — alphabetical
keys, single-quoted strings, block style, folded block scalars for long ARNs.
Documentation lookups go to the credential-free `aws-docs` MCP server, which a
task names in its `**Servers**:` line (`linear-filing.md` → "The Servers
field"); account actions go to the **AWS CLI** under an SSO
profile, with the SigV4 `aws-mcp` server a **fallback even when healthy** — its
one unique capability is `aws___retrieve_skill`, and its connection failures are
**its own bug, not a substrate one**. AWS publishes **no** propagation bound for
an IAM change — verify by retrying the call. Search the AWS docs before acting
and keep to least privilege (a service stack runs as its own passed role).
The `*-agent-provisioning` role is **inert by decision**, so IAM-creating
deploys run from the admin login. **No committed file names one account**
(an ARN or id), nor does a doc step tell the reader to commit one: a stack
imports another's export instead (`aws-infra.md` → "No committed value names
one account"). A session touching the account follows `aws-infra.md` →
"Working rules for a session that touches the account" (no drift, the operator
types secrets, every step closed, no committed id).

**A session cannot log itself in** (`aws sso login` is interactive), so
`schedule`, the one verb reading cost data, **gates its own launch** on
credentials that resolve. The profile is an **optional**
`aws.profile` in the untracked dev config. Detail:
`docs/conventions/aws-infra.md` → "Agent Toolkit for AWS", its templates under
`aws-infra.md` → "Linting: yamllint", the provisioning role under
`aws-infra.md` → "inert by DECISION", and
`docs/conventions/plan-sessions-and-gates.md` → "The AWS login gate".

### Node staging

A **release PR** (one changing the node's version) or one **adding a node
migration** is **staged before it merges** (until the node's first deploy, the
migration check skips, visibly); other PRs need no turn. The session agrees its
turn with the scheduler, then asks and gives back only through
`.claude/tools/node_staging.py`. Sessions never move `prod` or `staging`,
approve a prod run or force-release; the guard `no_pointer_branch_access.py` (no
escape marker) refuses those. Detail: `docs/conventions/node-staging.md` →
"Taking a turn".

## Skill tooling

A skill's deterministic helper is **Python under `.claude/tools/`**
(stdlib, `unittest`-covered), **never** a Cargo workspace member. MCP
is for prototyping and fallback; a repeated workflow is hardened into a
Python tool — **`/harden` is the verb**. **Repeated skill *prose*** gets
one source under `.claude/shared/`, filled into marked regions by
`make render-skills` and gated by `make render-check` (which fails on a
dangling marker); extract only genuinely verbatim repetition. Detail:
`docs/conventions/skill-tooling.md` → "Repeated prose gets one source".
**A tool that writes local state adds its store** to
`.claude/config/stores.manifest.json` in the same PR: the `store-writes`
lint fails one that does not, and the startup `stores` step reports each
unknown entry as an `operator` item, deleting nothing (`skill-tooling.md`
→ "A tool that writes local state adds its store to the manifest").

## Context economy

Every tool result is **replayed as input on every later turn**, so a fat early
payload is paid many times over, and **session length is the largest cost
lever** — cost is roughly **quadratic** in it. **Stage work so a session stays
short** (~4–5 levers or findings per PR, planned at or under the dev config's
**`breakdown.pr_target_lines_claude`** / **`_product`** for its kind of task,
floor ~150 unless trivially mechanical),
preferring an occasional **rebase** to a serial chain; this binds at *breakdown*
time. **Smaller is not monotonically cheaper** (a per-PR overhead floor), but
the upper bound is **absolute**. Lines proxy turns; the metric is **dollars**,
and **every session states its own cost at close**. **Sonnet-tier task workers
are rejected**, save a `Claude:` build, whose tier is the operator's runtime
knob. Detail: `docs/conventions/context-economy.md` → "Session length is itself
a cost lever"; the Sonnet ruling: same doc → "The ratified cost posture".

**Resident size is capped**: the `skill-size` lint hook caps skill entry
files and this file at 32,000 bytes, descriptions at 1,024, with no
exceptions: split an over-cap file or tool it. Convention docs, skill
side files and shared prose carry the same cap (cold files skipped).
**A pointer is capped too**: the `pointer-budget`
hook fails a citation whose target extent passes 8,000 bytes (cite the
section, not the file) or that cites a cold file by path and anchor.
Same doc → "Resident size has a hard cap".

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
Detail: `docs/conventions/context-economy.md` → "The levers".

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
`docs/conventions/shell-commands.md` → "every Bash invocation should
reduce", the fallback in `shell-commands.md` → "The dedicated Grep /
Glob tools aren't always present", the guards in `shell-commands.md` →
"The guard hooks".

**Firming has no per-session sweep**: `allowlist.py add` ad hoc,
`fewer-permission-prompts` on demand, and the startup pass's roughly
monthly refresh gate; do not reinstate a per-session pass. **An interpreter or
command-runner wildcard is never firmed** (`python3 *`, `bash -c:*`,
`env:*`): `add` refuses it and `cruft` flags it, with no
ratified-exception mechanism; never answer "don't ask again" on an
interpreter prompt (`docs/conventions/shell-commands.md` → "An
interpreter or command-runner wildcard is never firmed").

## Local integrations and guard hooks

The **user-local Claude Code configuration** the repo documents but does **not**
commit: the compound-shell, **git-grep**, destructive-command and AI-attribution
guards above; the **worktree edit-path guard** (blocks a file-mutating tool
targeting a base-repo absolute path from a worktree session, and advises on a
`Read` there); the **pointer-branch guard** (Node staging, above); and the
**private-key guard** with its `permissions.deny` rules (no agent session or
sub-agent touches the mainnet keys or runs a mainnet operation; no escape
marker), beside them the **inline-code deny rules** (the literal `python3 -c`,
`sh -c`, `node -e` and kin: a backstop under a blanket interpreter allow, not a
boundary). The daily startup pass names every `over-broad` allow rule in the
shared project-local and user-level settings. Also the **cycle-due hook** (the
daily roles' cycle check after every call, not only at idle points; an
auto-compaction is a defect: `docs/conventions/cycle-due-hook.md`), the iTerm2
tab-color integration and the shell setup, including the **session secrets**,
resolved from 1Password at launch (a dispatched tab is handed its dispatcher's
over a one-shot pipe), never written to a config file. A 1Password SSH prompt
for a private key from anything but the mainnet cockpit TUI or `dropset-admin`
is refused, commit signing excepted. Both settings files are git-ignored, so all
of it is opt-in; `settings.local.json` is **one shared file resolved through
worktrees to the main checkout**. A committed guard is **inert until wired**:
`make hook-wiring` (also run by the daily startup pass) names every guard that
cannot fire and writes nothing; the auditor's one ask applies a ticked wiring or
deny-rule fix. The **session helpers** (`cdds`, `fleet` and the session verbs)
*are* committed, at `.claude/shell/init.zsh`, sourced by one guarded
shell-profile line; only the runtime config (model ids, 1Password coordinates,
Linear ids, fleet knobs and the like) stays untracked, in the base checkout's
`.claude/config/dev.toml`, read at each point of use through `dev_config.py` and
never exported, its shape the committed `.claude/config/dev.manifest.json`, held
to the code and its generated template by `dev_config.py check`. Detail:
`docs/conventions/local-integrations.md`.

**Every launch loads only its session's MCP server set**: `_dropset_claude`
passes `--strict-mcp-config` and one mode-600 set file that
`mcp_server_set.py` resolves (every role's default is empty). The hosted
connectors stay off. A changed set means quit and
reopen, never `/mcp`. Detail: `mcp-server-sets.md` → "MCP server sets".

### Session substrate: capability, not attendance

A session runs on **Bedrock** unless it needs something Bedrock lacks —
web search or deep research (web fetch works there); sub-agents are not
a differentiator. An issue-keyed session (`issue <n>`) takes **the
token's substrate** (`[Architect/Anthropic]` for that need), kept for the
session's life. The daily verbs default to Bedrock, with `anthropic` the
escape (`schedule anthropic` puts planning back on the subscription).
Models are named by
**role tier** — advisor, executor, helper, background — each set in the
untracked dev config (`[models]`); each verb
pins its tier at launch and refuses an unresolved one, so no skill
checks its own model. `docs/conventions/session-helpers.md` → "The
verb table" maps each verb to its tier and default substrate; "Substrate
stickiness" covers the launch marker a reopen re-exports.

A scheduler may **dispatch**, on the operator's yes as `fleet go` is, through
`session_dispatch.py`, which opens a tab in the scheduler's own window (never a
new one) and types the verb (`issue <n>` for an issue, by number, never by
role). iTerm is driven only
via `.claude/tools/iterm_api.py`; **AppleScript is retired**.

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
"propose, don't act" is the third tier only — invoking the review
fan-out **is** its authorization. Full detail:
`docs/conventions/decision-classification.md`.

## Briefing sub-agents

A spawned `Agent` does **not** inherit this file, so it will reach for
forbidden compounds unless told otherwise. Prepend the **canonical
sub-agent brief** — read-only framing, Read / Grep / Glob over shell,
slice-read large files, one bare globbable command per Bash call,
material passed inline — to **every** `Agent` prompt, **by pointer**:
`lens_preamble.py --out <path> --no-facts` writes it once (add
`--grep-tool` in a session with Grep), and each prompt opens
"Read `<path>` first and obey it". Paste it verbatim
only to an agent without Read. Source:
`docs/conventions/sub-agent-brief.md` → "Prepend this standing brief";
a skill may narrow its subject scope but never loosen the shell rules.

## Docs and skills prose

Refer to users in the abstract, never by name, in any committed doc or skill.
**Never state where the operator works** (the place, its kind or its network)
in a doc, PR, Linear body, kick-off or hand-off; state the constraint
generically.
**Docs move with behavior**: a PR changing behavior the program spec
(`docs/program/`) or interface docs describe updates them in the same PR.
**No roadmap in the repo**: roadmap checkpoints and milestones, dated plans and
commercial reasoning live in Linear and the Planning document; committed text
states what exists or is about to be coded (process vocabulary excepted). **Rust
intra-doc links are gated** by the `rustdoc` hook (workspace doc build,
`-D warnings`): a doc comment on an **IDL-captured** item takes a code span,
never a link (Codama copies it verbatim into `sdk/rs/src/generated/`), and
**never widen an item's visibility** to make a link resolve — degrade it to a
code span, or re-path it. **Spelling (cspell):** `cfg/dictionary.txt` is for
terms in **≥ 2 files**; a word in just one file gets a top-of-file inline
`cspell:word` escape (one word per directive). The dictionary carries
`merge=union`, so **never hand-resolve a conflict in it** — the `--unique`
sorter hook re-sorts it at the next `make lint` (a deleted word it resurrects
does not heal). Each Makefile target declares
its own `.PHONY` beside its rule, never in one central sorted block. **Never
copy a claim out of an applied migration into prose** — a shipped migration
(comments included) can never be corrected; reference it and state the
*current* claim in the mutable doc, recording a wrong shipped comment's
correction elsewhere with a back-reference. Detail, by section:
`docs-and-style.md` → "Docs and skills prose", `docs-and-style.md` → "No
roadmap", `docs-and-style.md` → "Rust intra-doc links", `docs-and-style.md` →
"Spelling (cspell)", `docs-and-style.md` → "The dictionary's union merge" (the
`.PHONY` rule too) and `docs-and-style.md` → "applied migration".
