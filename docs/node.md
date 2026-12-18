# The node

`dropset-node` (the `node/` crate) is the Dropset node: an always-on
process. Today it does little on purpose. It exists so that the deploy
path, the logs and the stop signal can be proven on a program with few
reasons of its own to fail. It reads its settings and refuses a bad one,
migrates its database at start ("The database"), refusing to start if
it cannot, and stores the records its writer is sent ("The sinks").

Whether a deploy of it landed, and how to run a node command on the
deployed task, is in [`node-deploy.md`](node-deploy.md).

## Settings

The node reads its environment once, at the top of `main`, before
anything else runs, and turns it into one settings value or the full
list of what is wrong with it. It never starts half-configured. The
environment is read in `node/src/settings/env.rs` and nowhere else; a
test fails if any other file under `node/src` reads it.

| Variable                        | Default         | Valid                                   |
| ------------------------------- | --------------- | --------------------------------------- |
| `DROPSET_NODE_ENABLE`           | `ingest,record` | comma-separated modules of this build   |
| `DROPSET_NODE_QUEUE_MB`         | `256`           | 16 to 4096                              |
| `DROPSET_NODE_FEE_REFRESH_SECS` | `3600`          | 60 to 86400                             |
| `DROPSET_NODE_HEARTBEAT_SECS`   | `60`            | 1 to 3600                               |
| `DROPSET_NODE_SAMPLE_SECS`      | `10`            | 1 to 3600                               |
| `DROPSET_NODE_WORKER_THREADS`   | `4`             | 2 to 64                                 |
| `DROPSET_NODE_RUN_DIR`          | `/tmp`          | any path, not empty                     |
| `DROPSET_NODE_DB_HOST`          | required        | a host name or address, no port or path |
| `DROPSET_NODE_DB_NAME`          | required        | letters, digits and underscores         |
| `DROPSET_NODE_DB_PORT`          | `5432`          | 1 to 65535                              |
| `DROPSET_NODE_DB_USER`          | `node`          | letters, digits and underscores         |
| `DROPSET_NODE_DB_PASSWORD`      | unset           | any; a secret, for local runs only      |

- With `DROPSET_NODE_DB_PASSWORD` set, the node selects the password
  login. Unset, it selects the IAM login for the region in
  `AWS_REGION`, which is then required. The password is wrapped on
  arrival and prints only as redacted.
- A host name's labels are letters, digits and hyphens, with no
  trailing dot. A name ending in a number (`1.2.3`, `0x7f000001`) is
  refused unless it is a valid IP address.
- Each value is trimmed of leading and trailing ASCII whitespace first.
  Unset means the default; set but empty is an error, even for an
  optional setting. A value that is not UTF-8 is an error. A whole
  number is ASCII digits only: no sign, underscore or unit.
- A `DROPSET_NODE_` name the node does not know is an error.
  `DROPSET_NODE_BUILD` (the build stamp below) is known and ignored.
- On any error the node prints every one, sorted by variable name, one
  line each on standard error prefixed `dropset-node: settings:`, and
  exits with status 2, before its start line. A plain setting's line
  names its value; a secret's never does. Status 1 stays "failed while
  running".
- `DROPSET_NODE_WORKER_THREADS` is read, checked and logged today, but
  the node has no async runtime yet, so it controls nothing. It is the
  worker count that runtime will be built with, not the CPU count.
- A `manifest` command loads the same way but requires only the
  database variables.

## Secrets

The secrets are every `DROPSET_NODE_RPC_<CHAIN>`, the four exchange
credentials and `DROPSET_NODE_DB_PASSWORD`. Each is parsed from the
text the loader borrows out of the environment snapshot and wrapped
before its parser returns; it prints only as a host or `[REDACTED]`,
and no secret type is `Clone`, comparable or serializable. All are
optional at start.

| Variable                       | Valid                                                                        |
| ------------------------------ | ---------------------------------------------------------------------------- |
| `DROPSET_NODE_RPC_<CHAIN>`     | comma-separated entries, each an HTTP URL and a websocket URL joined by `\|` |
| `DROPSET_NODE_KRAKEN_KEY_ID`   | printable ASCII, no spaces                                                   |
| `DROPSET_NODE_KRAKEN_SECRET`   | standard base64 of at least one byte                                         |
| `DROPSET_NODE_COINBASE_KEY_ID` | `organizations/<uuid>/apiKeys/<uuid>` or a bare UUID                         |
| `DROPSET_NODE_COINBASE_SECRET` | standard base64 of a 64-byte Ed25519 key; a PEM block (an EC key) is refused |

- `<CHAIN>` is the chain's manifest name in capitals. Any such name is
  validated at start; once the manifest is read, an active chain with no
  list is an error naming the variable, and a list naming no chain is
  one log line, not an error.
- An RPC entry is one provider, the first entry the primary. Its two
  URLs come in either order and nothing is derived from either. Each
  must parse, have a host and carry no fragment; HTTP uses `https` and
  the websocket `wss`, with `http` and `ws` allowed only for
  `localhost`, `127.0.0.1` and `::1`. An empty entry, a repeated one, or
  one that is not exactly one URL of each kind is an error. An RPC URL
  prints as its host and port only, never its path or query, where a
  provider puts its key.
- Each exchange's two halves are set together or not at all; one alone
  is an error naming both. Each exchange has its own credential type,
  holding its secret decoded, as the bytes it signs with.
- A secret's error line names the variable and the entry's place,
  never its text.

A secret is unwrapped in exactly two files: `node/src/secrets/endpoint.rs`,
which hands a URL to a client library, and `node/src/secrets/sign.rs`,
which signs a request. Nothing hands a URL out as a string; each client
constructor lives in `endpoint.rs`, and every client error is passed
through its `redact`, which strips the URL and names the host. The
database is the exception: `endpoint.rs` only sets its password or IAM
token on the connect options (`db_login`), the connect is in
`node/src/db/`, and its errors are covered by the database errors' own
test ("The database"). Two tests hold the rule:

- `node/tests/secret_sites.rs` fails if the unwrap's name appears in
  any other file under `node/src`, or if a site stops using it.
- The canary test (`node/src/secrets/canary.rs`) loads recognizable
  fake secrets and drives the start log, every kind of error a secret's
  value can reach (an empty, non-UTF-8 or misspelled secret included),
  `redact` on a real client error, both signing functions' results and
  every signing error, the failover cursor's log lines, and the `Debug`
  of every type, failing if any fake, or any piece of one longer than
  eight characters, appears.

### RPC failover

Each chain has one failover cursor over its RPC list
(`node/src/secrets/failover.rs`), driven by the client that owns the
chain's connection. The cursor does no I/O and holds no timer: it is
told what happened and answers which entry to try next. The client
owns excluding the chain's markets, the resync and the reconnect
backoff.

- A failure report names the entry it is about. A late report about
  an entry the cursor has already left (an outage drops one side,
  then the other a moment later) moves nothing and logs nothing; the
  client carries on with the entry in use or being tried. The match
  is on the entry, not the connection, so a late report about the
  entry being retried (a list of one, or a round wrapped back to it)
  still counts.

- An entry is one provider. A failure on its HTTP side or its
  websocket side fails the whole entry, and both sides move to the
  next entry together.

- A failure moves the cursor only with a cause: a refused or dropped
  connection or a failed TLS or websocket handshake (`Connect`), no
  answer in time (`Timeout`), HTTP 401 or 403 (`Auth`), HTTP 429
  (`RateLimit`), or HTTP 500 to 599 (`Server`). An answered JSON-RPC
  error has no cause: the provider is up, so the cursor stays put.

- A connect round starts at entry 1 and tries each entry once, in
  order; the first that connects is used.

- When the entry in use fails, a round starts at the entry after it
  and wraps once through the list, ending with the failed entry
  itself. A reconnect for any other reason starts at entry 1.

- A round in which every entry fails hands back to the client's
  reconnect backoff, after which a new round starts at entry 1. A
  failure or success reported during the backoff, or before the first
  round, moves nothing and logs nothing. A list of one entry follows
  the same rule.

- Every move logs one line naming the chain, the failing side, the
  cause, the host left and the host tried (or the backoff), each host
  printed as host and port only:

```text
dropset-node rpc base: websocket failed (timeout) on a.example; trying b.example
```

### Signing

`sign.rs` holds one function per exchange. Each returns header values
flagged sensitive, which `HeaderValue`'s `Debug` prints as `Sensitive`,
and an error that names a variable at most, never the text it was
given. Each makes no network call: what a refused key does is the
caller's.

