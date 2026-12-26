# Shell setup and session secrets

## Shell setup (`~/.zshrc`)

The profile's end state is **two lines**: the package manager's line and
the one guarded source of `.claude/shell/init.zsh`, placed **above** the
shell framework's own source line. The project's runtime config (model
ids, the 1Password coordinates, the Linear ids, the fleet knobs, the
cargo job bound) is the dev config file ("The resolver and its config",
below), and `DROPSET_LINEAR_API_KEY` is a secret, resolved separately
("Session secrets", below). What the profile once carried for the iTerm
integration lives in the init, so both profiles work at once and a line
left in the profile runs twice, harmlessly:

- **Session→tty registration**, written once when the init is sourced,
  under `$ITERM_SESSION_ID`, a tty on standard input and the
  `iterm.disabled` opt-out, as `/tmp/iterm-session-tty-<uuid>` keyed by
  the *stable* session UUID.
  Key by the UUID only (`${ITERM_SESSION_ID##*:}`), **not** the whole
  `$ITERM_SESSION_ID`: its leading `wNtNpN` window/tab/pane prefix drifts
  when a pane is moved or split, so a coprocess launched later would look
  under a different key than the shell registered. The rationale stays
  beside the init's line so it isn't "simplified" back to the full id.

- **`DISABLE_AUTO_TITLE=true`** — stops the shell from re-titling the
  tab out from under the integration. The init sets it as its first act,
  so a profile sourcing the init above the framework needs no line of
  its own; the init needs nothing from a framework.

## Session secrets

### The resolver and its config

**Prerequisite: the 1Password CLI.** This whole mechanism is `op read`
under the hood, so on a new machine it needs, in order:

1. the `op` CLI installed (`brew install 1password-cli`);
1. the account whose domain goes in `[secrets] onepassword_account_ref` added to
   it (`op account add --address <account>.1password.com`);
1. either the desktop app's **CLI integration** enabled (1Password →
   Settings → Developer → "Integrate with 1Password CLI") or a
   `op signin` session, so a read can actually authorize.

Verify with a real read before blaming anything else — **writing the
value to `/dev/null`, never to your terminal**:

```sh
op read 'op://<vault>/<linear-item>/credential' \
  --account <account>.1password.com --out-file /dev/null
```

with the two coordinates the dev config holds.

Exit 0 means the reference resolved; a non-zero exit names the failing
reference. `--out-file` rather than a shell redirect keeps this a single
bare command, so it needs no compound.

**Never `op read` a credential into the transcript.** A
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

A launch whose secret does not resolve refuses (the secrets gate,
below), so **a refusal naming a service is the signal**: fix the
credential and re-run, and do not read a later MCP error as the
primary fault.

`DROPSET_LINEAR_API_KEY` is a secret, so unlike the ids above it is never
written into a config file. A `_dropset_secrets` helper resolves it from
1Password, and every session-*starting* helper calls it
before launching Claude Code (`cdds` does not — it only changes directory).

**The function is committed; its coordinates are not.** `_dropset_secrets`
lives in `.claude/shell/init.zsh` with the rest of the family, and reads
the account, vault, and item names from the dev config's `[secrets]`
section:

```toml
[secrets]
onepassword_account_ref = "<account>.1password.com"
linear_api_key_ref = "op://<vault>/<linear-item>/credential"
```

**No GitHub token is a session key.** `gh` keeps its own login in the system
keychain, and the daily start-up pass checks it (`gh auth status`). The former
`github_mcp_pat_ref` coordinate and `DROPSET_GITHUB_MCP_PAT` variable are
retired; delete the 1Password item and revoke the token after the merge.

**The dev config is one untracked file**, `.claude/config/dev.toml` in
the base checkout (git-ignored; a worktree session reads the base's
copy), with `dev.template.toml` beside it, generated. **One file,
not two**: the function bodies are committed, so the file holds only
values ("Deliberately one location only", below). Coordinates only: the
reader refuses a `[secrets]` value shaped like a token, so a pasted
secret fails at the first read.

That same file carries the non-secret launch knobs too — the `[models]`
tier table (`session-helpers.md` → "Substrate"), `aws.profile`
(`plan-sessions-and-gates.md` → "The AWS login gate") and the
`[cargo_pool]` knobs (`fleet-and-cargo-pool.md` → "Lanes") — each
documented where its consumer is rather than listed twice here. They are
untracked for different reasons: the `[secrets]` refs because they are
credential coordinates, the rest because they name one machine's setup.
`cargo_pool.build_jobs` reaches cargo as `CARGO_BUILD_JOBS`, exported by
the pool's directory hook, so the profile carries no line for it.

