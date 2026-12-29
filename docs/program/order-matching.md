# Order matching

There is no persistent order book account. Each take builds a fresh
**ephemeral book** on the SVM program heap, uses it to fill the
taker, and discards it when the instruction returns. Levels are
read from `Vault.remaining`, where prices, sizes, and per-level
expiries are already materialized — the matching engine does no bps
arithmetic at match time.

The taker instruction is exposed on-chain as `swap` — that is its name in
code, the IDL, and the SDK. This document calls it "the take" as a role
name (and "the swap hot path" elsewhere); both name the same instruction.
A second take, `swap_exact_in` (§ SwapExactIn), runs the same matching
walk with all-or-nothing settlement for routers.

## Book construction

On every taker instruction:

1. **Iterate** `MarketHeader.vaults` (active DLL only — tombstoned
   and frozen-then-drained vaults are not visited; frozen vaults
   that still sit on the active DLL are excluded at heap build, so
   none of their levels is visited).

1. **Range-check** the vault's `reference_price.price`. Drop the
   vault entirely if out-of-range (this is the deferred validation
   from the leader's hot path — a nonsense price renders the vault
   unmatchable here).

1. **Flush if armed.** If `FLUSH_BIT` is set on
   `reference_price.stamp`, materialize `Vault.remaining` from
   `LiquidityProfile` and current inventory per the formulas in
   **LiquidityProfile → Flush**, and clear the bit with one `u64` store.
   **Per-side size gate.** Before materializing, sum each side's
   `size_bps`; a side whose `Σ size_bps > 10000` is thrown out of
   matching — its `remaining` sizes are written as zero, so the collect
   step below drops every level on that side — while the other side (and
   every other vault) still matches. This is the authoritative home of
   the `Σ size_bps ≤ 10000` invariant: an over-cap side is skipped, just
   as an out-of-range reference price skips a whole vault; it does **not**
   abort the take (so one corrupt vault can't DoS every taker). The
   stored `LiquidityProfile` bytes are left untouched, so a leader's
   ladder self-heals on their next valid `SetLiquidityProfile`.

1. Iterate both sides of `remaining`, reading **two counters** for a
   taker: the consumed side's own `size` at its `price` (asks for a buy
   taker, bids for a sell taker), and the opposite side's flipped
   `flip_size` at its `flip_price` — a filled bid rests as an ask a
   buyer meets, a filled ask as a bid a seller meets. Each level has
   one deadline pair, which governs both counters.

1. **Collect** each live counter as an entry — `price_key`, `price`,
   `stamp & !FLUSH_BIT`, `sector_idx`, `level_idx`, the `flipped` flag
   naming which counter it is, and `size` — pushing it onto a `Vec`
   allocated on the program heap and skipping counters where the size
   is zero, either deadline has passed
   (`now_slot >= remaining.expires_at_slot` or
   `now_unix >= remaining.expires_at_unix`), or the price is a sentinel
   (`ZERO` / `INFINITY` / invalid). `price_key` is the `u32` sort key:
   `price.as_u32()` for asks (lowest price is best) and
   `price.bid_key()` for bids (which maps the highest price to the
   lowest key, so a single ascending sort serves both sides without a
   per-compare branch). `FLUSH_BIT` is masked off the stamp before it
   becomes the `nonce` key, so a just-flushed vault doesn't sort
   younger than a previously-flushed one with the same underlying
   nonce.

1. **Sort** the collected `Vec` once by
   `(price_key, nonce, sector_idx, level_idx, flipped)`: best price
   first, then oldest quote (lowest nonce) on equal-price ties, then
   lowest sector and level index, and a level's own counter before its
   flipped one, as a final deterministic tiebreak. A single
   `sort_by_key` over this materialized snapshot reproduces the spec's
   cross-vault price-time priority. A binary min-heap with `pop_min`
   was the originally-researched structure (see **Implementation notes**
   below), but at `N_LEVELS = 8` the whole book is at most
   `max_vaults_per_market × 16` entries, so one sort of a flat `Vec` is
   simpler than maintaining heap order and carries no meaningful CU cost
   at this scale; the heap design is retained only as a rejected
   alternative.

