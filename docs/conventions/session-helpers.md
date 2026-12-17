# Session helpers (`.claude/shell/init.zsh`)

The function family that starts and resumes Claude Code sessions is
**committed**, at `.claude/shell/init.zsh`. The shell profile's whole
share of it is one guarded line:

```sh
[[ -r ~/repos/dropset/.claude/shell/init.zsh ]] &&
  source ~/repos/dropset/.claude/shell/init.zsh
```

Source the **base checkout's** copy, mirroring how `settings.local.json`
resolves: exactly one live version exists and worktree copies are inert.
The script says so itself — it derives the repo root from its own
sourced location and warns if that lands inside `.claude/worktrees/`,
because a worktree copy would otherwise make every helper treat that
worktree as the base repo, quietly and plausibly. Guard the line so a
moved checkout costs a no-op rather than a broken shell.

**Why committed:** a helper documented here but living only in an
untracked profile copy is the same failure class as a guard hook with no
wiring — executable nowhere visible, and drifting with nobody able to
see the drift. Committing the functions makes this doc describe
something that actually runs.

**Check parity when committing a personal helper.** When moving an
operative personal script under version control, diff the **behavior**,
not just the shape (permission mode, display name, initial prompt, a
`git pull`), and decide each difference deliberately rather than
inheriting it. A behavior the operator's own copy had is evidence of
intent, not merely a difference to adjudicate: dropping one wants an
explicit ask rather than a recorded rationale. The `cdds` pull is such a
behavior — entering the repo means having current code — so it lives in
`_ds_pull` and every verb inherits it.

**What cannot ride this file:** the guard hooks' `settings.json` wiring.
That is JSON read by the harness, not shell read by zsh, so sourcing
this changes nothing about it — `make hook-wiring` remains the answer
there.

## The verb table

Every verb says the job, with **no alias**: the family is small and every
launcher is the operator's own muscle memory, so a second name for one verb is
the outcome to avoid. `dev` starts the development session; each role verb
starts its role alone, after a one-line notice when no pass ran today, and never
refuses for that (operator, 2026-12-09).

| Verb                   | Job                                             | Substrate             | Tier      | Sub-agents          | Issue token               |
| ---------------------- | ----------------------------------------------- | --------------------- | --------- | ------------------- | ------------------------- |
| `issue <n>`, task      | worktree session on Linear task n               | the token's, recorded | executor  | the session's       | `[Task/<Substrate>]`      |
| `issue <n>`, chore     | minor non-repo job, base checkout, no PR        | the token's, recorded | helper    | executor if Bedrock | `[Chore/<Substrate>]`     |
| `issue <n>`, architect | design or survey; read-only, temp               | the token's, recorded | advisor   | executor if Bedrock | `[Architect/<Substrate>]` |
| `issue resume`         | the resume picker                               | as picked             | —         | —                   | —                         |
| `dev [a]`              | fresh day: pass + role tabs; else the scheduler | as `schedule`         | advisor   | executor if Bedrock | — (no issue)              |
| `schedule [a]`         | the scheduler alone, no pass                    | Bedrock, or `[a]`     | advisor   | executor if Bedrock | — (no issue)              |
| `curate [a]`           | the curator: Backlog→Todo review, no PR         | Bedrock, or `[a]`     | advisor   | executor if Bedrock | — (no issue)              |
| `analyze [a]`          | the analyst, base checkout, no PR               | Bedrock, or `[a]`     | executor  | the session's       | — (no issue)              |
| `fleet [go]`           | batch resume                                    | per-window            | re-pinned | per-window          | —                         |
| `models [check]`       | print the tier table; `check` it for free       | —                     | —         | —                   | —                         |
| `cdds [n]`             | not a session verb — navigation                 | —                     | —         | —                   | —                         |

**The task tier knob**: a `[Task/Bedrock]` title carrying `Claude:` takes
its tier from `models.claude_task_tier` (`executor`, the default, or
`helper`; any other value refuses), read at a new launch only.

