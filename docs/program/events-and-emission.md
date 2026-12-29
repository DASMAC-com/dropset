# Events and emission

The protocol emits structured events on its **cold paths** so off-chain
indexers can reconstruct trades, liquidity flows, and fee accrual. The
**hot path emits nothing** — `SetReferencePrice` and `SetLiquidityProfile`
stay at two aligned `u64` stores (see **SetReferencePrice**); a leader's
quote refresh is recovered off-chain from account-state diffs, not from
an event.

**Mechanism — inner-instruction events (full fidelity, never dropped).**
Events are Anchor `#[event]` structs emitted via `emit_cpi!`: a self-CPI
whose *instruction data* carries the event, recorded as an inner
instruction. This is chosen for **full fidelity** — every fill of every
take must be recorded, even when a taker blasts through many price
levels. Inner-instruction data is **not** subject to the runtime's
cumulative ~10 KB-of-log-bytes-per-transaction limit
(`LOG_MESSAGES_BYTES_LIMIT`), so a large sweep never drops a fill. The
log-based alternative (`sol_log_data`/`emit!`) costs zero extra accounts
but **silently truncates** past that hard per-transaction ceiling — an
unacceptable, unrecoverable loss for the canonical trade record — so it
is rejected here. `emit_cpi!` requires the `event-cpi` feature and
appends two accounts, the `event_authority` PDA and the `program`, to
every emitting instruction.

**Account cost — cheap on the fill, matters only for routers.** This is
negligible on the taker fill itself: Dropset keeps the entire book
(`MarketHeader` + every vault) in a **single market account**, so a take
loads only a handful of accounts (the market, both treasuries, the
taker's two ATAs, the token program) and reconstructs the book in program
memory — it is **not** account-hungry, and +2 is immaterial. The cost
that matters is on **CPI callers (routers such as Jupiter/DFlow/Titan)**,
which thread our accounts into a multi-hop route under a tight
per-transaction account budget. If that budget ever binds, the
optimization is a **bare self-CPI** that carries the event in instruction
data but drops the `event_authority` auth PDA (saving one account — the
`program` account is still required for any self-CPI); origin is then
authenticated off-chain by program id + instruction binding. Default to
standard `emit_cpi!` for IDL/tooling compatibility.

**Emission points.** Whether an instruction emits follows from what it
does, not from a hand-kept roster — the `emit_cpi!` call sites in
[`lib.rs`](/programs/dropset/src/lib.rs) are the source of truth, and
each instruction's own spec section above records whether it emits. The
governing principle: an instruction emits exactly when it changes
economically-material state that an off-chain indexer **cannot**
reconstruct from end-of-slot coalesced account diffs. That is every
token-moving or share-changing flow (`CreateVault`, the deposit and
withdraw family — leader and force-withdraw variants included, each
paired with a `Realize` when it crystallizes fees; the force-withdraw
pair only on `admin-teardown` builds, inert on a build without it),
the per-leg `FillEvent` plus the take's one take-level event,
`PlatformFeeEvent` (only when a platform fee was skimmed), the
vault-lifecycle changes (`CloseVault`, `FreezeVault`), the two
authority rotations `SetLeader` and `SetQuoteAuthority` — a coalesced
diff collapses an A → B → C rotation inside one slot to A → C, and an
A → B → A one to nothing, which loses who held custody when and hides
from a maker that its own quoting delegation moved — the two name
writers `SetVaultName` and `OverrideVaultName`, for the same coalescing
reason (each carries both the old and the new name; `CreateVault`,
`FreezeVault` and `CloseVault` each carry the name they wrote or
blanked), the leader's fee retune `SetPerfFeeRate` (paired with a
`Realize` when its realize-first mints, and carrying the old and new
rate), the admin retuning levers (`SetMinLeaderShare`, `SetMarketFeeConfig`,
`SetTakerFee`, `SetRegistryDefaults`), and `SweepResidual` — which emits
on **every** call, including the zero-sweep case, because the three terms
it reports are a diagnosis an account diff cannot supply (see
**MarketHeader → Fee model → Residual sweep**).

The two **draining** closes emit for the same reason, and are the sharpest
case of the principle: `close_market_treasury` and
`close_registry_fee_vault` each transfer real value out — a leg's accrued
taker fee, a vault's collected market-creation fees — and then destroy the
account that held it. An indexer watching diffs sees the counter read zero
and the account vanish in the same slot, with no statement of where the
atoms went; the close is also the **only** path that moves accrued
protocol revenue, since `sweep_residual` subtracts the accrued counters by
design. So `CloseMarketTreasuryEvent` splits the outbound transfer into
`drained` and the `accrued_fee` share of it, and
`CloseRegistryFeeVaultEvent` reports `collected` — each naming its
`token_recipient` and `rent_recipient`, all of it unrecoverable once the
account is gone.

