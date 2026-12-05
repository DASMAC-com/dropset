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

**This replaces hand-copying.** These functions previously existed only
as reference implementations in this doc, which the operator copied into
an untracked `~/.zshrc` — the same failure class as a guard hook with no
wiring: documented, executable nowhere, and drifting with nobody able to
see the drift. It was not hypothetical; the `paps` block published here
never worked (`session-verbs.md` → "Why `schedule` computes a session id").
Committing the functions makes this doc describe something that actually
runs.

**And the drift ran the other way too — check parity when committing a
personal helper.** (This paragraph and the one above name the verbs by
their **pre-rename** spellings — `aps`, `naps`, `paps` — because that is
what they were called when this happened. The table below maps them to
the verbs that exist now.) The committed family was written from this
doc rather than from the profile, and the profile had moved on: the
operator's own `aps` passed `acceptEdits`, a display name, and
`/init-pr`, its `naps` passed a permission mode, and its base-`cd` did a
`git pull` — none of which the committed copies did. The gap went
unnoticed for a while because every helper still *worked*; it was only
the launch *shape* that differed, and the `acceptEdits` one meant
sessions started via the committed `aps` prompted on every edit. Worse,
the migration that
revealed this found the profile had **never sourced** the committed
script at all — it still carried full personal copies of every helper,
so nothing committed here had ever run.

The lesson generalizes past this one file: when moving an operative
personal script under version control, diff the **behavior**, not just
the shape, and decide each difference deliberately rather than
inheriting it.

**And check that a deliberate decision was the operator's to make.**
The `cdds` pull is the cautionary case: the migration decided *against*
adopting it, recorded the reasoning here, and was later reversed by
operator direction — the pull is now in `_ds_pull` and every verb
inherits it. The reasoning was sound in isolation (a navigation command
making a network call is a real cost) and still wrong, because it traded
away a property the operator was relying on: entering the repo means
having current code. A behavior the operator's own copy had is evidence
of intent, not merely a difference to adjudicate — so the burden runs
the other way, and dropping one wants an explicit ask rather than a
recorded rationale.

**What cannot ride this file:** the guard hooks' `settings.json` wiring.
That is JSON read by the harness, not shell read by zsh, so sourcing
this changes nothing about it — `make hook-wiring` remains the answer
there.

## The verb table

Every verb says the job. This replaced an
`aps`/`raps`/`naps`/`rnaps`/`paps`/`haps`/`caps`/`faps` family in a
clean cut with **no aliases** — the family is small and every launcher
is the operator's own muscle memory, so a half-migration leaving both
names alive was the outcome to avoid.

| Verb                   | Job                                             | Substrate             | Tier      | Sub-agents          | Issue token               |
| ---------------------- | ----------------------------------------------- | --------------------- | --------- | ------------------- | ------------------------- |
| `issue <n>`, task      | worktree session on Linear task n               | the token's, recorded | executor  | the session's       | `[Task/<Substrate>]`      |
| `issue <n>`, chore     | minor non-repo job, base checkout, no PR        | the token's, recorded | helper    | executor if Bedrock | `[Chore/<Substrate>]`     |
| `issue <n>`, architect | design, survey or audit; read-only, temp        | the token's, recorded | advisor   | executor if Bedrock | `[Architect/<Substrate>]` |
| `issue resume`         | the resume picker                               | as picked             | —         | —                   | —                         |
| `schedule [a]`         | fresh day: pass + role tabs; else the scheduler | Bedrock, or `[a]`     | advisor   | executor if Bedrock | — (no issue)              |
| `curate [a]`           | the curator: Backlog→Todo review, no PR         | Bedrock, or `[a]`     | advisor   | executor if Bedrock | — (no issue)              |
| `analyze [a]`          | the morning analyst, base checkout, no PR       | Bedrock, or `[a]`     | executor  | the session's       | — (no issue)              |
| `fleet [go]`           | batch resume                                    | per-window            | re-pinned | per-window          | —                         |
| `models [check]`       | print the tier table; `check` it for free       | —                     | —         | —                   | —                         |
| `cdds [n]`             | not a session verb — navigation                 | —                     | —         | —                   | —                         |

