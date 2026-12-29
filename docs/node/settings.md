# Settings and secrets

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
| `DROPSET_NODE_DB_MODE`          | `postgres`      | `postgres` or `none`                    |
| `DROPSET_NODE_DB_HOST`          | required        | a host name or address, no port or path |
| `DROPSET_NODE_DB_NAME`          | required        | letters, digits and underscores         |
| `DROPSET_NODE_DB_PORT`          | `5432`          | 1 to 65535                              |
| `DROPSET_NODE_DB_USER`          | `node`          | letters, digits and underscores         |
| `DROPSET_NODE_DB_PASSWORD`      | unset           | any; a secret, for local runs only      |
| `DROPSET_NODE_RPC_RPS_<CHAIN>`  | `50`            | 1 to 10000                              |

- `DROPSET_NODE_RPC_RPS_<CHAIN>` is the chain's RPC rate limit in requests a
  second, one limit per provider host shared by every caller on the chain
  (`solana.md`, "The Solana RPC client"). `<CHAIN>` is as for the RPC list;
  a chain's name holds no underscore, so the name is never read as an RPC list.
  The start log names each one set.

- With `DROPSET_NODE_DB_MODE` `none`, the node starts with no database, as the
  service stack's `none` mode runs it: the host and name are not required, and
  every `DROPSET_NODE_DB_` variable but the mode is an error if set
  (`<name> is set, but DROPSET_NODE_DB_MODE is none`); with no database login,
  `AWS_REGION` is not needed either. Nothing that needs a database runs: no
  migration, the empty manifest at revision 0 in place of the load
  (`manifest loaded` at `warn`, every count 0), and no `record` module, whatever
  `DROPSET_NODE_ENABLE` names, so no writer, retention job or sampler, and the
  stop logs no `storage` line. A reload reads the empty manifest again, so it
  changes nothing. The start log names the mode and no other database setting.
  The `db` and `manifest` commands need a database and ignore the mode.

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

- With `ingest` off in `DROPSET_NODE_ENABLE`, the node builds no
  ingest task, at its start or at any reload, and writes no
  `ingest task not built` line; a manifest whose tasks clash on an id
  is still refused.

- A `manifest` command loads the same way but requires only the
  database variables.

## Secrets

The secrets are every `DROPSET_NODE_RPC_<CHAIN>` and
`DROPSET_NODE_GEYSER_<CHAIN>`, the four exchange credentials and
`DROPSET_NODE_DB_PASSWORD`. Each is parsed from the text the loader
borrows out of the environment snapshot and wrapped before its parser
returns; it prints only as a host or `[REDACTED]`, and no secret type is
`Clone`, comparable or serializable. All are optional at start.

| Variable                       | Valid                                                                        |
| ------------------------------ | ---------------------------------------------------------------------------- |
| `DROPSET_NODE_RPC_<CHAIN>`     | comma-separated entries, each an HTTP URL and a websocket URL joined by `\|` |
| `DROPSET_NODE_GEYSER_<CHAIN>`  | comma-separated entries, each one URL ending in `?<header>=<token>`          |
| `DROPSET_NODE_KRAKEN_KEY_ID`   | printable ASCII, no spaces                                                   |
| `DROPSET_NODE_KRAKEN_SECRET`   | standard base64 of at least one byte                                         |
| `DROPSET_NODE_COINBASE_KEY_ID` | `organizations/<uuid>/apiKeys/<uuid>` or a bare UUID                         |
| `DROPSET_NODE_COINBASE_SECRET` | standard base64 of a 64-byte Ed25519 key; a PEM block (an EC key) is refused |

- `<CHAIN>` is the chain's manifest name in capitals. Any such name is
  validated at start; once the manifest is read, an active chain with no
  RPC list is an error, and a list naming no chain is one log line, not
  an error. A Solana chain with no Geyser list has no stream: its task
  is not built, which is one `ingest task not built` line.
- A Geyser entry is one provider's stream endpoint, the first entry the
  primary: one `https` URL (`http` only for the local hosts below) with
  no user name and no path but `/`, whose query is exactly one pair, the
  request header the token is sent under and the token, as in
  `https://host/?x-token=KEY`. The header is `x-token` or `x-api-key` and
  nothing else, so a change of vendor is a change of this value, never
  of code. The token is taken as written, never decoded: printable ASCII
  with no space, `%`, `+`, `&` or quote. An empty or repeated entry, a
  fragment, a user name, a path, or a query that is missing, holds a
  second pair or names another header is an error. A Geyser URL prints
  as its host and port only.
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
through its `redact`, which strips the URL and names the host.
`geyser_connect` opens a Geyser stream's channel over rustls, trusting
the bundled web roots, and sends the token under the entry's header on
every request; the channel is given the origin alone, and its errors
name the host. A stream takes an update of up to 32 MiB, over the
largest account. The interceptor holding the token is the one `Clone`
type with a secret in it, since tonic clones it per call; it has no
`Debug` and its value is flagged sensitive. The database is the
exception: `endpoint.rs` only sets its password or IAM token on the
connect options (`db_login`), the connect is in `node/src/db/`, and its
errors are covered by the database errors' own test ("The database").
Two tests hold the rule:

- `node/tests/secret_sites.rs` fails if the unwrap's name appears in
  any other file under `node/src`, or if a site stops using it.
- The canary test (`node/src/secrets/canary.rs`) loads recognizable
  fake secrets and drives the start log, every kind of error a secret's
  value can reach (an empty, non-UTF-8 or misspelled secret included),
  `redact` on a real client error, `geyser_connect`'s error on a refused
  local connect, both signing functions' results and every signing
  error, both failover cursors' log lines, and the `Debug`
  of every type, failing if any fake, or any piece of one longer than
  eight characters, appears.

### Failover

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

A chain's Geyser list has a cursor of its own, the same type over the
other list, so a stream failure never moves the RPC list, nor the
reverse. Its entry has one side, the stream, and its line names the
list:

```text
dropset-node geyser solana: stream failed (timeout) on a.example; trying b.org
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

### The order probe

`node/examples/order_probe.rs` is an attended tool, built like the fee probe,
that asks each exchange to preview an order and places none. It shows whether
Kraken accepts each fee-token flag, the fee Coinbase states, and whether a
smallest size or a smallest value is judged on the order as sent. Neither
venue's preview answer names the fee's token, so no line names one.

```sh
cargo run -p dropset-node --example order_probe -- --help
cargo run -p dropset-node --example order_probe -- \
  --kraken-key kraken.key --kraken-pair XBTUSD \
  --coinbase-key coinbase.key --coinbase-product BTC-USD
```

At start it reads each product's public listing: Kraken's `AssetPairs`
(`ordermin`, `costmin`, `lot_decimals`, `tick_size`) and `Ticker`, and
Coinbase's public product (`base_min_size`, `quote_min_size`, `base_increment`,
`price_increment`, `price`). For each product it previews a buy 5% under the
last trade and a sell 5% over it, both post-only limit orders, each at the
smallest size, one size step under it, the smallest size whose value at that
price reaches the smallest value, and one step under that. On Kraken every
preview is an `AddOrder` with `validate` set, made twice, with the flag `fcib`
(fee in base) and then `fciq` (fee in quote), a second apart. On Coinbase it is
an order preview (`/api/v3/brokerage/orders/preview`) sized in base. The
arithmetic is decimal, with no floating point. A Kraken pair is named by its id
or altname (`XBTUSD`), a Coinbase product by its id (`BTC-USD`); a name holds
only letters, digits and `-`.

Each preview prints one line: the venue, product, side, size and its name, the
flag, then accepted or the refusal's codes and the fee's amount where the answer
states it (Kraken's validate answer states no fee; Coinbase's `commission_total`
names no token), or the error of a call that had no answer. A size not above
zero, or past the arithmetic's range, prints a line saying so and is not
previewed. No key, signature, header or raw answer is printed. As in the fee
probe, it uses no proxy, control characters in anything printed become `?`, and
each call times out after 30 seconds.

The guard: the probe refuses to sign a Kraken order whose body does not carry
`validate` as `true`, and a test proves it. Each venue takes a key file, named
when, and only when, that venue has a product: two lines, the key id and then
the secret. Kraken's validate call needs a key allowed to place orders, which
the node's own key is not, so the operator makes a Kraken key for the probe
alone and deletes the key and its file after the run. Coinbase's preview needs
only the view permission, so its file may hold the node's own Coinbase key or a
key made for the probe, deleted the same way.

### The Geyser capture

`node/examples/geyser_capture.rs` is an attended tool that connects to a
chain's primary Geyser endpoint and prints what arrives. It reads
`DROPSET_NODE_GEYSER_<CHAIN>` (Solana's by default) with the node's own parser
and connects with `geyser_connect`, both compiled in by path, so `endpoint.rs`
is still the only file that unwraps a secret. No test runs it.

```sh
cargo run -p dropset-node --example geyser_capture -- --accounts <a,b> \
  --add-accounts <c,d> --add-after 30 --duration 120 --out capture.txt
```

It subscribes at processed commitment to every slot status (not filtered by
commitment, intra-slot statuses included), block meta, the accounts named by
`--accounts` and the non-vote transactions that mention them, under the filter
name `first`. It prints one line per message: the kind, the slot, the
provider's status, block hash or account address, the write version, the
transaction signature, the filter names stamped on the update, the bank id
when present, the encoded size and the receive time in microseconds. After
`--add-after` seconds it re-sends the request with a second filter, `second`,
over `--add-accounts`, so a run shows whether the first filter's updates are
disturbed; `--add-after` must be less than `--duration`. It ends after
`--duration` seconds (60 by default) and prints the messages and bytes by kind.
It writes no file unless `--out` names a new one, created once the connect
succeeds, which receives the same lines.

By default it never answers the server's pings, so a provider or proxy that
closes a stream on which the client sends nothing ends the run early, with a
stream error. `--answer-pings` replies to each ping with a request carrying the
ping alone, and its `pong` lines appear in the output. Whether a provider then
leaves the filters as they are is one thing such a run shows.