1. **Walk** the sorted `Vec` front-to-back and compute each fill.
   Units depend on side:
   ask `level.size` is in base, bid `level.size` is in quote (see
   **LiquidityProfile → Flush**), so the min runs in whichever unit
   the maker's leg is denominated in. A flipped counter is denominated
   like the side it rests on — an ask's `flip_size` is a bid's quote, a
   bid's an ask's base — so below, `level.size` and `level.price` read
   as the entry's counter and its price.

   - **Asks** (taker buying base):
     `fill_base = min(taker_unfilled_base, level.size, base_atoms)`;
     debit `base_atoms -= fill_base`, credit
     `quote_atoms += fill_base × level.price`.
   - **Bids** (taker selling base): let
     `taker_unfilled_quote = taker_unfilled_base × level.price`;
     `fill_quote = min(taker_unfilled_quote, level.size, quote_atoms)`;
     debit `quote_atoms -= fill_quote`, credit
     `base_atoms += fill_quote / level.price`.

   In both cases the trade never debits more inventory than the
   vault holds, and the debit is the **gross** output leg — the taker
   fee is not left in the vault. (An entry with `vault_leg == 0` yields
   a zero fill; the loop moves on.) Decrement the taker's unfilled
   amount, decrement the consumed counter by the gross output fill, and
   add the taker fee (from `market.taker_fee_ppm`) to the
   output leg's `accrued_<leg>_fee_atoms` on the header — see **MarketHeader →
   Fee model**.

   **Every fill flips.** The same level's *other* counter is credited
   with exactly the input atoms inventory was credited, on every
   partial fill. An ask fill of `dx` base for `dq` quote does
   `size -= dx`, `flip_size += dq`; a fill of that flipped bid for
   `dq'` quote does `flip_size -= dq'`, `size += dq' / flip_price`. A
   partially filled level therefore quotes both sides at once. The
   forward credit runs only while `flip_price` is matchable, so a
   zero-spread level never flips; the reverse credit needs no gate,
   since a flipped counter exists only where the forward one ran.
   Neither credit is visible to the rest of the take — it lands on the
   side this taker does not consume. Equal atoms move on both ledgers,
   so a vault's resting allowance per leg never exceeds the inventory
   backing it, and the unquoted remainder the flush left on each leg
   never moves: what one direction can drain is bounded by the flush
   allowance. A fill against a flipped counter emits an ordinary
   `FillEvent` at `flip_price` on that level, with `leg_kind` set to
   flipped, so a consumer reads which side filled from the event alone
   (see **Events and emission → The `FillEvent` layout**): on a Buy,
   `(sector_idx, level_idx)` names either `asks[level_idx]` or the
   flipped side of `bids[level_idx]`.

   Because the `Vec`
   is sorted best-price-first, the first entry whose price crosses the
   taker's limit lets the walk `break` immediately — every later entry
   crosses too. Continue until the taker is filled, a level crosses
   the limit price, or the `Vec` is exhausted.

1. **Tear down.** The `Vec` buffer is freed with the transaction;
   debited inventory, the `size` and `flip_size` moves, the cleared
   `FLUSH_BIT` on any flushed vault, the `accrued_<leg>_fee_atoms` increments,
   and `market.nonce` persist to
   chain. Takers bump `market.nonce` per fill but never touch
   `reference_price.stamp` beyond clearing `FLUSH_BIT`, and never
   touch `Vault.remaining.price` or either of its expiry deadlines.

### Fill semantics — the take is exact-in

A take means "I put in these tokens." Both conversions in the walk
round toward zero, so the largest whole number of output atoms a
taker's budget buys generally prices back to slightly **less** than
that budget. That change cannot be spent at any later level — every
later level is priced worse, so it converts to zero output there. The
engine consumes it rather than handing it back, but **only where the
taker demonstrably accepted the price**:

- On a leg that **fills** and where the **taker's own budget** is the
  binding cap, the walk ends there and the taker's whole remaining
  input is transferred. The vault is credited only the priced input
  leg; the difference is the **residue**, bounded by the input cost of
  one output atom *at that level's price* — a price the taker just
  traded at, since they received output from this level.
