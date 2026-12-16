<!-- cspell:word Defi -->

<!-- cspell:word ohlcv -->

<!-- cspell:word rollups -->

<!-- cspell:word undercount -->

# Dropset Interface Spec

The **consumer/client contract** for Dropset: the on-chain events the indexer
consumes, their wire representation, the order-book venue mapping, the
integrator surfaces, the REST API, and the SDK. It is the home for everything
an outside consumer or client touches.

**Doc boundary.** Dependency flows one way: **`interface.md` → `program/` →
IDL**. This document references *down* into the protocol spec (`program/`) and
the generated IDL; `program/` is self-contained and cites this file only for
decode strictness (§2). The canonical event schema is the program's Anchor
`#[event]` structs as surfaced in the IDL — the field lists below **mirror**
that schema for human readers.

**Status.** The core flows — `create_vault` / `deposit` / `withdraw` / `swap` —
are implemented and emit the events below; this spec is the consumer contract
for those events plus the not-yet-built integrator, REST, and SDK surfaces
(§4–§6). Items marked **(open: x)** depend on a decision tracked in
**§7, Open decisions affecting this contract**.

______________________________________________________________________

## 1. Event contract

Events are emitted on the cold paths (open / deposit / withdraw / realize, plus
the treasury / admin records below) and on the **taker hot path**; the **maker**
hot path
(`SetReferencePrice`/`SetLiquidityProfile`) emits nothing (see
**program/events-and-emission.md → Events and emission**). A single take can
match many levels across many vaults; **every leg is recorded — full fidelity,
never dropped**, which is why fills ride as `emit_cpi!` inner-instruction data
rather than logs (`sol_log_data` silently truncates past the ~10 KB-per-tx
ceiling, which a level-blasting sweep would hit). A single combined
**`FillEvent`** is emitted **per matched `(sector_idx, level_idx)` leg** — one
`emit_cpi!` per leg, in heap-pop (match) order. Each leg carries both the
per-leg fill *and* the take-level context (`market` / `taker` / `side`), so the
indexer reconstructs a take by grouping the legs of one transaction. Note that
`taker_fee_atoms` is **per-leg**, not take-level: the take's total fee is the
**sum** across its legs. An indexer that mistakes it for a take-level field —
one whose value repeats identically on every leg, as `market` / `taker` / `side`
do — will take a single leg's value for the whole take and **under-report** the
fee.

There **is** one take-level event: **`PlatformFeeEvent`**, emitted at most once
per swap, after the legs it was skimmed from. It is absent on the
no-integrator path, on a soft revert, and when the declared rate rounds to
zero atoms — so its presence is conditional, but when present it is the
integrator's only on-chain receipt for the fee they were paid.

### `FillEvent` — one per matched (sector_idx, level_idx) leg

Fixed-size, `#[event(bytemuck)]`, 256 bytes. The body is padding-free; fields
in wire order:

| field                                    | meaning                                                                                                                      |
| ---------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| `market`                                 | the market account                                                                                                           |
| `taker`                                  | the transaction initiator                                                                                                    |
| `leader`                                 | the vault's economic owner (carried directly — sectors are reused, so an index is not a stable attribution key)              |
| `quote_authority`                        | the delegated quoting wallet (for off-chain wash clustering)                                                                 |
| `sector_idx`                             | the matched vault's sector index — reused across vaults, so on its own it does not identify a vault                          |
| `level_idx`                              | which `LiquidityProfile` level on that vault                                                                                 |
| `vault_seq`                              | the vault's `Vault::seq`; `(market, sector_idx, vault_seq)` is the stable vault identity across sector reuse                 |
| `fill_price`                             | the level's absolute `Price` this leg filled at                                                                              |
| `flip_price`                             | the level's flip price at emit, or zero when the level cannot flip; on a flipped leg it equals `fill_price`                  |
| `fill_base`                              | base atoms moved on this leg                                                                                                 |
| `fill_quote`                             | quote atoms moved on this leg                                                                                                |
| `remaining_after`                        | the consumed side's allowance left after this leg: `Position::size` on a primary leg, `Position::flip_size` on a flipped one |
| `base_atoms_after` / `quote_atoms_after` | the vault's inventory after this leg                                                                                         |
| `nonce_after`                            | `market.nonce` after this leg's per-leg bump (price-time priority / dedupe ordering)                                         |
| `taker_fee_atoms`                        | protocol taker fee charged on this leg, in the output asset — accrued to the market, not to the vault                        |
| `side`                                   | taker direction: `0` = **Buy**, `1` = **Sell** — not which array filled; `leg_kind` says that                                |
| `leg_kind`                               | `0` = primary (consumed `Position::size`), `1` = flipped (consumed `Position::flip_size`)                                    |
| `_reserved`                              | a 46-byte reserve for later fields, written all-zero                                                                         |

The layout is pinned by compile-time asserts beside the struct in
`programs/dropset/src/events.rs` (size 256; `vault_seq` at 136, `fill_price` at
144, `side` at 208, `_reserved` at 210), so a decoder can be checked against
them.

### `PlatformFeeEvent` — at most one per swap

Emitted only when a caller declared a non-zero platform fee that rounds to at
least one atom. Standard `#[event]` (borsh).

| field              | meaning                                                                                        |
| ------------------ | ---------------------------------------------------------------------------------------------- |
| `market`           | the market account                                                                             |
| `taker`            | the transaction initiator                                                                      |
| `fee_authority`    | owner of the destination token account — the integrator being paid                             |
| `mint`             | the mint the fee was paid in: the swap's **output** leg (base on a Buy, quote on a Sell)       |
| `atoms`            | atoms transferred, computed on the aggregate output **after** the taker fee, rounded down      |
| `platform_fee_bps` | the rate the caller declared, in bps — recorded alongside `atoms` so the rounding is auditable |

It is deliberately **not** folded into `FillEvent`: the fee is computed once on
the aggregate output, not per `(vault, level)` leg. A multi-leg swap emits N
`FillEvent`s and at most one of these.

### Take-level aggregation — mostly derived

Apart from `PlatformFeeEvent` above, the indexer recovers per-take figures by
grouping the `FillEvent` legs of one transaction (they share `market` /
`taker` / `side` and the transaction coordinates below):

- `total_fill_base` / `total_fill_quote` — sum `fill_base` / `fill_quote` across
  the take's legs;
- total taker fee — sum `taker_fee_atoms` across the legs;
- `avg_price` — derived (`total_fill_quote / total_fill_base`). Note this is the
  **vault-side** price, not the taker's effective one; see the residue caveat
  below.