**Nothing is exported.** The shell init reads each value at its point of use
through the reader's `shell` subcommand, into function locals (`_dropset_cfg`),
so no child inherits config, and a tool or hook reads the file itself
(`dev_config.get`). An edit to the file reaches the next read; a launch's pinned
rows (the model tiers, the Bedrock region, the `[secrets]` coordinates) are read
once, by the launcher, so they reach the next launch. The one other reader of a
`[secrets]` coordinate is the Makefile, which reads
`secrets.onepassword_account_ref` itself as its `DROPSET_OP_ACCOUNT` default, at
each make run that expands it. It is not exported: only the recipes that reach
`op` get it, as `--account` or in the cockpit's environment
(`frontend-and-cockpit-keys.md` → "Where the 1Password account comes from").

**The config's shape is committed; its values are not.**
`.claude/config/dev.manifest.json` has one row per key: kind, default, required
or not, pinned or not, the verbs that need it, the anchor documenting it, and a
one-line `desc` (at most 72 characters). `dev_config.py template --write`
generates `dev.template.toml` from it, and `dev_config.py check` (a lint hook,
so CI enforces it) fails on a read of an unknown key, a stale row, a pinned key
read outside the launcher, a row with no `desc`, a name in the shell init, the
tools or the skills still carrying the retired short prefix, or a template that
is not byte for byte the generated one or that the reader would refuse once its
commented key lines are filled in. `dev_config.py compare` reads the file: one
line per row with its `desc` and a status (`MISSING`, `unset`, `default`,
`differs from default`, `set`, `retired`), then each key no row names as
`UNTRACKED`; only a knob or toggle value is printed, beside its default, never a
model id, coordinate or Linear id. It exits 1 on a `MISSING` row, an `UNTRACKED`
key or an unreadable file. The startup pass runs it (`--json`) as its `config`
step, and each `unset` row is one item for the auditor: a defaulted row is a
`fix` writing its default through `set`, a row with no default an `operator`
item, so the file shows every row. The check exists so a knob set in the file
always has a record in the repo.

**Retiring a key takes two PRs.** The one removing the last read marks the
row `retired: true` (`check` then requires that nothing reads it, and the
template skips it); once no checkout reads it, a later PR deletes the row.
For each `retired` or `UNTRACKED` key the file sets, `compare` reads the
manifest of every worktree under the base checkout and prints
`still read by <worktrees>` or `no checkout reads it`; a worktree with no
readable manifest is `unknown` and counts as reading it. `compare --json`
lists the keys no checkout reads as `dead` and the rest as `held`;
`dev_config.py drop KEY` deletes a dead one (it refuses a live row and a
held key, and never takes `--force` from the auditor), and
`dev_config.py set KEY VALUE [--dry-run]` writes one live manifest key; the
two are the only ways an agent edits the file, and each proves its edit by
a re-parse before writing.

**The profile sets no manifest name.** The manifest lists the
launcher-set names (`environment`) and the names the profile set before
the config moved to the file (`retired`); `compare` reads the shell
profile too and fails on each of them it sets or exports, by name, never
by value.

### The fleet budget and dispatch