- When the walk stops because the taker cannot afford one whole output
  atom at the best remaining level, **nothing is absorbed**. The
  taker's budget is what binds here too, so the symmetry is tempting —
  but they receive nothing at that level, so its price is not one they
  accepted, and it is chosen by whoever posted the level rather than
  bounded by the market. Absorbing here would let a vault leader rest
  a valid-but-far-out level at the tail of the book and confiscate the
  entire unspent budget of any walk that reached it, with `min_out`
  unable to object because the residue never reduces output. The
  remainder returns to the taker.
- When something else stops the walk — thin depth, an empty vault, or
  the limit price — the unspent budget is likewise still the taker's
  and is never transferred. A partial fill stays a partial fill.

The residue is booked to **neither** vault inventory nor an
`accrued_<leg>_fee_atoms` counter. It is not revenue and not a fee: it
is "someone sent in more than the engine could price," so it takes the
same path an unsolicited transfer does and sits in the treasury as
unattributed residual, recovered by `SweepResidual` (see **Treasury and
custody** below). Crediting the matched vault instead would hand one
leader a windfall the price it quoted did not earn, and lift depositor
NAV through `L = isqrt(base · quote)`.

The residue scales with the **value of one output atom**, not with the
output token's decimal count — a low-decimal token whose per-unit value
is correspondingly low cancels out entirely. In practice that is at
most one invisible atom into a 6-decimal token, and up to roughly one
cent of input where a single output atom is genuinely worth a cent.

## Implementation notes — heap and capacity

The ephemeral book is **heap-allocated**, not stacked: its length isn't
known until the active-DLL walk finishes, and even a worst-case buffer
would overflow the ~4 KiB SBPF stack frame. These constraints bound the
design:

- **Entry size.** Each collected entry (step 5 above) is ~40 B at
  8-byte alignment — the `price_key` (`u32`) plus the original `price`
  (kept for the fill math, so the sort reads the key and never decodes a
  `Price` twice), the masked `nonce` (`u64`), `sector_idx` / `level_idx`
  (`u32` each), the `flipped` flag, and `size` (`u64`).
- **Capacity.** A take reads two counters per level, so the book is
  bounded at `2 × max_vaults_per_market × N_LEVELS` entries. At the
  default cap (2 × 10 vaults × `N_LEVELS = 8` = 160 entries × ~40 B ≈
  **6.25 KiB**) it fits the **32 KiB default program heap** on its own.
  The book is the matcher's only heap structure sized by the market,
  reserved per **active** vault (`active_count`, never the slab length,
  which also counts tombstoned and free sectors); the rest is sized by
  the fill (see next). At ~640 B per active vault the book alone
  exhausts the default heap near **50 active vaults**; the fee-bearing take at
  the leg cap fits the default heap on every flipped book the tests build. Those
  books stop at thirteen vaults: flipping a level takes one sell, which fills
  one leg per vault up to the cap. So a `max_vaults_per_market` raised past ten
  re-measures the take's heap on the larger book first;
  `make program-heap-probe` covers books up to the cap's vault count.
- **The fill binds compute, so it is capped.** Each filled leg costs the heap a
  compact 80 B record (the per-leg part of its `FillEvent`, widened into the
  event only at emit time) and a 48 B rollback snapshot, pre-sized to
  `min(entries, MAX_LEGS_PER_SWAP)` so no doubling leaks; the emission writes
  each event on the stack, leaving the bump allocator only its self-CPI's two
  small lists a leg. What a leg costs that binds is compute: its match and its
  `emit_cpi!` self-CPI, about 9k CU. The leg count is attacker-shaped: one vault
  rests up to `2 × N_LEVELS` entries, own plus flipped, and nothing floors a
  level's size. So the walk fills at most **`MAX_LEGS_PER_SWAP` = 13** legs,
  declared once in math-core and read by the engine and the off-chain simulator
  alike, and stops there the way it stops on an exhausted budget — the taker
  keeps the remainder and the `min_out` soft-revert still runs. A book deeper
  than one transaction can settle gives a bounded partial fill or a clean
  soft-revert, never a heap abort at the default vault cap; a compute abort
  stays possible on a smaller budget or an unlucky key draw (see **Registry**).
  The sizing case is the costliest Sell measured, a Token-2022 fee-bearing quote
  leg behind nine hostile vaults' 144 skipped dust entries: 543,814 CU at 13
  legs, under the `SWAP_COMPUTE_UNIT_LIMIT` (550k) clients send
  (`sdk/rs/src/compute_budget.rs` lists the readings). The Buy mirror costs up
  to 577,200 CU with a platform fee and overruns that limit, and fits it without
  one on the test keys (see **Registry**). The cap was 19 until Anchor
  2.0.0-rc.4 raised each leg's emit cost by about 2.7k CU.
