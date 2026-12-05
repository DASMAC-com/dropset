# Architect sessions and the launch gates

## Architect sessions: temporary worktree, no PR

**Every architect session (`issue <n>` on an `[Architect/…]` title) — surveys
and audits included — runs in its own worktree, but that worktree is TEMPORARY
WORKING STATE and the session is READ-ONLY toward the repo: no commits, no PR.**
Durable state is captured in **Linear**; a spec file is **optional** but the
operator's ratification is not — nothing is filed before the operator's yes to
the filing ask; the tasks are then filed **Backlog** plus the
**`Session pending`** milestone and reviewed in the tab through `ratify-staged`,
one checkbox per task, until every one is ticked and uncommented and the whole
set moves to **Todo** in one batch on that answer — never on the session's own
judgment — and anything repo-bound lands later via a **follow-up worker task**.
This is the canonical statement of the mechanism; the `architect` and `schedule`
skills state their own duties and point here rather than redescribing it, and so
does `audit-scope`, which every audit runs through.

Operator ruling, **2026-09-14**, superseding the 09-11 shape
recorded on ENG-1367.

**What names the worktree — the bare issue number.** Every
issue-keyed session, its tab and its worktree directory are named
by the number alone (operator rulings 2026-09-16 and 2026-10-05:
the prefix is dead screen estate, and the number is what the
operator looks up in Linear). `issue` takes the governing
issue as its **only** argument — there is no topic form, so a
design thread with no issue files or names one first.

**One scheme for every session kind** (operator ruling,
2026-10-20): every session is linked to a Linear issue, so its
worktree, branch and purge read the same whatever the verb. This
table is the canonical statement; the `architect` section points
here.

| Launch                  | Worktree    | Branch     | Tier     | Pruned when, and how                                   |
| ----------------------- | ----------- | ---------- | -------- | ------------------------------------------------------ |
| `issue 1196`, task      | `1196`      | `eng-1196` | executor | issue Done/canceled, no open PR; clean and pushed only |
| `issue 1572`, architect | `1572`      | `eng-1572` | advisor  | issue Done/canceled; spec file discarded               |
| `issue 1843`, chore     | none (base) | none       | helper   | nothing to prune                                       |

**A worktree is named for its issue, never a word** (operator
ruling, 2026-10-30): `issue` refuses a worded tag at launch, as
every role's start internal does, and the dispatcher's grammar refuses
one too. A retired free-form launch once made an `exp-<name>` worktree;
nothing needed it, and a worded worktree only
came into existence inside the CLI, after `_ds_claude_pooled` had
keyed the cargo pool, so its session built on the base checkout's
slots.

The session name is the worktree column (`1843` for a chore).
The named exceptions: the daily roles `schedule-<day>` (`schedule`),
`curate-<day>` and `analyze-<day>` keep their day-keyed names (they
have no issue).
**Git branches keep the `eng-` prefix**, because
Linear's GitHub integration links branches and PRs on that form;
`claude -w` cannot choose a branch name (it would say
`worktree-<n>`), so `_ds_worktree_ensure` pre-creates the worktree
on `eng-<n>` (from `origin/main`, untracked) and `-w` reuses it.
Should that fail, the CLI's `worktree-<n>` arrives, `init-pr`
renames it for a task, and the pruner resolves it either way. A
chore runs in the base checkout and must never create a worktree,
`EnterWorktree` included. Two
mirrored normalizers agree on the rule: `_ds_tag_of` in the shell
and `normalize_tag` in `resolve_session.py` both map `1196`,
`eng-1196`, `ceo-1196` and `exp-1196` to `1196`.

**Pre-rename worktrees are grandfathered, not moved.** A live
transcript stamps its cwd into the old path, so renaming an
`eng-<n>` / `ceo-<n>` / `exp-<n>` directory would orphan its
conversation. `cdds`, `issue` and `issue resume` (and so `fleet`) and
`resolve_session.py` look for the bare directory first and then
each old spelling, which is the compatibility seam; a substrate
marker written under `eng-<n>` is still read. Before this, `fleet`
typed `task resume 1572` for an In Review architect thread, the
resolver looked only for `eng-1572`, and the `ceo-1572` worktree
the thread lived in was never reached.