**`issue <n>` is the one issue verb.** It types no role and no
substrate word: the title's issue token names both
(`linear-automation.md` → "The issue token"), and **every launchable
title carries one**, a task's included. `task`, `chore` and
`architect` were removed as typed verbs outright — no alias, no
deprecation line, no refusal stub — and a reload of the helpers in an
open shell drops them there too. Idempotent — a launch already recorded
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
follow the role. There is no substrate word, `resume <n>` or `fresh`:
a session keeps its substrate for life, and the credit-pinch override
is an edit to the token before the first launch. `issue resume` is the
picker, secrets gate and subscription guard included, and still
reaches a session whose worktree was pruned.

`[a]` is `anthropic` alone, a daily verb's web-research escape.
**The title guard** (`.claude/tools/verb_check.py`) is the title read:
given a number, it prints `<role> <substrate>` from the token and
refuses everything else, with no elision and no fall-open — an
unreachable Linear or a missing key refuses a new session, since its
boot skill could not read the issue anyway. The dispatcher imports the
same guard (`verb_check.resolve`) to class an `issue <n>` before it
admits it. Every Bedrock launch pins its sub-agents to tiers (see
"Model tiers" below); on the subscription a sub-agent naming no model
inherits the session's, and a named alias runs Claude Code's own
table. A launch into an existing session or worktree keeps the
substrate its marker records — a switch means a fresh worktree. The
table names verbs and tiers only, never a model class or id. **The tier
table itself is in "Model tiers" below.**

**`explore` is retired into `architect`**, the one read-only advisor
verb: the issue body sets its shape (design, survey or audit; the
`architect` skill → "Work shapes"), and the token's substrate covers
the web-research need. `schedule` remains a **base-repo** verb — it
touches the board, not a branch.

**`housekeeping` is retired — deleted, not aliased.** Its upkeep is
`upkeep.py`, which the `schedule` pre-launch runs before the session starts,
and its approvals ride the analyst's one ask. An alias would keep a
name whose meaning changed from a session with a closing gate to a
script. The 30-minute `/loop` cadence went with it and has no
replacement; the daily pass and `upkeep.py prune --apply` by hand
cover upkeep, and audits are hand-filed board work.

## Substrate: which provider a session runs against

**The rule is capability, not attendance.** A session runs on Bedrock
unless it needs something Bedrock lacks — web search or deep research
(web fetch works there; see below). An `architect` takes **its title
token's substrate**: `[Architect/Anthropic]` for that need,
`[Architect/Bedrock]` otherwise.
Sub-agents are *not* a differentiator:
Opus-spawning-Opus sub-agents are verified working on Bedrock.
Survey and audit work left the subscription once an audit's sub-agent
fan-out (ten at 1.0M–2.3M input each) spent the session window and
most of the weekly one. `schedule`
left it so a scheduler session is priced: on the subscription it has no dollar
figure. `schedule anthropic` is its way back.

**What Bedrock actually lacks**, measured 2026-10-23 from a Bedrock
`task` session's tool listing (the harness's tool set follows the
provider, not the verb): **`WebSearch` is absent**; `WebFetch` is
listed and answered a live fetch, and no deep-research tool is
listed. So the capability reason to leave
Bedrock is web **search**; a known URL fetches fine.

An earlier framing split on **attendance** (unattended work goes to
Bedrock) and was superseded. Who is watching says nothing about which
tools a session needs, and the verbs that actually broke on Bedrock
broke on capability.

**The 5-hour subscription window has no verb opening it by default.** It was the
retired `housekeeping` verb's one non-capability reason to stay on the
subscription, then `schedule`'s; with `schedule` on Bedrock, the day's first
anthropic-substrate session opens it — an `architect`, or any verb's `anthropic`
escape.

