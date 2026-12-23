# The frontend's API keys and the cockpit's RPC URL

## The frontend's server-side API keys

The frontend's route handlers read two server-only keys,
`DFLOW_API_KEY` and `JUPITER_API_KEY`, which lift the per-IP limits a
crowd behind one venue Wi-Fi would otherwise share (DFlow's only under
the endpoint selector below). They follow the
same boundary as `session-secrets.md` → "The boundary" by a different
mechanism: the consumer is a dev server,
not a session, so `_dropset_secrets` does not resolve them. Instead the
git-ignored `frontend/.env.local` holds each as an `op://` reference
under the consumer's own name, and whenever that file carries an
uncommented `op://` line, `make frontend` (and
`make frontend-localnet`) run the dev server under
`op run --env-file`, so the value exists only in that process's
environment. The app refuses an `op://`-prefixed value at startup, and
each handler answers a 500 per request: that is what a bare `pnpm dev`
over that file hands them. Under `make demo` the frontend runs in the
background with its output in a log, so an `op` that cannot authorize
shows up only there, as a frontend that never comes up. Unset, both
keys are simply absent and the browser calls the public endpoints
directly, so a checkout with no 1Password access loses nothing. The
browser uses the DFlow key only under `DFLOW_ENDPOINT=production`, the
explicit endpoint selector a mainnet production build must set; the
key alone does not select DFlow's production endpoint, and the DFlow
routes answer a 500 without it rather than falling back to the
developer endpoint. The keyed RPC provider follows the same mechanism:
`RPC_PROVIDER_URL` and `RPC_PROVIDER_WS_URL` hold its URLs whole (the
key rides the query string), with `RPC_PROVIDER_ORIGIN` beside them,
behind the app's own `POST /api/rpc` and, once `RPC_RELAY=1` turns it
on, the websocket relay `GET /api/rpc/ws`, and
`make frontend-keyed-check` is the operator's keyed run that confirms
none of it reaches a browser. No agent session holds that key: the frontend
targets run keyless in an agent shell, and the keyed check refuses there
(`guard-hooks-edit-attribution-keys.md` → "The agent-shell marker"). The
placeholders, the selector's rules and the Vercel variables live in
`frontend/.env.example`. `GET /api/rpc/ws-spike` exists only for the
websocket upgrade spike (probed by `frontend/scripts/ws-spike-probe.mjs`);
no flag gates it, and the change that turns the relay on deletes it. It
reads only `RPC_PROVIDER_ORIGIN`, which may be set without the keyed
URLs, and answers 500 without it.

## The cockpit's mainnet RPC URL

A paid provider's mainnet endpoint carries its API key in the URL, so
it is never typed: a typed export puts the key in shell history,
scrollback and the environment of every later process in that tab.
Instead `DROPSET_MAINNET_RPC_URL` holds a **pointer**, an
`op://<vault>/<item>/<field>` reference exported once in the profile.
A reference is not a secret, so it may sit in a config file and in
every shell's environment. The item holds the whole URL in one
concealed field and lives with the other API keys, not in the
private-keys vault: an RPC URL can be rotated and is not a key.

The cockpit binary dereferences the pointer itself, in mainnet mode
only, after its agent-shell refusal (so an agent shell can never raise
a 1Password prompt). It runs `op read <reference>` as a direct
subprocess, with fixed arguments, no shell and a timeout, adding
`--account` from `DROPSET_OP_ACCOUNT` when that is set;
`make tui-mainnet` passes the make variable of that name into the
cockpit's environment (its sources: "Where the 1Password account comes
from" below). The result
is held in memory and handed to the RPC client, never placed in the
process environment, written to a file or printed. Then it runs
`op signout` for the same account, before the typed confirmation and
the first frame; a failed signout is one warning line, and the CLI's
authorization idles out on its own.

The variable's value is treated four ways:

- **An `op://` reference** is dereferenced as above.
- **A loopback URL** (`http(s)://127.0.0.1` or `localhost`) is
  admitted untouched for the dress rehearsal; 1Password is not
  touched, and the rehearsal's own checks apply unchanged.
- **The keyless public endpoint**, `https://api.mainnet-beta.solana.com`
  exactly, is admitted only in a session that can spend nothing: the
  ephemeral wallet with no leader, quote or program key. That is the
  case `make mainnet-demo` launches, and that target always passes the
  public endpoint, so the watch-only demo never dereferences the
  exported pointer.
- **Anything else**, a literal `https://` URL included, is refused
  with a message saying a mainnet endpoint is never typed and pointing
  here. The value is not echoed.

A failed or timed-out `op read` refuses the launch: `op`'s own error
is shown, then one line naming the variable. An empty result, or one
that is not an `https://` URL, is refused without being printed.

**One endpoint.** The cockpit takes exactly one endpoint from exactly
one reference: no secondary variable, no fallback reference, and no
public-endpoint default when a read fails. Everything downstream (the
genesis-hash check, the typed confirmation, the client) receives the
resolved URL exactly as it would a typed one, and every sink that
renders text (the log pane and its file, the vault view, the launch's
error exit) reduces the endpoint to its host, since an HTTP client
error commonly prints the request URL.

The read's prompt is the 1Password CLI's **authorization prompt**, not
an SSH key prompt, so the rule refusing any private-key prompt from
anything but the cockpit does not apply to it. An `op` planted earlier
on `PATH` is **not** defended against: a process that can plant one
already runs as the operator.

## Where the 1Password account comes from

`op` refuses to read on a machine signed in to more than one account unless it
is told which, so every make target that reaches `op` passes
`DROPSET_OP_ACCOUNT` when it has one: as `--account` to the frontend's and the
collectors' `op run`, and in the cockpit's environment, whose binary runs `op`
itself. Short of a command-line `make DROPSET_OP_ACCOUNT=…`, which beats them
all, make takes the first of:

1. the **collectors' enclave file**, `infra/localnet/secrets.local.env`,
   which make includes, so a line there overrides an export;
1. the **environment**, when the variable is exported (CI, a
   container);
1. the **dev config's** `secrets.onepassword_account_ref`, the account
   the launcher's own secret reads use, read through `dev_config.py`
   only when a target expands the variable.

A source that sets the variable empty still counts, and stops the
lookup there. When none of them sets it and the dev config yields
nothing (a fresh clone with no dev config, CI), make passes no account
and no target fails for it. The profile need not export the variable.

A **bare run** (`cargo run`, a built binary) bypasses make, and no
product binary reads the dev config, so with the variable unset it
passes no account. On a multi-account machine `op` then refuses; that
refusal is accepted, and the fix is to export the account by hand for
that run or to go through make.