**Pruning is one rule for every session kind.** A worktree or
local branch survives iff it is tied to an **open PR**, or to an
issue whose **status type** is neither completed nor canceled;
everything else is cleanup-eligible (`upkeep.py`, daily, or its
`prune --apply` by hand). It decides
**by the issue, never by the prefix**: `eng-<n>` and every older
spelling (`worktree-<n>`, `worktree-eng-<n>`, `worktree-ceo-<n>`,
`worktree-exp-<n>`) resolve to issue `<n>`. So every issue-keyed worktree is
**protected while its issue is In Progress or In Review and
eligible once it is Done or canceled**. Upkeep passes the eligible
names to `prune_worktrees.py` as **`--closed`**: the issue's work
is settled, so uncommitted changes, unpushed commits and a missing
upstream no longer hold the name — they held a stray branch
forever — and the tree goes with one `--force`. **Only a live
session's lock holds it.** The CLI can leave its lock
(`claude session <n> (pid … start …)`) behind at exit — measured
on a headless run — so a Claude Code lock whose pid is no longer
running is **stale** and lifted; a reused pid, a bare `locked` or
a hand-written reason reads as live, which only skips the tree.
The report names each name's commits ahead of `origin/main` and
its tip: `git branch -D` drops the branch's reflog, so the tip is
the restore handle (`git branch <name> <tip>`) — use it promptly,
since `git gc`'s expiry counts from the object file's or pack's
age, not the deletion, so an old
stray's commits can go at the next gc. A dirty tree's uncommitted
files are discarded for good.

A name passed as **`--merged`** instead — `prune_worktrees.py`
called directly; upkeep's daily pass and its `prune --apply` both
pass `--closed` — keeps the per-**tier** gate, read from the launch's
substrate marker (`tier_of`), never from the branch name. An
**executor** worktree — or one with no marker — keeps the full
refusal: uncommitted changes, unpushed commits, or no upstream with
a commit beyond `origin/main` all hold it. An **advisor** worktree
(`architect`) is removed with one `--force`, discarding
its untracked spec file, which the read-only rule makes expendable
once the issue is Done. A live lock holds it (a stale one is
lifted as above), and so does a commit of its own beyond
`origin/main`, since a read-only session never makes one. The table's
tier column is each verb's own; the gate follows the marker
actually on disk, so a pre-marker worktree of the retired explore
verb, a number whose marker a task launch wrote first, a tree some
other launch made before the architect start reached it (it records no tier
on a tree it did not create), and a
pre-rename-named directory all get the executor gate under
`--merged`. A worded worktree left from before the refusal
(`ceo-<topic>`, `exp-<name>`) matches no issue: it is reported as
unresolvable, never removed. A
canceled issue whose PR is still open is always flagged, never
pruned.

**Two costs of sharing the number across roles, both worth
knowing before relying on the inheritance:**

- **`fleet` reaches such a session through `issue <n>`**, which
  re-pins the tier its marker records as well as the substrate: an
  `advisor` `.tier` reopens the architect session, a `helper` one
  the chore (which has no worktree to resolve), and none the task.
  A worktree with no marker is no recorded launch, so `issue <n>`
  reads its title and starts the token's role there. (This closed
  the first part of ENG-1402.)
- **An architect session writes its marker only on a worktree it creates** (or
  one whose `.tier` already says advisor) and leaves any other tree's marker
  untouched. Its substrate is its own: on a reopen the advisor substrate it
  recorded, else its title token's on a fresh session — never a task marker's.
  The marker keys on the **worktree tag alone**, which a task launch also writes
  — so an unconditional write by an anthropic architect start on 1196 would flip
  a `bedrock` marker and make the next `issue 1196` resume the *implementation*
  session on the subscription, silently. Writing one at all (its substrate,
  advisor `.tier`) is what lets a reopen keep its provider, the pruner lift the
  executor gate, and the fleet cost tool meter the session rather than leave it
  unattributed.

Both are the same root: `<n>` is not a single-owner namespace. It
names a worktree several session kinds can claim, with different
substrates and different pins.