- `KrakenCredentials::sign(path, nonce, body)` returns the `API-Key`
  and `API-Sign` headers (Kraken's Spot REST authentication guide):
  the HMAC-SHA512, keyed with the decoded secret, of the path (from
  `/0/private`) followed by the SHA-256 of the nonce in decimal and the
  body, base64-encoded. The body must itself carry the same nonce. A
  test checks the guide's worked example.
- `CoinbaseCredentials::jwt(method, host, path, now)` returns the
  `Authorization` value, `Bearer` and an EdDSA token living 120 seconds
  (Coinbase's "JWT Authentication" page): header `alg`, `typ`, `kid`
  (the key id) and a random `nonce`; claims `sub` (the key id), `iss`
  `cdp`, `aud` `["cdp_service"]`, `nbf`, `exp` and `uri`, the method, a
  space, then the host and path. The token is built from its three
  base64url segments, with no JWT crate, which would take the key at
  its own boundary. A key whose second half is not its seed's public
  key is refused, since Coinbase would refuse its tokens.
- Refused before anything is signed: a host or path that is empty or
  holds anything but printable, non-space ASCII; a path not starting
  with `/`; and for Coinbase a method that is not upper-case letters, a
  host holding `/`, or a path holding a query string (the Advanced
  Trade pages do not say whether `uri` covers one, and the Derivatives
  API page says query parameters are not signed). A request with a
  query signs its bare path and sends the query alongside, which no
  attended call has yet confirmed.

### The fee probe

`node/examples/fee_probe.rs` is a temporary program for the attended
check that confirms the fee design against the real exchanges. It is an
example, not a command of the node, and nothing in the node calls it.
It makes five signed calls: Kraken's `GetApiKeyInfo` and `TradeVolume`,
and Coinbase's `key_permissions`, `transaction_summary` (spot) and an
order preview of a market buy of 100 units of the quote currency, which
places nothing. It signs with `sign.rs`, compiled in by path, so that
file is still the only one that unwraps a secret.

```sh
cargo run -p dropset-node --example fee_probe -- --write-template keys.env
cargo run -p dropset-node --example fee_probe -- --key-file keys.env \
  --kraken-pair XBTUSD --coinbase-product BTC-USD
```

The first form creates a file readable by its owner alone, holding the
four credential variables with empty values. The second reads the keys
from that file, never the environment, and uses no proxy. It prints
only the permission and fee fields and each preview total, as raw
strings; for a failed call, including one answering HTTP 200 with an
in-band error list, it prints the HTTP status and the exchange's own
error text. No field it picks is a key id, a portfolio id, a balance or
a volume. Control characters in anything printed become `?`, and each
call times out after 30 seconds.

## What it prints

The node logs to standard output, one JSON object per line, and writes no log
line to a file; its two files are the pid file ("The pid file") and the health
file ("The health check"). Standard error carries only the settings errors of a
bad environment, before any log line, with exit status 2, and the usage line
refusing a command line it does not know, with exit status 3. The `db revert`,
`db status` and `health` commands are not the running node: each prints plain
text, `db revert` and `db status` writing their usage and database errors to
standard error ("The database"), `health` its one line to standard output ("The
health check").

- The fields come in a fixed order: `ts`, the time of the event (UTC,
  RFC 3339, six decimal places, `Z`, so lines sort as text); `level`
  (`info`, `warn` or `error`); `msg`, the line's name in lower-case
  words; then the line's own fields as tabled below. A field added later
  goes last, and a field with nothing to say is left out, never `null`.
- Field names are lower-case with underscores, a number carrying its
  unit in its name (`_ms`, `_secs`, `_bytes`). Values are strings, whole
  numbers, booleans, lists of strings, or one flat object of whole
  numbers. Free text is cut to 1,000 characters and a list to 50
  entries, ending in `…` when cut.
- A line is written whole, in one write, so two never mix. A failed
  write loses that line and the node runs on; the next line starts on a
  line of its own, after any fragment the failed one left. A line asked
  for from inside a write on the same thread (the panic hook's, for a
  panic in the logger itself) is dropped, so it can neither deadlock nor
  report as fatal a panic the logger catches.

| Line                       | Level | Fields, in order                                             | When                                                       |
| -------------------------- | ----- | ------------------------------------------------------------ | ---------------------------------------------------------- |
| `started`                  | info  | `version`, `build`, `pid`, `workers`                         | once setup is over                                         |
| `setting`                  | info  | `name`, `value`, `hosts`, `from`                             | after `started`, one per setting, in name order            |
| `setting unused`           | warn  | `name`                                                       | at a manifest load, one per RPC list it does not name      |
| `heartbeat`                | info  | the fields below                                             | from beat 0, at each heartbeat interval                    |
| `stopping`                 | info  | `signal`                                                     | on the first SIGTERM or SIGINT                             |
| `shutdown stage overran`   | warn  | `stage`, `tasks`, `deadline_ms`                              | a stop stage passed its deadline                           |
| `pid file failed`          | warn  | `path`, `error`                                              | just after `started`, if the pid file was not written      |
| `pid file removal failed`  | warn  | `path`, `error`                                              | just before `shutting down`, if it could not be removed    |
| `shutting down`            | info  | `records_unwritten`                                          | the last line of a clean stop                              |
| `fatal`                    | error | `error`, `location`, `exit_code`                             | the last line of a failed run                              |
| `stop already in progress` | info  | `stage`, `remaining_ms`                                      | a second stop signal during the stop                       |
| `health file failed`       | warn  | `path`, `error`                                              | a write failed, at the first or after one that worked      |
| `storage down`             | error | `error`, `since`                                             | storage goes down ("The storage signal")                   |
| `storage up`               | info  | `down_secs`                                                  | storage goes up ("The storage signal")                     |
| `records dropped`          | error | `dropped_raw`, `dropped_kept`, `first_seq`                   | once per run of drops ("The records")                      |
| `batch rejected`           | error | `records`, `first_seq`, `last_seq`, `error`                  | the first rejected batch since a clear ("The writer")      |
| `records gap closed`       | warn  | the gap's seven fields                                       | a stored gap record is cleared ("The records")             |
| `manifest row left out`    | warn  | `table`, `key`                                               | at a manifest load ("The manifest in memory")              |
| `market`                   | info  | `id`, `base_decimals`, `quote_decimals`, `address` on a pool | at a manifest load, one per market that is on              |
| `manifest loaded`          | info  | `rev`, `chains`, `venues`, `markets`; warn at 0 markets      | at a manifest load, after the `market` lines               |
| `manifest refused`         | error | `rev` when the database was read, `errors`                   | a load gave no manifest ("The manifest in memory")         |
| `market status`            | info  | the fields below; warn when the new status is excluded       | a market's status changes ("The state store")              |
| `task stop overran`        | warn  | `task`, `deadline_ms`                                        | a task a plan stopped was aborted ("The supervisor")       |
| `task failed`              | error | `task`, `error_kind`, `error`, `failures`, `restart_in_ms`   | a task failed and will be restarted                        |
| `task panicked`            | error | `task`, `location`, `message`, `failures`, `restart_in_ms`   | a task ended in a panic, even one told to stop             |
| `task restarted`           | info  | `task`, `failures`                                           | a failed or panicked task is started again                 |
| `task parked`              | error | `task`, `error_kind`, `error`, `failures`                    | a `config` or `auth` error parks a running task            |
| `task finished`            | info  | `task`                                                       | a run-once task ended without an error                     |
| `heartbeat venue`          | info  | the fields in "The venue lines and falling behind"           | each beat, one per venue, after `heartbeat`                |
| `falling behind`           | warn  | `cause`, then `venue` and `lag_ms_p99`, or `queue_bytes`     | a venue or the queue starts running late ("The heartbeat") |
| `caught up`                | info  | as `falling behind`; `lag_ms_p99` left out with no update    | the first beat where that has ended ("The heartbeat")      |
| `migration refused`        | error | `error`                                                      | setup's migration failed, just before `fatal`              |

- `version` is the crate version; `build` is the full git commit SHA the
  binary was built from, baked in at compile time from the
  `DROPSET_NODE_BUILD` environment variable, or `unknown` when that is
  absent or empty; `pid` is the process id; `workers` is the async
  runtime's worker threads, `DROPSET_NODE_WORKER_THREADS`.
- `setting`'s `name` is the variable's full name, and `from` is `default` or
  `set`, a secret's `set` or `unset`. `value` is the value as text, left out for
  a secret and an RPC list; `hosts` is only an RPC list's, each entry's HTTP
  host in order, with its port when not the default, and no scheme, path or key.
  `AWS_REGION` gets a line only when the IAM login is chosen. `setting unused`
  names an RPC list whose chain the manifest does not have, likely a mistyped
  name.
- `stopping`'s `signal` is `SIGTERM` or `SIGINT`. `shutting down` is
  written once the stop stages have run, and the process then exits
  with success. Any other exit is a failure, without `shutting down`.
- `fatal` is the last line of a failed run, which exits with its
  `exit_code`. Its `error` is the node's own wording naming the step
  that failed, never a library's or the system's text. `location`
  (`file:line:column`) is only on the panic hook's line, for a panic
  outside every task.
- `migration refused` carries the database error's text as `error`, which
  names the host and user and never a secret ("The database"); the
  `fatal` after it exits 2.
- The two pid file lines and `health file failed` carry the file's
  `path` and the system's text for the failure as `error`, which names
  no secret ("The pid file", "The health check").
- `market status` carries `market`, `venue`, `status` (`syncing`, `live` or
  `excluded`), `reason` (the reason's name, only when excluded), `previous`
  (the status before, without its reason, so a change of reason alone reads
  `excluded` again) and `previous_secs` (how long the status before lasted, in
  whole seconds). A market's first state writes none.
- The supervisor's five lines after `task stop overran` name the task
  as `task` (`<kind>:<name>`, `ingest:kraken`). `error_kind` is
  `config`, `auth`, `failed` or `returned` (a task that ended with no
  error and without being told to stop); `error` is the error's own
  text, scrubbed, left out for `returned`; `failures` is the failures in
  a row, this one included, the same count on the `task restarted` line
  after it; `restart_in_ms` is the wait before the restart, left out on
  a `task panicked` line while the node stops. `location` is the panic's
  `file:line:column` and `message` its text, scrubbed and cut to 300
  characters with no `…`. Until the log scrubber exists, the scrub keeps
  nothing, so `error` and `message` are left out of every line.
- A line whose event does not exist yet is listed, with its fixture, and first
  written by the build that creates the event. The writer's loop writes the two
  storage lines, `batch rejected` and `records gap closed`, though the one
  record sent yet is stage 3's `Node Stopped` ("Signals, the stop and the exit
  codes"). `records dropped` carries the run's two counts and its first `seq`
  as the line is written, `batch rejected` the batch's record count, its first
  and last `seq` and the sink's text, and `records gap closed` the closed gap's
  `dropped_raw`, `dropped_kept`, `dropped_bytes`, `first_seq`, `last_seq`,
  `from` and `to`, the two times written like `ts`. The node already writes
  `shutdown stage overran` and `stop already in progress`, but each needs a task
  that holds the stop up, and the one registered task, the writer, does so only
  while the store is down.

The table is held to the node's list of lines by a test. Every line also
has a fixture under `node/src/logger/fixtures/`.

## The pid file

The node writes its process id to `dropset-node.pid` in its run
directory (`DROPSET_NODE_RUN_DIR`, `/tmp` by default), so a command can
signal the running node without assuming it is process 1. The file
holds the id in decimal and a newline, nothing else, so
`kill -TERM "$(cat …)"` reaches it.

- It is written once, after the signal handlers are installed and before
  `started`, to a temporary file beside it that is renamed over, so a
  reader never sees half a number. A file already there is overwritten
  whatever it holds; the node never refuses to start because of it.
- The node holds an exclusive lock on the file for its life, the standard
  library's file lock, taken on the temporary file before its text and
  carried through the rename. The system drops it however the node dies,
  so a file nobody holds the lock on names no live node, though its
  process id may since be a stranger's. The file is made new with mode
  `0600`, so no other user can open it to take that lock.
- A failure to write it or to take the lock is one `pid file failed` line
  just after `started`, and a failure to remove it one
  `pid file removal failed` line; neither changes anything else, and a
  node that could not write the file runs on without one.
- A clean stop removes it just before `shutting down`, and only if it
  still holds this node's id: a second node started in the same
  directory will have overwritten it, and the first leaves that file
  alone. The check and the removal are two steps, so a second node
  writing in the instant between them loses its file.
- A fatal exit, a panic, or a signal the node does not catch (`SIGKILL`)
  leaves it in place, stale until the next start overwrites it.
- No other command writes or removes it; `dropset-node reload` reads it.
- The host must give a run directory that exists, is writable by the
  node's user (uid 10001 in the image) and is not shared with another
  container: two containerized nodes are each process 1, so they would
  take each other's file for their own.

`dropset-node reload` asks the running node to reload its manifest. It reads
`DROPSET_NODE_RUN_DIR` and nothing else, as `health` does: no database and no
other setting, and a bad value prints the settings error on standard error and
exits 2. It opens the pid file without following a link, tries the node's lock,
shared so two reloads at once never take each other for the node, and sends
SIGHUP only when the node holds it, so a stale file is not signalled, nor a link
or anything but a regular file. In a shared run directory such as the `/tmp`
default another user could plant and lock a file, so a held file's owner must
match: a caller other than root signals only through a file of its own, and
root, which an exec into the container may run as, signals only a process owned
by the file's owner (read from `/proc`) or through a file root owns. The one gap
left is a node exiting and its id reused in the instant between the check and
the signal. It never waits for the reload; what the node does on SIGHUP is in
"Signals, the stop and the exit codes".

| Exit | Stream          | Printed line                                                                   | When                                                                                                    |
| ---- | --------------- | ------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------- |
| `0`  | standard output | `dropset-node reload: signalled the node, pid <n>`                             | the node held the lock and the signal was sent                                                          |
| `0`  | standard output | `dropset-node reload: no running node; the manifest is read at the next start` | no file, a link or not a regular file, not a process id, a file nobody holds, or the process gone since |
| `5`  | standard error  | `dropset-node reload: could not signal the node, pid <n>: <reason>`            | nothing sent: the held file's owner does not match, the lock could not be tried, or the signal refused  |
| `5`  | standard error  | `dropset-node reload: could not signal the node: <reason>`                     | the file is there but could not be opened, such as one this user may not read                           |

Run it locally with the two required database variables and a password
set; Ctrl-C stops it:

```sh
DROPSET_NODE_DB_HOST=localhost DROPSET_NODE_DB_NAME=dropset \
  DROPSET_NODE_DB_PASSWORD=x cargo run -p dropset-node
```

## The health check

A container host cannot read the heartbeat line; it can only run a
command and read its exit code. So the supervisor's loop rewrites
`dropset-node.alive` in the run directory every 10 seconds, and
`dropset-node health` reads it.

The file is one JSON object on one line, for example
`{"ts":1796288400,"n":42,"max_age_secs":30}`: `ts` is when it was
written (Unix time, whole seconds, wall clock), `n` the number of the
last heartbeat logged, and `max_age_secs` how old it may be and still
count as healthy, always 30.

- It is written on its own timer, in the loop's timer arm beside the
  heartbeat's, never by a task or another thread. The first write
  follows beat 0's line; each next one comes 10 seconds after the
  previous, with no catch-up after a late one. When a beat and a write
  fall due together, the beat is written first.
  `DROPSET_NODE_HEARTBEAT_SECS` does not move it; 10 and 30 seconds are
  constants, not settings.
- It is replaced whole: written to `dropset-node.alive.tmp` beside it
  and renamed over. A `.tmp` left by a killed node is overwritten.
  Nothing is forced to disk.
- It is not rewritten once `stopping` is logged, and is left in place at
  exit: only the pid file is removed.
- A failed write is one `health file failed` warning, at the first write
  or after one that worked, never repeated while writes keep failing,
  with no line when they work again. The node tries again every 10
  seconds and never stops itself over it.

`dropset-node health` reads the file, prints one line on standard output
and exits. It loads none of the node's settings, starts no async
runtime and opens no connection: it reads `DROPSET_NODE_RUN_DIR` (`/tmp`
by default) and nothing else, so it answers with every required setting
unset. With no argument the node runs; with exactly `health` the check
runs; anything else that is not a `db revert` or `db status` line ("The
database") is one usage line on standard error, exit 3, and no node
starts.

| Exit | Printed line                                              | When                                                        |
| ---- | --------------------------------------------------------- | ----------------------------------------------------------- |
| `0`  | `healthy: beat 42, 12s ago`                               | present, valid, its age (`now − ts`) at most `max_age_secs` |
| `1`  | `unhealthy: stale: beat 42, 200s ago, allowed 30s`        | older than `max_age_secs`                                   |
| `1`  | `unhealthy: missing: /tmp/dropset-node.alive`             | no file                                                     |
| `1`  | `unhealthy: unreadable: /tmp/dropset-node.alive: <error>` | it cannot be opened or read                                 |
| `1`  | `unhealthy: invalid: /tmp/dropset-node.alive`             | not as below                                                |
| `1`  | `unhealthy: setting: <error>`                             | `DROPSET_NODE_RUN_DIR` is set but empty or not UTF-8        |

A `ts` in the future counts as age 0. The check reads at most 4 KB, and
a larger file is invalid; so is anything but one JSON object, a field
missing or not a whole number of zero or more, or a `max_age_secs` of 0.
Extra fields are ignored. The check itself exits only 0 or 1.

What a healthy answer proves: within the last 30 seconds the
supervisor's loop turned and wrote the file, and the loop is not stuck
writing a heartbeat line. The worker threads are what make the loop's
timers fire, so with all of them blocked no write is made. It does not
prove that any venue is connected, any market is live, any one task is
not stuck, or storage is up.

The check acts only where the node runs as a service (on AWS, a service
of one node on Fargate), which replaces a node that fails it; plain
Docker and compose only mark the node unhealthy. With the host checking
every 60 seconds and 3 failures in a row, a stuck node is replaced in
roughly 3 to 4 minutes. If the run directory cannot be written, a
working node is restarted every few minutes; the `health file failed`
line is how to find the cause.

## The heartbeat

The supervisor's own loop writes the heartbeat, in its timer arm;
it is not a task. Beat 0 is the loop's first act, right after the start
lines, and each next one comes `DROPSET_NODE_HEARTBEAT_SECS` after the
previous was written: a late beat is never followed by a short one, and
the timer never fires twice to catch up, so `n` rises by exactly one. A
node stopped before `started` writes no beat, and none is written after
`stopping`. Gathering the numbers reads counters and never waits, but
for the venue lines' byte totals ("The venue lines and falling
behind"). The
worker threads are what make the loop's timer fire, so with all of them
blocked no beat is written.

| Field                        | Meaning                                                        |
| ---------------------------- | -------------------------------------------------------------- |
| `n`                          | the beat's number, from 0                                      |
| `uptime_secs`                | whole seconds since `started`, rounded down                    |
| `interval_ms`                | milliseconds since the previous beat, or `started`             |
| `tasks`                      | `running`, `backoff` and `parked`, always all three            |
| `restarts`                   | restarts made since the previous beat                          |
| `restarts_total`             | restarts made since start                                      |
| `storage`                    | `up` or `down`, the storage signal now                         |
| `storage_down_secs`          | whole seconds since storage went down; left out when up        |
| `queue_bytes`                | the record queue's byte count now: everything not yet stored   |
| `records_dropped`            | records dropped since the previous beat, every kind and source |
| `records_dropped_total`      | records dropped since start                                    |
| `records_dropped_kept`       | of those, the kept-for-good kinds, since the previous beat     |
| `records_dropped_kept_total` | the kept-for-good kinds dropped since start                    |
| `batches`                    | batches the sink accepted since the previous beat              |
| `records_written`            | records in those batches                                       |
| `write_ms_p99`               | the p99 time of writes since the previous beat; none: left out |

The record figures are read off the queue with no lock: its byte count
and the two drop totals, which are never reset ("The records"). A
reading never has the kept total above the whole one, but with no lock
a drop can fall between the two reads, so for one beat
`records_dropped_kept` can exceed `records_dropped`; the next beat
evens it out. A
kept-for-good record is any but an exchange's raw message. There is no
capacity field; the bound is the `DROPSET_NODE_QUEUE_MB` setting's line.

The counting rule every later field follows: a count with no ending
covers the time since the previous beat, and one ending `_total` the
time since start; a count of 0 is printed. A figure over the interval
(`_p99`, `_max`) with nothing to measure is left out, never 0. Each part
of the node keeps only a running total that is never reset, and the
heartbeat prints the difference from what it last printed. Values are
whole numbers, one flat object of them, or a string from a short fixed
set; the line never carries a list, free text or anything that grows
with venues, markets or tasks. `uptime_secs` and `interval_ms` come from
a clock that never steps; `storage_down_secs` comes from the wall clock,
a step back reading as 0. A task told to stop counts as running.

### The venue lines and falling behind

Straight after each `heartbeat` line comes one `heartbeat venue` line per venue
instance, in the manifest's order, read from the load counters ("The load
counters") by `node/src/load/beat.rs`, the one taker of each venue's histograms.
Its fields follow the counting rule above: a venue with no update still gets its
line, with zero counts. Beat 0's lines carry zero counts and no percentile
whatever was recorded before them, though beat 0 still takes the histograms and
keeps the totals, so beat 1 covers only the time since beat 0. The node watches
every venue the loaded manifest turns on, whose counters setup builds with the
state store. No adapter publishes yet, so every market stays `syncing`, as the
store first records it, and each line has no updates, resyncs or percentiles.

| Field              | Meaning                                                        |
| ------------------ | -------------------------------------------------------------- |
| `n`                | the beat's number, the `heartbeat` line's                      |
| `venue`            | the venue instance's id                                        |
| `live`             | the venue's markets live now                                   |
| `syncing`          | the venue's markets syncing now                                |
| `excluded`         | the venue's markets excluded now                               |
| `updates`          | live copies published since the previous beat                  |
| `lag_ms_p99`       | the update lag's p99, whole ms rounded up; no update: left out |
| `venue_lag_ms_p99` | the venue lag's p99, likewise; nothing measured: left out      |
| `resyncs`          | changes into syncing since the previous beat                   |
| `bytes_recorded`   | bytes of its records the sink accepted since the previous beat |

The three status counts are read one by one, so a market changing
status meanwhile can be counted twice or not at all for that beat.
`bytes_recorded` comes from the writer's per-venue totals, copied out
from behind the lock the writer takes once per accepted batch; with no
venue watched it is not read.

After the venue lines, the loop judges two conditions, never on beat 0.
A venue is **falling behind** while its line's `lag_ms_p99` is over 250,
a fixed number and not a setting; a beat with no update ends it. The
**queue** is falling behind while `queue_bytes` is over half of the
`DROPSET_NODE_QUEUE_MB` bound. Each start is one `falling behind` line
(warn) and each end one `caught up` (info), the venues' in their order
and then the queue's; nothing is written while a condition continues,
and nothing sheds load. A dropped record is not falling behind. Their
`cause` is `lag` or `queue`; `venue` and `lag_ms_p99`, the figure the
venue line of the same beat carries, come only with `lag`, and
`queue_bytes` only with `queue`. A venue that stops publishing reads as
caught up: its stall shows as `updates` 0 beside `live` above 0.

## The storage signal

`node/src/writer/signal.rs` holds whether storage is up: `Up`, or
`Down` with `since`, when it went down. The supervisor makes it once, at
start, and it outlives every run of the writer task.

- It starts `Down`, `since` the run's start.
- It goes `Up` when a sink accepts a batch. Only the writer sets `Up`.
- It goes `Down` at the first unavailable or timed-out write after it
  was up, `since` that failure. Later failures of the same outage leave
  `since` where it is. A rejected batch changes nothing.
- When the writer task fails (not when it is stopped), the supervisor
  marks it `Down`, `since` the failure, unless it is down already.
- With the `record` module off there is no writer, and it stays `Down`
  for the whole run. With it on, no task sends a record yet, so it stays
  `Down` until the stop, whose `Node Stopped` is the first record the
  writer stores.

It is a topic ("Topics and commands"): every task reads it through
`topics.storage()`, whose reader returns the state now or waits for the
next change, a slow reader seeing only the latest. The
writing side is a separate handle the supervisor lends to the writer:
one call marks an accepted batch, the other a failed write with its
error text. The runtime only publishes the signal, logs its changes and
reports it on the heartbeat; nothing in it stops or slows on it.

`storage down` is written each time it goes down, and at the first
failed write of a run never up, with the failure's text as `error` and
`since` in the form of `ts`: at worst one per outage. `storage up` is
written each time it goes up, the first time in a run included, with
`down_secs`, the whole seconds it was down.

## The sinks

`node/src/writer/sink/` holds the `Sink` trait the writer sends batches
through, with one call, `write`, taking a batch of `Stamped` records and
answering `Ok` or a `SinkError`. There is no `flush`. The writer is
generic over `Sink`, so nothing boxes it; `write` returns a `Send` future,
so the writer can run on a spawned task.

- **`Ok`** means every record of the batch is stored, and would survive the
  node dying, before `write` returns.
- **`Unavailable`** means the store could not be reached, timed out or
  refused the login, and the batch may or may not have been stored: the
  writer sends the same batch again. A sink that cannot tell answers this.
- **`Rejected`** means the store refused the batch's content and stored none
  of it: sending it again cannot help.
- The error's text is for the log only.
- Building a sink cannot fail and reaches for nothing: it connects inside
  `write`, fetches its own credentials each time it opens a connection, and
  closes what it holds when dropped.

The rest of the contract, what the writer promises a sink and what a sink
owes in return, is stated once, on the trait's doc comments.

`PostgresSink` (`postgres.rs`) is the sink the writer runs with. It stores
records in the four `record_` tables ("The database").

- **Building it** takes the opener, the venue-kind lookup the writer's parts
  carry and a clone of the record sender. It reaches for nothing.
- **One connection at most**, opened inside `write` through the opener, each
  opening fetching its own credentials, and kept from one write to the next.
  There is no pool. A write that does not finish, cancelled or failed, throws
  the connection away, and the next write opens a new one.
- **One transaction per batch**, with `synchronous_commit` left on, and `Ok`
  only after the commit. Inside it there is one `INSERT` per kind present,
  its rows sent as one array per column. Every insert ends
  `ON CONFLICT DO NOTHING` on `(run, seq)`, so a record already stored is
  success.
- **`Rejected`** only when PostgreSQL refuses the data itself, SQLSTATE class
  22 or 23, or for a whole number past `BIGINT`, which no store could take.
  Everything else is `Unavailable`: no connection, a timeout, a refused login,
  a missing table or column.
- **Each field.** A time is sent as whole microseconds and made a
  `TIMESTAMPTZ` exactly in SQL; `run` and `seq` go as `BIGINT`. An amount goes
  as its string of digits, its decimals beside it. Every word comes from one
  function per type, which a test lists: `started` or `stopped`; `syncing`,
  `live` or `excluded`, with the reason's name exactly when excluded, and
  likewise `previous` and `previous_reason`, both empty on a market's first
  status; `sell_base` or `buy_base`. A print's `version_mark` is
  `sequence:<n>`, `checksum:<n>`, `slot:<n>` or
  `block:<number>:<hash in lower-case hex>:<log index>`, beside the label's
  generation and count, all three empty with no label. A gap's `from` and `to`
  are stored as `dropped_from` and `dropped_to`.
- **A raw message or a sample** has no table yet. It is not stored and does not
  fail its batch. Once the rest is committed, each one is noted as a drop, a
  raw message by its venue's kind and a sample as a kept record, so it shows in
  `records dropped` and the next gap record. Its bytes come off the queue's
  count with the accepted batch's, and the writer's totals count it as written.
  So a gap's `first_seq` to `last_seq` can span stored records, its counts
  saying how many were dropped, and each batch carrying one opens a run of
  drops. No task sends either kind yet.

`CountingSink`, compiled for tests only, accepts every batch, stores nothing
and cannot fail. It counts batches and records, read through a `SinkCounts`
handle taken before the sink is given away. A scripted sink, also compiled for
tests only, answers each call from a script (accept, unavailable, rejected, or
wait and then answer) and records every batch it was handed.

## The writer

`node/src/writer/run.rs` is the writer task: one task, registered with a
`PostgresSink` when the `record` module is on, never otherwise. Each run
borrows the queue's receiving end, which the supervisor lends under a lock, and
writes batch after batch, and a gap record after each run of drops, until the
queue is closed and empty.

- **Batching.** A batch opens with the first record taken off the queue and
  closes at the first of three limits, each a constant: 1,000 records; 4 MB,
  summed from the sizes that travel with each entry, never measured again; or
  250 ms since its first record was taken. A record that would take it past 4
  MB closes it and opens the next; one larger than 4 MB is a batch of one. A
  closed batch goes to the sink at once, and the next opens as soon as the
  sink answers. While it holds a batch the writer takes nothing more.
- **`Unavailable`**, or a `write` with no answer in 10 seconds, which is
  cancelled by dropping its future: the same batch goes again, the same records
  in the same order, after a wait of 1 s doubling to 30 s and then 30 s for as
  long as it takes, with no random part. The wait starts over at 1 s after a
  batch is accepted or rejected. The writer never drops a record by giving up.
  Each failure calls the storage signal's failed-write mark with the sink's
  text, or `the write timed out after 10 s`.
- **`Rejected`**: the batch is discarded whole, with no wait. Its records join
  the drop state by their own kind, size and `seq`, and its bytes come off the
  queue's count at the same moment ("The records"). Neither storage mark is
  called. The first rejection since the drop state was last cleared writes
  `batch rejected` beside `records dropped`; later ones write nothing.
- **`Ok`**: the batch's bytes come off the queue's count, and the accepted
  mark is called.
- **The in-hand note.** Before each call the writer puts the batch it holds
  where the supervisor can read it, and with it the note: record count, bytes,
  first and last `seq`. It stays through every retry and is cleared at the
  accept, with nothing that can fail between it and the bytes coming off, or
  just before a rejected batch joins the drop state, whose bytes come off
  first. A record carried to the next batch is kept in the same place until it
  opens that batch.
- **A failed run.** The writer's task spec gives the supervisor a call for each
  failure: the batch in hand, if any, is a lost batch (`batch_lost`, "The
  records"), joining the drop state and so the next gap record, its bytes off
  the queue's count. Repeated failures never leave the count too high. A batch
  the sink stored but never answered, failing first, is counted as dropped
  too, an overstatement accepted. A failure in the sink loses nothing else:
  the queue and what is on it are untouched, and the next run, under the
  supervisor's usual wait, takes the lock, then any carried record first. The
  writer never parks and owns no markets. After a stop there is no such call,
  and the count at exit counts the batch in hand instead.
- **The gap record.** The writer looks at the drop state after each batch the
  sink accepts or rejects, and once a second while it has nothing to write. A
  run that has ended ("The records") gets one gap record, taken under the
  sender's lock with the next `seq` and handed to the sink alone, as a batch of
  one, apart from the batch path: it never goes through the queue, adds nothing
  to the byte count and has no note. It never changes, so every try sends the
  same record. `Unavailable` is retried with the batch's waits and failed-write
  marks. Accepted, it clears what it carried and writes `records gap closed`;
  drops that came after it was made stay, to form the next gap. Rejected, it is
  discarded, the drop state keeps everything, `batch rejected` follows its rule,
  and the next gap, under a new `seq` and covering everything outstanding, is
  made no sooner than 30 seconds later.
- **The stop** is the closed queue; the stop handle is not read, nor the stage's
  deadline. The writer keeps taking and writing until the queue is closed and
  empty. A batch then closes as soon as the queue has nothing more to give,
  never waiting out its 250 ms, and the wait between tries is 1 second flat.
  Its last act is a gap for any drops outstanding, the second not waited out,
  tried like any batch; it may carry a higher `seq` than `Node Stopped`. Then
  it returns `Ok` and its sink is dropped, unless the stage aborts it first.
- **Totals**, never reset: every `write` is timed from the call to its answer,
  a cancelled one counting its 10 seconds, into a histogram the heartbeat reads
  without zeroing; batches and records accepted; and each venue's carried bytes
  in accepted batches, a raw message counting to its venue and a status or
  print to its market's, the node record and a gap to none. The heartbeat
  prints `batches`, `records_written` and `write_ms_p99` from them.

## Signals, the stop and the exit codes

The node handles exactly SIGTERM, SIGINT and SIGHUP, all three installed before
the settings are read. SIGTERM or SIGINT starts the stop, on one clock started
when the signal is received: the supervisor's begin-stop call ends the heartbeat
and every restart, `stopping` is written with the signal's name, and the three
stop stages run, the whole stop inside 25 seconds of the signal.

| Stage | Stops                                     | Deadline                       |
| ----- | ----------------------------------------- | ------------------------------ |
| 1     | execute and quote (no task kind yet)      | 15 seconds                     |
| 2     | ingest, the refreshers and the sampler    | 2 seconds                      |
| 3     | the writer, only with the `record` module | what is left of the 25 seconds |

Each stage stops its kinds together through the supervisor's stage call, and
with nothing to stop takes no time and writes no line. A stage past its deadline
aborts what is still running, writes one `shutdown stage overran` line naming
the stage, the tasks and the deadline, and the next stage starts; an abort lands
only at the task's next await, and the exit ends a task that never reaches one.
Before waiting for the writer, stage 3 sends the `Node Stopped` record and
closes the record queue's sending side, which is the writer's stop ("The
writer"); a record sent after that is a drop. The 15, 2 and 25 seconds are
constants, not settings, sized to a host that waits 30 seconds before it kills
the node. Then the pid file is removed, `shutting down` is written with
`records_unwritten`, and the node exits 0. The supervisor counts
`records_unwritten` once the writer has ended, waiting up to a second for an
aborted one to let go of the queue: the entries still on the queue plus every
record the writer took off it and had not had answered, counted as each was
taken (the batch in hand, one being built, one carried to the next). A batch
in hand at an abort is counted though the store may have taken it.

During the stop the signals are still read. Every further SIGTERM or SIGINT is
ignored, and the first such repeat writes one `stop already in progress` line
with the stage running and the milliseconds left of the 25 seconds; SIGHUP is
caught and can never kill the node, does nothing until the manifest's reload is
built (`dropset-node reload` sends it), and during the stop is ignored with no
line. If the signal stream itself ends, the stages still run and the node exits
1, its last line `fatal` and its pid file left in place. If the thread reading
the signals panics, the hook writes its `fatal` line, the stages still run, and
the node exits 101 with no further line and the pid file in place, a stop on a
signal included.

A stop already waiting once setup is over abandons the start: no `started`, no
heartbeat and no task, so the stages have nothing to stop. A stop signal then
writes `stopping` and `shutting down` (after `pid file failed`, if the file
could not be written) and exits 0; a stream already ended writes `fatal` and
exits 1, and a panic of the signal thread exits 101. A waiting SIGHUP is no
stop, and the start goes on.

| Exit  | Meaning                                                                                                             |
| ----- | ------------------------------------------------------------------------------------------------------------------- |
| `0`   | a stop signal was received and the stages ran, even if one overran                                                  |
| `1`   | fatal: the signal stream ended (the stages run, if anything had started) or the loop ended                          |
| `2`   | setup failed: the settings (no `fatal` line), the signal handlers, the runtime, the migration, or the manifest load |
| `3`   | a command line it does not know: one usage line, before setup, no node started                                      |
| `101` | a panic outside every task: the panic hook's `fatal` line; on the signal thread, the stages run first               |

Setup is everything before `started`: the panic hook first, then the signal
handlers, the settings, the `tokio` multi-thread runtime, built with the
worker-thread setting and its socket driver, the one database opener and the
migration ("The database"), the pid file, the manifest's load through that
opener ("The manifest in memory"), then the run's effects with the state store
built over the loaded manifest's markets ("The state store"), the supervisor
and the writer's task, whose sink connects through the same opener. A stop
signal sent during the migration or the load waits on the stream and is acted
on when it ends; a failed migration exits 2 before the pid file is written, and
a failed load exits 2 with the pid file left in place.

## The model

`node/src/model/` holds the types the rest of the node counts in, the label,
status and state every market carries, the error every task returns and the
trait every adapter implements. It is not named `core`, since a module of that
name in the crate root hides Rust's own `core` there.

- **`Amount(pub u128)`** is a count of a token's smallest units, as one
  market counts them: the unit belongs to the market, not the asset, so
  an amount means something only beside its market and side. It has no
  `+`, `-`, `*` or `/` and no `From` a smaller integer; it is made by
  writing `Amount(n)`. `checked_add` and `checked_sub` return `None`
  rather than wrap. `Display` prints the bare integer.
- **The two rounding functions**, `mul_div_down(mul, div)` and
  `mul_div_up(mul, div)`, are the only divisions in the model. The
  product is held in 256 bits (`ruint`, which no public type carries),
  so it cannot overflow part-way; a zero divisor or a result past 128
  bits is `None`. Rounding up is the rounded-down result plus one when
  there is a remainder, and `None` if that does not fit.
- **`FeeRate`** is parts per billion, never above 100% (`from_ppb`, or
  `from_millionths` for a pool's fee unit). `of_up(amount)` rounds the fee up
  and is at most `amount`, so it returns an amount, not an optional one; how a
  venue itself rounds is data, the `FeeRounding` on its `VenueFee`.
  `value_within(budget)` is the largest value whose value plus fee fits the
  budget, and `value_to_net(target)` the smallest whose value minus fee reaches
  the target, `None` at 100% or when it does not fit. `of_down`,
  `value_within_down` and `value_to_net_down` are the same three with the fee
  rounded down.
- **`UnixMicros(pub u64)`** is microseconds since 1970. `since` gives the
  gap, zero if the other time is later, so a clock stepping back never
  makes an age huge. `now` is the one read of the wall clock into it; a
  clock before 1970 reads as zero.
- **`Side`** is `SellBase` (base in, quote out, against the bids) or
  `BuyBase` (quote in, base out, against the asks).
- **The ids** (`id.rs`): the four text ids (`AssetId`, `ChainName`,
  `VenueId`, `MarketId`) are cheap-to-clone text, each with a private field,
  `as_str()`, `Display` and `Ord`, so an ordered map can key by them. Each
  `parse(text)` checks the shape and nothing else; whether the name is a real
  row is the manifest's check. **`AssetId`** is a letter, then 1 to 9 letters
  or digits, case kept and compared exactly (`EURC`, `tGBP`). **`ChainName`**
  is a lower-case letter, then 1 to 19 lower-case letters or digits (`base`).
  **`Exchange`** is a closed enum (`kraken`, `coinbase`, `orca`, `uniswap-v3`,
  `uniswap-v4`, `aerodrome`): `from_name` gives `None` for a name it does not
  know, and `Exchange::ALL` lists every variant. No exchange's name is
  another's followed by a hyphen, so **`VenueId`**, an exchange's name
  optionally followed by a hyphen and a chain name (`aerodrome-base`), reads
  one way. **`MarketId`** is a venue id, a colon, then `BASE-QUOTE` or a pool
  address of 32 to 66 letters and digits (`coinbase:EURC-USDC`). **`Token`**
  is an asset and its decimals as one venue counts it, its fields public and
  holding no range. A market has no type beyond its id, and no id is
  serialized.
- **`parse_decimal(text, decimals)`** is the one way a venue's text becomes a
  whole number: `"1.25"` at 2 decimals is 125, exactly or not at all. It takes
  digits (only the ten plain ones) with an optional point (`12`, `.5`, `5.`,
  `007`), then optionally `e` or `E`, an optional sign and one or more digits
  (`1e-7`, `2.5E3`); anything else is refused. More decimals than asked for is
  `TooPrecise` unless the extra digits are all zeros, and nothing is ever
  rounded; a value past 128 bits is `TooLarge`. Text over 80 bytes is `TooLong`
  before any of it is read, and an exponent never becomes a power of ten, so a
  hostile number costs at most 80 bytes of work. Its error has fixed text and
  carries none of the input. `parse_amount` and `parse_price` (64 bits) wrap it,
  and `format_decimal` writes a value back with all its decimals, so parsing its
  output gives the same number up to 78 decimals (past that the text is over 80
  bytes).
- **`StateVersion`** is the label on each copy of a market the node
  keeps: `generation`, the number of the market's rebuild (0 for the
  first copy in a run), `count`, how many labels that generation handed
  out before this one, and `mark`, the venue's own label. A **`Mark`**
  is Coinbase's `Sequence` number, the Kraken `Checksum` the node
  reproduced, the highest Solana `Slot` of any account in the copy, or
  the last EVM log applied (`Block`: number, hash and log index).
  Neither type is ordered: `newer_than` is the only comparison, `None`
  across generations and the higher `count` inside one. The state store
  hands the values out.
- **`Status`** is `Syncing`, `Live` or `Excluded(Reason)`. A
  **`Reason`** carries no text, and `as_str` gives its snake-case name:
  `disconnected` (the connection is down, or the adapter failed or is
  being started again), `gap` (a sequence number was skipped),
  `checksum_mismatch` (the node's book does not reproduce the venue's
  checksum), `reorg` (the chain rolled back further than the node can
  undo, or the undo did not match), `silent` (nothing arrived for longer
  than the venue's limit on a connection that claims to be up), `crossed`
  (best bid at or above best ask), `invalid_message` (a message that
  cannot be read or breaks a rule), `model_error` (a pool model returned
  an error), `reconcile_mismatch` (a full re-read differs from the
  node's copy), `unsupported` (a pool the node refuses), `halted` (the
  venue says the market is not trading) or `removed` (a manifest reload
  took the market away). The adapter raises every reason but `removed`,
  which only the state store raises; the supervisor also raises
  `disconnected` once an adapter has ended. A missing fee excludes no
  market.
- **`AdapterError`** is what every kind of task returns: `Config` (the
  manifest entry cannot be run as written), `Auth` (the venue refused
  the credentials) or `Failed` (anything else the task cannot recover
  from). Its text is the node's own words, never a venue's bytes, and
  `Display` prints it.
- **The quote's data** (`quote.rs`) is what a quote is asked and how it
  fails. A `QuoteRequest` is a side, a `Specified` amount and the
  caller's `now` (the quote reads no clock). `ExactIn` is the most the
  taker gives, which no answer exceeds; `ExactOut` is what the taker
  wants, which a full answer never undershoots.
- **A venue's fee** (`VenueFee`) is a rate, the token it is paid in
  (`FeeToken`: `Base`, `Quote`, `Input` or `Output`, stated per market,
  never assumed), its `FeeRounding` (`Down` only where the venue's rule
  is known exactly, else `Up`), its `FeeSource` (`Setting` from the
  manifest, `Venue` read this run, `Stored` from an earlier run) and
  when it was read. `FeeToken::side_for(side)` gives the `FeeSide`, the
  answer amount that holds it: `Base` is the input when selling base and
  the output when buying, `Quote` the reverse. An answer lists it as a
  `FeeCharge`, already inside that side's amount.
- **The cost types** (`cost.rs`) are what a quote is handed besides a
  market's state. A `FeeTable` maps each exchange market to its `VenueFee`;
  an on-chain market's fee is in its snapshot. `ChainCosts` maps each
  on-chain market to its `Costs`: a `chain_fee` (gas on an EVM chain, the
  base fee plus the priority fee on Solana) and a `tip` to a block builder,
  each `None` where it does not apply, never where it is not yet known;
  `Costs::NONE` is what an exchange market's answer carries. A `Cost` is an
  amount of an asset at its decimals, its `CostSource` (`Chain`, from the
  chain's RPC, or `Relay`, from a block-building service) and when it was
  read. A `CostState` holds the two as `Arc`s: `venue_fee` gives a market's
  fee (`None` is `FeeUnknown`) and `chain_costs` its costs (`None` on an
  on-chain market is `ChainCostUnknown`). `Exchange::fee_terms` is the token
  an exchange's fee is paid in and its rounding, `Input` and up on Kraken,
  `Quote` and up on Coinbase, `None` for every on-chain kind.
- **A partial fill** (`Fill::Partial`) means the held state ran out; its
  `PartialReason` is `BookExhausted` (the whole book was held), `DepthLimit`
  (the side is as long as the subscribed depth, so the real book may be deeper)
  or `TicksExhausted` (a pool's held range). Rounding to a size step is never
  partial.
- **`QuoteError`**, in its declared order, which is also the precedence when
  more than one applies: `ZeroAmount`, `FeeUnknown`, `FeeStale { age_secs }`
  (pools only), `ChainCostUnknown` (pools only), `Unsupported`, `EmptyBook`,
  `BelowMinimum { min, unit }` (`min` is the smallest amount that passes, in the
  `MinUnit`, base or quote), `Overflow` and `Model`.
- **`QuoteAnswer`** is what a quote returns: the `market` and `version`
  quoted, `amount_in` (all that leaves the taker's balance at the venue, the
  fee included when paid in the input token), `amount_out` (all that arrives,
  after the fee when paid in the output token), the `Fill`, the `FeeCharge`,
  the `Costs` (beside the amounts, never inside; both `None` on an exchange)
  and `steps`, the levels or ticks touched. Neither amount is zero; in rounds
  up, out rounds down. A full `ExactIn` answer spends at most the request and
  a full `ExactOut` one delivers at least it, each off by under one size
  step's worth; a partial `ExactIn` answer spends less than the request by
  more than rounding, and a partial `ExactOut` one delivers less. Answers
  compare equal field by field, so a replay can check one.
- **The `Quote` trait** is what every snapshot implements: its `market`, its
  `version`, when the node `received` the last message applied, the venue's
  own `venue_time` on it (`None` where it sends none), and
  `quote(&QuoteRequest, &CostState)`. `quote` is pure (the same snapshot,
  request and cost state give an equal answer; no network, clock or logging),
  never panics, and returns every failure as a `QuoteError`. On a book the
  only cost it reads is `CostState::venue_fee`.
- **The order rules and a level** (`book.rs`): **`OrderRules`** is a
  `size_step` (above zero) and a `min_size` (zero when the exchange states
  none), both in base units, and an optional `min_value` in quote units before
  any fee; the largest order and the price step are left out on purpose. A
  **`Level`** is a `price` in ticks and a `size` in base units.
- **`BookSnapshot`** is one checked copy of an exchange's order book: the
  market, its `StateVersion`, the exchange's own time on the last message
  applied (`venue_time`, optional), when the node received it, the
  `price_decimals` (a price is its ticks over ten to this power, in whole quote
  per whole base), the rules, the decimals this exchange counts sizes and costs
  in for the market, the bids best (highest) first and the asks best (lowest)
  first, either possibly empty, and the `depth_limit` subscribed to (`None`
  where the exchange sends the whole book). Its fields are private, each read
  through a method of its name, so `BookSnapshot::new(BookParts)` is the one
  way to make one. `new` also works out and keeps, privately, the power of ten
  `e = quote − base − price` decimals. `top(n)` lends the best `n` levels of
  each side, all of a shorter side, and copies nothing. **`Snapshot`** is the
  copy of any market's state; its one variant so far is `Book`.
- **`BookError`** is why `new` refuses, the first found in this order:
  `BadRules` (a zero size step), `BadScale` (`e` above 19 or below −38), then
  the bids' levels and then the asks', each side `ZeroPrice`, `ZeroSize` and
  `Unsorted` (not strictly falling bids or rising asks; a repeated price
  counts), and last `Crossed` (both sides hold a level and the best bid is at
  or above the best ask). A size off the step and a side past the depth limit
  are not refused. The book adapter is to turn `Crossed` into
  `Excluded(Crossed)` and any other refusal into `Excluded(InvalidMessage)`.
- **A level's value** is `size × price × 10^e` when `e` is zero or more,
  exact, and `size × price ÷ 10^−e` when it is below, rounded against the
  taker: down when the taker receives quote (a sale into the bids), up when
  the taker pays it (a purchase from the asks). Each level, and the part
  taken of one, is valued on its own; products are held in 256 bits, and a
  value or a sum past 128 bits is `QuoteError::Overflow`.
- **The four walks** (private to `book.rs`) settle a side on an order: a
  whole number of size steps (the step applies to the order's total) never
  above the side's reach, its sizes' sum stepped down. Taking an order
  walks from the best level, each whole until the last, which gives what is
  still missing. Selling a fixed base steps it down and buying one steps it
  up, each capped at the reach. Buying for a quote budget takes the most
  base the asks give for it, stepped down; selling for a quote target the
  least base the bids pay it for, stepped up and capped at the reach. A walk
  gives the order, its value, the levels touched and whether the side ran
  out (the reach was the lesser, the whole side costs less than the budget,
  or the order's value is under the target). It allocates nothing, reads a
  level at most twice and may give an order of zero.
- **`BookSnapshot::quote_with(&QuoteRequest, &VenueFee)`** turns a walk into
  a **`BookQuote`**: `amount_in`, `amount_out`, the `FeeCharge`, the `Fill`
  and the `steps` (levels touched). It is pure and never panics. Selling
  `ExactIn` or buying `ExactOut` fixes base; the other two fix quote. The
  fee sits on `paid_in.side_for(side)` and is worked out once, on that
  side's traded amount, rounded as the fee's `rounds` says (`of_up` or
  `of_down`). A fee on the fixed end moves the walk's input: `ExactIn(x)`
  with the fee on the input walks `value_within(x)`, a budget left room for
  the fee, and `ExactOut(y)` with it on the output walks `value_to_net(y)`,
  a target grown to net it (each `_down` when the fee rounds down;
  `value_to_net` giving no answer is `Overflow`); otherwise the walk is
  given the request. A fee on the input is added to
  `amount_in`, one on the output taken from `amount_out`, so a fee in base
  leaves the base amount off the size step. The minimums apply to the order
  and its value before any fee: an order of zero or under `min_size` is
  `BelowMinimum` in base with `min` the smallest size that passes
  (`min_size` stepped up, at least one step); then a value under
  `min_value` is `BelowMinimum` in quote; then an answer amount of zero is
  `BelowMinimum` of one unit in its token. An empty side is `EmptyBook`
  before any minimum. A side that ran out is `Partial(DepthLimit)` when it
  holds at least `depth_limit` levels, else `Partial(BookExhausted)`. The
  error given is the first found in this order: `ZeroAmount`, `EmptyBook`,
  `BelowMinimum`, `Overflow`, save a sum past 128 bits before a minimum can
  be judged, which is `Overflow`.
- **A book's `Quote`** (`book.rs`) returns the snapshot's own `market`,
  `version`, `received` and `venue_time`. Its `quote` gives `ZeroAmount` for a
  zero request, then `FeeUnknown` when `CostState::venue_fee` has no fee for the
  market, then calls `quote_with` with that fee and returns any error it gives.
  The answer is the snapshot's market and version with the `BookQuote`'s
  amounts, fill, fee and steps, and `Costs::NONE`, since an exchange has no
  chain fee and no tip. It ignores the request's `now`. `Snapshot` implements
  `Quote` by passing each call to its variant.
- **`MarketState`** (`state.rs`) is what the node holds for one market:
  `Syncing { since }`, `Live { snapshot, since }` or
  `Excluded { reason, since }`. Only `Live` holds a copy, an
  `Arc<Snapshot>` never changed after it is built, so a live market with no
  copy, or a set-aside one with an old copy, cannot be written. `since` is
  when the market entered its status, not when it last changed: a live
  market on its thousandth copy keeps the `since` of its first, and a change
  of reason is a change of status with a new `since`. The state store
  stamps it. `status()` gives the `Status`, `since()` the time, and
  `snapshot()` the copy, `Some` only when live.
- **`Publish`** is the update an adapter hands the state store: `Syncing`,
  `Live(Arc<Snapshot>)` or `Excluded(Reason)`. It carries no `since`.
- **`Adapter`** (`adapter.rs`) is the trait every venue's adapter
  implements, one method, `run(self, ctx: TaskContext)`, returning a
  sendable future of `Result<(), AdapterError>`. It has no `venue()` or
  `markets()`, since the supervisor has both from the manifest. `run`
  connects, loads, follows the venue and rebuilds a copy it can no longer
  follow; it returns only when told to stop (`Ok(())`) or on an error it
  cannot recover from; once its stop has fired it returns `Ok(())` within
  the deadline the runtime gives; and while it runs it is the only writer
  of its markets' state. Placing orders is not on this trait.

The node keeps no float. Clippy denies float arithmetic for the whole
crate (`node/Cargo.toml`), and a line outside the model may allow it only
with a written reason, which the crate requires of every allow; inside
the model the lint is forbidden, so no line can allow it. Clippy cannot
refuse a float *type* (its `disallowed-types` does not fire on `f64`), so
the `node-no-float-types` lint hook fails on the words `f32` or `f64`, or
a number suffixed with either, in a node source line before any `//`
comment. Neither catches a float that never names its type, such as an
unsuffixed literal handed to a library. The supervisor's random wait is
integer arithmetic for the same reason.

Inside the model a forgotten check fails lint: Clippy refuses integer
arithmetic that could overflow and every `as` conversion, so a sum is a
checked call and a conversion a `try_from`, and refuses `unwrap`,
`expect`, indexing, `panic!`, `todo!`, `unimplemented!` and
`unreachable!`. A test module may allow them with a
written reason, since a test panics to fail. No model type is
serialized.

## The manifest in memory

The manifest lasts in the database; the running node holds a checked copy
in memory (`node/src/manifest/`), built once at start and again at each
reload, never changed in place and never written back. It is shared as
`Arc<Manifest>`, and every type in it has public fields, so a test builds
any manifest by hand from `Manifest::for_test()`, an empty one at revision
0, with no rows and no database. The same lints as the model's hold there.

- **`Manifest`**: its `revision`; the `chains` and `venues` a switched-on
  market leads to, and nothing more; the hand `fees` and the `retention`
  rules, sorted by venue, then by market or by age; and `left_out`, the
  fee and retention rows dropped because their venue's exchange is one
  this binary does not know.
- **`ChainSpec`**: the chain's kind (EVM or Solana), its chain id, its
  confirmations and undo depth, its poll interval (unset stays unset: the
  default is the EVM client's), its data fee (none, or OP Stack's) and its
  gas asset.
- **`VenueSpec`**: everything one adapter is given, defaults already
  applied: its exchange, its chain, its named contracts, its depth and
  reconcile interval, and its `markets`, those that are on, in id order,
  never empty.
- **`MarketSpec`**: the market's id and its base and quote tokens. On an
  exchange the two decimals are the market row's; on a pool they are the
  token rows', and `pool` holds the pool's address and its two tokens'.
  A `uniswap-v4` pool, and no other, also carries its key's fee and tick
  spacing; that fee is the pool's identity and stays a plain number, not
  a `FeeRate`.

Two questions are asked of it. A market's **hand fee** is its own fee row
if it has one, else its venue's, else none, and the fee is then read from
the exchange; a `HandFee` keeps its row's `created_at`, when it was set. A
venue **records raw** messages unless a retention rule
that applies to it, at 0 days, keeps less than everything; the rules that
apply are the venue's own if it has any, else those with no venue.

**Addresses** are parsed once, there, and no adapter parses address text. An
address is an EVM address (`0x` and 40 lower-case hex digits), an EVM word such
as a Uniswap v4 pool id (`0x` and 64), or a Solana address (base58 text of
exactly 32 bytes). Any other text is refused, never a panic, and each prints as
the spelling it was parsed from. A Uniswap v4 pool's id is the Keccak-256 hash
of its key's five 32-byte words: the two token addresses, the numerically lower
first, the fee, the tick spacing and a zero hook address. Native ETH is the zero
address, valid there, and sorts first.

**The lines.** `Manifest::log_lines` returns what a load prints, in order:
a `manifest row left out` line per entry of `left_out`, at warn; a
`market` line per market that is on, in id order, a pool market's with
its `address`; then `manifest loaded`, with the revision and the counts,
at warn when no market is on. It prints nothing itself; the start prints them.

**The load** (`node/src/manifest/store.rs`) connects and reads inside 10
seconds, then validates, which does no I/O. `read` takes the seven tables and
the revision in one read-only transaction at repeatable read, so a change
committed meanwhile is seen whole or not at all; the revision is the highest
`manifest_change.id`, 0 with none. The load never migrates: a database without
the manifest tables is a failed load like any other. It fails as `Database`,
with the database error's own text (which names no secret) or
`timed out after 10 seconds`, or as `Refused`, with the revision read and one
line per violation.

**At start** the node loads during setup, with no retry. A failed load writes
`manifest refused` at error, with `rev` (left out when the database was not
read) and `errors` (cut to 50), then `fatal` with
`the manifest could not be loaded`, and exits 2. A good load is handed on: the
cost board's `set_manifest`, then a publish on the `manifest` topic ("Topics"),
whose one owner is the loader and from which the writer reads a venue's kind.
After `started` and the `setting` lines it prints `setting unused` for each
RPC variable that names no chain in the manifest, then the lines above. The
hand-on and the printing are one function each, for the reload to run again.

**The comparison.** A reload restarts only the ingest tasks whose input changed,
so `manifest::diff` compares two manifests task by task
(`node/src/manifest/diff.rs`, pure code). `ingest_inputs` names each task's
input, its chain's `ChainSpec` if it has one and its `VenueSpec`s in id order: a
venue with no chain (an exchange) is its own task, `ingest:<venue id>`; so is a
venue on a Solana chain, with its chain's specification; the venues on one EVM
chain share one task, `ingest:<chain name>`. Two tasks that would take one id,
an EVM chain named like a venue with its own task, are an error naming the id;
the caller's line is `two tasks would be named <id>`. `diff` lists, each in id
order, the tasks to `stop` (only in the old), to `start` (only in the new) and
to `restart` (in both, input different); a task in both with equal input is
untouched. `fees` and `retention` say whether those lists differ. The revision
and `left_out` are part of no input, so a change only to them restarts nothing.

## The manifest rows

One function, `validate`, decides whether a manifest is valid; the start's load
calls it, and a reload, every command and the import will. It is
handed **`ManifestRows`** (`node/src/manifest/rows.rs`): the revision, passed
through and judged by no rule, and one list per table, whose order means
nothing. A row holds every column of its table under the column's name, as
stored: text is a `String`, a column that may be unset an `Option`, the numbers
stay signed (`i16`, `i32`, `i64`) and a yes-or-no is a `bool`, so a negative
value is reported by its rule rather than refused by a type. No row holds an id
type. A venue's `contracts` is a map of name to address text; the read turns an
entry whose value is not text into its JSON type, a space and its JSON
(`number 7`), which no address spelling has, so `V2` refuses it. Of the
`created_at` columns only the fee row's is kept, for the hand fee's time.

**The violation.** What is wrong is a list of `Violation`s, each a `Rule`
(the design's ids: `V1`, `V2`, `V5`, `V7` to `V16`, `V24`, `V25`), a table,
a key naming the row and a text, printed as one line:

```text
error: V12: market aerodrome-base:0x…: a pool market states decimals
```

The key is an asset's symbol, a chain's or a venue's name, a token as
`EURC@base`, a market's id, a fee row's market (or its venue when it has none),
and a retention row as `kraken/7` (`*/7` with no venue). Every violation is
returned, sorted by table (asset, chain, token, venue, market, fee, retention),
then key, then rule number. One mistake gives one line: a row failing a rule
about its own shape is not judged by the rules that build on it, and a row
naming a row that is not sound (an asset or chain of the wrong shape, a venue
whose name is not derived, a market whose id is not) is reported for the
reference alone. The text may quote the row; the manifest holds no secret and no
URL.

**The every-row pass** (`node/src/manifest/validate.rs`) is the first of
two, the rules that hold for every row, switched on or not. It reads no
database, network, environment or clock, and logs nothing.

- **`V1`**: every check migration 1 states, repeated in code with one text
  per check (`contracts_is_object` excepted: a row's contracts is
  already a map). A venue's name is its exchange, or its exchange, a hyphen
  and its chain (`name_is_derived`), and a market's id names its own venue
  (`id_is_derived`).
- **`V2`**: an address is spelled as its chain's kind requires, for a token,
  a market and a contract entry: on `evm`, `0x` and 40 lower-case hex digits,
  or 64 for a `uniswap-v4` market; on `solana`, base58 of exactly 32 bytes.
  It is skipped where the chain's kind, or a market's exchange, is one this
  binary does not know.
- **`V5`**: a fee row's venue has no chain; a pool's fee is read from the
  pool.
- **`V7`**: a retention row's venue has no chain, its `keep` is `all`,
  `cuts` or `none`, and `cuts_every_secs` is set only with `cuts`.
- **`V8`**: retention never keeps more of older data. One venue's rows,
  and apart from them the rows with no venue, in order of `after_days`,
  each keep the same as the one before or less: `all`, then `cuts` with no
  interval, then `cuts` at an interval, smaller first, then `none`. The
  later row is reported.

Whether an exchange, a chain kind or a data-fee word is known is not judged
here, so an older binary starts beside a row it never loads; those rules are
the second pass's. The pass's tests and a container test share one table of
cases, so each `V1` line is held both to its text and to the migration
refusing the same rows by the check's name.

**`validate`** (`validate(rows, rpc_chains)`, the one function) runs the
every-row pass, then the switched-on pass (`node/src/manifest/validate/on.rs`),
and returns every violation of both, sorted as above, or with none the
`Manifest`. An empty list of violations means rows that broke no rule still did
not convert, a fault in the binary. `rpc_chains`, the chains that have an RPC
variable, is the one fact about its surroundings it is told. A row the every-row
pass reported is not judged again, nor is a rule that builds on it: a market is
judged only on a venue whose exchange, chain and chain kind are known and fit,
and a pool id only from token rows and an address that are sound.

**What is judged.** A market is **on** when it and its venue are active. A
market is judged when it is on, and a venue or a chain when a market that is on
leads to it; a token row is read then, for `V12` and `V13`. An active venue with
no market on counts as off. All else is the every-row pass's alone, so a venue
that is off may name an exchange this binary does not know, and a chain nothing
uses may have an unknown kind.

- **`V9`**: a venue's exchange is one this binary knows.
- **`V10`**: a chain's kind is `evm` or `solana`; `chain_id` is set on `evm`
  and unset on `solana`.
- **`V24`**: `data_fee` is `none` or `op_stack`, and `none` on `solana`.
- **`V25`**: `poll_secs` is unset on `solana`.
- **`V11`**: the exchange fits the chain: `orca` on `solana`; `uniswap-v3`,
  `uniswap-v4` and `aerodrome` on `evm`; `kraken` and `coinbase` on none.
- **`V12`**: on a venue with a chain, a market has an address, no decimals and
  a token row on that chain for its base and its quote; on one with none, no
  address and both decimals.
- **`V13`**: a `uniswap-v4` market has both key columns, `key_fee` at most
  1,000,000 and `key_tick_spacing` at most 32,767 (v4-core's limits), and its
  address is the pool id of its tokens' addresses and its key. The limits are
  judged first, and a key past one gets no pool id line. A key on any other
  exchange is refused. The lower bounds are `V1`'s.
- **`V14`**: a venue's `contracts` holds exactly the names its exchange needs,
  one table in the module (`contract_names`): `uniswap-v3` `factory`,
  `quoter`, `tick_lens`; `uniswap-v4` `pool_manager`, `state_view`, `quoter`;
  `aerodrome` `factory`, `quoter`; the rest none.
- **`V15`**: `depth` is set only on `kraken`, at 10, 25, 100, 500 or 1000;
  `reconcile_secs` is unset on `kraken` and `coinbase`.
- **`V16`**: a chain in use has an RPC variable.

There is no `V17`: two active markets with one pair on one venue have one id,
which `V1` refuses. No rule needs the network; those checks are each adapter's,
when it starts a market.

**The build.** `chains` and `venues` hold only what a market that is on leads
to, a venue's markets in id order. Defaults are applied there: Kraken's `depth`
is 100; `reconcile_secs` is 60 on `orca` and 300 on an EVM venue. A pool
market's decimals and token addresses are its token rows', and its `v4_key` is
set on `uniswap-v4` alone. `fees` and `retention` keep every row whose venue's
exchange is known, on or off, and the retention rows with no venue. A fee or
retention row whose venue's exchange is unknown is named in `left_out` instead,
not refused.

## The cost board

`node/src/cost/` holds the one `CostBoard`, the node's current fees and
chain costs. `current()` hands out the current `Arc<CostState>`. Each fee
or chain writer replaces one part and publishes a new state that shares the
other part's `Arc`, and `set_manifest` rebuilds both, so a reader never
sees a half-written state and a state already handed out never changes. One
standard-library mutex guards the inputs and the current state together;
it is never held across an await, and a poisoned lock is recovered.

There are four writers: `set_manifest(manifest)`, which the manifest loader
calls at the start's load and will at each reload; and, with no caller yet,
`set_venue_fees(readings)`, for a fee task after a good read;
`set_stored_fees(readings)`, for the stored read; and
`set_chain_costs(entries)`, for a chain task. A fee writer hands in a
`FeeReading` (a rate and when it was read) per market. The last three
replace the entries they name and leave every other market's alone. The
board holds listed markets only: `set_manifest` drops every entry and kept
reading of a market no longer listed, and a write naming a market that is
not listed, or of the wrong kind, is dropped and counted
(`dropped_writes`), not an error. So the stored read must follow the first
`set_manifest`, and a market a later reload newly lists has no stored
reading until the stored read runs again. A chain writer hands in a
market's `Costs` only once every part that applies is known.

After each fee write the board works the table out again, in one function with
no clock and no I/O. An exchange market's fee is the first of: its hand fee (the
market's own row, else its venue's), with `source` `Setting` and `observed` the
fee row's `created_at`, so the board reads no clock; the exchange's last reading
in this run, however old; and the stored reading. A reading from this run beats
a stored one whatever their times, and a reading under a setting is kept, so
removing the setting at a reload shows it at once. A market with none of the
three has no entry. `paid_in` and `rounds` come from the exchange's `fee_terms`.

## The load counters

`node/src/load/` holds how busy and how late each venue is. The state store
records into it inside `publish`, so no adapter carries telemetry code, and
the heartbeat reads it ("The venue lines and falling behind").

- **The histogram** counts durations in microseconds in 105 fixed buckets,
  from 1 microsecond to 60 seconds, four to each doubling. A value under
  1 microsecond lands in the first bucket and one over 60 seconds in the
  last. Each bucket is one atomic number, so recording takes no lock. A
  take reads each bucket and zeroes it, one after another, so a value
  recorded meanwhile lands in this take or the next, never both. From a
  take, the 99th percentile is the top of the first bucket at or under
  which 99 in 100 of the values fall, at most about a fifth above the true
  value up to 60 seconds; a value over 60 seconds reads as 60 seconds. It
  is `None` when the take holds nothing. It reads in microseconds, or in
  whole milliseconds rounded up, so a lag under 1 ms is 1.
- **The per-venue counters** are one set per venue instance, shared by every
  market of the venue: a total of updates, a total of resyncs, and histograms of
  update lag and venue lag. `venue_load()` returns the store's side,
  `VenueLoad`, which is cloned to each market and only records, and the
  heartbeat's side, `VenueLoadReader`, which is not `Clone` and takes with
  `&mut`, so only its one holder takes. The totals are `Total`s, which can only
  be added to and read; the heartbeat subtracts the total it last printed.
- **A live copy** (`record_live`) adds an update, an update lag of the
  publish's clock reading less the copy's `received`, and, when the copy
  has a venue time, a venue lag of `received` less that time. Both are
  wall-clock microseconds through `UnixMicros::since`, so a negative lag
  counts as zero. A change into syncing (`record_resync`) adds a resync.
- **The status counts** are three gauges, live, syncing and excluded. The
  store counts each market's first state as syncing when it adds the
  market, at build or at a reload, and each change of status inside
  `publish` (`record_status`), adding the new status before taking off
  the old. A market a reload removes is published as excluded, then taken
  off the counts (`record_removed`); a writer outliving the reload records
  no load through the removed entry.

## The state store

`node/src/state/` holds the one current copy of every market. An adapter
publishes a new copy; each reader is woken to read the latest state and never
receives every update. Setup builds the store over the loaded manifest's
markets and the supervisor hands each run its handle, but no adapter publishes
yet, and a reload does not yet change the store's markets.

- **The store**, `StateStore`, shared as `Arc<StateStore>`, is built once in
  setup, once the manifest is loaded and before any task starts, from the
  markets it turns on, each with its venue's load counters (one set per venue).
  No `Node Started` record is sent yet; the build that sends it sends it before
  the store, so that one keeps the first `seq`. Each market's entry holds a
  topic of its `MarketState`, its venue, its load counters, and the writer's
  side (the generation, the count, the rebuild check's notes) behind the
  market's own lock, so a publish on one market never waits for one on another;
  the only locks they share are the record queue's and the logger's, taken on a
  change of status. A market's first state is `Syncing`, its `since` one clock
  reading for every market, with one status record (`previous` none) and no
  line.
- **The handle**, `StateWriter`, is built by the supervisor for each run of a
  task from the markets it owns, and is in the run's context as `state`; it
  reaches them without the store's map. Its `publish`, `next_version` and
  `new_generation` panic, in every build, for a market it does not own, which
  the supervisor's guard turns into a failed task. Once a run has ended,
  however it ended, the supervisor ends its handle and then calls
  `task_ended`, which publishes each market not already excluded as
  `Excluded(Disconnected)`; one already excluded keeps its reason and its
  time. A clone of an ended handle that is still running (a task it spawned)
  publishes nothing, and its labels move no count or generation. Two clones
  publishing one market may publish out of label order; an adapter doing so
  owns the order.
- **A publish** never waits and returns nothing. It reads the clock once; then,
  under the market's lock, compares the statuses (a change of reason is a
  change), stamps `since` on a change and keeps it otherwise, replaces the
  topic's value, and on a change sends the status record (`at` the new
  `since`) and writes `market status`; then counts the load: a live copy adds
  an update and its lags, a change into syncing a resync. The status a market
  already has changes nothing and wakes nobody, but a live copy on a live
  market replaces the copy and keeps `since`. A record the queue refuses is
  its drop: the state still changes and the line is still written.
- **The labels**: a market has no generation until its first `new_generation`
  (generation 0, count 0); each later one returns the next generation, count
  0, and `next_version` the current generation and the next count. A
  `next_version` before any `new_generation` in this run of the node, and a
  generation or count that would run out, panics.
- **The rebuild check**: a change into syncing, or into excluded for any
  reason but `Halted`, and a `task_ended` naming the market, mark it for a
  rebuild, so its next live copy must carry a higher generation than the last
  live copy did; every live copy must carry the current generation. A copy
  breaking either is not published, and the call panics. A halted market goes
  live again in the same generation.
- **Reading**: `subscribe` returns a `MarketReader` on the messaging module's
  generic reader, or `None` for a market the store does not have; `latest`
  copies the state now and marks it seen, and `changed` waits for a newer one,
  returning `MarketGone` once the entry is gone. `get` is a one-off read.
- **The map** of markets sits behind a lock taken by `subscribe`, `get`,
  `markets`, `market_set`, `writer`, `task_ended` and a reload, never by a
  publish.
  `markets` lists the current set, and `watch_markets` returns a
  `MarketsReader`, whose `changed` waits for the next reload that adds or
  removes a market and returns the new set. A reader calls `watch_markets`
  before `markets`, since the other order misses a reload between the two.
- **A reload**: the supervisor's one call, `reload`, names the markets added,
  each with its venue's load counters, and the markets removed; it is made
  after the removed markets' tasks have ended and before any new task starts,
  and a reader sees the whole change at once. A removed market is published
  as `Excluded(Removed)` through the usual publish, record and line included,
  and its entry then goes: `subscribe` and `get` return nothing, and a reader
  still held gets that last state, then `MarketGone` once the task's writer is
  dropped. An added market starts as at start: `Syncing` since the reload, one
  record and no line, its `previous` none, or `Excluded(Removed)` when it was
  removed earlier in this run. The store keeps a removed market's writer side
  (its generation, last live copy and rebuild mark) for the rest of the run,
  so the next `new_generation` follows it. A market the reload does not name
  is not touched.
- **The sampler**, `state::sampler`, is one task for every venue; no adapter
  samples. Every `DROPSET_NODE_SAMPLE_SECS`, the first tick one interval after
  it starts and a late tick followed by one full interval with no catch-up, it
  reads the clock once, lists the store's `markets` and `get`s each, and sends
  one `Sample` record per live book, moved or not, every sample of a tick
  sharing that `at`; a reload's added and removed markets show from the next
  tick. A missing sample means not live or dropped, never quiet; a pool sends no
  sample. It never touches the database, shares each copy's level lists rather
  than copying them, and leaves a refused send to the queue's drop. It is
  registered only with both `ingest` and `record` on, though the supervisor's
  start does not register it yet; it stops with ingest, makes no last sample,
  and ends `Ok` on its stop.
- **Reading many markets**: `market_set` returns one `MarketSetReader` over
  the markets named, leaving out any the store does not have. Its `changed`
  waits until at least one of them was published since it last returned, then
  lists each such market once, however many times it was published; its
  `latest` copies one market's state now, or nothing for a market not in the
  set or gone. Each market keeps a flag per set reader over it, which a
  publish raises after replacing the value, under the market's own lock,
  waking the reader; nothing waits on the reader (the wake, like the topic's
  own channel, takes only its library's brief internal lock), and a slow
  reader owes at most one flag per market. A publish that changes nothing
  flags nobody, and a dropped reader stops being flagged. A market a reload
  removes is listed once more and marked gone for good, so `latest` returns
  nothing for it even when a writer still holding its old entry publishes
  again. A market a reload adds is in no earlier set: a reader watches
  `watch_markets` and asks for a new set.

## The EVM chain client

`node/src/evm/` holds the listening side of the EVM chain client as plain
values; nothing calls them yet, and the connection that feeds them (the
websocket, `subscribe`, the per-stream queue, the height poll) is built on top.
A pool's logs arrive pushed over a websocket, in order, with no sequence
number; the newest blocks can be replaced (a reorg), and the provider then sends
the replaced block's logs again marked removed. The module keeps the model's
lint rules (no overflow, no `as`, no panic). Its address, hash and byte types
come from `alloy-primitives`, the node's one EVM dependency, with no features;
that crate's 256-bit integer is the model's `ruint`, one copy.

- **The stream types.** A block is named only by a `BlockRef` (number and hash),
  since two rival blocks can share a number. A `ChainLog` carries the log object
  it was parsed from, as received (`raw`). A stream delivers `Log`, `Removed`
  and, always last, `Lost` with a cause (`Disconnected`, `Failover`,
  `OutOfOrder`, `Invalid`, `Stalled`, `Lagged`, `Shutdown`), which every
  consumer treats alike: exclude the market, then resync. A `LogFilter` refuses
  an empty address list.
- **`ChainLog::parse`** reads one log object of a logs notification and its
  `removed` flag. A pending log (no block hash, block number or log index), a
  message that does not parse, one with more than four topics, or one over 4 MB
  is `Invalid`.
- **`StreamOrder`** accepts the first log anywhere, then only a log of the
  filter's addresses that sorts strictly after the last by (block number, log
  index), with the same hash at the same number; else `OutOfOrder`. A removed
  log moves the expected position back to the start of its block (the lowest,
  over a run of them), after which that block is accepted again only with a new
  hash, so a stale repeat of a removed log is `OutOfOrder`. It never moves the
  position forward, since a replaced block without a pool log sends none.
- **`HeightWatch`** takes the chain height the caller polls. A rise is
  `Rising`; a run of `stall_polls` flat polls is `Stalled`, and the caller moves
  to the next endpoint. If that endpoint's first height is no higher, the chain
  itself is `Halted` (and `status()` says since when), until a height above the
  halted one, `Resumed`.
- **`UndoBuffer`** holds a market's state after each block in which it changed,
  `depth` blocks of the chain back (from the chain's settings, no default),
  always keeping one older entry as the floor. A removed log rolls back to the
  newest state before its block: `AlreadyDone` when nothing is at or above it,
  `Mismatch` when the entry there has another hash, `TooDeep` when no state from
  before it is held.

A model test drives random chain histories, with reorgs past the depth and
repeated (stale ones included) and dropped messages, through the order check and
the buffer, and requires the state to match the chain after every message or a
resync to be signalled. After a dropped message a difference can pass unseen, so
a history is checked only up to its first drop.

## The supervisor

`node/src/supervisor/` holds the supervisor's decisions as pure code and the
loop that carries them out on the `tokio` runtime. `main` runs the loop on its
own thread, never spawned, with no task kind registered yet, so it supervises
nothing but writes the heartbeat and the health file. Each task
(`ingest:<name>`, `refresher:<name>`, `writer`, `sampler`) is in one of four
states:

| State     | Meaning                                                    |
| --------- | ---------------------------------------------------------- |
| `Running` | started and not yet ended, including after a stop is asked |
| `Backoff` | it failed and a restart is scheduled                       |
| `Parked`  | it failed with a `Config` or `Auth` error; no restart      |
| `Stopped` | ended or dropped after a stop, or a run-once task finished |

A task's name is 1 to 40 characters: a lower-case letter, then lower-case
letters and digits with single hyphens between runs (`kraken`,
`uniswap-v3-base`, `base`), the shape of every venue id and chain name.
`TaskId::new` refuses any other non-empty name with `NameMalformed` (an empty
one is `NameMissing`) and lower-cases nothing; a venue id's or chain name's
text fits the shape, so it is never refused. It takes text, not a `VenueId` or
a `ChainName`, which keeps the task id free of the manifest's types. The one
colon in an id is the one after its kind, which the loop's kind check reads.

A failure is an `AdapterError` returned, a panic, or a return from a
task meant to run for good. On a failure the task's markets are
excluded first, then the task spec's own failure call runs if it has
one (the writer's, "The writer"), then one line is logged, then the
restart is scheduled. Only an ingest
task or a refresher returning `Config` or `Auth` parks; a reload, or a
node restart, tries every parked task again, with its count of failures
in a row set back to zero. Once a stop is asked, however a task ends is
`Stopped`, with no failure line and no restart, and no market excluded
unless a plan stopped the task (below).

The wait before a restart is 1 second, doubling with each failure in a
row up to 60, plus a random 0 to 25 percent; nothing is taken off. A
run that lasts at least 120 seconds sets the count of failures in a row
back to zero.
There is no limit on restarts, and the node keeps a total of restarts
made that is never reset.

The loop owns every task. It calls a task's `run` inside the spawned
task, so a panic there is caught like any other, and every run sees
its own id as a task-local value. Each task gets a stop handle, a
child of its kind's, which is a child of the node's. A stop asked
while a task waits to restart stops the task at once.

A handle reaches the running loop. Its apply call, for the reload to
make, carries out a plan of tasks to stop, to start and to replace in
one step of the loop, so a stop of the node lands before it or after it,
never inside it, and answers once the loop has taken it, without waiting
for any task to end. A task waiting to restart or parked stops at once;
a running one is told, and aborted with one `task stop overran` line if
it has not ended within 2 seconds, stage 2's deadline. Once it has ended
its markets are excluded and the loop forgets it, so its id can be
started again. A start adds and starts a task with no failures in a row,
leaving out an id already held or a spec whose kind is not its id's. A
replacement starts, with a stop handle of its own, once the old run has
ended, at once for a task waiting or parked; one of an id not held is a
start, and a later plan's stop or replace of a task still ending drops
or swaps the replacement. The plan's stops, starts and replacements
write no line of their own, but each sends its task-state records. Every
apply also starts again each parked task the plan does not name, from
zero failures in a row, and names it in its answer. Once the node's stop
is asked the call does nothing and answers so, and a replacement whose
old run ends after it never starts. Its begin-stop call, the node's
first act on a stop, ends the heartbeat and the health file's timer and
counts a stop as asked of every task without telling any of them: a task
waiting to restart or parked is stopped at once, and a running one is
`Stopped` however it later ends, so nothing restarts from `stopping` on.
Its stage call stops every task of the named kinds, waits up to a
deadline, aborts the rest and returns their ids. Its counts of
`Running`, `Backoff` and `Parked` tasks and of restarts are read without
a lock. Excluding markets, writing the
`task …` lines and sending one task-state record per transition go
through traits; the lines are written to the node's log ("What it
prints"), and the other two are not yet written.

A panic unwinds: the node crate fails to compile with `panic = "abort"`, since
an abort would end the whole node where the supervisor restarts one task. The
panic hook (`supervisor/panic_hook.rs`, installed first in `main`) replaces
Rust's own and writes nothing to standard error. Until the log scrubber exists,
it keeps none of a task panic's message. Inside a supervised task it notes the
location (file, line, column) and the message, scrubbed and then cut to 300
characters, and the `task panicked` line carries both beside the failure count
and the wait, each left out when empty ("What it prints"). Anywhere else it
writes one `fatal` line with the location and exit code 101, the code Rust exits
with when `main` panics. A panic inside the hook aborts the node with Rust's own
message on standard error; a second panic while one unwinds reaches the hook
first, then aborts.

## Topics and commands

`node/src/messaging/` holds how the node's modules message each other:
by design they send messages rather than call each other. There are four
kinds of message:

- A **topic** is a value that changes: one latest value, one owner that
  may publish it, and any task may read it. A reader that falls behind
  skips to the newest and never gets a backlog.
- A **record** is a fact sent down the record queue to storage, never
  read back in the process (see "The records").
- A **command** is one module asking one other to act, through a
  bounded inbox.
- A **reply** is the answer to one command, sent once, to the asker.

### Topics

Every topic is read through one generic reader. Its first read returns
the value now; after that it waits for a value newer than the last one
it saw, so a reader busy through five publishes wakes once, with the
fifth. Publishing never waits, whether or not anyone reads, and no
reader can make it wait. A topic always has a value, and its value is
cheap to copy. The runtime owns each topic and lends its writing end to
each run of the owning task, so a reader outlives the owner's restarts.
Once the topic is gone for good, the reader's wait returns `Closed`.

Every task reaches every topic through one handle, `Topics`, in its
context as `topics`. The supervisor builds it once, before any task
starts. It holds no logic and hands out no writing end: each method
hands back a reader the owner makes or copies, which has seen the value
now, so a run started long after the handle was built still waits for
the next change. The PR that first builds a topic or a command adds its
row here.

| Topic          | Method                              | Owner                                             | Readers                         |
| -------------- | ----------------------------------- | ------------------------------------------------- | ------------------------------- |
| `Storage`      | `storage()`                         | the writer (the supervisor when the writer fails) | any task                        |
| `manifest`     | `manifest()`                        | the manifest loader                               | any task; the writer's kind map |
| a market       | `market(id)`, `market_set(markets)` | the state store                                   | any task                        |
| the market set | `markets()`                         | the state store                                   | any task                        |

A market's topic is its `MarketState`. `market` returns the store's
`MarketReader` for one market, or nothing for one the store does not have;
`market_set` returns one `MarketSetReader` over many, which wakes once when
any of them is published and lists which (see "The state store"). `markets`
returns the store's `MarketsReader`, whose `changed` returns the new list
after a reload that adds or removes a market.

The `manifest` topic's value is the current `Arc<Manifest>`, the empty
manifest until the start's load publishes, which is before any task runs.

### Commands and replies

A command goes in the receiver's **inbox**, a bounded queue with one receiver.
The runtime is to build each inbox once, at start, with a capacity the design
that owns it names (there is no default), and give a sender only to the tasks
named for it. A send never waits: it returns once the inbox holds the command,
or hands the command back as refused, `Full` or `Closed`, and nothing retries it
for the sender. The receiver takes commands in the order they were sent, each
stamped with the time of its send, so it can refuse a stale one. A command is
never called an instruction, so it is not confused with a Solana instruction.

A command that wants an answer carries a `Reply`; one without wants none.
Answering consumes the reply, never waits, and is not an error when the asker
has gone. Every wait for a reply has a deadline, and past it the asker gets
`TimedOut`. A reply dropped unanswered wakes the asker at once with `Dropped`,
so a dead receiver never leaves an asker hanging.

The runtime is to own each inbox and lend it to every run of the receiving task,
one run at a time, so the inbox outlives a run. Once a run's task has finished,
the runtime empties the inbox with one call: each waiting asker gets `Dropped`,
and a restarted receiver never acts on a command from before it failed. An inbox
keeps two totals never reset, commands sent and commands refused, and reports
its depth.

Something that must never be refused is a topic the receiver reads, not an inbox
entry, and its acknowledgement is a second topic the receiver publishes with its
own state.

No inbox exists yet, so the runtime's building, lending and emptying of one is
not yet written. Each inbox is listed here with its receiver, senders, capacity
and command:

| Inbox | Receiver | Senders | Capacity | Command |
| ----- | -------- | ------- | -------- | ------- |

## The records

`node/src/records/` holds what the node sends to storage and the queue it goes
down. Setup builds the queue and the writer takes from it ("The writer"); no
task sends a record yet.

- **The stamp** wraps each record as a `Stamped`. The sender sets `run` to the
  run's start, the same on every record of a run, and `seq` from 1 in each run,
  one higher per send. `(run, seq)` is a stored record's unique key. Setup
  reads the clock once for `run`, and the storage signal starts at that same
  moment.
- **The kinds** are `Node` (started or stopped, with the crate's version and
  the build commit, both filled from the binary by `Record::node`); `Status`
  (a market's new status and the one before it, `None` on its first in a
  run); `Raw` (one message exactly as the venue sent it, with no field saying
  whether the venue is an exchange or a chain); `Sample` (a copy of one book
  taken by the sampler: `at` when it took it, the copy's own `received` and
  `venue_time`, its label and decimals, and the snapshot's bid and ask lists,
  shared and not copied); `Print` (one trade, `side` the taker's, with no fee
  field); and `Gap` (one per run of drops: exchange raw messages lost, every
  other record lost, the bytes, and the first and last `seq` and times). The
  market and venue ids and the level type are the model's.
- **The size** (`Record::size`) is the size of `Stamped` plus the length of
  everything the record holds on the heap: the raw bytes, each level list (its
  length times the size of `Level`), each string and each id's text. It counts
  lengths, not what the allocator set aside, and counts a shared part in full.
  It is a `match` with no wildcard arm, so a new kind does not compile without a
  size.
- **The queue** is one unbounded channel for every kind, plus one count of the
  bytes in it, which is the bound: `DROPSET_NODE_QUEUE_MB`, in bytes as `size`
  counts them. Each entry carries its size, so the number added to the count is
  the number later taken off. Bytes leave the count when the sink has accepted
  the batch holding the record, not when the writer takes it off the queue.
  The count is read with no lock. Setup holds the receiving end for the run.
- **The sender** (`RecordSender::send`) never waits and returns nothing. It
  measures the size, then, under one standard mutex, takes the next `seq`,
  tests the count, and either adds the size and pushes the record or drops it.
  The queue's order is therefore `seq` order, and a drop still uses up a
  `seq`. A sender is built for one task with that task's venue kind. An
  exchange's raw message is accepted only while the count plus its size is at
  most 90 percent of the bound. Every other record, a chain's raw events
  included, is accepted up to 100 percent. A send that finds the receiving end
  gone is a drop. The sender never prints a record, and a queued entry's
  `Debug` shows its `seq` and size, never the record.
- **A drop** is noted in the open run of drops, under the same lock. It counts
  the drop in `dropped_raw` (an exchange raw message) or `dropped_kept`
  (anything else) and adds its bytes; the run's `first_seq` and `last_seq` are
  the lowest and highest `seq` dropped, `from` the earliest drop time and `to`
  the last drop's, so a wall clock stepped back delays no gap. Two totals beside
  the run, records dropped and those of them kept for good, are never reset and
  are read by the heartbeat with no lock. The record's sender is told nothing.
  The first drop of a run writes one `records dropped` line, once the lock is
  let go; a later drop of the same run writes none.
- **A lost batch** (`RecordSender::batch_lost`) is the call, made through the
  writer's failure call the supervisor runs, for a batch the writer had in
  hand when it failed: its bytes come off the count and each record is noted
  as a drop by its own kind, size and `seq`, joining the same run. A raw
  message counts as `dropped_raw` only when the manifest's venue kind, which
  the writer's call passes, is an exchange. A gap record in the batch is
  passed over: it was never counted, and its run stays open for the next
  take.
- **A rejected batch** (`RecordSender::batch_rejected`) is the writer's call
  for a batch the sink refused, with the same accounting. The first since the
  last clear also writes `batch rejected`, after any `records dropped` it
  opened; a clear lets the next rejection write it again.
- **The gap** closes a run. A run has ended once it holds drops and none has
  been added for one second; `take_gap` then returns a stamped `Gap` record,
  and `take_gap_at_stop` returns it without waiting out the second, for the
  writer's last act at the stop. A gap takes the next `seq` under the lock,
  carries the run's `run`, and adds nothing to the byte count. Taking clears
  nothing: a gap never accepted leaves the run open, later drops join it, and
  the next take covers them all, so a long outage is one gap. Once the sink
  has accepted the gap, `gap_stored` clears what it carried and writes
  `records gap closed`; a drop noted after the take opens the next run, with
  its own `records dropped` line. Records between a gap's `first_seq` and
  `last_seq` may have been stored; its counts say how many were not.
- **A stored amount** goes to storage as a string of decimal digits
  (`amount_digits`), never a number, with the decimals it is read with on the
  same record, so the largest 128-bit amount survives.

## The database

`node/src/db/` opens the node's PostgreSQL database and migrates it. At start,
before the writer is registered and the pid file written, the node makes its
one opener and migrates, with no retry; a failure writes `migration refused`
and `fatal` and exits 2 before `started`. The same opener serves the manifest's
load ("The manifest in memory") and every connect of the writer's sink.

- **Opening.** The connect options are built field by field from the database
  settings; no connection URL is ever assembled. With a password set, the node
  logs in with it and uses TLS if the server offers it, without demanding it,
  since a local container offers none. With no password (always, on AWS) it logs
  in with a fresh IAM token per connection, from the AWS RDS crate's token
  generator, and TLS is required. The AWS config the token is signed with is
  loaded once, when the opener is made, so a reconnect does not reload it. The
  opener also holds the credentials it last fetched and signs each token with
  them until five minutes before they expire, so on AWS a connect calls the
  credential endpoint only when they near expiry; a failed fetch is not held. A
  refused connect keeps them, so credentials revoked early fail connects until
  that margin. The server's certificate is not verified and no certificate file
  is carried, so an attacker already inside the private network could pose as
  the database and capture a token, which works as a password for 15 minutes.
  The connect, token included, has 10 seconds; each statement has 10 seconds.
  The connection names itself `dropset-node`.
- **Secrets.** The token comes back as a secret and prints as
  redacted. Nothing in the module logs a token, a password or an AWS
  credential, and no database error's text names one; a test proves it
  for every error.
- **Migrations.** Each migration is a pair under `node/migrations/`,
  `NNNN_name.up.sql` and `NNNN_name.down.sql`, compiled into the
  binary. Migrating applies what is missing over one connection, each
  migration in its own transaction, with 60 seconds per statement. Two
  nodes migrating at once take turns on a lock: the second waits up to
  10 minutes, then finds nothing to do.
- **Refusals.** Migrating refuses, applying nothing, when the database is dirty,
  when an applied migration's file has changed, or when the database holds a
  migration the binary does not know. Every applied migration is checked before
  anything runs. The last names both versions and the line to run: "the
  database is at 7, this binary knows up to 6; run
  `dropset-node db revert --to 6` from the newer image". That line prints the
  plan; adding `--apply` runs it.
- **`dropset-node db revert --to <version>`** prints the plan and changes
  nothing: each applied migration above that version, newest first, with the
  full text of its down file, then a line saying nothing was changed. It does
  not even create the bookkeeping table. **`--apply`** after it runs those down
  files, newest first, each in its own transaction, prints one line per file it
  ran and the version the database now rests at, and exits. A down file that
  fails rolls back alone, so the database rests at that file's version, which
  the error names with the versions already reverted. A down file deletes
  whatever its up file added: reverting migration 1 drops the manifest.
- **The marked line.** A down file whose first line is the comment
  `-- revert: rows not restored` cannot give back the rows its up file removed;
  the plan prints a warning line for each one, and the seeded test compares
  only its schema, saying rows were not compared.
- **Seeds.** Every migration after the first ships a seed,
  `node/migrations/seeds/NNNN_name.seed.sql`: inserts valid for the schema
  just before that migration. They sit one directory down because SQLx reads
  every `.sql` file in `node/migrations/` as a migration. The seeded test
  migrates to the version before each one, loads its seed, records every
  table's columns, constraints, indexes, triggers and rows, goes up, comes down
  and compares, failing on any difference and naming the table. A column's type
  is compared with its length or precision, so a column widened from 32
  characters to 64 and never narrowed back fails. Functions, types and
  sequences outside a table are not compared. A missing seed fails naming the
  file to add; a seed that names no migration after the first, or inserts no
  row, fails naming itself.
- **`dropset-node db status`** prints one line: the database's highest applied
  version (0 for none), the highest this binary knows, and `match`,
  `database-behind` or `database-ahead`. It takes no lock and applies nothing.
  The deploy tool's revert keys on its exit status.
- **The `db` commands** never start the node and write no pid file. They read
  only the database variables, and `db revert` refuses like migrating does.
  Exit status: 0 on success (for `db status`, a match), 4 when `db status`
  finds the versions differ, 2 for bad settings, 3 for a command line they do
  not know, 1 for a database failure.

Migration 1 creates the eight `manifest_` tables and their checks. Migration 2
creates the four `record_` tables, which keep records for good; the writer's
`PostgresSink` fills them ("The sinks"):

- **`record_node`**: one row per start and stop of the node, with its event
  word, time, version and build.
- **`record_gap`**: one row per run of drops, with the raw, kept and byte
  counts dropped, the first and last sequence and the span of time.
- **`record_status`**: one row per change of a market's status, with its
  reason and the status and reason before it. Indexed on market and time,
  newest first.
- **`record_print`**: one row per trade at a venue, with the market's version
  (its three columns set together or not at all), the venue's time and the
  time received, the side, both amounts, their decimals and the venue's trade
  id. Indexed on market and time received, newest first. A trade id is not
  unique, since a venue can resend a trade.

Every record table is keyed by `(run, seq)`: `run` is the run's start in
microseconds, a name for the run rather than a time to read, and `seq` the
record's place in it. A row written twice meets its own key, so an insert with
`ON CONFLICT DO NOTHING` stores it once; a plain insert is refused. Each carries
`stored_at`, the time of the insert.
An amount is digits only, `0` or up to 39 digits with no leading zero, with
its decimals beside it, 0 to 36. No record table refers to the manifest: a
market is stored as its id. A word list that grows with the code (event and
status words) is checked in code; the SQL checks only each word's shape.

The SQL lint covers `node/migrations/` with one rule off there only: a
keyword used as a column name (`name`, `quote`, `at` and the like),
which PostgreSQL accepts unquoted. The database tests (`node/src/db/tests/`)
run on PostgreSQL 18 in a Docker container under `make test-postgres`
(`docs/ci.md`, "Tests (Postgres)"). The runner takes its migration set as an
argument there, so two sets stand in for two binaries: the newer set migrates,
the older refuses, the plan writes nothing, the apply reverts, and the older
set then matches and starts. Those proofs build every set on migration 1
alone, so a later migration changes none of their versions.

## The image

`node/Dockerfile` builds the image from the repo root as its context. It lives
with the crate, so it is one of the node's inputs ("The version"). It follows
the localnet images' pattern: the pinned toolchain in its own early layer,
cargo-chef so dependencies build once and cache apart from the source, and a
slim Debian runtime with certificates only.

- Both base images come from Docker Hub, pinned by the digest of their
  multi-arch index, and the image is built for ARM (`linux/arm64`). The
  runtime base also names its exact dated release; the Rust base keeps
  its major-only tag, since `rust-toolchain.toml` is the one compiler
  pin. No bot moves either pin; an ordinary task raises one. cargo-chef
  is pinned to an exact version.
- The `BUILD_COMMIT` build argument, the full commit SHA, becomes the
  start line's `<build>`.
- The node runs as the non-root `dropset` user (uid 10001), as the
  container's first process, so the host's stop signal reaches it
  directly.
- Its build caches are its own (`node-reg`, `node-git`).

Only two kinds of image exist: a staging candidate (`<version>-rc.N`,
"Staging") and a release (`<version>`). A release is a merge to main
whose prod deployment file names, as `ImageTag`, a version with no image
on Docker Hub yet. That merge builds the image from its own commit and
pushes it as `dasmac/dropset-node:<version>`, then writes the Git tag
`dropset-node-v<version>` at the commit, once, whether or not prod is
ever moved to it; a tag already at another commit fails the run. The same
run then waits for the operator's approval in the `node-prod` environment
and moves the `prod` branch to the release commit, stating the commit,
the tag and the image's digest; a commit `prod` is already at or past is
refused. A node merge that leaves the version unchanged is not a release:
its tag already has an image, so it builds nothing, asks for no approval
and leaves `prod` where it is, and main's tip gets no image between
releases. A rollback is that workflow run by hand with an earlier commit
on main, whose image must already exist: the same approval, then a forced
move (`docs/ci.md`, "11. The node image"). The image is public, so it
holds no secret or setting. It runs on AWS and is not part of the
localnet compose project; no make target builds or runs it.

## The version

The node's image is named by the node's version, so the crate states its
own `version` in `node/Cargo.toml` rather than the workspace's. The prod
stack reads the image to run from `infra/aws/deploy/node-prod.yml`, the
Git sync deployment file for the prod service stack: once the prod sync
switch on the node foundation stack is on, a push to the `prod` branch
updates the stack from that file (`infra/aws/README.md`, "The node's
service stacks"). The tag rule: its `ImageTag` parameter equals that
version, always.

A change to the node needs no version bump. A **release** is a PR that
changes the version. The bump rule: a release's new version is a plain
`MAJOR.MINOR.PATCH`, with no pre-release or build suffix, and greater than
the version at the base. A release merges only the code that was staged (the
wall, "Staging").

The **node's inputs** are `node/**`, `rust-toolchain.toml`,
`infra/aws/node-service.yml`, `infra/aws/deploy/node-prod.yml`, the root
`Cargo.toml` apart from its `members` list, and the node's own dependency
set in `Cargo.lock`: every package reachable from the node crate, by name,
version, source and checksum. A workspace crate in that set counts its
directory too. The staging deployment file is not an input. The **node code
paths**, which the image workflow builds on (`docs/ci.md`, "11. The node
image"), are `node/**`, `Cargo.lock`, the root `Cargo.toml` and
`rust-toolchain.toml`.

The `Dropset node version` check holds the tag rule, the bump rule and the
wall on every pull request and in the merge queue (`docs/ci.md`, "The node
version check"). Its `--inputs-changed` mode says whether a change touches
the node's inputs.

## Staging

The staging service stack deploys from `infra/aws/deploy/node-staging.yml`
on the `staging` branch, a pointer branch: nothing is committed to it, it is
only moved, and Git sync applies the staging file at its tip. Staging is
**held** when that tip is not a commit on main and **free** when it is. On
main the file's `ImageTag` is empty, so the service runs no task. The
session rules for taking a turn are `docs/conventions/node-staging.md`'s.

**The lease.** A PR takes staging by committing a **candidate tag** to the
staging file, the crate's version at its head plus `-rc.N` (`0.2.0-rc.1`),
and carrying the `staging` label. The `Node staging` workflow
(`node-staging.yml`, `docs/ci.md`, "12. Node staging") then builds
`dasmac/dropset-node:<candidate tag>`, points `staging` at the PR's head and
writes the **holder record**: a deployment in the `staging` environment with
the commit, the PR number, the candidate tag and the time. Before it stages
it checks that the tag is `<version>-rc.N` with N a positive integer, that
Docker Hub has no image at that tag, and that the head contains the commit
`prod` points at. A tag is written once, so each new candidate raises N.
Another PR asking while staging is held is refused, naming the holder and
since when; a holder whose PR is closed or unlabelled is released first.

**The release.** Staging goes back to main's tip, and the record is marked
inactive, when the holder empties the tag, removes the label or closes the
PR. A force-release, a hand dispatch of the workflow, does the same
whoever holds staging; it is also the remedy when the branch and the
record disagree, which the workflow refuses to act on. The order before a
staged PR merges:

1. empty the candidate tag and push;
1. wait for the release run to end green;
1. enqueue.

The `Dropset node version` check holds the tag empty on every PR and in the
merge queue. In the queue, while staging is held, it also fails a group that
holds the staged commit or the PR the holder record names, and any group when
no active record exists, so a PR cannot merge holding staging.

**The wall.** A release must have been staged, at its own inputs. The check
reads the PR's newest staging record, active or retired, and fails a release
when there is none, when its candidate tag is not the head's version plus
`-rc.N`, or when any of the node's inputs ("The version") differs between the
staged commit and the checked one. It compares content, not commits, so a
squash or a rebase that changes no input passes. In the queue the checked
commit is the group's head, so a node change queued ahead of the release fails
it. A record that cannot be read fails the check as an error, never a pass. The
wall holds no PR that leaves the version alone; one adding a migration is still
staged, for its rehearsal (below).

## Rolling back past a migration

An older image refuses a database that holds a migration it does not
know, so a node version that carried a migration cannot go back by an
image rollback alone. The schema goes back first, on the newer image,
with `node_deploy.py revert`; then the ordinary rollback run brings the
older image back. The procedure, as tool lines and as the plain AWS CLI
lines they issue, is in [`node-deploy.md`](node-deploy.md), "Rolling
back past a migration", with what a revert deletes and the rule for a
PR that changes the revert path (the node's `db revert` or `db status`
included): it repeats the staging rehearsal before it merges.

**A new migration is rehearsed.** A candidate that adds a file under
`node/migrations/` runs `node_deploy.py rehearse-revert staging` during
its staging turn, before it merges: it reverts the staging clone to
prod's version on the candidate's image, checks that prod's image
accepts the result, and lets the candidate migrate again. Its
`REHEARSE-REVERT PASS` line goes in the PR description, where
`review-pr` looks for it ([`node-deploy.md`](node-deploy.md),
"`rehearse-revert`"). The rule holds for a release PR or not; until the
node's first deploy the check skips it, visibly
([`node-staging.md`](conventions/node-staging.md), "Which PRs take a
turn").
