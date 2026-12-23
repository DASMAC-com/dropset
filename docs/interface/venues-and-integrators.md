<!-- cspell:word Defi -->

<!-- cspell:word ohlcv -->

<!-- cspell:word rollups -->

# The venue mapping and the integrators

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
  Its USD figure depends on the conditional price feed (§4, price feed).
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
The per-vendor scoping here is authoritative. `/v1` below names an owned,
read-only REST surface (raw state plus rollups, described by OpenAPI 3.1);
nothing serves one today, since the prototype indexer that did was removed.

Checked against each vendor's current (2025–2026) onboarding, framing an
integration as a thin transform over `/v1` holds cleanly for essentially
**one** path (CoinGecko), partly for a **second** (DeFiLlama's volume
adapter), and **not at all** for the other five — they either never touch
`/v1` or need surfaces beyond it. The seven aggregator vendors fall into
**three integration shapes** (DeFiLlama spans two — its volume and TVL
adapters differ), and only the first is served by `/v1`. Volume
flavor is per consumer: raw fills to OHLCV / order-book vendors,
self-trade-adjusted to wash-sensitive ones.

| Consumer                              | Integration shape                                                                                                                                                                                    | Feeds from               | Control / adapter owner                               | Needs from us                                             |
| ------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------ | ----------------------------------------------------- | --------------------------------------------------------- |
| **CoinGecko / GeckoTerminal**         | Project-hosted, read-only REST adapter conforming to GeckoTerminal's non-EVM on-chain DEX spec (`/latest-block`, `/asset`, `/pair`, `/events`); the vendor polls it. Order-book shaped.              | **`/v1`**                | **Ours — fixtures-ready** (most listable Solana path) | GeckoTerminal on-chain DEX endpoints + new `/v1` surfaces |
| **DeFiLlama** (volume / fees)         | `dimension-adapters` **JS PR** whose per-day `fetch` may call `/v1`. Report **self-trade-adjusted `dailyVolume`** (DeFiLlama de-washes) + `dailyFees`; OHLCV / order-book vendors get **raw** fills. | **`/v1`**                | Ours (PR + their review)                              | de-washed `dailyVolume` + `dailyFees`                     |
| **DeFiLlama** (TVL)                   | `DefiLlama-Adapters` **JS PR**                                                                                                                                                                       | **on-chain vault reads** | Ours (PR)                                             | vault balances (the deferred TVL rollup)                  |
| **DEXScreener**                       | Vendor-side crawler / partner request                                                                                                                                                                | on-chain (their parser)  | **Out of our control — "live on vendor"**             | listing packet: program id + audit + decoder              |
| **Birdeye**                           | Vendor-side crawler / BD partner                                                                                                                                                                     | on-chain (their parser)  | **Out of our control — "live on vendor"**             | same listing packet                                       |
| **Jupiter**                           | Off-chain **quoting Rust adapter (B1)** implementing the `Amm` trait                                                                                                                                 | **on-chain state**       | Ours (SDK) + Jupiter onboarding                       | slippage-bounded take ix + stable account metas           |
| **DFlow**                             | Routing venue (aggregator); same off-chain-quote + on-chain-swap shape                                                                                                                               | **on-chain state**       | Ours (SDK) + DFlow BD                                 | same as Jupiter                                           |
| **Titan**                             | Own off-chain venue module + an on-chain adapter module, both from a public template; no stated audit or traction bar.                                                                               | **on-chain state**       | Ours (SDK + adapter module) + Titan review            | `swap_exact_in` + an allocation-free, exact quote         |
| **beethoven**                         | A library a calling program links; it brings no aggregator flow. **No handler is built**; a calling program takes through `swap_exact_in`.                                                           | on-chain CPI             | None — not an integration                             | —                                                         |
| **Dropset frontend**                  | Reads vaults, positions and fills straight off the market accounts and the program's transactions.                                                                                                   | **on-chain state**       | Ours                                                  | —                                                         |
| **MM bots** (incl. the reference bot) | Read book / vault / fill state over RPC; drive quoting via the SDK.                                                                                                                                  | **on-chain state** + SDK | Ours / community                                      | —                                                         |

### Transforms over `/v1` — the listable path (CoinGecko, DeFiLlama volume)

Only **CoinGecko / GeckoTerminal** and **DeFiLlama's volume adapter** are
genuine transforms over `/v1`, and both need surfaces beyond raw state and
rollups. Each is authored against the vendor's **published spec** and
validated against **the vendor's fixtures** (not self-authored guesses).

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
below), never `/v1`.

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