**What a Bedrock launch exports:** `CLAUDE_CODE_USE_BEDROCK=1`,
`AWS_REGION`, `ENABLE_PROMPT_CACHING_1H=1`, and
`AWS_BEARER_TOKEN_BEDROCK` resolved from 1Password at launch. Every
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

| Tier         | Verbs                                                                     | Default substrate                                  | Unset                |
| ------------ | ------------------------------------------------------------------------- | -------------------------------------------------- | -------------------- |
| `ADVISOR`    | `schedule` `curate`, `issue <n>` architect                                | `schedule` `curate` bedrock; architect token's     | refuses to launch    |
| `EXECUTOR`   | `issue <n>` task, `analyze`, Bedrock sub-agents, the Bedrock `opus` alias | task token's; `analyze`, sub-agents, alias bedrock | refuses to launch    |
| `HELPER`     | `issue <n>` chore, the Bedrock `sonnet` alias                             | chore token's; the alias bedrock                   | refuses to launch    |
| `BACKGROUND` | Claude Code's small slot                                                  | follows the session                                | warns (Bedrock only) |

**The model id lives ONLY in the runtime config, never in the repo.**
Models ship every couple of months and the tiers exist to hot-swap
them, so the repo version-controls the variable names and this schema
and pins no model at all — not in the launcher, not in a fallback, not
in this doc. A new model is one edit to the runtime config:

```sh
DS_MODEL_ADVISOR='<model-id>[1m]'
DS_MODEL_ADVISOR_SUBSTRATE=anthropic   # optional; the default; architect only
DS_MODEL_EXECUTOR='<model-id>[1m]'
DS_MODEL_EXECUTOR_SUBSTRATE=bedrock       # optional; the default
DS_MODEL_HELPER='<model-id>[1m]'
DS_MODEL_HELPER_SUBSTRATE=bedrock         # optional; the default
DS_MODEL_BACKGROUND='<model-id>'
```

An unset advisor, executor or helper model refuses to launch and names the
variable, rather than quietly running a committed id that has gone a
generation stale — the slip that motivated the tiers. Three details
are decisions rather than omissions:

- **One id serves both substrates.** Claude Code maps a first-party id
  (`claude-<family>-<version>`) to the `us.anthropic.` cross-region
  profile when it runs on Bedrock (measured from its request log), so
  an override flips the provider without a second spelling. A
  Bedrock-form id still works on Bedrock; it is just not portable.

- **The background tier has no substrate variable.** It is Claude
  Code's small/fast slot, which its docs illustrate only with session
  title generation — a failure there degrades a nicety, never task
  output — and it goes to whichever provider the session is on. It is
  pinned on Bedrock launches only; on the subscription Claude Code's own
  default is right, and per the same docs a Bedrock session with
  `ANTHROPIC_MODEL` set routes background tasks to that model when the
  slot is unpinned, so an unset value only prints a note. Claude Code
  maps a first-party id in this slot to its `us.anthropic.` profile, as
  it does the primary model's (measured from its request log), so a
  first-party id is
  portable and `models check` maps it the same way; a Bedrock-form id
  must be the exact profile id.

- **Every sub-agent lane is bound to a tier** on every Bedrock launch
  (a task, chore, architect or `schedule` launch alike), scoped to
  the one `claude` command as `ANTHROPIC_MODEL` is:

  | Agent `model:` | Slot                             | Tier       |
  | -------------- | -------------------------------- | ---------- |
  | (none)         | `CLAUDE_CODE_SUBAGENT_MODEL`     | executor   |
  | `opus`         | `ANTHROPIC_DEFAULT_OPUS_MODEL`   | executor   |
  | `sonnet`       | `ANTHROPIC_DEFAULT_SONNET_MODEL` | helper     |
  | `haiku`        | `ANTHROPIC_DEFAULT_HAIKU_MODEL`  | background |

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
window and reports nothing. The retired `DS_BEDROCK_MODEL` and
`DS_BEDROCK_FAST_MODEL` are named on launch if still set.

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
the operator checks the model there. That is what retires the
in-skill model guards that used to spend a turn asking which model was
running.