**The exact-in residue caveat — a volume undercount.** Under exact-in the taker
is debited the sum of the priced input legs **plus** the residue the matching
walk absorbed. That residue is credited to no vault and to neither accrued-fee
counter, and it appears in **no `FillEvent` field**, so summing the legs
reports *less* input volume than was actually transferred, and an average price
derived from them flatters the taker's real execution. The residue is
not recoverable from the events alone: the taker's real debit is `amount_in`
less the walk's unfilled remainder, and that remainder is a local of the
matching walk that no event carries. The two practical paths are the swap's own
input **token transfer** — one per side, riding the same inner-instruction
stream the events do, but a **Token-program** instruction rather than a Dropset
event, so the `__event_authority` recognizer in §2 will not match it — or,
later and in aggregate, `SweepResidual`. This is
also why the treasury's custody invariant is
`>=` rather than `==` against the vault and fee counters.

### Lifecycle / liquidity events

- **`Deposit` / `Withdraw`** — inventory deltas (join/exit liquidity; feed TVL
  and per-depositor cost-basis).
- **`CreateVault`** — a new vault/leader enters a market.
- **`CloseVault`** — a leader moves their vault from the active DLL to the
  tombstone DLL: matching stops, but depositor flows stay open until the vault
  drains.
- **`FreezeVault`** — an admin freezes a vault: it stays on the active DLL
  but is excluded from matching from the next take; depositor withdrawals
  stay open; quote writes still land but are inert.
- **`Realize`** — performance-fee accrual (leader economics).
- **`SetLeader`** / **`SetQuoteAuthority`** — custody and quoting-delegation
  rotations, carrying the old and new key and the unchanged other half of the
  authority pair. An end-of-slot account diff can coalesce a rotation away, so
  these records are how a maker learns its delegation moved.
- **`SetPerfFeeRate`** — a leader's performance-fee retune, carrying the old
  and new rate. The program realizes at the old rate first, so any `Realize` in
  the same instruction precedes it and was minted at the old rate.
- **`SetVaultName`** / **`OverrideVaultName`** — a leader's rename and an
  admin's rewrite, carrying the old and new name; the admin variant also carries
  the `lock` it set or cleared.

### Treasury / admin events

Cold-path records an indexer needs for revenue reconciliation and for auditing
config changes. All are standard `#[event]` (borsh).

- **`SweepResidual`** — collects the treasury's unattributed residual: the
  difference between the treasury balance and the sum of vault inventory plus
  accrued fees. Exact-in makes this bucket accrue routinely (see the residue
  caveat above), so it is the aggregate recovery path for volume the
  `FillEvent` legs do not carry.
- **`CloseMarketTreasury`** / **`CloseRegistryFeeVault`** — teardown of the
  market treasury and the registry fee vault.
- **`SetTakerFee`** / **`SetMarketFeeConfig`** / **`SetDefaultFeeConfig`** —
  fee-schedule changes at market and registry-default scope.
- **`SetMaxPlatformFee`** — the ceiling a caller-declared platform fee is
  clamped to.
- **`SetMinLeaderShare`** — the floor on a leader's share.
- **`SetRegistryDefaults`** — registry-wide default parameters.
- **`SetMaxVaultsPerMarket`** — the registry's per-market vault cap, old and
  new, which every `CreateVault` reads live.

### Dedupe / primary key

The event primary key is **`(slot, txn_index, signature, event_ordinal)`**.
`event_ordinal` is assigned in **heap-pop (match) order**, independent of flush
boundaries; `base_atoms_after` / `quote_atoms_after` snapshot the vault after
that leg. The emit model is **per-leg emit** — each matched leg is its own
`emit_cpi!` `FillEvent`, dispatched one at a time — so `event_ordinal` is the
inner-instruction index within the transaction, counting **all** Dropset
self-CPI inner instructions (stable across replay).

Plain `(slot, txn_index, signature)` is insufficient: it collides across the N
legs of one take.

### Volume integrity

Self-trade / wash is **detected off-chain** (wallet clustering over the
`taker` / `leader` / `quote_authority` exposed on every leg) — there is no
on-chain wash flag (a fresh wallet defeats a signer check; no leader allowlist).
Publish **both raw and self-trade-adjusted** volume; never silently net.

______________________________________________________________________

## 2. Wire representation

An `emit_cpi!` event is a **self-CPI inner instruction** (not a `Program data:`
log). Its instruction data is:

```text
[ EVENT_IX_TAG_LE  (8 bytes, 0x1d9acb512ea545e4) ]
[ event discriminator (8 bytes) ]
[ borsh-serialized event fields ]
```

emitted under **Dropset's own `__event_authority` PDA** (the program's event
authority — **not** any other program's).

**Indexer extraction.** The geyser transaction subscription **filters on
Dropset's `__event_authority` PDA**; an event inner instruction is recognized by
**program-id + the `EVENT_IX_TAG` prefix** (not a one-byte tag). The indexer
**walks inner instructions** to locate and strip the `[tag][discriminator]`
envelope; the Codama-generated struct codec then decodes the borsh body
(**Codama supplies only the post-extraction codec**, not the extraction).