**The fleet's size is a budget the machine sets, not a session count.**
`.claude/tools/machine_load.py` reads the pool lock's build queue, memory,
pressure and load, and answers how many more sessions of a class fit: `building`
or `free`, classed per verb as the dispatcher does (`session-helpers.md` → "The
verb table"). Every class spends one ceiling on live top-level `claude` clients
(a sub-agent runs inside its parent's process), the scheduler, curator, auditor
and advisor sessions included; a builder is further refused on the pool-lock
wait. Swap is reported, never a refusal — macOS leaves a stale residue paged out
long after the pressure behind it has gone. Every launch, and every resume that
knows its session id (all but the bare tag picker), appends its reading, under
the class its `<key>.class` record carries, to `sessions/<id>.load` and its
sample line to `fleet-load.log`, both beside the substrate markers, and the
daily digest's `## Wait` section reads them back. The probe's knobs sit in the
same file. The first two are **required**: unset or malformed, the probe answers
no reading naming the key and the launcher refuses the launch, as it does
an unset model tier. The cargo pool's two knobs are required in the same way
while the pool is on (`fleet-and-cargo-pool.md` → "Both knobs are required");
the gate takes `cargo_pool.build_jobs`, falling back to an inherited
`CARGO_BUILD_JOBS` while a profile still sets it, and refuses naming the key
only when both are unset. The launcher exports none of them: the probe reads
the file itself, and only `CARGO_BUILD_JOBS`, which cargo reads from its
environment, is exported (by the pool's hook, else the gate on success).

The dispatcher (`session_dispatch.py`, and `fleet_resume.py` through its gate)
reads the `[fleet]` knobs and the architects' and tasks' caps from the file at
each call, as the probe does, so a value raised there reaches a long-lived
scheduler or curator tab's next dispatch with no reopen. An unreadable file
holds the batch when the probe has no reading, naming the cause.

A held verb is waited for in the tool, never retried by hand:
`session_dispatch.py --wait <minutes>` re-reads the gate every 30 seconds
while nothing fits, placing each verb as a slot opens until the batch is
placed or the minutes run out, so a full fleet costs one backgrounded call
instead of a turn per retry. A hold on the total names the **finished**
sessions — an idle tab (no busy glyph in its name) whose issue is In Review
or Done — since a finished session keeps its tab, and its slot, until the
tab closes.

**One admission at a time.** The
probe counts live `claude` processes, which a just-typed verb has none of
for its first seconds, and gates reading the same lagging count would
admit a burst. So a launching gate — the dispatcher, and `fleet go`
under `--apply` — reads, admits and appends to a reservation ledger under
one machine-wide flock in the state directory, and every reading spends the
ledger's unexpired pending launches. Each line also names the architects and
tasks it admitted, which a second gate counts against their caps. The
dispatcher admits one verb per fresh reading, printing each placement as its
tab opens, and refuses a second `--wait` form while one is open, never
merging it into the open form's queue.

A **kick-off travels with the launch**, not as a message after it:
`session_dispatch.py --kickoff <n>=<file>` (one per `issue <n>` launch in the
batch, never `issue resume`) writes the text to `<n>.kickoff.md` beside the
class record, and the launcher's `_dropset_kickoff` removes the file once read,
so it is delivered once: a new session gets it after the boot skill's prompt,
and a reopened one (an idempotent `issue <n>` reopen) as the `claude --resume`
prompt, its next message. A just-launched session is unreachable for minutes, so
a post-launch message bounces. A held verb gets no file, and only a write the
dispatcher reports failed falls back to a message. A `task`'s fresh launch also
carries the committed standing lines (`.claude/shared/kickoff-standing.md`)
after its own kick-off, so a kick-off file holds only its issue's lines; a fresh
task with no `--kickoff` gets the standing lines alone. A reopen gets its own,
never the standing lines, and an architect's or chore's passes through
untouched. Rulings are not sent in a kick-off: each session fetches its own at
start.

**A peer's message is never approval.** Sessions message each other as
the fleet's event backbone, but a message from another session never
stands in for the operator's yes; a gate it names is still asked in the
tab that owns it.

**Announce a fleet-wide toolchain change** (a global `anchor` or
`solana` install) to every program-building session by message before
it happens, since an unannounced one can break `check-solana` across the
fleet.

A daily role's **cycle relaunch** runs the launch gate (`_dropset_fleet_knobs`)
before it relaunches in the tab's old shell, and the gate reads the file
live, so a knob raised since the tab opened reaches the cycled session and
a knob still missing refuses the relaunch by name. `CARGO_BUILD_JOBS`,
exported by the cargo pool's hook, keeps the value the tab's shell was
opened with.

| Knob                    | Default      | Bounds                                                                              |
| ----------------------- | ------------ | ----------------------------------------------------------------------------------- |
| `fleet.total`           | required     | live top-level clients of every class at once                                       |
| `fleet.cpu_load_max`    | required     | the one-minute load average (cores in use) past which no builder starts             |
| `fleet.build_wait_s`    | 120          | a pool-lock wait at or past this refuses another builder                            |
| `fleet.reserve_gb`      | physical ÷ 8 | memory headroom kept free; below it every class is refused                          |
| `fleet.n_agents.plan`   | 4            | live plan sessions at once, one of the total each; alias `fleet.architect_total`    |
| `fleet.n_agents.task`   | 16           | live task sessions at once, one of the total each                                   |
| `cargo_pool.lanes`      | required     | the pool's build lanes (`fleet-and-cargo-pool.md` → "Lanes"), in each launch record |
| `cargo_pool.build_jobs` | required     | compiler processes one build runs (`CARGO_BUILD_JOBS`); lanes × jobs is the ceiling |

### The boundary

The committed function reads the `[secrets]` coordinates from the dev
config at each launch, into its own locals; nothing exports them.

That split — committed function, uncommitted coordinates — is the point
of the boundary. An `op://` reference is a *pointer*, not a value, so
committing one would leak no credential; but it would publish the layout
of a personal secret store into permanent git history, and history does
not forget.

*Deliberately one location only.* No reader falls back to the
environment: two supported homes for the same coordinates is somewhere
for them to disagree, and the failure is silent — the stale copy wins
and the wrong credential resolves. The dev config is the one home.

With no coordinates set at all the helper resolves nothing and warns; an
already-exported `DROPSET_LINEAR_API_KEY` still wins, so pinning a key by hand
remains the escape hatch.

**Migrating off an in-profile copy — a one-time operator step.** A
profile that defines its **own** `_dropset_secrets` function overrides the
committed one: sourcing `.claude/shell/init.zsh` does **not** remove
that definition, and whichever is defined last wins. Two checks say
whether the migration is done, and note that **neither is a count of
`op://` references**: a coordinate is a pointer, not a secret.

- **No personal `_dropset_secrets` function definition remains** in the
  profile — only the single guarded line that sources `init.zsh`.
- **No direct exports of `DROPSET_LINEAR_API_KEY`.**
  A *secret* assigned in a config file is the thing this boundary exists to
  prevent; a `[secrets]` *pointer* is not.

Nothing in the repo can do this step: `~/.zshrc` is untracked and
machine-local by design.

### Launch-time resolution

Four things about how `_dropset_secrets` resolves are load-bearing:

- **Resolution is lazy — at session launch, not at shell init.**
  `op read` costs a round trip and can raise a Touch ID prompt, and
  every plain terminal tab would otherwise pay both for secrets it will
  never use. Only the session helpers call `_dropset_secrets`, so opening an
  ordinary tab stays instant.

- **The empty-value guard makes it at most one fetch per shell.** A
  second call in the same shell is a no-op, so helpers that chain into
  one another don't re-prompt. It also lets an already-exported value
  win, which is the override path when a key has to be pinned by hand.

- **`--account` is explicit** because the laptop is signed into more
  than one 1Password account, and a bare `op read` cannot disambiguate
  between them.

- **An unresolved (empty) secret warns in `_dropset_secrets`; the launch
  refuses it one step later.** A read that times out refuses at once
  instead (below).

**Every launch proves its secrets work, and refuses otherwise.**
`_dropset_claude` runs `_dropset_secrets_gate` before `claude` starts, and the
bare `issue resume` picker, the one launch that bypasses `_dropset_claude`,
runs it too, so no verb can start a keyless session. The gate runs
`.claude/tools/secrets_probe.py`, which makes one cheap authenticated
call per service — Linear's GraphQL `viewer { id }` with the key bare and,
for a Bedrock token the dispatcher handed over (below), Bedrock's one-result
`ListInferenceProfiles`; a launch checks nothing about GitHub — and prints one
line per
service, `pass` or `FAIL — <reason>`; the reasons, listed in the tool's
docstring, include `DROPSET_LINEAR_API_KEY unset`, `rejected (HTTP 401)`,
another HTTP status and `unreachable (<error class>)`. **No line
carries a value**, and the probe runs in the launching shell, before
the session exists, so nothing reaches its history. On any failure the
gate prints those lines and
`a session secret did not verify — refusing to launch` in the
launching tab, and the remedy is to unlock 1Password and re-run the
same command. `[fleet] secrets_verify = false` skips the probe; the
test suites' fixture sets it, so no launch test reaches the network.

**Every launch-time read is bounded, and a read past its bound refuses at
once.** A read still waiting on its approval prompt never reaches the gate, and
with nobody at the machine it would wait forever. So each `op read` in
`_dropset_secrets` (the Linear key) and in
`_dropset_bedrock_env` (the Bedrock bearer token) goes through
`_dropset_op_read`, which runs it under `.claude/tools/run_bounded.py`: the
child keeps this shell's standard streams, session and terminal (so it keeps the
tty 1Password authorizes), its stdout goes straight into the shell's variable
without passing through the wrapper, and past the bound the child is killed and
the wrapper exits `124`. The bound is `timeouts.op_read_s` seconds, an optional
dev config knob, default 60. A read that times out signs the CLI out, prints
that the 1Password read of `<NAME>` timed out after `<N>s` because its approval
prompt was not answered, then `NOT launching`, and returns non-zero, so the
launch stops there, before the secrets gate and before any later read waits out
its own bound. That wording is deliberately apart from an **empty** read's
`_dropset_secrets: <NAME> unresolved` warning, which still goes on to the gate's
refusal. The gate's one re-read of a rejected value is bounded the same way. The
startup pass, best-effort throughout, words it `skipping the startup pass`
instead and the pre-launch goes on (its tabs' own reads are bounded in turn).
The sign-in gate's own probe read (`plan-sessions-and-gates.md` → "The 1Password
sign-in gate") runs under the same wrapper and bound, and refuses in the same
words, so no `op read` in the shell init is unbounded.

**The operator's hand check, owed once:** no agent may run `op`, so the
suites prove the bound against a stub `op` that never returns, and one
real launch through the wrapper must be checked by hand: it prompts
once and resolves. If the wrapper ever changes which terminal
1Password authorizes (a prompt on every read, or a read that never
sees the approval), the fallback is a job-and-kill bound in zsh.

**A rejected value that is set is re-read once.** The empty-value guard keeps an
exported key for the tab's life, so a tab that read a token before a rotation
still holds the old one. When the probe's reason for a value that is *set* is
`rejected (…)` and that secret's own `[secrets]` coordinate is set, the gate
clears it, runs `_dropset_secrets` again (a fresh read, so the usual signout
follows; the Bedrock token, which `_dropset_secrets` does not read, the gate
reads itself through `_dropset_op_read`, as the launch's own token for the
substrate restore) and re-probes; on a pass it notes
`re-read <service> from 1Password` and launches. Nothing else is re-read: an
**empty** value's read already failed this launch, and a second prompt would
only wait out its bound; an **unreachable** service or another HTTP status says
nothing about the value, so an outage refuses the launch without dropping a
working key.

### Rotation and sign-out

**Rotating a session secret**, either one:

1. Create the new token, and write it into the **same** 1Password item
   the `[secrets]` coordinate names, replacing the old value in place.
   A new item needs its coordinate updated in the dev config, which
   the next launch reads.
1. Revoke the old token.
1. Nothing else. A session reads the variable (`${DROPSET_LINEAR_API_KEY}`) when
   it starts, so the next launch from any tab picks up the new value: a fresh
   tab reads it, and a tab still holding the old value has it rejected by the
   gate and re-read. A session already running keeps the value it started with;
   relaunch it.

**The launcher signs the CLI out after its own reads.** The CLI's desktop-app
authorization is "confined to a terminal session but extends to sub-shell
processes in that window" on macOS, so per tty, not per window; it "expires
after 10 minutes of inactivity" with "a hard limit of 12 hours" (1Password's app
integration security page, `www.1password.dev/cli/app-integration-security`,
which names no setting to lengthen either), and every agent shell under the tab
would inherit it. So once the launch's reads are done — the Bedrock bearer token
included — `_dropset_claude` runs `op signout --account` once, before `claude`
starts (`fleet` and the bare `issue resume` picker do the same). It runs only
when a read did, so a key pinned by hand costs no signout. A refusal inside
`_dropset_claude`, the secrets gate's included, signs out first, and `issue`
signs out on every exit, its starts' early refusals included; a daily verb
refusing before it (the `dev` pre-launch's AWS gate) or never reaching it (the
pre-launch, whose tabs open elsewhere) leaves the tab warm until a later launch
signs out or it idles out; no agent starts there. A failed signout warns and
does not stop the launch. The `op run` make recipes take the keyless branch in
an agent shell (`guard-hooks-edit-attribution-keys.md` → "The agent-shell
marker"). Commit signing is untouched: it goes through the 1Password SSH agent,
not the CLI sign-in.

**Never a day-long sign-in.** Signing the CLI in once a day would authorize
every process in the login session against the whole account, agent shells
included, and the launch's own sign-out could not survive it: the first launch
to sign out would end it for every tab after.

### An agent's 1Password access is limited

An agent session holds only the two session keys the launcher resolves for it
(`secrets.linear_api_key_ref` and `secrets.bedrock_api_key_ref`) and uses
1Password for commit signing. It runs no other 1Password read, and the operator
refuses a prompt for anything else. The guards refuse a typed `op` call and the
key items by name; they do not see a make recipe, so the `op run` recipes take
the keyless branch in an agent shell (`guard-hooks-edit-attribution-keys.md` →
"The agent-shell marker"). The redesign of agent secret access is a separate
design, and this section is replaced when it lands.

### The hand-off to a dispatched tab

**A dispatched tab is handed its dispatcher's secrets instead.** Because
1Password authorizes one tty at a time, every tab a dispatcher opens would raise
its own approval prompt, and an unattended launch would wait out its bound and
refuse. The two givers, `session_dispatch.py` and `fleet_resume.py`, hand each
tab they open whichever session secrets their own process holds, so after the
operator's development-session approval a dispatched tab, Bedrock or
subscription, needs no prompt for a secret its dispatcher holds. The mechanism
lives in `.claude/tools/secrets_handoff.py` (the giver) and
`_dropset_handoff_take` in the shell init (the taker):

- **One named pipe per launch**, `handoff/<key>.fifo` under the
  session-substrate directory beside the kick-off files, in a directory only the
  user can enter (0700, owned by the user, never a symlink; the pipe itself
  0600). The key is the kick-off file's: the issue number, or a daily verb's
  name. `issue resume` (the picker) gets none. The giver makes the pipe before
  it types the verb. A writer thread waits for the launcher to open it, writes
  once and removes it. A few seconds after its verb is typed
  (`WRITE_TIMEOUT_S`), a pipe nobody opened is removed. Nothing is ever at
  rest.
- **The fixed list** is `DROPSET_LINEAR_API_KEY` and `AWS_BEARER_TOKEN_BEDROCK`,
  in code on both sides, and both travel. Adding a name is a design change, not
  a patch. The GitHub PAT left the list on both sides in one change: a tab
  opened before it keeps the old taker, which accepts the shorter payload, so
  no ordering is needed; the new taker discards a payload from an old giver
  that still names the PAT, whole, and reads 1Password. A shell sourced before
  the change still calls the removed config key and the probe's `github`
  argument, so **re-source or relaunch an open tab** after the merge.
- **The Bedrock token and the off switch:** `secrets-handoff.md`.
- **The taker runs first.** `issue`, `schedule`, `curate` and `audit` set
  `_dropset_launch_key` and take their pipe before anything else, and
  `_dropset_secrets` calls it again (a no-op once taken). The read is bounded by
  `timeouts.handoff_read_s` seconds (an optional knob, default 5), with shell
  tracing off. A payload over 16 KiB, or one with any line that is not
  `NAME=<printable token>` for a listed name, is discarded whole. A carried
  value fills only an empty variable, so a key pinned by hand still wins.
  Anything still empty falls back to the bounded 1Password read above, and a
  launch handed every secret it needs makes no read and so no sign-out.
- **The gate re-reads every handed secret alike.** A handed Linear key or
  Bedrock token rotated since launch is rejected and re-read once,
  like any held value; the one addition is its notice, which names the secret
  and says the dispatcher holds a stale value, so the operator can close and
  relaunch the dispatcher's session. Unattended, that re-read times out and the
  launch refuses, naming the secret. **The Bedrock token is probed only when
  handed** (a one-result `ListInferenceProfiles`): one this launch just read
  from 1Password is as fresh as a re-read. Bedrock answers a bad key with a 403
  that only its message tells from a permission denial, which is never re-read.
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

### SSH prompts and running sessions

**A 1Password SSH prompt naming a private key, raised by any process but a
mainnet signer (the cockpit TUI or `dropset-admin`, whose prompts the operator
approves with biometrics; `guard-hooks-edit-attribution-keys.md` → "The
private-key guard hook"), is refused** — the commit-signing key's prompt from
git excepted.

The coordinates above are placeholders. The real account domain, vault
name, and item titles appear only in the untracked dev config —
never in a symlink into a tracked config repo — so substitute your own.
Naming the real ones here would buy a reader nothing (they have to
substitute regardless).

**Editing the profile does not reach a running session.** An agent's
Bash shells initialize from a **snapshot** captured when the session
started (under the shell-snapshots directory in the Claude home), not
from a live read of `~/.zshrc` or `~/.zshenv`. So adding or changing
any environment variable an agent needs takes effect only in a session
launched **after** the edit (a dev config key, by contrast, reaches
the next read, a pinned one the next launch); a
mid-session edit reaches the running session not at all, so "re-source
your profile and retry" is never the instruction to give the operator.