Everything whose entire effect is already
recoverable from a single account diff emits **nothing**: the leader
quote-refresh pair (`SetReferencePrice`, `SetLiquidityProfile`) on the
hot path, the vault-config setters (`SetAllowOutsideDepositors`,
`SetOutsideDepositsApproved`), the registry
and market bootstrap
(`Init`, `AddAdmin`, `RemoveAdmin`, `CreateMarket`), and the **purely**
rent-returning teardown closes — `close_market` and `close_registry`,
which move no tokens and whose whole effect is a refund of lamports.

**Per-emit cost.** Each `emit_cpi!` runs as a self-CPI: ~1000 CU
invocation overhead + `data_len/250` CU for the payload. The hard
ceiling is **64 inner instructions per transaction**
(`MAX_INSTRUCTION_TRACE_LENGTH`), not bytes. With per-leg emit (one
`emit_cpi!` per matched leg; see **Granularity** below), this count —
not the per-CPI 10 KiB data cap — would bound a take at
`64 − (top-level ix + token CPIs)` legs in one transaction, one fewer
when a platform fee is skimmed, since its `PlatformFeeEvent` is one more
self-CPI (a single `FillEvent` is a 256 B body behind a 16 B envelope,
nowhere near the data cap). In practice compute binds first: the walk
fills at most `MAX_LEGS_PER_SWAP` legs (see **Order matching** →
**Implementation notes — heap and capacity**), well inside the trace
count. Each emit writes its event on the stack: an event of fixed-size
fields, `FillEvent` and `PlatformFeeEvent` among them, takes `emit_cpi!`'s
one-argument form, whose buffer the event type sizes, and the five events
carrying a vault name take a 256 B stack buffer passed as the macro's storage
argument. The matcher still buffers a compact per-leg record and builds
each `FillEvent` from it just before its `emit_cpi!`, keeping one event
live at a time.

**Why fills must be events, not account diffs.** `market.nonce` is
bumped on every fill and every quote update, and a geyser stream
delivers end-of-slot *coalesced* account state — so per-fill price,
counterparty, and size cannot be recovered from account diffs alone. The
fill event is therefore the authoritative trade record. It carries the
taker and, per leg, the matched vault's **`leader` and `quote_authority`
directly** — not merely the vault's sector index, since sectors are
**reused via the free list** (see **Storage layout**), so an index is not
a stable attribution key; the inner-instruction budget easily affords the
pubkeys — alongside amounts, price, and post-fill inventory. **The
protocol does not stamp
an on-chain self-trade/wash flag** — there is no leader allowlist (see
**Registry**), a fresh wallet trivially defeats a signer-based check,
and the deliberately-minimized match loop should not carry it. Wash
classification is left to off-chain consumers, which have the
maker/taker identities to cluster on.

**Vault identity — every sector-carrying event also carries
`vault_seq`.** Pubkeys attribute a fill to a leader, but not to a
*vault*: one leader can open a vault, drain it, and reopen on the same
reclaimed sector. So every event that names a sector by `sector_idx` —
`CreateVault`, `CloseVault`, `FreezeVault`, `SetMinLeaderShare`,
`Deposit`, `Withdraw`, `Realize`, and `Fill` — also carries `vault_seq`,
the occupying vault's `seq` from the market's monotonic vault counter
(see **Vault**). `(market, sector_idx, vault_seq)` is the stable vault
identity. Without it, an RPC-poll indexer that misses one
`CreateVaultEvent` attributes the new occupant's flows to the previous
one. The seq is read while the sector is still occupied, so a draining
withdraw that reclaims its sector in the same instruction still names
the outgoing vault.

**Granularity — per-leg emit, every leg recorded.** A single take can
sweep many levels across many vaults (the sorted-`Vec` fill loop in
**Order matching**). The emit model is **resolved: per-leg emit** —
every matched `(sector_idx, level_idx)` leg is its own `emit_cpi!`
`FillEvent`, accumulated by the matcher and dispatched one at a time in
heap-pop (match) order, so a leg's inner-instruction index is a stable
ordinal. The one take-level event is `PlatformFeeEvent`, emitted once
after the fills when a platform fee was skimmed; per-take fill figures
(total fill, average price, total taker fee) are still derived off-chain
by grouping the legs of one transaction. An aggregated `FillBatch` was
considered and rejected — per-leg emit is the simplest fixed-size record, each
`FillEvent` sits far inside the per-CPI 10 KiB data cap so a leg never
splits, and the only emission ceiling is the 64-instruction trace count
above (not event size), which the leg cap keeps a take well inside.
Because fills ride as inner-instruction data rather than logs, no leg
is ever silently truncated: the leg cap stops the *walk*, never the
record, so every leg that filled is emitted and the
budget past the cap stays with the taker.

