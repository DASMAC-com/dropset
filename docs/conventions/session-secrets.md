# Shell setup and session secrets

## Shell setup (`~/.zshrc`)

The attend toggle needs a stable session→tty map, and the Linear
automation needs its ids in the environment. Put all of it in one place:

- **Linear MCP ids** — `LINEAR_TEAM_ID`, `LINEAR_PROJECT_ID`, and
  `LINEAR_ASSIGNEE_ID` (see
  [linear-automation](linear-automation.md) for what reads them).
  These are plain identifiers, so they sit in the file directly.
  `LINEAR_API_KEY` is a secret and is resolved separately — see
  "Session secrets" below.

- **Session→tty registration**, keyed by the *stable* session UUID:

  ```sh
  if [ -n "$ITERM_SESSION_ID" ]; then
    tty > "/tmp/iterm-session-tty-${ITERM_SESSION_ID##*:}"
  fi
  ```

  Key by the UUID only (`${ITERM_SESSION_ID##*:}`), **not** the whole
  `$ITERM_SESSION_ID`: its leading `wNtNpN` window/tab/pane prefix drifts
  when a pane is moved or split, so a coprocess launched later would look
  under a different key than the shell registered. Keep this rationale
  so the line isn't "simplified" back to the full id.

- **`DISABLE_AUTO_TITLE=true`** — stops the shell from re-titling the
  tab out from under the integration.

## Session secrets

**Prerequisite: the 1Password CLI.** This whole mechanism is `op read`
under the hood, so on a new machine it needs, in order:

1. the `op` CLI installed (`brew install 1password-cli`);
1. the account whose domain goes in `DS_OP_ACCOUNT` added to it
   (`op account add --address <account>.1password.com`);
1. either the desktop app's **CLI integration** enabled (1Password →
   Settings → Developer → "Integrate with 1Password CLI") or a
   `op signin` session, so a read can actually authorize.

Verify with a real read before blaming anything else — **writing the
value to `/dev/null`, never to your terminal**:

```sh
op read "$DS_OP_LINEAR_REF" --account "$DS_OP_ACCOUNT" --out-file /dev/null
```

Exit 0 means the reference resolved; a non-zero exit names the failing
reference. `--out-file` rather than a shell redirect keeps this a single
bare command, so it needs no compound.

**Never `op read` a credential into the transcript.** This used to be
written here without the `--out-file`, which is the whole hazard: a
credential echoed into a transcript is in the session log, in any
transcript-mining pass, and in whatever the operator keeps — and
**rotation is the only remedy**. To check that a reference resolves,
discard the output as above, or let `op run` fail, which names the
failing reference without printing the value. To *use* a credential,
wrap the consumer in `op run --env-file`, so the value exists only in
the child process's environment.

Same principle as keeping real `op://` item names out of committed docs,
applied to a different surface: there the risk is the repo, here it is
the transcript.

This is worth stating first because the failure used to be quiet and
land far away: the helper calls `op read`, and a read that resolved
nothing printed one warning and launched anyway, so the first symptom
was an opaque MCP error mid-session. The launch now refuses instead
(the secrets gate, below), so **a refusal naming a service is the
signal**: fix the credential and re-run, and do not read a later MCP
error as the primary fault.

`LINEAR_API_KEY` and `GITHUB_MCP_PAT` are secrets, so unlike the ids
above they are never written into a config file. A `_ds_secrets` helper
resolves them from 1Password, and every session-*starting* helper calls
it before launching Claude Code (`cdds` does not — it only changes
directory).

**The function is committed; its coordinates are not.** `_ds_secrets`
lives in `.claude/shell/init.zsh` with the rest of the family, and reads
the account, vault, and item names from three shell variables:

```sh
DS_OP_ACCOUNT='<account>.1password.com'
DS_OP_LINEAR_REF='op://<vault>/<linear-item>/credential'
DS_OP_GITHUB_REF='op://<vault>/<github-item>/credential'
```

