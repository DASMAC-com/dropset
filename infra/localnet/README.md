# Localnet Docker stack

The Dropset localnet container stack. It runs the off-chain services of
the localnet MVP, each as a compose service, against a **host-run**
`solana-test-validator` (deliberately not containerized — the
`dropset-tui` control plane owns its lifecycle):

- a local **Solana Explorer** (`make explorer`),
- the **event indexer** — Postgres + worker + `/v1` API
  (`make indexer-up`, see [`docs/indexer.md`](../../docs/indexer.md) §8),
- the **maker + taker bots** (`make bots-up`).

The container services reach the host validator over
`host.docker.internal:8899` (RPC) / `:8900` (PubSub).

## The validator: Alpenglow and 200ms slots

`dropset-tui` starts the validator (Agave 4.4 or later, per
`make check-solana`) on **Alpenglow** consensus with **200ms slots**,
matching mainnet. Set `DROPSET_LOCALNET_ALPENGLOW=0` to start it on
Tower consensus instead, where slots run nearer 250ms.

A single node starts Alpenglow at genesis, so the localnet cannot
rehearse mainnet's Tower-to-Alpenglow switch.

One launch flag in `tui/src/validator.rs` is a stopgap, to be dropped
once the standard validator does without it: `--ticks-per-slot 32`,
because the 4.3 test validator paces slots by tick count (~400ms by
default), whatever the slot-time features say. Every feature the
validator knows is left active, SIMD-0500's refusal of pre-v3 programs
included, since the program builds for sBPF v3
([`docs/program-build.md`](../../docs/program-build.md)).

CI starts no validator: the Rust suites run on litesvm, whose feature
set comes from its crate pin rather than the validator binary.

## Why a local explorer

The hosted `explorer.solana.com` is served from a **public** HTTPS
origin, and modern browsers block a public page from reaching a
**loopback** address:

- **Brave** blocks any public site from accessing `localhost` by
  default (its Localhost Resource Permission feature).
- **Safari** treats `http://localhost` from an HTTPS page as mixed
  content and blocks it.
- **Chromium** browsers enforce Private Network Access: a public page
  reaching a private/loopback address needs the server to return
  `Access-Control-Allow-Private-Network: true`, which
  `solana-test-validator` does not send.

So the hosted explorer stalls on "loading" against the localnet — not
a CORS or indexer problem (the validator's CORS is fine), purely the
public-origin → loopback block. Serving the explorer from
`http://localhost` makes the page itself loopback, so its client-side
RPC fetch to the loopback validator is loopback → loopback and no
browser blocks it.

## Usage

The `dropset-tui` control plane owns the stack's lifecycle: it pulls
the explorer image and starts it in the background at launch (so it is
serving by the time you open it) and tears it down on quit. Drive it by
hand with:

```sh
make explorer       # pull (or build) + start, detached
make explorer-down  # stop and remove
```

The explorer is published on host port **3100** (the container serves
`3000` internally). That leaves `localhost:3000` to the frontend's
`next dev` (`make frontend`), so the explorer and the frontend can run
at the same time.

The image is prebuilt in CI (`.github/workflows/explorer-image.yml`,
multi-arch amd64 + arm64) and published to Docker Hub, so a cold
localnet **pulls** it in seconds rather than compiling the explorer from
source. The from-source build is the fallback, used only when the pull
is unavailable (offline, or a freshly-bumped version CI hasn't published
yet); that build takes a few minutes.

Pulling is the normal path for the explorer (`make explorer`), and a
source build is the fallback; every Rust service builds locally either
way. A bare `docker compose build` compiles every service at once, the
explorer included, and a killed build (exit code 137) is usually
Docker's memory: an 8 GB Docker Desktop allocation was measured too
small for that and 20 GB enough, so raise it under Docker Desktop,
Settings, Resources. The make targets print the same advisory when a bring-up
fails.

`make demo` checks the frontend toolchain in the foreground before it
starts anything: node's major version must equal `engines.node` in
`frontend/package.json` and pnpm must equal its `packageManager` pin.
It installs nothing; a mismatch prints the fix, `corepack enable` under
the pinned node.

Pin or bump the explorer version by editing two coupled values in one
commit: the `image:` tag on the `explorer` service in
`docker-compose.yml` (what localnet pulls) and `ARG EXPLORER_REF` in
`explorer.Dockerfile` (the explorer source it is built from). The tag is
the version identity: CI publishes a tag it has not pushed before, so a
new source must come with a new tag — changing `EXPLORER_REF` alone,
without bumping the tag, will not republish. The converse holds too: a
tag bump alone, `EXPLORER_REF` kept, republishes the same explorer
source on the current `node:22-bookworm-slim` base, which is how a
Node security fix reaches the image (`v2` picked up Node 22.23.4's
distrust of the compromised emSign certificates). A from-source
fallback build instead uses whatever node base this machine has
cached, and `pull_policy: missing` keeps that local tag afterward, so
once CI has published the tag, run `docker compose pull explorer` to
replace a local build with the published image.

Open an account against the localnet at (one line; wrapped here):

```txt
http://localhost:3100/address/<PUBKEY>
    ?cluster=custom&customUrl=http://127.0.0.1:8899
```

## Grafana

Grafana OSS serves the provisioned `market-data` dashboard on
host port **3200** (the container serves `3000` internally), clear of
the frontend on 3000 and the explorer on 3100. It rides along with
`make collectors-up`, because a collector you cannot see is a collector
you cannot verify, and runs standalone with `make grafana` against
whatever history is already on the volume.

It is a pure **reader**: it logs in as `dropset_ro`, the read-only role
`db-schema/migrations/0002_reader_role.sql` creates, so the one-writer-
per-table rule of `docs/data-feeds.md` §8 holds by privilege rather than
by convention. The dashboards and the datasource are declarative,
bind-mounted read-only out of `market-data/grafana/`, and the service has
no volume — see that directory's `README.md` for the edit-and-export
loop, kiosk mode, and how to read the panels.

## The bots

The maker and taker bots run from a single shared image
(`bots.Dockerfile`, both binaries) with one compose service each:

```sh
make bots-up    # build (first run) + start maker-bot + taker-bot
make bots-down  # stop and remove both
```

Prerequisites: a host-run validator with the program deployed and the
mock CADC/USDC market bootstrapped and seeded — bring it to `Ready`
with the `dropset-tui` control plane first. The bots read the cluster's
genesis hash on startup and **refuse any non-localnet cluster**, so a
misconfigured RPC fails fast rather than signing against a public chain.

Both sign with the repo `keys/` keypairs, bind-mounted read-only:

- the **maker** quotes as the leader (`keys/EEEE.json`) and funds it
  from the localnet faucet over RPC — no host wallet needed. Every price
  feed is keyless, so the whole cascade runs with nothing configured.
- the **taker** signs swaps with `keys/FFFF.json` and mints itself back
  up to target inventory under the mock-mint authority
  (`keys/BBBB.json`, the committed localnet admin the host TUI created
  the mints under) — no host wallet needed.

The first build compiles the bots from source (slow); later runs reuse
the cargo-chef dependency cache.