- **A cap change ships in order.** The cap is compiled into every client that
  quotes, the WASM build included, so no client may carry a higher cap than the
  deployed program: it would quote legs the program does not fill, which fails
  `swap_exact_in` with `ExactInShortFill` and leaves `swap` with a partial fill
  or a soft-revert. A client on a lower cap only under-quotes. So lowering the
  cap ships the clients first, and raising it ships the program first.
- **The cap's known limit.** At a cap under seventeen legs, sixteen dust entries
  ahead of the honest book, which one vault reaches alone once its bids flip,
  fill the whole cap: the take settles with no fill from the honest book. The
  taker keeps the rest of the budget, but a dust-quoting vault can deny takes a
  useful fill until its entries are consumed (`tests/flip.rs` pins both sides:
  one vault's eight asks are walked past, sixteen entries fill the cap). A cap
  of seventeen or more closes it for one such vault. A floor on materialized
  level size, the only lever against the dust shape itself, is a recorded
  product call, not built.
- **A heap frame raises the heap bound.** A `RequestHeapFrame` **does** raise
  it: the installed allocator (Pinocchio's `default_allocator!`) ends at the
  256 KiB maximum frame, so the bytes of a requested frame are usable; a
  sixty-vault book's take faults on the default heap and completes behind a
  256 KiB request (`tests/flip.rs`). The taker bot and the TUI's swap probe
  send that request (`SWAP_HEAP_FRAME_BYTES`); the frontend and a routed swap do
  not.
- **Bump allocator, no reclaim.** The runtime's default allocator is a
  bump allocator whose `dealloc` is a no-op, so each `Vec` doubling
  permanently leaks the old buffer for the rest of the instruction. The
  book is therefore pre-sized to its bound in one allocation, and is
  walked in place rather than copied.
- **Tear-down is free.** The `Vec` is dropped when the VM tears down the
  entire heap region at instruction return — zero work, zero CU.

The source-grounded version of these constraints — SVM heap mechanics, the
allocator and the matching recipe, each with a file:line permalink — lives in
[`docs/research/svm-heap.md`](../research/svm-heap.md), which also keeps the
rejected `BinaryHeap`/`pop_min` matcher as a considered alternative; the runtime
limits that govern emit fidelity (see **Events and emission**) are in
[`docs/research/anchor-emit-cpi.md`](../research/anchor-emit-cpi.md).

## Crossed leader quotes

The protocol **does not** auto-match leaders against each other. If
Leader A's ask drifts below Leader B's bid (e.g. because A just
`SetReferencePrice`'d without observing B), nothing happens on chain
until the next taker arrives. A crossed book is an arbitrage
opportunity — any taker can profit from it, including the leaders
themselves (a leader is just another pubkey on the taker side, so
self-arbitraging a stale neighbor is the cheapest path to clean it
up) — which gives leaders a standing incentive to keep their
reference prices honest without the matching engine needing a
leader-vs-leader pre-pass.

## Minimum-output guard (`min_out`)

The take instruction accepts a `min_out: u64` for SDK
composability. The matcher snapshots every touched sector's
inventory + both counters (`size` and `flip_size`) of each touched
level + `market.nonce` + both
`accrued_<leg>_fee_atoms` counters before
mutating, runs the full fill loop, then checks whether the
achievable net output — after **both** the taker fee and the
caller-declared platform fee, i.e. what actually reaches the
taker's token account — meets `min_out`. On
failure the snapshots are walked in reverse to restore exact
pre-swap state, the accumulators are rolled back to their pre-swap
values (a swap that does not commit must not leave phantom accrued
fee — see **MarketHeader → Fee model**), `FLUSH_BIT` is re-armed on
every vault the
matcher flushed during the walk, and the instruction returns
without emitting events or firing CPI transfers. No error — the
surrounding transaction survives so a bundle of instructions that
includes the swap doesn't unravel when no liquidity is available
at the caller's price.

`min_out == 0` is the legacy "any fill counts" behavior: a
zero-fill swap still soft-reverts (no events, no transfers), but
a partial fill with `total_out > 0` always commits. Frozen vaults
are skipped from the matching set entirely so an admin-initiated
freeze takes effect from the next taker instruction rather than
waiting for per-level expiry.

## Platform fee (caller-declared)

Two distinct fees come off the output leg, in a fixed order:
`fill → taker fee → platform fee`.

- **Taker fee** — protocol revenue. Per market, admin-set
  (`MarketHeader.taker_fee_ppm`, ppm), read on the hot path.
- **Platform fee** — integrator revenue. Declared per swap by the
  caller as `platform_fee_bps` (bps, not ppm), bounded by
  `MarketHeader.max_platform_fee_bps`, and paid out immediately.

The platform fee exists so a frontend or router earns a kickback for
routing flow to Dropset. Without it the eCLOB route is the one path
that earns an integrator nothing, which inverts the incentive to
route to our own book — including for our own frontend.

**Permissionless.** Any caller may declare a fee and name any
beneficiary; the program-enforced ceiling, not an onboarding step, is
what bounds the *fee*. There is no per-integrator state and no
allowlist.

One thing the ceiling does **not** bound: the beneficiary is
caller-chosen and never signs, so naming a fresh one each swap costs
the taker another rent-exempt balance for the new fee account, and
those lamports are recoverable by whoever closes it. A hostile
transaction builder can therefore extract SOL from its own takers
outside both the ceiling and `min_out`, which are denominated in
output-leg atoms. The taker signs, so this is consent-bounded rather
than an escalation — but the ceiling is not the whole story.

**Zero new state.** The fee is transferred in the same transaction as
the fill, to the beneficiary's token account for the swap's *output*
mint (base on a Buy, quote on a Sell). Nothing accrues, so there is no
claim instruction and nothing to reconcile. (Rejected: on-chain
accrual with a later claim — it would spare integrators a pre-created
ATA per output mint, at the cost of new state, a claim instruction,
and its own invariant.)

**The fee account is created on demand.** The optional account group
is `(platform_fee_authority, platform_fee_ata)`; a swap with no
integrator passes neither and declares `0`, so the direct paths (the
TUI, the taker bot, the `sdk/rs` router adapter, and the tests) carry
no fee plumbing. When a fee *is*
declared, the handler CPIs the ATA program's `create_idempotent` with
the runtime-selected output mint — which both derives the canonical
address (rejecting any other account) and creates it when missing,
with the taker funding its rent (the rent minimum for a token account
at the current rate) once per
`(beneficiary, mint)` pair. This is deliberately *unlike* DFlow, whose
`/order` rejects a request when the fee account doesn't exist.

Because the output leg is side-dependent and Anchor's account
constraints are static, there is no mint to bind the fee ATA to at
macro-expansion time — so it carries no `associated_token::*`
constraints and no `init_if_needed`. Deferring to the CPI is both the
only form that can key off the leg chosen at runtime and the stronger
check, since the ATA program is the authority on its own derivation.

**Rounding** is down, so the taker keeps the dust — matching the taker
fee. A rate whose fee rounds to zero atoms transfers nothing, creates
no account, and emits no event.

**The treasury invariant is untouched.** The two payouts — taker and
beneficiary — sum to the output leg net of the taker fee, which is
exactly what a single taker transfer paid out before the split. Note
that this is *less* than the matching loop debited from vault
inventory: the loop debits the **gross** output and books the taker fee
into `accrued_<leg>_fee_atoms`, so paying out `gross − accrued` is
precisely what keeps
`treasury.amount >= Σ vault.<leg>_atoms + accrued_<leg>_fee_atoms`
holding with no new slack on the output leg. (The exact-in residue is
an *input*-leg effect and is unaffected by how the output is split.)
The platform fee only *splits* that same outbound transfer
between two destinations; it moves no vault state and accrues none of
its own, which is why it needs no `min_out` rollback entry — it is
computed after that gate, from no vault state.

Worth stating plainly: this fee is charged to the taker, not to the
LPs. The vault trades at exactly the price it quoted and books the
same inventory either way; what the taker gives up is what the
integrator gains.

## SwapExactIn

`swap_exact_in(side, amount_in, limit_price_bits)` is the take a
router calls. A router (Titan, Jupiter) hands a venue only an input
amount and reads the output as a balance difference, with no step that
refunds unspent input. Under `swap`, a zero fill or a missed `min_out`
soft-reverts with success, and a book that runs out fills what it can
and leaves the rest with the taker. Either way the unspent input would
be stranded in the router's own account.

`swap_exact_in` runs the **same** matching walk as `swap` (one shared
function: book construction, price-time sort, per-leg fill, flip, taker
fee accrual and nonce bumps are identical), then requires the whole
`amount_in` to be consumed. Anything else fails with `ExactInShortFill`,
which reverts the transaction: no level filled, the book ran out, the
limit price or level expiry stopped the walk, or the
`MAX_LEGS_PER_SWAP` cap did. A taker-bound last leg that absorbs
exact-in residue counts as a full fill. A nonce overflow keeps `swap`'s
`MathOverflow`. On success the taker pays exactly `amount_in` and
receives the output net of the taker fee, and one `FillEvent` per leg
is emitted, byte-identical to what `swap` emits for the same legs.

How it differs from `swap`:

- **No `min_out`.** A short fill is an error, never a soft revert. The
  output floor is the router's own check on the balance difference.
- **No platform fee.** A router takes its cut on its own side, so there
  is no `platform_fee_bps` and no `PlatformFeeEvent`.
- **13 accounts, not 17**: `taker` (signer, read-only, since it pays no
  lamports), `market` (writable), `base_mint`, `quote_mint`, the two
  token programs, the taker's base and quote token accounts, the two
  market treasuries, `clock`, then the event authority and the program.
  There is no platform-fee authority or fee account, no associated
  token program and no system program.
- **Taker token accounts are not pinned to the ATA.** Each is checked
  for its mint and for token owner equal to `taker` only, so a router
  can pass a program-derived account holding its intermediate balance.
  This is the one deliberate loosening against `swap`.

`swap` itself is unchanged: its arguments, accounts and soft-revert
behavior are exactly as described above.

**Under a calling program.** `tests/swap_exact_in_cpi.rs` takes the
instruction by CPI from a test-only calling program
(`programs/cpi-caller`, never deployed) whose taker is its own derived
account, signing with its seeds, over plain token accounts that account
owns. On the ten-vault cold book (every vault flushed in the same
transaction), measured per side:

| Take                 | Transaction | Caller  | Dropset |
| -------------------- | ----------- | ------- | ------- |
| 1 leg (buy and sell) | 106,440     | 106,290 | 104,277 |
| 13 legs, buy         | 213,203     | 213,053 | 211,040 |
| 13 legs, sell        | 213,167     | 213,017 | 211,004 |

Dropset's own reading is identical to the same take sent directly, so the CPI
costs only the caller's 2,013 CU. A take at `MAX_LEGS_PER_SWAP` (13 legs)
completes under the caller on the 32 KiB default program heap, one invocation
deeper. This capped take, on a book with no dust, needs a compute budget past
the 200k default, well within the `SWAP_COMPUTE_UNIT_LIMIT` (550k) the taker bot
and the TUI send. Sent directly, a take the book could fill only across more
than 13 legs fails with `ExactInShortFill` and moves nothing, while `swap` on
the same state fills exactly 13 legs and keeps the change.