**A chore is the cheap member of the family** — a minor job
whose deliverable lands outside the repo (a key file, a local
deploy, a one-off probe), on the **helper** tier, on the substrate
its `[Chore/<Substrate>]` title token names (`[Chore/Anthropic]` is
the web-research escape). It shares this section's read-only posture
but **not the worktree**: it never produces a PR, so it launches in
the **base checkout** with no worktree, branch or `init-pr`, and its
only prompt is `/chore <n>` — the `chore` skill bootstraps from the
issue, which is the whole brief, and closes by moving it to In Review
and then asking once in the tab to mark it Done, each a
`board_batch.py state` write (`close_session.py` refuses the base
checkout). **A Bedrock launch, resumes included, probes the model
first** — one `maxTokens: 1` Converse call with the agent key — and
refuses with the error on anything but an answer (an alias, which
Bedrock cannot resolve, is skipped with a note): the first chore's tab
403'd on every turn (the agent identity lacked the Marketplace
actions that enable the helper model) and only looked alive.
`models check` cannot catch that, since a control-plane read passes
for a model the account may not invoke. When the refused body names
Marketplace actions, the refusal adds one line naming the fix: the
account has not yet accepted the model agreement (Bedrock subscribes on
a first call, which needs Marketplace actions the agent key deliberately
lacks), so it is accepted once from the admin SSO login. That is not a
credential failure, and widening the agent's policy is not the fix. The
launch writes a substrate
marker with a `helper` `.tier` beside it, so
`issue <n>` — and so `fleet` — reopens the chore by its computed id
on the recorded substrate. A chore
and a task are
separate Linear issues (operator ruling, 2026-10-14), so they should
never share a number; since that is discipline rather than a
guarantee, `issue <n>` reopens whichever role the number's marker
records rather than starting a second one. Like every `issue <n>`
launch it is idempotent, so there is no `resume` word.