**Decode strictness differs between the two SDKs** — an indexer should know
which behavior it is relying on. The Rust `try_decode_event_payload` requires
the body to be **fully consumed** and returns `DecodeError::TrailingBytes`
otherwise, so a field appended on chain makes an event stop decoding rather
than silently decoding as its old, narrower shape; `decode_event_payload` runs
the same check and discards the reason via `.ok()`. A body shorter than its
struct fails as `DecodeError::BodyDecode`: no decoder defaults a missing tail,
because after the first mainnet publish a changed Borsh event body renames the
event rather than growing in place (`program/events-and-emission.md`, "Cold-path
events are frozen after the first mainnet publish"). The TypeScript
`decodeFillEventPayload` agrees on the short direction and differs on the wide
one: it slices the body to the decoder's fixed size and tolerates trailing
bytes, yielding `null` only on a short payload, a discriminator mismatch, or a
decode throw. That tolerance is a **bytemuck-`FillEvent`-only allowance** — the
fill body grows by carving its reserve, not past its fixed size — and the TS SDK
ships no payload decoder for any Borsh event. Its generated Borsh struct codecs
(`getSetTakerFeeEventDecoder` and the rest) read their fields from the front of
the body and ignore any remainder, so a consumer calling one directly gets the
tolerant behavior, not the Rust strictness. An indexer that wants wire-format
drift to surface loudly rather than pass silently wants the Rust `try_` form.

**Why inner-instruction, not logs.** Full fidelity. Inner-instruction data is
not subject to the runtime's ~10 KB cumulative log-bytes-per-tx limit, so a
take that blasts through many levels **never drops a leg**; `sol_log_data`/
`emit!` would silently truncate. The cost is the two appended accounts
(`event_authority` + `program`) on every emitting ix — **trivial on the fill**
(the whole book is one market account) but a real budget item for **routers**
(§4). If a router's multi-hop account budget ever binds, the escape hatch is a
**bare self-CPI** (+1 account — drop the `event_authority` PDA); origin is
authenticated off-chain by program id + instruction binding, so the auth PDA is
optional.

**Price / amount encoding (open: f).** Choose one representation (string vs
scaled integer vs decimal) as the single source of truth shared by the
`#[event]` structs, the SDK, and the OpenAPI types; CI asserts `/v1` types match
SDK-generated types.

______________________________________________________________________

## 3. Venue mapping — order book (not AMM pool)

Dropset is an **order-book venue**, not a constant-product pool:

- **Price / depth** come from the **active, non-frozen, unexpired
  `LiquidityProfile` levels** across the market's vaults: best bid/ask + per-
  level depth. `spot` = mid (or last-fill VWAP); `q/b` is a *metric*, never the
  displayed price.
- **`reserve_in_usd` = the sum of matchable level sizes**, **not**
  `base_treasury.amount` / `quote_treasury.amount` (those custody pooled
  inventory across active **and tombstoned** vaults, **plus** the market's
  accrued protocol fee — total custody, not matchable liquidity and not
  even all depositor-owned; see **program/market-header.md → MarketHeader**).
  Its USD figure depends on the conditional price feed (§5, price feed).
- **Fee taxonomy:** only `taker_fee_rate` maps to a vendor "swap fee" field;
  the one-time `vault_open_fee` and the leader `perf_fee` are protocol-revenue /
  leader-economics, **not** per-trade fees.

### Mint qualification — the listing checklist

`create_market` is permissionless and admits **any** mint the token program
accepts, classic SPL Token or Token-2022 with **any** extension set. The
program gates nothing; **the lister qualifies the mint** — the frontend
roster, or any third party surfacing a market. A mint whose extensions make a
dead market costs its creator the create fee and nothing else.

The one program-side defense: every inbound leg — `deposit`, `deposit_leader`
and `swap`'s input — requires the treasury to receive **exactly** the amount
it books, failing `TransferShortfall` otherwise. The ledger therefore never
credits atoms the treasury does not hold at the moment it books them; only an
issuer lever acting afterwards (below) can open a gap.

| Extension                                                                                                                                 | What it does to a market                                                                                                                                                                                                                                                                                                         |
| ----------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `TransferFeeConfig`                                                                                                                       | While the computed fee is non-zero, every inbound transfer on that leg fails `TransferShortfall`: no deposits, and no swaps paying that leg in. Outbound payouts still settle, net of the fee at the recipient. A zero fee works until the fee authority raises it (effective two epochs later), which closes that leg's inflow. |
| `TransferHook`                                                                                                                            | Leg transfers pass no hook accounts, so once a hook program is set every transfer on that leg fails: a dead market. A hook program set after listing traps the funds already in custody.                                                                                                                                         |
| `PermanentDelegate`                                                                                                                       | The delegate can move treasury atoms without the market's signature. The ledger does not see it; the shortfall falls on whoever withdraws last, and `sweep_residual` reads zero. An issuer lever — see **Issuer authority over the treasury** below.                                                                             |
| `NonTransferable`                                                                                                                         | The first deposit fails: a dead market.                                                                                                                                                                                                                                                                                          |
| `DefaultAccountState` = Frozen                                                                                                            | The treasury ATAs are created frozen, so every transfer on that leg fails until the freeze authority thaws them.                                                                                                                                                                                                                 |
| `Pausable`                                                                                                                                | A pause halts every transfer on the leg — deposits, swaps, withdraws and teardown — until unpaused.                                                                                                                                                                                                                              |
| `ConfidentialTransferMint`, `InterestBearingConfig`, `ScaledUiAmount`, `MetadataPointer`, `TokenMetadata`, `Group*`, `MintCloseAuthority` | Inert for the market's transfers. `InterestBearingConfig` and `ScaledUiAmount` change only the *UI* amount: the program, prices and events are all in raw atoms, so a display must apply the mint's scaling itself.                                                                                                              |

**Issuer authority over the treasury.** Each treasury is an ordinary ATA,
pooled across every vault on the market, so the issuer levers act on all
depositors at once, and the program cannot prevent them:

- a **freeze authority** on either leg (classic SPL Token or Token-2022) can
  freeze a treasury, halting every transfer on that leg — deposits and swaps,
  and `withdraw`, `withdraw_leader`, `force_withdraw`, `sweep_residual` and
  `close_market_treasury` for every depositor, teardown included — until
  thawed;
- a Token-2022 **`Pausable`** mint halts every transfer while paused;
- a Token-2022 **permanent delegate** can move treasury atoms without the
  market's signature.

The program emits nothing on a freeze or pause; it surfaces only as the token
program's error on the next transfer. Refusing such mints is not viable — a
regulated stablecoin typically carries a freeze authority, as USDC does — so
these are disclosed rather than defended against. The
incentive runs the right way: an issuer that froze or drained a pooled
treasury would forfeit the trust its token runs on.

______________________________________________________________________

## 4. Integrators / consumers

This is the **single home** for how every outside consumer integrates —
the aggregator vendors, the routers, and our own frontend / bots — split
by **how each ingests** and whether the integration is in our control.
`indexer.md` §11 owns only the *net-new `/v1` surfaces* the
transform-over-`/v1` vendors drive; the per-vendor scoping here is
authoritative.

Checked against each vendor's current (2025–2026) onboarding, §5's "thin
transforms over `/v1`" framing holds cleanly for essentially **one** path
(CoinGecko), partly for a **second** (DeFiLlama's volume adapter), and
**not at all** for the other five — they either never touch `/v1` or need
surfaces it does not yet expose. The seven aggregator vendors fall into
**three integration shapes** (DeFiLlama spans two — its volume and TVL
adapters differ), and only the first is the indexer's to serve.

| Consumer                              | Integration shape                                                                                                                                                                                    | Feeds from               | Control / adapter owner                               | Needs from us                                                              |
| ------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------ | ----------------------------------------------------- | -------------------------------------------------------------------------- |
| **CoinGecko / GeckoTerminal**         | Project-hosted, read-only REST adapter conforming to GeckoTerminal's non-EVM on-chain DEX spec (`/latest-block`, `/asset`, `/pair`, `/events`); the vendor polls it. Order-book shaped.              | **`/v1`**                | **Ours — fixtures-ready** (most listable Solana path) | GeckoTerminal on-chain DEX endpoints + new `/v1` surfaces (indexer.md §11) |
| **DeFiLlama** (volume / fees)         | `dimension-adapters` **JS PR** whose per-day `fetch` may call `/v1`. Report **self-trade-adjusted `dailyVolume`** (DeFiLlama de-washes) + `dailyFees`; OHLCV / order-book vendors get **raw** fills. | **`/v1`**                | Ours (PR + their review)                              | de-washed `dailyVolume` + `dailyFees`                                      |
| **DeFiLlama** (TVL)                   | `DefiLlama-Adapters` **JS PR**                                                                                                                                                                       | **on-chain vault reads** | Ours (PR)                                             | vault balances (the deferred TVL rollup)                                   |
| **DEXScreener**                       | Vendor-side crawler / partner request                                                                                                                                                                | on-chain (their parser)  | **Out of our control — "live on vendor"**             | listing packet: program id + audit + decoder                               |
| **Birdeye**                           | Vendor-side crawler / BD partner                                                                                                                                                                     | on-chain (their parser)  | **Out of our control — "live on vendor"**             | same listing packet                                                        |
| **Jupiter**                           | Off-chain **quoting Rust adapter (B1)** implementing the `Amm` trait                                                                                                                                 | **on-chain state**       | Ours (SDK) + Jupiter onboarding                       | slippage-bounded take ix + stable account metas                            |
| **DFlow**                             | Routing venue (aggregator); same off-chain-quote + on-chain-swap shape                                                                                                                               | **on-chain state**       | Ours (SDK) + DFlow BD                                 | same as Jupiter                                                            |
| **Titan**                             | Own off-chain venue module + an on-chain adapter module, both from a public template; no stated audit or traction bar.                                                                               | **on-chain state**       | Ours (SDK + adapter module) + Titan review            | `swap_exact_in` + an allocation-free, exact quote                          |
| **beethoven**                         | A library a calling program links; it brings no aggregator flow. **No handler is built**; a calling program takes through `swap_exact_in`.                                                           | on-chain CPI             | None — not an integration                             | —                                                                          |
| **Dropset frontend**                  | Consumes `/v1` (vaults, positions, prices).                                                                                                                                                          | **`/v1`**                | Ours                                                  | —                                                                          |
| **MM bots** (incl. the reference bot) | Read book / vault / fill state from `/v1`; drive quoting via the SDK.                                                                                                                                | **`/v1`** + SDK          | Ours / community                                      | —                                                                          |

### Transforms over `/v1` — the listable path (CoinGecko, DeFiLlama volume)

Only **CoinGecko / GeckoTerminal** and **DeFiLlama's volume adapter** are
genuine transforms over `/v1`, and both need `/v1` to grow first (the
net-new surfaces are tracked in **indexer.md §11**).

- **CoinGecko / GeckoTerminal.** Non-EVM Solana venues are not
  auto-crawled, so the listable path is a small **project-hosted,
  read-only REST adapter** conforming to GeckoTerminal's on-chain DEX
  spec — `/latest-block`, `/asset`, `/pair`, `/events` — which
  GeckoTerminal **polls** (public, no auth). Submission is a form plus a
  manual review (order of a week or two), free. The adapter is a thin
  transform, but an order book has no pool reserves, so `reserves` /
  `priceNative` are **synthesized** — price from last-fill / mid,
  "liquidity" from matchable depth or vault TVL; the LP `join` / `exit`
  event types have no analog and are omitted (or mapped to vault deposit
  / withdraw). The USD figures wait on the conditional price feed
  (open: h).
- **DeFiLlama (volume / fees).** A JavaScript PR to `dimension-adapters`
  whose per-day `fetch` may legitimately call `/v1`. It must report
  **self-trade-adjusted `dailyVolume`** (DeFiLlama de-washes) and
  `dailyFees`. Raw volume ships today; the de-washed flavor is the added
  surface.

### Vendor-side crawlers — no `/v1` role (DEXScreener, Birdeye)

Both build their **own** on-chain parser and consume nothing from `/v1`;
their public APIs are read surfaces, not submission channels. Our
deliverable is a **listing packet, not code**: a stable program id, an
open-source + audited program, and an IDL / reference decoder — which
`dropset_sdk::events` already is — so the vendor can decode fills.
Onboarding is relationship-driven: DEXScreener via a Discord request gated
on liquidity / volume; Birdeye via its BD channel, likely a paid
partnership. Both model a venue as an AMM pool (liquidity = pooled
reserves), so expect the same order-book-mapping friction as the CoinGecko
case; the order-book precedent (OpenBook, Phoenix are indexed) shows it is
workable but bespoke on the vendor's side.

### Routers / order-flow — a different model (Jupiter, DFlow, Titan)

A router integration is an **off-chain quoting adapter** that reads
market-account state and prices a swap, backed by a **slippage-bounded
take CPI** into the program — the SDK + on-chain layer (the "B1" note
below), never the REST surface.

- **Jupiter.** Implement `jupiter-amm-interface`'s `Amm` trait
  (`from_keyed_account`, `get_accounts_to_update`, `update`, `quote`,
  `get_swap_and_account_metas`). Jupiter **forks** the adapter and calls
  `quote()` in-process against cached account bytes — network calls are
  forbidden inside it. The gate is code health, an independent security
  audit, demonstrated traction, and a reputable team; no fee. It leans
  entirely on the on-chain take ix exposing a real `Price` limit, an aggregate
  `min_out` floor, and a stable `AccountMeta` set — exactly the
  "Routers (B1)" note below.
- **DFlow.** An aggregator that treats venues as interchangeable liquidity
  sources (AMMs, prop AMMs, order-book venues alike); becoming a routable
  venue is the same off-chain-quote + on-chain-swap shape as Jupiter, plus
  DFlow's own BD onboarding. It reads chain state, not `/v1`.
- **Titan.** Not routable for free through Jupiter: a Titan venue is its own
  build, an **off-chain venue module** (the `TradingVenue` trait) plus an
  **on-chain adapter module**, both from a public template, with no stated
  audit or traction bar. Its quote must allocate nothing, average under a
  microsecond, and match the on-chain output exactly.
- **beethoven.** A library a calling program links, not an aggregator: it
  brings no aggregator flow, so no beethoven handler is built. A router or a
  calling program takes through `swap_exact_in` below.

**Routers (B1) — take-ix limit semantics.** *(Canonical name: the take is
exposed on-chain, in the IDL, and in the SDK as the `swap` instruction;
"take" is this spec's role name for the same call. This paragraph describes
`swap`, the direct callers' take; the SDK adapter's routers take through
`swap_exact_in`, described after it.)*
The take instruction's limit
argument is a **regular 8-significant-figure `Price`** (the worst acceptable
fill). The reserved encodings `0x0` and `0xFFFFFFFF` are **no-bound sentinels**
(see **program/vault.md → Price**), so a router must pass a real `Price` to get
slippage protection. Slippage protection proper is the separate `min_out`
argument, checked **once against the aggregate output net of both the taker fee
and the platform fee** — what actually lands in the taker's ATA. When that
aggregate falls short, the engine **soft-reverts**: it rolls back every
mutation, transfers nothing, emits no events, and returns **success**, so the
surrounding transaction survives. A **partial fill commits only when it clears
`min_out`** — a partial below the floor is rolled back in full, not committed.
`min_out == 0` opts out of *that comparison*, but not out of the soft revert: a
**zero fill soft-reverts regardless**, so a zero-`min_out` swap that matches
nothing still commits nothing. The one path that does **not** return success is
a **nonce overflow**, which restores state and then returns a hard error. The
book lives in a
**single market account** (vaults are inside it), so the take is **not
account-hungry** — its list doesn't grow with the levels or vaults a fill
crosses. What a multi-hop route does budget for is the fixed tail: the **+2
`event-cpi` accounts** the fill appends (see **program/events-and-emission.md →
Events and emission**), and the **+4** the platform fee adds (the optional
`(fee_authority, fee_ata)` group, plus the ATA and System programs that create
the fee account — see **program/order-matching.md → Platform fee**). Those four
are present even on a no-fee take, since Anchor encodes an absent optional
account as the program id rather than by dropping the slot. The SDK adapter's
`PLAIN_SWAP_ACCOUNTS_LEN` is that count, the number to read rather than pin (its
`SWAP_ACCOUNTS_LEN` counts `swap_exact_in`). If the budget ever binds, use the
**bare-self-CPI (+1)** escape hatch. The dominant cost is **CU** (the in-memory
book reconstruction), not account loading — consider a bounded top-of-book fast
path if a full reconstruction is too heavy, and validate each router's actual
swap-CPI contract before assuming a shared trait.

**Routers — the exact-in take, `swap_exact_in`.** A router that hands the venue
only an input amount and reads the output as a balance difference cannot use
`swap`: its soft revert and its partial fills would strand unspent input in the
router's account. `swap_exact_in(side, amount_in, limit_price_bits)` runs the
same matching walk and **errors unless the whole `amount_in` is consumed**
(`ExactInShortFill`): a zero fill, a book that runs out, a limit price or
expiry that stops the walk, and the leg cap all revert the transaction. There
is no `min_out` (the router checks the output itself) and no platform fee. It
takes **13 accounts**, against `swap`'s 17: `taker` (read-only signer),
`market`, `base_mint`, `quote_mint`, `base_token_program`,
`quote_token_program`, the taker's base and quote token accounts, the two
market treasuries, `clock`, and the 2 `event-cpi` accounts. The taker's token
accounts are checked for mint and token owner only, **not** the ATA derivation,
so they may sit at any address, such as a router's program-derived token
account. It emits the same per-leg `FillEvent`s as `swap` (see
**program/order-matching.md → SwapExactIn**). Size `amount_in` from a quote (the
SDK's `simulate_swap`): when a level-capped leg leaves a remainder too small to
buy one whole output atom at the next level, that remainder is unspent input
too, and the take reverts. Both token programs are accepted through the token
interface, classic SPL Token and Token-2022 alike.

The SDK adapter (`DropsetAmm`) builds `swap_exact_in` for every router, with the
13 accounts above (`SWAP_ACCOUNTS_LEN`), and its taker is whatever authority the
router names for the token transfers, never assumed to be the end user. Its
quote agrees with the instruction: an input the simulated walk would not fully
consume (thin depth, the leg cap, a sub-atom remainder) is reported as **cannot
fill** (`AmmError::CannotFill`), never as a partial amount (Titan's wrapper
reports it in Titan's form instead, below). Whether an input fills whole is not
monotone in its size (a sub-atom gap can sit at a level boundary), so a router's
size search finds an input that lands, not necessarily the largest. The plain
`swap` stays for direct callers (the TUI, the taker bot, tests), built from the
generated builder or `DropsetAmm::plain_swap_instruction`.

The SDK adapter is built for a named **deployment** (the router traits carry
no cluster) and takes the market account's **owner** with its bytes: an owner
other than that deployment's program id is refused before anything is quoted.
A lookalike market owned by a program at the localnet id, whose secret is
committed, would otherwise price a mainnet route from attacker data, even
though the swap itself still targets the right program.

**The Titan module.** Titan's venue module quotes through `TitanBook`
(`adapters::titan`), not `DropsetAmm::quote`, since its template runs the quote
and its bounds search under a no-allocation assertion and requires a
one-microsecond average. At each state update `TitanBook::update` builds a
**take ladder** per side (`take_ladder::TakeLadder`): the walk's rungs in
price-time priority, each with the depth a fill can take there and its full-fill
input, output and fee. A quote walks the rungs with scalar arithmetic and
computes only the taker-bound last leg. A differential test holds it equal to
`simulate_swap` with no limit and no platform fee; it allocates nothing and ran
in a few hundred nanoseconds on an 18-rung book. The quote takes no clock. The
ladders are a snapshot at the clock passed to the update, so a level that
expires before the swap lands is skipped on chain: the take then fills worse
levels, or short-fills and reverts. An input the book cannot fully consume is
reported in Titan's own form, `Ok` with `not_enough_liquidity` set and the
amount the walk consumed, never an error (every template error allocates). Each
quote carries the marginal rate, in raw output atoms per raw input atom net of
the taker fee, at the level its last atom trades at; an input that fills no leg,
zero included, carries the spot rate. The rate never rises with size. A chord
between two quotes can beat the rate at its left end by up to one input atom's
worth of output, plus one fee atom, for each full leg it crosses, because the
engine floors a full leg's input and its fee. Titan's suite allows two output
atoms of slack, so a market where one input atom buys many output atoms (a
high-value base with few decimals, sold) can fail its mean-value check on an
interval that crosses a level boundary.

### MCP servers — orthogonal to listing

Whether a vendor ships a Model Context Protocol server is **mostly
irrelevant to getting listed**. As of writing, official MCPs exist for
CoinGecko (read-only market data), Jupiter (docs-only), and DFlow (agent /
trading tools); DEXScreener, DeFiLlama, and Birdeye have only community
wrappers (and "Birdeye MCP" collides with an unrelated reputation-SaaS
product — not the crypto-data vendor); Titan has none. Every one is a
**consume-data / agent-tooling** surface, not a submit-your-DEX channel,
so none shortcuts the integration work above. DFlow's is the only one with
operational weight, and only as a consumer of DFlow's routing — still not
a listing path for us.

**Price feed — optional, display-only, conditional (open: h).** The protocol
and indexer are oracle-free. A USD/FX feed is deferred **only if every
aggregator-listed market has a USD-stable quote leg**; any non-USD-quote
flagship requires a USD reference feed (GeckoTerminal needs USD reserve/volume
to display). The *quoting* feed used by makers lives in the **MM-bot layer**,
not the protocol or indexer.

______________________________________________________________________

## 5. API surface

- **One REST service.** The prototype ships **`/v1` only** (frontend + bots):
  vaults, positions, prices, book/depth, fills. Heavy derivation (APR, PnL,
  FX-pair grouping) stays client-side; `/v1` returns raw state + rollups.
- **Aggregator namespaces** (e.g. the GeckoTerminal endpoints) are **thin
  transforms over `/v1`**, authored against each vendor's **published spec** and
  validated against **the vendor's fixtures** (not self-authored guesses).
- **OpenAPI 3.1** describes the owned surface — primarily the frontend `/v1`
  contract, where Dropset owns both ends and can codegen typed clients + a mock
  server. It is not a spec the aggregators "consume."
- **Volume flavor per consumer:** raw fills to OHLCV/order-book vendors;
  self-trade-adjusted to DeFiLlama-style wash-sensitive consumers.

______________________________________________________________________

## 6. SDK

Two independent codegen spines:

**(A) IDL → clients.** `anchor-cli` emits the IDL → **Codama** generates the
TypeScript (`@solana/kit`) and Rust clients (instruction builders, account /
event codecs, PDA helpers). CI discipline:

- **How the program is built** — the one canonical statement, which the Makefile
  and CI point at rather than restate. The **program crate** depends on
  `anchor-lang` 2.0 from the `anchor-next` branch, pinned by the lockfile. The
  **tooling** is the stable crates.io `anchor-cli`, pinned to an **exact**
  version (the Makefile's `ANCHOR_CLI_VERSION`, mirrored by the Tests workflow's
  `ANCHOR_VERSION`), which by default builds the **sBPF v3** ELF the program
  ships as, driven through the crates.io `cargo-build-sbf` rather than the Agave
  bundle's copy (the Makefile's `check-sbf` floor, the Tests workflow's exact
  `SBF_VERSION`). The exact CLI pin rather than latest stable is deliberate: the
  CLI generates the IDL, so its version is part of the IDL-diff baseline below.
  The crate pin and the CLI pin move independently: a crate bump is its own
  decision, never a side effect of a CLI bump. The measured toolchain facts and
  the probe recipe behind this bullet are in
  [program-build.md](program-build.md).
- **Gate CI on a diff of the full regenerated IDL.** `metadata.spec` is the
  Anchor **IDL-spec toolchain** version (constant once the CLI is pinned) and
  `metadata.version` is the program crate version — so an equality check on a
  single metadata string catches **neither** field/type/discriminator changes;
  diff the whole document.

**(B) Consensus math + book math → WASM.** Two solana-free crates, split by
audit severity. **`dropset-math-core`** holds the consensus-critical
arithmetic that **runs on-chain** — the `Price` codec, the pure matcher math,
and the share/NAV/PnL kernels (the seeding `isqrt`, single-leg deposit
sizing, the pro-rata withdrawal slice, and the perf-fee + realized-PnL
formulas). The on-chain program depends on it directly (the `Price` codec via
the `idl` feature; the matcher + share kernels through thin `&mut Vault`
wrappers), so a bug here is an on-chain bug — keeping the crate small focuses
the must-audit surface. **`dropset-interface`** holds the off-chain-only
half — the account-layout mirror and the just-in-time book reconstruction
(`simulate_swap`) that decode raw account bytes for routers, the `/orderbook`
depth endpoint, and the WASM client. It **depends one-way on
`dropset-math-core`** (no cycle) and never runs on-chain, so a bug there
mis-predicts a quote rather than corrupting state — lower audit priority,
parity-pinned by the conformance vectors rather than by the engine running
the code.

**Both clocks are inputs to book reconstruction.** Level expiry is
dual-domain (program/set-reference-price.md → **Expiry — the dual gate**): every
level carries a slot deadline and a wall-clock deadline and rests only while it
is inside both. So `simulate_swap` / `resting_levels` — and every mirror of
them, the pure-TS market view, the TUI, and the frontend book viz — take
`(now_slot, now_unix)`, the second in unix seconds. Passing one where the other
belongs is a **silent** wrong answer: the book renders depth the engine will not
fill, or hides depth it would. Off-chain consumers on a trusted, NTP-synced host
(the maker, the TUI) read `now_unix` from that host's clock rather than the
chain — the sysvar is itself a stake-weighted median accurate only to a few
seconds, so such a host is well inside the noise and the maker's re-quote path
pays no RPC for it. The browser frontend cannot trust the visitor's clock, so it
checks the device clock against `getBlockTime` and corrects it past a tolerance
(`frontend/lib/eclob/chainClock.ts`); removing that correction would let a
skewed device show levels the engine has already dropped. `now_slot` comes from
the chain, since nothing off-chain can derive it. The
`simulate_swap_vectors.json` fixture covers each domain independently
(slot-dead/wall-live, wall-dead/slot-live, and the boundary in each), so a
mirror that drops a conjunct fails rather than merely drifting.

Both compile to **WASM** for any TypeScript consumer that must run the exact
arithmetic. (The on-chain crates cannot target `wasm32`; a hand-mirrored port
is rejected.) `make wasm` builds one package over `dropset-interface` whose
`wasm` feature turns on math-core's, so it exports both the `simulate_swap`
binding and the `Price` codec bindings. Correctness is enforced by **shared
conformance vectors run in both Rust and TS CI**, generated from the engine's
reference traces; the vectors pin **both** the numeric outputs **and** the
chosen wire encoding (open: f) — or scope the first freeze to math and defer
wire-encoding conformance until (f) lands.

Three vector sets are checked in and replayed by both forks:
`price_vectors.json` (the `Price` codec), `quoting_vectors.json` (the
native↔relative book translation), and `share_vectors.json` (all six
share/NAV/PnL kernels above, so the frontend's deposit and withdraw sizing
in `frontend/lib/eclob/vaultTx.ts` runs the engine kernels through WASM;
its display-only PnL breakdown in `frontend/lib/data/pnl.ts` is a float
re-derivation that no vector pins). The `Price` vectors also pin the
**reject contract** via an `encode_reject` set: both forks reject non-finite
and negative inputs (Rust `from_value` → `None`, TS `encodePrice` →
`RangeError`), and also any finite value so large that `value * 1e7`
overflows `u64` (e.g. `1e300`, `1e13`). The latter used to diverge — Rust's
saturating `f64`→`u64` cast normalized huge values to a bogus finite
`Price` while TS threw — but `from_value` now rejects at that boundary so
the two forks agree; the `share_vectors.json` `merge_entry_basis` set
likewise pins the `weighted_average` blend for structurally-valid prices
above the FX band (exact-bigint precision and `u128` saturation).

A fourth fixture, `simulate_swap_vectors.json`, is scoped narrower than the
three above: it pins the book simulator rather than exercising the shared
math-core kernels. It carries three parts: `market_data`, the primary
market's account bytes; `markets`, a map of additional named buffers
(a `far_out` book resting an unaffordable level behind an honest one on each
side, and a `flush` book whose vault materializes its levels from a relative
profile instead of from `remaining`); and `books`, five expected resting
books — one at a live clock for each of the three markets, plus the primary
book at each expiry domain's deadline, where both sides come back empty.
Each case names the buffer it quotes against — `"primary"` means
`market_data`, anything else is a key in `markets`.

It has three readers, spanning four matchers:

- `sdk/interface/tests/wasm_conformance.rs`, gated to the `wasm32` target
  and run under `wasm-pack test --node`, drives the **compiled binding** —
  proving its decode, `side: u8` dispatch, and `Quote` marshalling.
- `sdk/interface/tests/native_conformance.rs` replays the same cases
  through the **native matcher** on the host, so a plain `cargo test`
  covers them. Six of the cases pin the dual expiry gate, and before this
  existed the entire Rust workspace was blind to them — dropping a
  conjunct from the native filter left `cargo test` green and surfaced
  only in the TS or wasm job.
- the TS suite drives the **pure-TS mirror**, and additionally replays the
  `books` block through the **committed** `.wasm` binary — the only
  behavioral gate on that artifact, since CI's byte-diff deliberately skips
  it (`wasm-opt` is not byte-reproducible across platforms).

Together with `programs/dropset/tests/sdk_conformance.rs` pinning the
native matcher to the engine in litesvm, that closes the chain
wasm-binding == native == TS mirror == engine.

One property sits outside that chain and needs its own oracle: the
equal-price **nonce** tie-break. A `Quote` cannot observe it — two levels at
one price fill to identical totals in either order — so no case replay and
no engine differential can see it, and comparing the emitted `books` only
catches a change once the binary is rebuilt. `native_conformance.rs`
therefore derives the expected order from the vaults' own nonces rather than
from the fixture, and the primary market deliberately gives sector 0 the
*newer* quote so that nonce order, sector order and DLL walk order disagree.

`sdk/interface` (`dropset-interface`) is an **off-chain** layout and simulator
crate: the account layouts and `simulate_swap`, with no instruction builders
and no CPI. **No on-chain CPI crate is built**; a program that takes on-chain
calls `swap_exact_in` (§ 4) through its own CPI.

______________________________________________________________________

## 7. Open decisions affecting this contract

This is the open-decisions list for the consumer contract — the **(open:
x)** markers elsewhere in this document point here. (Letters are
non-contiguous because they share a labelling scheme with protocol-level
decisions that do not affect this contract.)

- **(a)** Emit model — **resolved: per-leg emit.** Each matched leg is its own
  `emit_cpi!` `FillEvent` (see §1), so `event_ordinal` is the inner-instruction
  index and the PK `(slot, txn_index, signature, event_ordinal)` is frozen.
- **(f)** Price/amount wire representation — shared by events, SDK, OpenAPI.
- **(h)** Price-feed conditional trigger — required once any non-USD-quote
  market is listed on an aggregator.

______________________________________________________________________

## 8. The admin tool

`dropset-admin` (crate `admin/`) is the command-line tool for the admin work
done to the program by hand. It never holds a role's private key: each role is
an address, and the SSH agent signs for it, one 1Password approval per
signature. It talks to one RPC endpoint and the SSH agent and nothing else, and
nothing runs on a timer except the confirmation wait.

```sh
dropset-admin --config <path> <command> [flags]
```

**The config** is one TOML file of non-secrets, always named by `--config`;
there is no default path, and nothing is written under the home directory.
Each line is `key = "string"`; an unknown, repeated or missing key is refused
at load, and a rejected value is never printed.

| Key                        | Holds                                                        |
| -------------------------- | ------------------------------------------------------------ |
| `cluster`                  | `mainnet`, `rehearsal` or `localnet`                         |
| `rpc_url`                  | a 1Password reference on `mainnet`; a loopback URL otherwise |
| `op_account`               | the 1Password account the reference resolves in (mainnet)    |
| `base_mint`, `quote_mint`  | together name the one market                                 |
| `admin`, `leader`, `quote` | the role addresses                                           |
| `upgrade_auth`             | optional; the upgrade authority, default `admin`             |
| `ssh_sock`                 | optional SSH agent socket; default is the usual discovery    |
| `log`                      | path of the append-only log of every send                    |

`mainnet` requires the mainnet genesis hash; `rehearsal` (cloned mainnet state,
mainnet program id) and `localnet` (localnet program id) refuse it. The program
id comes from the SDK's deployment for the cluster, never from the file. Two
roles, or the two mints, sharing one address are refused. The RPC URL is
resolved through `op` at launch, never printed, and redacted from every error.

**Every command** refuses inside an AI agent's shell (any cluster), loads the
config, resolves the URL, checks the genesis, reads the registry and the market
as the command needs, once each, and prints its plan: the state read, each
transaction and its signers, and `PERMANENT` on a command that cannot be
undone. It sends only on a typed `yes` (no flag skips it), after re-reading and
refusing if the state the plan rests on changed (the vault's number and flags,
the admin set, or a deposit's or withdraw's bounds).
Each signature is verified against its address before the send, and each send
is appended to the log as `sent`, then `confirmed`, `failed` or `unknown`. The
signer pays, in every case.

**The commands**, each signed and paid by one key, `open-vault`'s two
transactions by one key each, save `rotate-leader`, which the program asks both
leaders to sign. The admin commands also read the registry and
refuse when the configured admin key is not in its admin set; the admin-signed
vault instructions pin the vault number read at plan time, so the program
refuses a sector reused before the send:

- `create-market --base-mint <pubkey> --quote-mint <pubkey>`: create the market
  for the two mints, signed and paid by the admin key, its fee waived.
- `create-vault`, taking `--name`, `--leader`, `--quote` and `--perf-fee-ppm`:
  create a vault on the config's market for the leader, the admin key passing
  it as an override, with its create fee waived. Outside deposits start closed.
  Refused when the leader already leads a vault there or the name is taken.
- `open-vault --vault <n>`: open vault `#n` to outside depositors in two
  transactions, the leader key's allow and then the admin key's approval. A
  re-run after a failure sends only the missing half.
- `set-leader-share --vault <n> --share-ppm <ppm>`: set vault `#n`'s minimum
  leader share, in parts per million of its shares; the admin key signs.
- `freeze-vault --vault <n>`: freeze vault `#n`; the admin key signs. Matching
  skips it, and its leader's key is barred from leading a vault on the market
  until the sector is reclaimed (freezing a closed vault puts that bar back).
  `PERMANENT`: there is no unfreeze. It is the one stop that needs neither the
  leader nor the quote key.
- `add-admin --address <pubkey>`, `remove-admin --address <pubkey>`: change the
  registry's admin set; the admin key signs. `remove-admin` refuses the
  configured admin key itself and the last admin.
- `set-vault-cap --cap <count>`: set the registry's cap on active vaults per
  market, which every market's create reads live; the admin key signs. The plan
  prints the current cap and the config's market's active vault count, so that
  market must exist. Refused outside the program's `1` to `10` and when the cap
  is unchanged. A cap at or under a market's count closes nothing; that market's
  creates refuse until closes bring the count under it.
- `rotate-leader --vault <n> --new-leader <pubkey>`: hand vault `#n` to a new
  leader key in one transaction, the old leader paying and the new one
  co-signing, so the SSH agent must serve both. Refused when the vault is
  frozen, or the new key is the zero address, the leader already, the
  configured admin or quote key, leads an open or frozen vault on the market,
  or holds a depositor position on this one; the plan warns when the new key
  holds no SOL. `PERMANENT`: undoing it needs the new key. A lost leader key
  cannot be rotated away; `cancel-quote` and `freeze-vault` still stop the
  vault.
- `rotate-quote --vault <n> --new-quote <pubkey>`: set vault `#n`'s quote
  authority; the leader key alone signs. The old quote key is not needed, so
  this is the rotation for a quote key in doubt. Refused for the zero address,
  the current authority, and the configured leader or admin key.
- `close-vault --vault <n>`: close vault `#n`; the leader key signs. Matching
  never visits it again, and its depositors can still withdraw. `PERMANENT`.
- `leader-deposit --vault <n> --quote-atoms <atoms>`: top up the leader's stake
  with that many quote atoms from its own token accounts, the program deriving
  the base leg, capped 100 bps above the plan's figure. Refused when the vault
  is frozen, closed or unseeded, or a token account holds less than its bound
  (the base account must hold the cap).
- `leader-withdraw --vault <n> --percent <1-100>`: withdraw that share of the
  leader's shares as read into its token accounts (created if absent, the
  leader paying the rent), each leg floored 100 bps below the plan's figure.
  100 takes them all, though fee shares minted at send stay behind on an open
  vault; there the minimum leader share can refuse it, and on a closed or
  frozen vault the floor is waived. A closed vault emptied this way is gone:
  the program frees its sector.
- `cancel-quote --vault <n>`: zero every level of vault `#n`'s profile, signed
  and paid by the quote key. Reversible: the node quotes again unless it is
  stopped first. The program has no pause instruction.

**Stopping a vault.** A vault's quotes outlive the node that wrote them, so
stopping the node stops nothing; the stop is an on-chain write. `cancel-quote`
(quote key) empties the book and is reversible: the next profile write re-arms
the ladder. The stops that hold are `PERMANENT`: `close-vault` (leader key; its
depositors can still withdraw, then `leader-withdraw --percent 100` drains the
leader) or `freeze-vault` (admin key alone). The program has no pause, so when
the node cannot be stopped or the quote key cannot sign, go straight to one of
those two. A quote key in doubt is replaced by `rotate-quote`, which the leader
key signs alone; then set the config's `quote` to the new key. A lost leader
key cannot be rotated away: `cancel-quote` and `freeze-vault` still stop its
vault.

**The stops** — each refuses with nothing sent, unless noted:

| Failure                              | What the tool does                                                                                                                     |
| ------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------- |
| An address no SSH agent serves       | refused before any plan                                                                                                                |
| Agent locked, or a prompt declined   | stops; names the key and the count signed                                                                                              |
| A rotation's second signature fails  | nothing sent: both signatures go in one transaction                                                                                    |
| Wrong cluster, or genesis mismatch   | refused before the plan, and again after `yes`                                                                                         |
| State changed between plan and `yes` | refused; run it again (a fill on a quoted vault changes a deposit's or withdraw's bounds: `cancel-quote` first)                        |
| The work is already done             | refused (a cancel on a zero profile, a frozen vault frozen again)                                                                      |
| `open-vault` second half fails       | the leader half stands; a re-run sends only the admin half                                                                             |
| Removing the admin key in use        | refused, as is removing the last admin                                                                                                 |
| The program would reject it          | refused at the simulation, with its logs                                                                                               |
| Payer short of the fee               | refused, naming the lamports to add                                                                                                    |
| RPC down or rate-limited             | one bounded retry per call, then stops                                                                                                 |
| Send lands, confirmation lost        | reports `unknown` with the signature (exit 3) and the block height it can land until; a re-run after that re-reads and refuses if done |
| Lost confirmation on a stake move    | a deposit or partial withdraw re-run sends again: check the logged signature first                                                     |

`make admin-localnet-test` runs every command end to end against a local
validator with the program preloaded, signed through a throwaway `ssh-agent`.