**`issue <n>` is the one issue verb.** It types no role and no
substrate word (nor `resume <n>` or `fresh`): the title's issue token
names both (`linear-automation.md` → "The issue token"), **every
launchable title carries one**, a task's included, and a session keeps
its substrate for life (a switch means a fresh worktree) — the
credit-pinch override is an edit to the token before the first launch.
`task`, `chore` and `architect` are not typed verbs (no alias, no
refusal stub), and a reload of the helpers in an open shell drops them
there too. Idempotent — a launch already recorded
for the number (its substrate marker exists and its session is found)
reopens on its recorded tier and substrate with no title read, so a
title edited since is ignored, a marker another role wrote reopens that
session rather than starting a second role, and **an unreachable Linear
never blocks a reopen**. A chore or an architect is found by the
transcript under its computed session id, worktree or none, and reopens
by that id, so a pruned architect worktree still reopens; a task is
found by the session resolver. A stale marker (no session found) falls
through to a new launch, never to a picker; a resolver that gives no
answer refuses. Nothing recorded: the title is read
(`verb_check.py <n>`), and a title with no token, `[Operator]`, a
malformed bracket or an unreadable title **refuses the new session**,
naming the fix. Before it starts, it prints the line it resolved
(`2491: architect on anthropic`, or `… (reopen)`), then calls the
role's start internal (`_ds_task_start`, `_ds_chore_start`,
`_ds_architect_start`, each taking the number and the substrate), so
tier, worktree, initial prompt, session-id seed and admission class
follow the role. `issue resume` is the picker, secrets gate and
subscription guard included, and still reaches a session whose worktree
was pruned.

`[a]` is `anthropic` alone, a daily verb's web-research escape. **The title
guard** (`.claude/tools/verb_check.py`) is the title read: given a number, it
prints `<role> <substrate>` from the token (then `claude` for a `Claude:` title,
`est=<n>` for a task's filed estimate, and `servers=<a>,<b>` for a body
`**Servers**:` line) and refuses everything else (an unreadable body too), with
no elision and no fall-open — an unreachable Linear or a missing key refuses a
new session, since its boot skill could not read the issue anyway. The
dispatcher imports the same guard (`verb_check.resolve`) to class an `issue <n>`
before it admits it. Every Bedrock launch pins its sub-agents to tiers (see
"Model tiers" below); on the subscription a sub-agent naming no model inherits
the session's, and a named alias runs Claude Code's own table. The table names
verbs and tiers only, never a model class or id. **The tier table itself is in
"Model tiers" below.** `schedule` is a **base-repo** verb — it touches the
board, not a branch.

**There is no `housekeeping` verb.** Upkeep is `upkeep.py`, which the
`dev` pre-launch runs before the session starts; its approvals ride
the analyst's one ask, and `upkeep.py prune --apply` can also run by
hand.

## Substrate: which provider a session runs against

**The rule is capability, not attendance.** A session runs on Bedrock
unless it needs something Bedrock lacks — web search or deep research
(web fetch works there; see below). Who is watching says nothing about
which tools a session needs. An `architect` takes **its title token's
substrate**: `[Architect/Anthropic]` for that need, `[Architect/Bedrock]`
otherwise. Sub-agents are *not* a differentiator: Opus-spawning-Opus
sub-agents work on Bedrock, and a large fan-out on the subscription
spends the session window. `schedule` runs on Bedrock so a scheduler
session is priced (on the subscription it has no dollar figure);
`schedule anthropic` is its way back.

**What Bedrock actually lacks** (the harness's tool set follows the
provider, not the verb): **`WebSearch` is absent**; `WebFetch` works,
and no deep-research tool is listed. So the capability reason to leave
Bedrock is web **search**; a known URL fetches fine.

**The 5-hour subscription window has no verb opening it by default**: the
day's first anthropic-substrate session opens it — an `architect`, or any
verb's `anthropic` escape.