There is **no PR to open** — the worktree arrives on its `eng-<n>` branch (see
the table above), as any git worktree must carry one; these sessions simply
never commit to or push it. A spec file, when one is warranted at all, sits
**untracked** in the worktree at the **worktree root**, never under a
repo-shaped path (the `architect` skill → "The deliverable: Linear tasks, and
optionally a spec file"), as `<issue-number>-<topic>.md` — a bare number;
the literal token `ENG-` is not part of the filename. `close_session.py` admits
it in every mode (park, In Review, Done / Canceled) once the issue says where
the spec lives in Linear: `docs/conventions/fleet-winddown.md` → "The stand-down
act".

**Why a worktree at all, if nothing is committed from it.** So
the operator can iterate a spec or plan file **in a real editor**
between turns, which is the whole point of the on-disk
deliverable: they edit faster than they answer serialized
questions. The worktree is where that file lives while it is
being worked; it is not a staging area for the repo.

**Two superseded framings, named so neither gets resurrected.**
Both verbs originally ran in the **base repo**, where a spec
left untracked was protected by nothing: the first one sat
awaiting operator feedback with **its issue already marked Done
while the read-back loop was still open**, and no part of the
cleanup machinery recognized any of it as live work. The 09-11
fix was a worktree **plus an open PR**, reasoning that
the pruner will not remove a worktree holding unpushed work.
That is **superseded rather than unsolved** — and the
distinction matters, because the PR argument is otherwise
tempting enough to reinvent. The failure was the spec file being
the **only copy of live work**. What prevents it is **durable
state living in Linear**, which makes the worktree's contents
expendable by construction and removes any need for a PR to
protect them.

**The protection is a PAIR, and the second half is the one that
actually carries it:**

1. **The state machine keeps the board honest.** **In Progress** while the spec
   is drafted, **In Review** from the filing ask for a session with tasks to
   file (otherwise when the deliverable is handed off), **Done only on the
   operator's ratification** — never self-marked (`architect` → `closeout.md`).
   (This also gates pruning, as it does for an *implementation* worktree: per
   the table above, the worktree is protected while the issue is In Progress or
   In Review and eligible once it is Done or canceled.)
1. **Durable state reaches Linear BEFORE the handoff**, so the
   worktree's contents are expendable *by construction* at any
   moment the state could lie. This is the half that actually
   carries the protection: a worktree removed at any time — by
   hand, by accident, by a future sweep — loses nothing that
   matters.

**Do not read this as "the worktree must not be pruned while the
session is live."** That is the weaker framing and it makes the
worktree sound precious, which inverts the ruling: the worktree
is **expendable**, and that is the property being relied on. The
1313-class failure was the **file being the only copy** — that
is what the ruling forbids, and it is both stronger and more
useful than "keep the issue honest," because it holds even when
the issue state is wrong.

For an audit the pair is already satisfied by design: findings
land as staged issues under `Session pending`, which is durable
from the moment they are filed, so the worktree holds nothing
irreplaceable at any point.

**Two exits, and only one involves a fold:**

- **A spec** is handed to the curator, the body's one reviser, which
  copies it into the implementing issue's body; delete the file.
- **Audit findings** are already durable as staged Linear
  issues, so there is nothing to fold — the session runs
  `ratify-staged`, closes, and the worktree is simply expendable.

**The read-back protocol** — stage 1 writes the design (a file or the issue
body) ending in its task list, names where it is in plain text, lets the
operator edit it in place and reads it back **once** per round; stage 2 is
`ratify-staged`, whose filed tasks sit under `Session pending` — every architect
session's, audit findings included — until the operator's review clears them —
plus the `NEEDS-CONFIRM` / `NEEDS-FEEDBACK` markers and the top-of-file index of
open items, is specified in the `architect` skill and applies to the survey
shape's findings record unchanged — `python3 .claude/tools/spec_markers.py`
included, run on the spec or findings file before any draft is announced (it
checks the markers and the 80-column wrap, which a design written into an issue
body escapes: Linear reflows it), and, for a spec file, its `snapshot` / `diff`
pair for each round's read-back. Naming the path out loud is a **hard
requirement**: the operator works the file through an editor, and cannot edit a
path they were never told.

Two survey-shape rules, both stated in the `architect` skill →
"Work shapes":

- **The spec file is the medium from the first draft.** A survey of
  more than a few findings drafts straight into
  `<worktree>/<n>-<slug>.md` with the markers and index, never the
  scratchpad first. Three survey sessions on 2026-11-25 drafted in
  the scratchpad and then rewrote the whole draft as a spec file when
  the operator asked for one.
- **A survey fan-out returns bounded summaries.** Each sub-agent puts its full
  findings in an appendix file and ends on a summary of at most ~300 words,
  deduped against the sibling lenses its brief names. The summary has a fixed
  shape: one line per finding giving a slug, its severity, a one-line claim and
  the appendix section heading that holds the detail. The main loop builds from
  the summaries and slices an appendix only by that section. Whole appendix
  reads cost those same sessions 30–90k each, replayed for the rest of the
  session.

**What did not change:** `schedule` is still a base-repo verb — the
worktree home moved where these sessions run, not which provider
they run against (`schedule`'s own move to Bedrock is the substrate
section's, `session-helpers.md` → "Substrate").

`schedule` additionally **gates its launch on a usable
AWS session** — see "The AWS login gate" below. No other verb does.

## The AWS login gate

**`schedule` refuses to launch without a usable AWS session** — the only
AWS-gated verb, since the retired `housekeeping` verb took its gate with it.
It reads cost and account data — the upkeep pass it runs first reports
spend and runs the monthly permission refresh, and the planning
bootstrap reports that spend —
and the login is **interactive**, so a session that discovers an
expired token mid-conversation cannot self-heal. Measured: a scheduler
session's Cost Explorer read failed on an expired session and the spend
report had to be deferred a day. Launch time is the one moment
interactivity is free, because the operator is at the keyboard typing
the verb anyway.

The gate is `_ds_aws_login` in the committed
`.claude/shell/init.zsh`, and its shape is three steps:

1. **Probe** with `aws sts get-caller-identity`. A live session stops
   here, so a valid launch never stops for a login.
1. **Log in** with `aws sso login --use-device-code --no-browser` only
   if the probe failed.
1. **Re-probe**, and refuse the launch if *that* fails.

**The login is the device-code flow, with the browser left to the
operator.** The plain flow opens the default browser, which silently
signs in as whichever identity that browser already holds: an admin
login can complete as the PowerUser and then fails at role-credential
fetch with no access. `--use-device-code` prints a URL and an
eight-character code to type on the AWS page, and `--no-browser` keeps
the CLI from opening the URL itself, so the operator picks the browser
(incognito if need be) and with it the identity. It replaced
`aws login --remote` on operator direction (2026-10): that flow takes a
long authorization code back by paste, and the device code is short
and typed on the AWS side. A login you run by hand takes the same
flags.

**The profile must be an SSO profile.** `aws sso login` refreshes only
a profile carrying `sso_session` (or the legacy inline
`sso_start_url`); a `login_session` profile written by `aws login`
fails with `Missing the following required SSO configuration values`.
Once the probe has failed, the gate checks that shape with
`aws configure get` — a local read, safe on the hot path — and on a
non-SSO profile **refuses** with the `aws configure sso` instruction
rather than falling back to `aws login --remote`, so there is one login
path and no guessing which ran. To convert a profile, run
`aws configure sso` (reusing the existing SSO session name) and name
the result after the profile the gate probes, or add `sso_session`,
`sso_account_id` and `sso_role_name` to its stanza by hand.

**Step 3 is the load-bearing one.** A login can exit 0 having left a
profile that still cannot call STS, so the gate trusts the probe rather
than the login's exit status: the invariant defended is "this session's
credentials **resolve**", never "a login ran".

**Two bounds on that invariant, because the stronger phrasing is wrong.**
`sts:GetCallerIdentity` is authorization-free — it succeeds for any
signature that verifies — so a green gate does **not** prove Cost
Explorer is readable, and on this account cost access is separately
gated (a root-only billing toggle, and `PowerUserAccess` does not cover
everything). And the probe checks validity *now*, not remaining
lifetime: a token with a minute left passes, while SSO tokens are
hours-scoped and a scheduler session is long-lived and resumable. So the
gate **narrows** the mid-conversation failure rather than closing it.
Reading the SSO cache's `expiresAt` and re-logging below a threshold
would close more of it; that is deliberately not built.

Measured on `aws-cli/2.38.4`: `aws sso login help` lists both
`--use-device-code` and `--no-browser`. An expired SSO profile fails the
probe with `Token has expired and refresh failed`.

**The profile is untracked runtime config.** Set `DS_AWS_PROFILE` in the
runtime config alongside the `DS_OP_*` coordinates to pin one; left
unset, the CLI resolves its own default, which is the common case. It is
not a committed constant because this account's profile names carry the
account id.

Three deliberate bounds on the gate:

- **An absent `aws` CLI warns and launches anyway.** The gate exists to
  catch an *expired token*, which is the measured failure. A machine
  with no `aws` has nothing to log into, and blocking there would make
  the committed verb unusable on a checkout without AWS. A *failed or
  dismissed* login is a different condition and does stop the launch.

- **An `aws` too OLD for `sso login --use-device-code` takes that same
  branch.** It is the same "AWS is not set up here" shape, so it warns
  and launches — on an SSO profile only, since a non-SSO profile is
  refused first by the shape check above, old CLI or not. Without this
  it would be strictly worse than having no CLI at all: the login fails
  on the unknown option, the re-probe fails, and the verb refuses to
  start — while a machine with no `aws` starts fine.

  **The gate detects this AFTER the failed re-probe, not before the
  login**, by looking for `--use-device-code` in
  `AWS_PAGER= aws sso login help`. That ordering is a safety
  property, not an accident: `help` renders through groff and a pager,
  the one part of the CLI that can fail for reasons unrelated to whether
  a flag exists. Deciding the *hot* path on it would mean a broken
  pager on a **current** CLI silently warn-and-launching every expired
  session — the exact failure the gate exists to catch. Placed after the
  re-probe it can only widen an outcome that is already a refusal. The
  price is one stray unknown-option error from the attempted login on a
  genuinely old CLI, which the warning tells the operator to ignore.

- **`architect` is not gated.** It argues design rather than reading
  cost data, and an interactive login is a poor thing to stand between the
  operator and a design thought. Add it only if an architect session is
  actually found wanting one.

**One consequence worth knowing: the login blocks on the operator.** That
is exactly right for a verb the operator types — which `schedule` is,
being the verb that opens the day. It would be
wrong for a verb typed into a tab by automation, so note that
`session_dispatch.py` dispatches `issue <n>` verbs, which run on Bedrock and
are deliberately **not** gated. Keep it that way: gating a dispatched
verb would hang a tab nobody is watching, waiting on a device code.

It runs **after** `_ds_subscription_guard`, which matters: the guard clears an
`AWS_REGION` inherited from a previous `task` in the same tab, and the
AWS CLI reads that variable, so probing first would probe under the
Bedrock launcher's environment rather than the operator's own.

## The 1Password sign-in gate

**`schedule`, `curate` and `analyze` refuse to launch when the 1Password
CLI cannot read**, before any marker, session id or transcript of the
launch exists. Measured 2026-11-29: a macOS update reset the CLI's
desktop-app integration, the Bedrock token read failed with
`You are not currently signed in` part-way through a launch, and what
that launch left behind made every later `schedule` read the day as warm,
skipping the pre-launch until the operator moved a transcript by hand.

The gate is `_ds_op_gate` in `.claude/shell/init.zsh`: one `op read`
of a configured `DS_OP_*` reference with the value discarded, so it
prints no secret. `op account list` would not do, since it lists
configured accounts whether or not they are signed in. On a failed
read (other than a timed-out one, below) the verb prints one line
naming the recoveries — unlock the 1Password app, check Settings →
Developer → "Integrate with 1Password CLI", run `op signin`, or, where
it helps, launch `<verb> anthropic` — and stops. The probe is bounded
by `DS_OP_READ_TIMEOUT` like every
other launch-time read (`session-secrets.md` → "Every launch-time read is
bounded"): one
whose approval prompt goes unanswered signs the CLI out and refuses
with the timed-out wording.

- **It probes only when a read is pending**: coordinates set and a
  value they resolve still empty in the shell, so a tab already holding
  its keys is not prompted again. The Bedrock token counts unless the
  typed word is `anthropic`. The pre-launch probes **always**, since the
  curator's and analyst's tabs it opens are new shells.
- **It runs first in the pre-launch**, before the AWS login gate, so a
  signed-out CLI stops the morning before the interactive login and the
  minutes-long upkeep pass.
- **A launch that fails after the gate leaves the day fresh.** Once a
  daily-role client exits, a transcript recording no successful
  assistant reply is renamed `<sid>.jsonl.stray` beside itself (never
  deleted; a successful reply anywhere keeps it), so it neither makes
  the day read warm nor gets resumed. And the day's
  `plan-prelaunch-<day>` marker makes the day warm only once the
  morning **left a session** — a curator or analyst transcript of that
  day, or one still starting — so a pre-launch whose tabs all failed
  reads as fresh, whatever the upkeep pass stamped, and the next `schedule`
  is a pre-launch again. "Still starting" is the
  `<kind>-starting-<day>` mark a `curate` or `analyze` launch holds,
  with its shell's pid, from the verb typed until it returns
  (`_ds_morning_run`): without it, a `schedule` typed while those tabs wait
  on their 1Password prompts would start a second morning. A mark
  whose pid no longer runs (a tab closed outright) is ignored. Of
  `.claude/session-substrate`, only those files and the
  `plan-cycle-<day>` counter bear on freshness; the rest of the
  directory is resume state, and nothing here deletes from it.
- **`<verb> anthropic` is offered in the refusal only where it is a way
  round**: a daily role whose shell already holds the session keys, so
  the Bedrock token is the one read left. The pre-launch's new tabs
  read every key afresh, so it never offers it there.
- **It is a shell gate in the operator's own terminal, never an agent
  step**: the private-key guard keeps `op` out of agent sessions, and
  nothing read is written to a file or exported beyond what the launch
  already resolves.

### "AWS changes take a while to get picked up" — the two mechanisms

The observation is real, but it names **two** different things. It is
worth asking which of the two has a number worth designing around;
neither does:

- **SSO session expiry** is a *local* credential cache.
  `aws sso login` refreshes it and the result is usable immediately; there is no
  propagation involved. This is the failure the gate above handles, and
  it is the one that actually bit a scheduler session.
- **IAM policy propagation** is genuine eventual consistency. AWS
  documents IAM as a distributed, *eventually consistent* service whose
  caching "can add time", with changes not visible "until the previously
  cached data times out" — and publishes **no bound**. Its own guidance
  is to "verify that the changes have been propagated before production
  workflows depend on them" rather than to wait a fixed interval
  ([IAM troubleshooting][iam-consistency]).

So the honest conclusion is that there is **no latency figure to design
around** — AWS declines to give one, and an invented one would be worse
than none. Verify a permission change by retrying the actual call.

**Not measured here:** the wall-clock for a policy change to take effect
on this account specifically. The experiment, if it is ever worth
running, is to attach a trivially-checkable grant and poll the
corresponding call until it succeeds, recording the elapsed time — one
data point, and an unbounded mechanism does not become bounded by
sampling it once, which is precisely why this stayed unmeasured rather
than being turned into a constant.

[iam-consistency]: https://docs.aws.amazon.com/IAM/latest/UserGuide/troubleshoot.html
