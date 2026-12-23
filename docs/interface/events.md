<!-- cspell:word undercount -->

# The event contract and its wire representation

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
`#[event]` structs, the SDK, and any owned REST surface's types.