**What a Bedrock launch exports:** `CLAUDE_CODE_USE_BEDROCK=1`,
`AWS_REGION`, `ENABLE_PROMPT_CACHING_1H=1`, and
`AWS_BEARER_TOKEN_BEDROCK` resolved from 1Password at launch, or handed
over. Every
Bedrock launch also binds the sub-agent slots to tiers — the `haiku`
one only when the background tier is set — scoped to the one `claude`
command (see "Model tiers").
An anthropic launch exports none of them —
**the absence of `CLAUDE_CODE_USE_BEDROCK` IS the subscription pin**, which is
why an anthropic launch *clears* those variables rather than merely
warning about them (see below). **Neither exports the model**: every
verb hands its tier's model to `claude` as an `ANTHROPIC_MODEL`
assignment scoped to that one command, the same on both substrates, so
no pin outlives the session into the tab.

**Two classes, and conflating them gets it wrong in both directions.**
The five Claude variables are *owned* — nothing else sets them, so they
are cleared outright. `AWS_REGION` and `AWS_BEARER_TOKEN_BEDROCK` are
*shared* with the operator's own environment: an `AWS_REGION` from the
shell profile, or a bearer token exported by hand (which the `${VAR:-…}`
form exists to honor, so running with no 1Password coordinates at all is
supported). Clearing those outright destroys values the launcher never
owned, and destroying the token in particular makes the *next* `task` in
that tab fail against config the operator chose not to set.