**Define those in the untracked runtime config** (`~/.zshrc`), alongside
the `LINEAR_*` ids that already live there. **One personal config file,
not two** — that is the operator decision, and the reasoning is that the
separate coordinates file existed to keep *scripts* out of the profile,
so with the function bodies now committed there is nothing left for it
to keep out.

That same file carries the non-secret launch knobs too — the
`DS_MODEL_*` tier table (`session-helpers.md` → "Substrate"),
`DS_AWS_PROFILE` (`architect-sessions-and-gates.md` → "The AWS login gate")
and `DS_CARGO_POOL` / `DS_CARGO_LANES` / `CARGO_BUILD_JOBS`
(`fleet-and-cargo-pool.md` → "The cargo pool") — each
documented where its consumer is rather than listed twice here. They are
untracked for different reasons: these `DS_OP_*` refs because they are
credential coordinates, those because they name one machine's setup.

**Export every variable a hook, the dispatcher, the machine-load probe
or any Python tool reads** (`export NAME=value`, never a bare
`NAME=value`). A plain profile assignment satisfies the shell's own
check and reads as unset to every subprocess. A plain assignment is
right only for a variable the shell helpers alone read, such as the
three 1Password refs above and the model tiers; the private-key
guard's two `DS_OP_*` variables are read by a hook, so they are
exported.

**The config's shape is committed; its values are not.**
`.claude/shell/runtime-config.manifest.json` has one row per variable
the shell init or a tool reads: kind, required or optional, repo
default, the verbs that need it, and the anchor documenting it.
`.claude/shell/runtime-config.example.zsh` is a copy of the config
holding placeholders only. `runtime_config_check.py --static` (a lint
hook, so CI enforces it) fails on an undocumented read, a stale row, a
knob default that disagrees with the code, a row the example omits, or
an example line assigning a tool-read row without `export`.
`--live` reads an environment: each required row set or missing, each
optional knob at its default or `pinned: NAME=value (default d)`, and
any `DS_*` / `LINEAR_*` name the manifest does not know. The cargo pair
is optional there while `DS_CARGO_POOL=0`, as at launch. It prints a model id,
secret reference or Linear id only as `set`. The morning upkeep pass
runs it as its `config` step, and `_ds_upkeep` exports the shell's
manifest variables to that pass alone, since a Python child sees only
exported ones. It names the ones it had to export in
`DS_CONFIG_UNEXPORTED`, and a tool-read row among them reports
`UNEXPORTED` and counts as missing, required or not. Run by hand,
`--live` sees only what is exported. The
check exists because three knobs were pinned in the profile on
2026-10-28 and the repo had no record of it.

**The names are mid-migration from `DS_` to `DROPSET_`.** Each live
`DS_` row carries a `successor`, the same suffix under the new prefix,
which the check knows but nothing reads yet; the four retired names get
none, and `LINEAR_*` and `CARGO_*` stay as they are. Until the rename
lands, the profile sets both names to the same value, and the example
shows the new line above the old one. `--live` is the way to see what is
left: it lists each new name still lacking where its old one is set,
each pair whose values differ (by name, never by value), and each new
name set while its old one is not, which does nothing yet. Launcher-set
rows are left out, and it prints one summary line when nothing is left.
`--static` fails on a successor read early, so no code reads a new name
before the rename task moves it, and on a live `DS_` row with no
successor, so a row added mid-migration carries its new name too.

