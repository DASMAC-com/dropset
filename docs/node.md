# The node

`dropset-node` (the `node/` crate) is the Dropset node: an always-on
process. Today it does nothing useful on purpose. It exists so that the
deploy path, the logs and the stop signal can be proven on a program
that cannot fail for its own reasons. It reads its settings and refuses
a bad one, but it opens no connection yet.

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
  `DROPSET_NODE_BUILD` (the build stamp below) is known and ignored. So
  are the per-chain RPC lists (`DROPSET_NODE_RPC_<CHAIN>`) and the
  Kraken and Coinbase credential pairs, whose values this module does
  not read; they are the secrets module's.
- On any error the node prints every one, sorted by variable name, one
  line each on standard error prefixed `dropset-node: settings:`, and
  exits with status 2, before its start line. A plain setting's line
  names its value; a secret's never does. Status 1 stays "failed while
  running".
- A `manifest` command loads the same way but requires only the
  database variables.

## What it prints

One line to standard output per stage of its life, plus one per setting
once it has started:

| Stage    | Line                                                  |
| -------- | ----------------------------------------------------- |
| Start    | `dropset-node <version> <build> started`              |
| Settings | `dropset-node setting <VAR> <value> <set or default>` |
| Alive    | `dropset-node heartbeat <n>`, at the heartbeat period |
| Shutdown | `dropset-node shutting down`                          |

- `<version>` is the crate version.
- The setting lines follow the start line in name order. The password's
  line reads only `set` or `unset`, and the region gets a line when the
  IAM login is chosen.
- `<build>` is the full git commit SHA the binary was built from, baked
  in at compile time from the `DROPSET_NODE_BUILD` environment variable.
  It reads `unknown` when that is absent or empty.
- `<n>` counts the heartbeats from 1.
- The shutdown line prints on the terminate signal or the interrupt
  signal, at once rather than at the next heartbeat, and the process
  then exits with success. Any other exit is a failure: the node exits
  non-zero, without the shutdown line.

Run it locally with the two required database variables and a password
set; Ctrl-C stops it:

```sh
DROPSET_NODE_DB_HOST=localhost DROPSET_NODE_DB_NAME=dropset \
  DROPSET_NODE_DB_PASSWORD=x cargo run -p dropset-node
```

## The image

`infra/node/Dockerfile` builds the image from the repo root as its
context. It follows the localnet images' pattern: the pinned toolchain
in its own early layer, cargo-chef so dependencies build once and cache
apart from the source, and a slim Debian runtime with certificates
only.

- Both base images come from Docker Hub, pinned by the digest of their
  multi-arch index, and the image is built for ARM (`linux/arm64`).
- The `BUILD_COMMIT` build argument, the full commit SHA, becomes the
  start line's `<build>`.
- The node runs as the non-root `dropset` user (uid 10001), as the
  container's first process, so the host's stop signal reaches it
  directly.
- Its build caches are its own (`node-reg`, `node-git`).

The image is built by the AWS stack's workflow and first run on AWS. It
is not part of the localnet compose project, and no make target builds
or runs it.