**Serialization mode.** Anchor v2's `#[event]` macro picks between two
serializers: the default (`wincode` with a borsh-wire-compatible
config; supports `Vec` / `String` / `Option`) and opt-in zero-copy
`#[event(bytemuck)]` (`repr(C)` POD structs only, written as
`bytemuck::bytes_of(self)`). The **fill event uses
`#[event(bytemuck)]`**: it is fixed-size by construction (taker plus
per-leg `leader` / `quote_authority` pubkeys, amounts, price, post-fill
inventory) and is the hot-path emission, so both the zero serializer
cost and the small stack footprint of the event-struct literal at the
macro site matter. The cold-path events (`Deposit`, `Withdraw`,
`CreateVault`, `Realize`) use the default `#[event]` — they benefit from
dynamic fields and emit too rarely for bytemuck to pay back.

**The `FillEvent` layout.** The body is 256 bytes, laid out by concern
on alignment-1 `Pod*` wrappers under the carve rule (see
**Conventions**): the four pubkeys, then `sector_idx`, `level_idx` and
`vault_seq`, then the two prices, then the amounts and post-fill
counters, then the byte-wide `side` and `leg_kind`, then a 46-byte
reserve. It has no padding fields; the IDL still renders each wrapper
as its integer. Three fields describe the leg against its level, so the
event alone answers what a reverse-order book needs:

- **`leg_kind`** — `0` when the leg consumed the level's own side
  (`Position::size`), `1` when it consumed the flipped side
  (`Position::flip_size`). **`side`** keeps its meaning, the taker's
  direction, so it never names the array filled; `leg_kind` does.
- **`flip_price`** — the level's `Position::flip_price` at emit, zero
  when the level cannot flip (its flip price is not matchable). On a
  primary leg it is where the proceeds now rest, so against
  `fill_price` it is the spread the level will capture. On a flipped
  leg it equals `fill_price`, the price the leg filled at.
- **`remaining_after`** — the allowance left after the leg on the side
  it consumed, in that side's atoms: `size` for a primary leg,
  `flip_size` for a flipped one.

The reserve is sized for five more `u64`-wide slots and six flags,
deliberately above the rule's minimum because a wire record's growth
costs every leg. As with accounts, the test decoder asserts it is
all-zero on every emit. **Carve options:** the five slots and six
flags the reserve was sized for are not yet itemized.

**Cold-path events are frozen after the first mainnet publish.** A default-mode
event is decoded field by field, and its discriminator hashes the event *name*,
not its fields. So a post-launch change would leave two body generations under
one discriminator, and a reserve could not help, because a body carrying a
`String` has no fixed offsets. The rule: after the first mainnet publish of the
program and its SDKs, any change to a Borsh event body, an appended field
included, **renames the event**, which gives it a fresh discriminator. No
decoder defaults a missing tail. The Rust decoder is strict in both directions —
a short body fails to decode and a wider one is rejected as trailing bytes (see
[`interface/events.md`](../interface/events.md) §2, "Decode strictness") — so a
body changed in place surfaces as a decode failure rather than as a plausible
old-shape event. The TypeScript fill decoder's slice to the fixed size is the
one allowance, and it is **bytemuck-`FillEvent` only**: that body grows by
carving its zeroed reserve, never past its fixed size, so the slice is
consistent with the reserve-carve rule above and admits no Borsh event. (The TS
SDK's generated Borsh struct codecs are not payload decoders and ignore a
remainder too; `interface/events.md` §2 says so.)

**Schema source of truth.** This section specifies the emit *mechanism*;
the event *schema* (the field-by-field layouts) is owned by the
program's `#[event]` structs and **canonicalized in the generated IDL**,
which off-chain clients are generated from and the self-CPI instruction
data decodes against. Default-mode events
encode borsh-wire-compatible, so existing borsh-decoder tooling keeps
working unchanged; bytemuck events surface in the IDL as a `repr(C)`
blob (tagged `{serialization:"bytemuck",repr:{kind:"c"}}`) and decode
by offset — indexers must read the IDL tag and dispatch accordingly.
Verified macro expansion and CU sources are in
[`docs/research/anchor-emit-cpi.md`](../research/anchor-emit-cpi.md)
§4.