**The substrate override** is the two substrate names and nothing else, as an
optional literal word on a daily verb: `schedule anthropic`, `curate anthropic`,
`analyze anthropic`. An issue-keyed session takes no word: its issue token
names the substrate. `schedule` reads no substrate variable: Bedrock is its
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
`[Architect/Anthropic]` token is the same escape for an architect session.

**The Bedrock identity is model-agnostic.** `dropset-bedrock-agent` is
the shared IAM user, invoke policy and API key every role's Bedrock
sessions use; its only model-specific piece was a published default
model id nothing read, now retired. It keeps its name: a rename would be
a stack-replacing migration for no functional gain.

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
file because `session_metrics.py` reads the marker as one bare word.
The bare `issue resume` picker cannot know
which session will be chosen, so it resumes unpinned.

A new `issue <n>` launch also writes `<key>.token` (`Task/Bedrock`),
which a reopen never rewrites and a later new launch does:
`fleet_cost.py local --by verb` keys a session on it before the
bootstrap prompt and prints build, design, board, chore and other
subtotals (its docstring has the rules).

**A per-session record sits beside the tag marker.** Every new session
of every verb — `_ds_session` (`schedule`, `curate`, an architect,
a chore) and a task's own launch, which now passes a fresh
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
alone was the ratified behavior and is not sufficient on its own, since it
announces a slip it then permits; the warning is kept beside the correction
because a silent fix would hide that the tab was in an unexpected state.

The gate does **not** call the provider. A live probe would cost a round
trip on every launch to answer what the session's own first turn answers
for free, so the "provider answering" half is served by making that first
failure legible. `DS_BEDROCK_PROBE=1` buys the pre-flight when
diagnosing a launch.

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
`make tools-tests` before review. Skipping the map once cost three
review fix cycles, all four lenses finding the same two gaps: the
marker sharers and the re-entry paths.

## The exit estimate

**Every launch prints its session's cost estimate when `claude`
returns**, whether by `/exit`, Ctrl+C or Ctrl+D. That covers
`_ds_session` (`schedule`, `curate`, an architect, a chore),
a task's own
launch and every task reopen. The epilogue, `_ds_exit_estimate`,
runs `session_metrics.py --brief --session-id <sid>` and prints the
one-paragraph figure, priced at Bedrock rates on either substrate (a
subscription session's says not billed). A resumed session prints its
cumulative figure, since the transcript is the whole session.

The verbs that compute their id pass it, and so does a task reopen
that resumed by id. One that reached its session by `--continue`
resolves the id through `resolve_session.py` by tag after exit, when
the newest transcript is the one just used. The tag picker, used when
the worktree is gone, gets no id from that and prints the one warning
line. The bare `issue resume` picker prints nothing. In both cases
nothing names the session that was picked.

**The sidecar.** The same call writes `sessions/<sid>.estimate` beside
the per-session substrate record. It holds JSON with `session_id`,
`substrate`, `cost_usd` (the total across main and sub-agents, null
when an unpriced model withholds it), `turns` and `written_at`. The
daily digest compares its own figure against it, and
`prune_conversations.py` deletes a session's sidecar along with its
transcript.

**Best-effort.** A failure prints one warning line and returns zero.
The launcher still returns `claude`'s own status. A sidecar that cannot
be written is not a failure: the figure is already printed, and the
digest reads a missing sidecar as none recorded.

**Not a `SessionEnd` hook.** A hook's stdout goes to the debug log and
is never shown, its default budget is 1.5 seconds, and whether it fires
on a killed process is undocumented. The one case the epilogue misses,
a terminal closed outright, is covered by the next morning's digest.