So a subscription verb **undoes a launch** rather than clearing: the launcher
records what each shared variable held beforehand and what it installed,
and restores the former only where the current value is still the
latter. That is what makes three otherwise-broken cases come out right —
a subscription verb in a tab that never launched (leave them alone), a second
`task` in one tab (the first launch's record wins), and a value the
operator swapped by hand afterwards (recognized as theirs, kept).

## Model tiers: the role → model table

**Models are named by the capability a role needs, never by model
family and never by substrate**, because the models get renamed out
from under us. A family name (`opus`, `haiku`) drifts the first time a
role changes family, and Claude Code owns those as its own alias slots.
A substrate name ("seat") breaks the first time the top model leaves the
subscription. "Frontier" was rejected too: the executor's model can be
newer than the advisor model. **Advisor / executor** follows the
pairing Claude's own docs use for the advisor tool — the advisor
decides, the executor carries the work out — so the nouns describe the
roles and outlive any model. **Helper** is the third role: minor
non-repo jobs that merit neither, on a cheaper (Sonnet-class) model.

| Tier         | Verbs                                                                   | Default substrate                                  | Unset                |
| ------------ | ----------------------------------------------------------------------- | -------------------------------------------------- | -------------------- |
| `ADVISOR`    | `schedule` `curate`, `issue <n>` architect                              | `schedule` `curate` bedrock; architect token's     | refuses to launch    |
| `EXECUTOR`   | `issue <n>` task, `analyze`, other sub-agents, the Bedrock `opus` alias | task token's; `analyze`, sub-agents, alias bedrock | refuses to launch    |
| `HELPER`     | `issue <n>` chore, the Bedrock `sonnet` alias                           | chore token's; the alias bedrock                   | refuses to launch    |
| `BACKGROUND` | Claude Code's small slot                                                | follows the session                                | warns (Bedrock only) |

**The model id lives ONLY in the dev config, never in the repo.**
Models ship every couple of months and the tiers exist to hot-swap
them, so the repo version-controls the key names and this schema
and pins no model at all — not in the launcher, not in a fallback, not
in this doc. A new model is one edit to the base checkout's untracked
`.claude/config/dev.toml` (`session-secrets.md` → "The resolver and its
config"), read by the next launch:

```toml
[models]
advisor = "<model-id>[1m]"
executor = "<model-id>[1m]"
helper = "<model-id>[1m]"
background = "<model-id>"
```

An unset advisor, executor or helper model refuses to launch and names the
key, rather than quietly running a committed id that has gone a
generation stale — the slip that motivated the tiers. Three details
are decisions rather than omissions:

- **One id serves both substrates.** Claude Code maps a first-party id
  (`claude-<family>-<version>`) to the `us.anthropic.` cross-region
  profile when it runs on Bedrock (measured from its request log), so
  an override flips the provider without a second spelling. A
  Bedrock-form id still works on Bedrock; it is just not portable.

- **No tier has a substrate setting.** A launch takes its issue
  token's, or a daily verb's word. The background tier is Claude Code's
  small/fast slot, which its docs illustrate only with session title
  generation — a failure there degrades a nicety, never task output —
  and it goes to whichever provider the session is on. It is pinned on
  Bedrock launches only; on the subscription Claude Code's own default
  is right, and per the same docs a Bedrock session with
  `ANTHROPIC_MODEL` set routes background tasks to that model when the
  slot is unpinned, so an unset value only prints a note. A first-party
  id here maps to its `us.anthropic.` profile as the primary's does
  (measured), so it is portable and `models check` maps it alike; a
  Bedrock-form id must be the exact profile id.

- **Every sub-agent lane is bound to a tier** on every Bedrock launch
  (a task, chore, architect or `schedule` launch alike), scoped to
  the one `claude` command as `ANTHROPIC_MODEL` is:

  | Agent `model:` | Slot                             | Tier       |
  | -------------- | -------------------------------- | ---------- |
  | (none)         | `CLAUDE_CODE_SUBAGENT_MODEL`     | executor\* |
  | `opus`         | `ANTHROPIC_DEFAULT_OPUS_MODEL`   | executor   |
  | `sonnet`       | `ANTHROPIC_DEFAULT_SONNET_MODEL` | helper     |
  | `haiku`        | `ANTHROPIC_DEFAULT_HAIKU_MODEL`  | background |

  \* A task launch's sub-agents inherit the session's own tier.

  The slot words are Claude Code's, not ours: its Agent tool accepts
  `opus`, `sonnet`, `haiku` or a raw model id, with no `helper` or
  `executor` slot, so a skill wanting a helper lane must spell it
  `sonnet`, and the binding is what makes that word mean the helper
  tier. **Skill prose names the tier with the slot word in
  parentheses** — "the helper tier, spelled `sonnet` in the Agent
  call" — never the family alone. A per-call model and agent
  frontmatter still beat the no-model default (Claude Code's sub-agent
  docs); the `[1m]` suffix is kept, so sub-agents get the 1M window.
  An unset executor or helper refuses a Bedrock launch, since an
  unbound slot would silently run Claude Code's own table. On the
  subscription nothing is bound: a sub-agent naming no model runs the
  session's own tier. If Claude Code ever accepts custom alias names,
  the slot words retire for the tier names.

- **The auto-mode classifier has no tier.** Claude Code chooses its
  model itself and exposes no setting for it.

A Bedrock model without a `[1m]` window suffix **warns and is
still honored**, because Bedrock defaults an unsuffixed id to the 200k
window and reports nothing. The region is `bedrock.region`, pinned like the
tiers, default `us-west-2`, the agent stack's, where the key works.

**Fail-fast is deterministic, pre-session, and free.** Measured, the
CLI does *not* reject an unknown id at startup — the session starts,
and its first request fails with a `400` naming the model identifier
as invalid. So every managed verb resolves its tier first and
**refuses to launch** when the config does not resolve: an unset model, a model
containing whitespace, or a substrate other than `anthropic` /
`bedrock`. That check is offline. Whether an id names a **real** model
is a network question and is deliberately *not* asked per launch — a
minimal live turn measured about eight cents on Fable, every reopen.
`models check` asks it for free instead, through Bedrock's
`get-inference-profile` control-plane read under the admin login (the
bearer token stripped, or the call silently runs as the agent user and
reads as AccessDenied). Its bound: `ACTIVE` does not prove the account
may *invoke* the model — an un-submitted use-case form still reads
`ACTIVE`. An alias (`fable`) is Claude Code's to resolve and is
reported, not checked.

**Every managed verb pins; a bare `claude` is unmanaged by design** —
the operator checks the model there. So no skill guards its own model.

**The substrate override** is the two substrate names and nothing else, as an
optional literal word on a daily verb: `schedule anthropic`, `curate anthropic`,
`analyze anthropic`. `schedule` reads no substrate variable: Bedrock is its
default, `schedule anthropic` the subscription override, and `schedule bedrock`
a no-op spelling. A bare `schedule` reopen lands on the substrate the day's
current session recorded; a word that disagrees warns and is ignored, and a
session with no record reads as anthropic. **Retention:** a Fable-class model on
Bedrock falls under the account's standing AWS human-review opt-in, which is a
condition of Fable access and cannot be narrowed per model (see
`infra/aws/README.md`); a model whose allowed modes include `none` is not
retained under it. The operator accepts that as standing for `schedule`. An
executor onto anthropic is rare and exists for one capability reason — web
search is unavailable on Bedrock (see "What Bedrock actually lacks") — so reach
for it when a task needs live web research, not by habit. An
`[Architect/Anthropic]` token is the same escape for a plan session.

**The Bedrock identity is model-agnostic.** `dropset-bedrock-agent` is
the shared IAM user, invoke policy and API key every role's Bedrock
sessions use, with no model-specific piece. It keeps its name: a rename
would be a stack-replacing migration for no functional gain.

**Substrate stickiness.** A launch records its choice in an untracked
marker under `.claude/session-substrate/`, keyed by worktree tag; the
resume verbs read it and re-export accordingly, **and re-pin the tier's
model**. This exists because the slip is **silent in both directions**
— a Bedrock session resumed onto the subscription quietly eats its 5-hour
window, and a subscription session resumed onto Bedrock quietly spends credits
on attended work. Neither errors. **An absent marker reads as
`anthropic`**, the conservative default, which is also correct for
every session predating markers (the retired `seat` value reads the
same). Every role's start writes a marker, and
a marker's **presence** is the tier record unless a `<key>.tier` file
sits beside it (`advisor` from an architect, `helper` from a chore):
present with no `.tier` reopens the executor tier, which is how
`issue <n>` reads a recorded task. The architect and chore starts write
that `.tier` file, and a task launch removes it; the tier is a separate
file because `session_metrics.py` reads the marker as one bare word. A
task records its own model tier in `<key>.task-tier` instead (`helper`
in `.tier` would reopen it as a chore), and a reopen keeps it; its
second line, `subagent-tier=`, records the sub-agent tier for the
digest (a reopen derives it from line one).
The bare `issue resume` picker cannot know
which session will be chosen, so it resumes unpinned.

A new `issue <n>` launch also writes `<key>.token` (`Task/Bedrock`),
which a reopen never rewrites and a later new launch does:
`fleet_cost.py local --by verb` keys a session on it before the
bootstrap prompt and prints build, design, board, chore and other
subtotals (its docstring has the rules). Beside it, the same launch
writes `<key>.claude` (`yes` or `no`, from the guard's `claude` word),
which splits the build, design and chore subtotals into a `Claude`
share; `fleet_cost.py backfill-claude` writes it once for token files
from before the flag. `<key>.estimate` holds the guard's `est=<n>` (a
task's changed lines, cleared when none), which the digest stores beside
the actual; it is not the per-session exit estimate below.

**A per-session record sits beside the tag marker.** Every new session
of every verb — `_ds_session` (`schedule`, `curate`, an architect,
a chore) and a task's own launch, which passes a fresh
`--session-id` — writes `sessions/<session-id>` holding `bedrock` or
`anthropic`, decided by whether `CLAUDE_CODE_USE_BEDROCK` is set. It
is written on create and never on a resume; a create overwrites, since
it is reached only while no transcript exists, so an earlier record
belongs to an attempt that never started a session. `schedule`'s reopen
reads it, and so do `session_metrics.py` and `fleet_cost.py`, ahead of
the tag marker — the only record a base-repo session has, and the only
one a relaunch on the other substrate cannot overwrite. A task reopen
does not read it.

**Two guards, pointing opposite ways.** A Bedrock launch **hard-gates** on the
environment being present — no bearer token means no launch, because the
alternative is an opaque provider error several turns in, long after work has
started. A subscription verb **warns and clears**: these helpers export into the
*calling* shell (they must — a child process could not set what `claude`
inherits), so a tab that ran a Bedrock `issue <n>` is still a Bedrock tab
afterwards, and the next `schedule` in it would silently run on credits. Warning
alone is not sufficient, since it announces a slip it then permits; the warning
is kept beside the correction because a silent fix would hide that the tab was
in an unexpected state.

The gate does **not** call the provider. A live probe would cost a round
trip on every launch to answer what the session's own first turn answers
for free, so the "provider answering" half is served by making that first
failure legible. A handed token is the secrets gate's to probe, a
`chore` or `analyze` launch probes the model itself, and `models check`
diagnoses by hand.

All of it is covered by `.claude/scripts/test_ds_substrate.py`, which
drives the real zsh functions.

**Before editing a verb, map its states once.** A change to one verb's
launch is half the change: list every verb that writes a marker keyed
the same way, by tag (the task, architect and chore starts), and
every path that re-enters its sessions without running the launch —
an `issue <n>` reopen, `issue resume`, `fleet`, and
`session_dispatch.py`'s grammar. Each
needs the new export or pin too. Search for the verb's tests in
`.claude/scripts/test_ds_substrate.py`, which sits outside the
`.claude/tools/tests` tree a scoped search reaches, and run the full
`make tools-tests` before review. The marker sharers and the re-entry
paths are the two gaps a skipped map leaves.

## MCP server sets

Every launch loads only the MCP servers its session needs. A session's
**MCP server set** is the union of three inputs and nothing else: its
role's default, the `**Servers**:` line of its issue body, and its
per-session record. Every role's default is **empty**: the board tools reach
Linear with the API key, so no role loads `linear`, and no role has a dev
config knob.

`_ds_claude`, where every launch ends, asks `.claude/tools/mcp_server_set.py` to
write the set file — the named user-scope entries from the client's user config,
in the `mcpServers` shape, at `.claude/session-substrate/mcp/<key>.json` (the
session's marker key, `/` and other unsafe characters turned to `-`), mode 600 —
then runs its `check` as the start check, refusing a file that differs from the
resolved set, and passes `--strict-mcp-config --mcp-config <file>`. The
`issue resume` picker, which skips `_ds_claude`, passes the task set. A launch
naming no role refuses rather than loading every MCP server. The tool refuses a
name no configured MCP server carries (listing those that are) and an entry
holding a literal secret in a header, argument, environment value, URL query or
URL userinfo (a `${NAME:-default}` fallback counts as literal): the fix is a
`${NAME}` reference, which the client expands from the launch environment, so no
secret reaches the set file. The hosted (claude.ai) connectors are off for every
session (the strict pair drops them) and cannot be named for one.

The set is fixed for the client's life: changing it is a quit and a
reopen, which resumes the session under the new set with its history
intact. Never use the in-session `/mcp` toggle — it is written per
project path and outlives the session.

**The record** is `<key>.servers` beside the substrate marker (a name per
line; a daily role's key is `sessions/<id>`, a legacy marker's its
`eng-<n>` key), which every launch and reopen reads and
`mcp_server_set.py record` writes. Three ways in, one record:

- **The body line**, `**Servers**: <name>, <name>` (names have no dot, which
  Linear would turn into a link), read once at a first launch by `verb_check.py`
  (a last `servers=<a>,<b>` word beside the title token) and copied in.
- **Trailing words** after any launch verb, repeatable: `issue 1234 +aws-docs`,
  `schedule bedrock +linear`. `+<name>` adds to the record and launches or
  reopens with it; `-<name>` removes one (never a role default's); a later bare
  `issue <n>` keeps the record. An unknown name refuses, listing the configured
  ones; `issue resume` takes none.
- **Dispatch**: `session_dispatch.py` types the same trailing words, and
  `validate()` mirrors the shell (the `tests/issue_grammar.py` table pins
  both), so the scheduler can start an issue with a server on.

A new launch starts its record from the body line and the typed words; a
cycle relaunch of a daily role carries the last cycle's record forward. The
purge removes the record and the set file with the number's other markers.

No role default names `aws-docs` or `aws-mcp`: AWS work carries the body
line (`linear-filing.md` → "The Servers field").

**THE STOP RULE.** A session that lacks an MCP server it needs stops, names
the server and prints the exact reopen line (`issue <n> +<name>`). It never
works around it: no web fetch of the same pages, no hand-built API call, no
settings edit. A sub-agent has its session's set and the same rule
(`sub-agent-brief.md` → "Prepend this standing brief").

## The auto-compact window

The client's auto-compact window is the dev config's
`session.autocompact_window` (default 1,000,000), one value for every
role. `_ds_claude` and the `issue resume` picker set the client's
`CLAUDE_CODE_AUTO_COMPACT_WINDOW` on that one command's environment
(`local -x`), never exported into the shell, so the shell still exports no
config value. The intent: with million-token models and the cycle check, a
daily session should almost never reach auto-compaction, and an
auto-compaction stays a defect.

Measured first-hand (12-14, client probe with debug output): a window of
5,000,000 reported `effectiveWindow=980000`, so a value above the model's
context is clamped to it less a reserve, never honored. The default
therefore means "the model's whole window" on a million-token model.

The window must stay above the highest cycle threshold, so a cycle is always
due before a compaction: the daily roles' thresholds are the dev config's
`cycle.scheduler_prefix_tokens` and `cycle.curator_prefix_tokens` (default
250,000 each, `daily_cycle.py`), each snooze moving the due point up by a
fifth of its threshold, and 980,000 clears the default by fourteen snoozes
(on a million-token model; a smaller model clamps the window lower).
Raise either key past the window less its snoozes and a compaction comes
first; this relation is the check when they move.

Settled policy: one window for every role, at the default (whatever the
model allows); no per-role window, no config check tying it to the cycle
thresholds, and only the board sessions cycle.

`dev_config.py compare` fails while the shell profile still sets the
variable: delete that line (the attended profile chore).

## The exit estimate

**Every launch prints its session's cost estimate when `claude`
returns**, whether by `/exit`, Ctrl+C or Ctrl+D. That covers
`_ds_session` (`schedule`, `curate`, an architect, a chore),
a task's own
launch and every task reopen. The epilogue, `_ds_exit_estimate`,
runs `session_metrics.py --brief --session-id <sid>` and prints the
session metrics block, the same one the closing message carried, now
with the final figures, closing turns included; on the terminal its
top line is bold, not a markdown header. Priced at Bedrock
rates on either substrate, unlabelled. A resumed session prints its
cumulative figure, since the transcript is the whole session.

The verbs that compute their id pass it, and so does a task reopen
that resumed by id. One that reached its session by `--continue`, or
through the tag picker, resolves the id after exit with
`resolve_session.py --tag <n> --last-session --since <launch>`. That
returns the newest transcript under the worktree's slugs written since
the launch, so it still answers once the session has removed its own
worktree. A `--continue` that finds nothing there falls back to the id
it resolved at launch. `--continue` keeps the id it resumes, so that id
still names the session when the worktree's slug directory is gone too.
The tag picker launches from the base checkout, so its session is
usually filed under the base's slug. That resolves to none and prints
the one warning line. The bare `issue resume` picker prints nothing.

**The sidecar.** The same call writes `sessions/<sid>.estimate` beside
the per-session substrate record. It holds JSON with `session_id`,
`substrate`, `cost_usd` (the rated models' total across main and
sub-agents, null when no billable model has a rate), `turns` and
`written_at`. The
daily digest compares its own figure against it, and
`prune_conversations.py` deletes a session's sidecars (this one, its
`.load` and `.class`) along with its transcript; a kept session's `.load`
and `.class` also go once it was quiet for 14 days.

**Best-effort.** A failure prints one warning line, naming the exit
code and the last line of stderr, and returns zero; a usage error adds
that the shell predates the tool. The launcher still returns `claude`'s
own status. A sidecar that cannot
be written is not a failure: the figure is already printed, and the
digest reads a missing sidecar as none recorded.

**Not a `SessionEnd` hook.** A hook's stdout goes to the debug log and
is never shown, its default budget is 1.5 seconds, and whether it fires
on a killed process is undocumented. The one case the epilogue misses,
a terminal closed outright, is covered by the next digest.