**The fleet's size is a budget the machine sets, not a session count.**
`.claude/tools/machine_load.py` reads the pool lock's build queue, memory,
pressure and load, and answers how many more sessions of a class fit: `building`
or `free`, classed per verb as the dispatcher does (`session-helpers.md` →
"Session helpers" → `session_dispatch.py`). Every class spends one ceiling on
live top-level `claude` clients (a sub-agent runs inside its parent's process),
the scheduler, curator, analyst and advisor sessions included; a builder is
further refused on the pool-lock wait. Swap is reported, never a refusal — macOS
leaves a stale residue paged out long after the pressure behind it has gone.
Every launch, and every resume that knows its session id (all but the bare tag
picker), appends its reading, under the class its `<key>.class` record carries,
to `sessions/<id>.load` and its sample line to `fleet-load.log`, both beside the
substrate markers, and the daily digest's `## Wait` section reads them back. The
probe's knobs sit in the same file. The first two are **required**: unset or
malformed, the probe answers no reading naming the variable and the launcher
refuses the launch, as it does an unset model tier. The cargo pool's two knobs
are required in the same way while the pool is on (`fleet-and-cargo-pool.md` →
"The cargo pool"). The launcher exports each knob it checked once they pass,
since the probe and cargo read their environment and a plain profile assignment
would not reach them.

The dispatcher (`session_dispatch.py`, and `fleet_resume.py` through its
gate) does not trust that export: a long-lived scheduler or curator tab
holds the value it was launched with. It re-reads the four `DS_FLEET_*`
knobs from the profile (`$ZDOTDIR/.zshrc`, else `~/.zshrc`) at call time,
runs the probe under them, and prints a note naming both values when the
shell disagrees. Only literal assignments at column zero are read, so a knob
set inside a function or conditional, a knob the profile does not set, and
an unreadable profile all fall back to the environment.

A held verb is waited for in the tool, never retried by hand:
`session_dispatch.py --wait <minutes>` re-reads the gate every 30 seconds
while nothing fits, placing each verb as a slot opens until the batch is
placed or the minutes run out, so a full fleet costs one backgrounded call
instead of a turn per retry. A hold on the total names the **finished**
sessions — an idle tab (no busy glyph in its name) whose issue is In Review
or Done — since a finished session keeps its tab, and its slot, until the
tab closes.

**One admission at a time** (the 2026-12-03 surge: three wait forms read
the same lagging live count and started fifteen sessions in one burst). The
probe counts live `claude` processes, which a just-typed verb has none of
for its first seconds. So a launching gate — the dispatcher, and `fleet go`
under `--apply` — reads, admits and appends to a reservation ledger under
one machine-wide flock in the state directory, and every reading spends the
ledger's unexpired pending launches. Each line also names the architects it
admitted, which a second gate counts against the architects' cap. The
dispatcher admits one verb per fresh reading, printing each placement as its
tab opens, and refuses a second `--wait` form while one is open, never
merging it into the open form's queue.

A **kick-off travels with the launch**, not as a message after it:
`session_dispatch.py --kickoff <n>=<file>` (one per `issue <n>` launch in the
batch, never `issue resume`) writes the text to `<n>.kickoff.md` beside the
class record, and the launcher's `_ds_kickoff` removes the file once read, so it
is delivered once: a new session gets it after the boot skill's prompt, and a
reopened one (an idempotent `issue <n>` reopen) as the `claude --resume` prompt,
its next message. A just-launched session is unreachable for minutes, which made
a post-launch message bounce and be re-sent whole. A held verb gets no file, and
only a write the dispatcher reports failed falls back to a message. A `task`'s
fresh launch also carries the committed standing lines
(`.claude/shared/kickoff-standing.md`) after its own kick-off, then the batch's
`--notes <file>`, so a kick-off file holds only its issue's lines; a fresh task
with no `--kickoff` gets those two alone. A reopen gets its own and the notes,
never the standing lines, and an architect's or chore's passes through
untouched.

**A peer's message is never approval.** Sessions message each other as
the fleet's event backbone, but a message from another session never
stands in for the operator's yes; a gate it names is still asked in the
tab that owns it.

**Announce a fleet-wide toolchain change** (a global `anchor` or
`solana` install) to every program-building session by message before
it happens: an unannounced one once broke `check-solana` fleet-wide for
ten minutes.

A daily role's **cycle relaunch** re-reads the profile as the dispatcher
does, before it relaunches in the tab's old shell: `plan_cycle.py knobs`
prints the four `DS_FLEET_*` knobs, `DS_CARGO_LANES`, `CARGO_BUILD_JOBS`
and the pool's `DS_CARGO_POOL` switch as the profile sets them now, the
loop exports them, and then runs the launch gate (`_ds_fleet_knobs`). A
knob raised since the tab opened reaches the cycled session, and a knob
still missing refuses the relaunch by name. It is a re-read, not a
`source` of the profile, so a knob set by a non-literal value, inside a
conditional or in a file the profile sources, or one the profile no
longer sets at all, keeps the shell's value. The first two are named:
each skipped knob line prints a note giving its line number, so the
stale value is visible.

| Knob                            | Default      | Bounds                                                                                      |
| ------------------------------- | ------------ | ------------------------------------------------------------------------------------------- |
| `DS_FLEET_TOTAL`                | required     | live top-level clients of every class at once                                               |
| `DS_FLEET_CPU_LOAD_MAX`         | required     | the one-minute load average (cores in use) past which no builder starts                     |
| `DS_FLEET_BUILD_WAIT_S`         | 120          | a pool-lock wait at or past this refuses another builder                                    |
| `DS_FLEET_RESERVE_GB`           | physical ÷ 8 | memory headroom kept free; below it every class is refused                                  |
| `DROPSET_FLEET_ARCHITECT_TOTAL` | unset        | live architect sessions at once, each still one of the total; unset, the total alone binds  |
| `DS_CARGO_LANES`                | required     | the pool's build lanes (`fleet-and-cargo-pool.md`, "The cargo pool"), in each launch record |
| `CARGO_BUILD_JOBS`              | required     | compiler processes one build runs; lanes × jobs is the fleet ceiling                        |

`DS_FLEET_CAP` (builders only) and `DS_FLEET_LOAD_PER_CORE` are
retired; the launcher names them if a shell still sets them.

The committed function reads whatever `DS_OP_*` variables are
shell-visible, so plain assignments in the profile satisfy it directly.

That split — committed function, uncommitted coordinates — is the point
of the boundary. An `op://` reference is a *pointer*, not a value, so
committing one would leak no credential; but it would publish the layout
of a personal secret store into permanent git history, and history does
not forget.

*Deliberately one location only.* An earlier revision also sourced a
separate file at `~/.config/dropset/secrets.zsh` (or wherever
`DROPSET_SECRETS_FILE` pointed). That path was removed rather than left
dormant: two supported homes for the same three variables is somewhere
for them to disagree, and the failure is silent — the stale copy wins
and the wrong credential resolves. The profile is the one home.

With no coordinates set at all the helper resolves nothing and warns; an
already-exported `LINEAR_API_KEY` / `GITHUB_MCP_PAT` still wins, so
pinning a key by hand remains the escape hatch.

**Migrating off an in-profile copy — a one-time operator step.** Before
the helper family was committed, `~/.zshrc` defined its **own**
`_ds_secrets` function. Sourcing `.claude/shell/init.zsh` does **not**
remove that older definition, and whichever is defined last wins — so a
profile still carrying its own copy silently overrides the committed
version, which is the real hazard here. Two checks say whether the
migration is done, and note that **neither is a count of `op://`
references**: under the shape above the profile legitimately carries the
two coordinate refs.

- **No personal `_ds_secrets` function definition remains** in the
  profile — only the single guarded line that sources `init.zsh`.
- **No direct exports of `LINEAR_API_KEY` or `GITHUB_MCP_PAT`.** A
  *secret* assigned in a config file is the thing this boundary exists
  to prevent; a `DS_OP_*` *pointer* is not.

Nothing in the repo can do this step — `~/.zshrc` is untracked and
machine-local by design — which is exactly why it is written down here
rather than automated.

Four things about that shape are load-bearing:

- **Resolution is lazy — at session launch, not at shell init.**
  `op read` costs a round trip and can raise a Touch ID prompt, and
  every plain terminal tab would otherwise pay both for secrets it will
  never use. Only the session helpers call `_ds_secrets`, so opening an
  ordinary tab stays instant.

- **The empty-value guard makes it at most one fetch per shell.** A
  second call in the same shell is a no-op, so helpers that chain into
  one another don't re-prompt. It also lets an already-exported value
  win, which is the override path when a key has to be pinned by hand.

- **`--account` is explicit** because the laptop is signed into more
  than one 1Password account, and a bare `op read` cannot disambiguate
  between them.

- **An unresolved (empty) secret warns in `_ds_secrets`; the launch
  refuses it one step later.** The warning alone was not enough
  (below). A read that times out refuses at once instead (below).

**Every launch proves its secrets work, and refuses otherwise.**
`_ds_claude` runs `_ds_secrets_gate` before `claude` starts, and the
bare `issue resume` picker, the one launch that bypasses `_ds_claude`,
runs it too, so no verb can start a keyless session. The gate runs
`.claude/tools/secrets_probe.py`, which makes one cheap authenticated
call per service — Linear's GraphQL `viewer { id }` with the key bare,
GitHub's `GET /user` with the PAT as `Bearer` — and prints one line per
service, `pass` or `FAIL — <reason>`; the reasons, listed in the tool's
docstring, include `LINEAR_API_KEY unset`, `rejected (HTTP 401)`,
another HTTP status and `unreachable (<error class>)`. **No line
carries a value**, and the probe runs in the launching shell, before
the session exists, so nothing reaches its history. On any failure the
gate prints those lines and
`a session secret did not verify — refusing to launch` in the
launching tab, and the remedy is to unlock 1Password and re-run the
same command. `DS_SECRETS_VERIFY=0` skips the probe; the test suites
set it, so no launch test reaches the network.

**Every launch-time read is bounded, and a read past its bound refuses at
once.** A read still waiting on its approval prompt never reaches the gate, and
with nobody at the machine it used to wait forever. So each `op read` in
`_ds_secrets` (the Linear key and the GitHub PAT) and in `_ds_bedrock_env` (the
Bedrock bearer token) goes through `_ds_op_read`, which runs it under
`.claude/tools/run_bounded.py`: the child keeps this shell's standard streams,
session and terminal (so it keeps the tty 1Password authorizes), its stdout goes
straight into the shell's variable without passing through the wrapper, and past
the bound the child is killed and the wrapper exits `124`. The bound is
`DS_OP_READ_TIMEOUT` seconds, an optional runtime-config knob, default 60. A
read that times out signs the CLI out, prints that the 1Password read of
`<NAME>` timed out after `<N>s` because its approval prompt was not answered,
then `NOT launching`, and returns non-zero, so the launch stops there, before
the secrets gate and before any later read waits out its own bound. That wording
is deliberately apart from an **empty** read's `_ds_secrets: <NAME> unresolved`
warning, which still goes on to the gate's refusal. The gate's one re-read of a
rejected value is bounded the same way. The upkeep pass, best-effort throughout,
words it `skipping the upkeep pass` instead and the pre-launch goes on (its
tabs' own reads are bounded in turn). The sign-in gate's own probe read
(`architect-sessions-and-gates.md` → "The 1Password sign-in gate") runs under
the same wrapper and bound, and refuses in the same words, so no `op read` in
the shell init is unbounded.

**The operator's hand check, owed once:** no agent may run `op`, so the
suites prove the bound against a stub `op` that never returns, and one
real launch through the wrapper must be checked by hand: it prompts
once and resolves. If the wrapper ever changes which terminal
1Password authorizes (a prompt on every read, or a read that never
sees the approval), the fallback is a job-and-kill bound in zsh.

The measured case, 2026-11-30: two task sessions and an architect, dispatched in
one batch about two hours after the fleet launch, came up with `LINEAR_API_KEY`
unset (a Linear 401) or never started; one dispatched 15 minutes later was fine.
The cause was the dispatched tab's own read: `session_dispatch.py` typed the
verb into a fresh tab, so every dispatched launch then ran `op read` (before the
hand-off below), and two hours after the last approval the desktop-app
authorization had long idled out (ten minutes), so each read raised an approval
prompt with the operator away. An unanswered prompt fails the read, which
returns nothing; `_ds_secrets` printed its warning into a tab nobody watched and
launched anyway. The verb that never started was most likely still waiting on
its prompt (nobody saw that tab). A race with another tab's `op signout` is not
needed to explain it: past the idle window, every read prompts regardless.

**A rejected value that is set is re-read once.** The empty-value guard keeps an
exported key for the tab's life, so a tab that read a token before a rotation
still holds the old one — the GitHub MCP rejection after the 2026-11-30 token
rotation. When the probe's reason for a value that is *set* is `rejected (…)`
and that secret's own `DS_OP_*` reference is configured, the gate clears it,
runs `_ds_secrets` again (a fresh read, so the usual signout follows) and
re-probes; on a pass it notes `re-read <service> from 1Password` and launches.
Nothing else is re-read: an **empty** value's read already failed this launch,
and a second prompt would only wait out its bound; an **unreachable** service or
another HTTP status says nothing about the value, so an outage refuses the
launch without dropping a working key.

**Rotating a session secret**, either one:

1. Create the new token, and write it into the **same** 1Password item
   the `DS_OP_*` reference names, replacing the old value in place. A
   new item needs its reference updated in the runtime config, which
   reaches only shells opened after the edit.
1. Revoke the old token.
1. Nothing else. Each MCP server's registration expands the variable
   (`${GITHUB_MCP_PAT}`, `${LINEAR_API_KEY}`) when a session starts, so
   the next launch from any tab picks up the new value: a fresh tab
   reads it, and a tab still holding the old value has it rejected by
   the gate and re-read. A session already running keeps the value it
   started with; relaunch it.

**The launcher signs the CLI out after its own reads.** The CLI's desktop-app
authorization is "confined to a terminal session but extends to sub-shell
processes in that window" on macOS, so per tty, not per window; it "expires
after 10 minutes of inactivity" with "a hard limit of 12 hours" (1Password's app
integration security page, `www.1password.dev/cli/app-integration-security`,
read 2026-12-02, which names no setting to lengthen either), and every agent
shell under the tab would inherit it. So once the launch's reads are done — the
Bedrock bearer token included — `_ds_claude` runs `op signout --account` once,
before `claude` starts (`fleet` and the bare `issue resume` picker do the same).
It runs only when a read did, so a key pinned by hand costs no signout. A
refusal inside `_ds_claude`, the secrets gate's included, signs out first, and
`issue` signs out on every exit, its starts' early refusals included; a daily
verb refusing before it (the `schedule` pre-launch's AWS gate) or never
reaching it (the pre-launch, whose tabs open elsewhere) leaves the tab warm
until a later launch signs out or it idles out; no agent starts there. A failed
signout warns and does not stop the launch. Agents keep using 1Password exactly
as before, through the make targets that wrap their consumer in `op run`; the
first such run in a session prompts the operator again — the frontend dev server
and the collectors' start included, inside the session, by the operator's
ruling. Commit signing is untouched: it goes through the 1Password SSH agent,
not the CLI sign-in.

**A day-long sign-in was rejected.** Signing the CLI in once each
morning for the whole day would authorize every process in the login
session against the whole account, agent shells included, and the
launch's own sign-out could not survive it: the first launch to sign
out would end it for every tab after.

**A dispatched tab is handed its dispatcher's secrets instead.** Because
1Password authorizes one tty at a time, every tab a dispatcher opened used to
raise its own approval prompt, and an unattended launch waited out its bound and
refused. The two givers, `session_dispatch.py` and `fleet_resume.py`, hand each
tab they open whichever session secrets their own process holds, so after the
operator's morning approval a dispatched tab, Bedrock or subscription, needs no
prompt for a secret its dispatcher holds. The mechanism lives in
`.claude/tools/secrets_handoff.py` (the giver) and `_ds_handoff_take` in the
shell init (the taker):

- **One named pipe per launch**, `handoff/<key>.fifo` under the
  session-substrate directory beside the kick-off files, in a directory only the
  user can enter (0700, owned by the user, never a symlink; the pipe itself
  0600). The key is the kick-off file's: the issue number, or a daily verb's
  name. `issue resume` (the picker) gets none. The giver makes the pipe before
  it types the verb. A writer thread waits for the launcher to open it, writes
  once and removes it. A few seconds after its verb is typed
  (`WRITE_TIMEOUT_S`), a pipe nobody opened is removed. Nothing is ever at
  rest.
- **The fixed list** is `LINEAR_API_KEY`, `GITHUB_MCP_PAT` and
  `AWS_BEARER_TOKEN_BEDROCK`, in code on both sides, and all three travel.
  Adding a name is a design change, not a patch.
- **The Bedrock token and the off switch:** `secrets-handoff.md`.
- **The taker runs first.** `issue`, `schedule`, `curate` and `analyze` set
  `_ds_launch_key` and take their pipe before anything else, and `_ds_secrets`
  calls it again (a no-op once taken). The read is bounded by
  `DS_HANDOFF_READ_TIMEOUT` seconds (an optional knob, default 5), with shell
  tracing off. A payload over 16 KiB, or one with any line that is not
  `NAME=<printable token>` for a listed name, is discarded whole. A carried
  value fills only an empty variable, so a key pinned by hand still wins.
  Anything still empty falls back to the bounded 1Password read above, and a
  launch handed every secret it needs makes no read and so no sign-out.
- **The gate's re-read is unchanged.** A handed Linear key or GitHub PAT
  rotated since the morning is rejected and re-read once, like any held value;
  the one addition is its notice, which names the secret and says the
  dispatcher holds a stale value, so the operator can close and relaunch the
  dispatcher's session. Unattended, that re-read times out and the launch
  refuses, naming the secret. **A handed Bedrock token is never re-read** (no
  Bedrock probe): a rotated one fails in that dispatcher's tabs until it is
  relaunched or the switch is set.
- **A typed verb is unchanged**: it finds no pipe and reads 1Password itself.
  The hand-off is keyed on the launch, never on the verb's name. A pipe with no
  writer (its giver died) times out, is removed and falls back. So does a pipe
  another process read first (the giver removes it after its one write, or the
  launcher's read comes back empty). A pipe that vanishes under the giver drops
  that launch alone. The two sides tolerate each other's absence. A
  giver without the change opens a tab that finds no pipe. A launcher without
  it ignores the pipe, which the giver removes at its timeout.

**No value is ever shown.** A value moves only from the giver's environment to
the pipe to the receiving shell's environment. It is never an argument, a typed
line, a tool call's input or output, or a file's content. Neither giver prints
one on any stream, dry run included (the dry run names the secrets it would
hand over). Every error names the key or the secret, and an exception in the
writer is reported by its class alone. The launcher prints nothing it read.
`test_secrets_handoff.py` and the shell launcher suite search every output
stream for the stub values over the success, timeout, dry-run and
forced-exception paths.

**A 1Password SSH prompt naming a private key, raised by any process but the
cockpit (the mainnet cockpit TUI, whose prompts the operator approves with
biometrics; defined under `guard-hooks-edit-attribution-keys.md` → "The
private-key guard hook"), is refused** — the commit-signing key's prompt from
git excepted.

The coordinates above are placeholders. The real account domain, vault
name, and item titles appear only in the untracked runtime config —
never in a symlink into a tracked config repo — so substitute your own.
Naming the real ones here would buy a reader nothing (they have to
substitute regardless).

**Editing the profile does not reach a running session.** An agent's
Bash shells initialize from a **snapshot** captured when the session
started (under the shell-snapshots directory in the Claude home), not
from a live read of `~/.zshrc` or `~/.zshenv`. So adding or changing a
`DS_OP_*` coordinate — or any environment variable an agent needs —
takes effect only in a session launched **after** the edit; a
mid-session edit reaches the running session not at all. This is stated
here because this section is exactly where someone looks when a
variable fails to appear, and it once cost a wrong instruction to the
operator ("re-source your profile and retry", which cannot work).
