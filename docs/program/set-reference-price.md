<!-- cspell:word alpenclock -->

<!-- cspell:word misprices -->

# SetReferencePrice

Hot path. Takes
`(vault_idx: u32, price_bits: u32, quote_slot: u32, quote_unix: u32)`
from the leader over just two accounts — the signer and the market.
`price_bits` is the raw `Price` encoding; `quote_slot` and `quote_unix`
are the two expiry datums (see **Expiry — the dual gate**). All three
are written verbatim, with **no** write-time validation. The one domain
guard is that the signer equals the target vault's `quote_authority`.

Both datums are **leader-supplied rather than read from the `Clock`
sysvar**, which is what keeps this path syscall-free: a program-side
clock read would cost ~100+ CU on a handler otherwise measured in tens.
Only the taker path, which already loads `Clock`, ever reads them back.

Storing an invalid `price` or a stale datum is fund-safe, not just
"skipped": matching gates every vault on `has_valid_reference_price()`
and re-checks each level's price and expiry, so an invalid price parks
the vault out of the book and a bad slot just never matures the levels
(self-grief). Value extraction never reads the reference price at all —
the HWM / perf-fee kernel is `L = isqrt(base·quote)` over inventory, so
a bogus quote cannot move a leader's high-water mark. Crystallized-PnL
reporting reads it, but only to split *reported* realized PnL into FX vs
yield; the tokens withdrawn are a price-independent pro-rata inventory
slice. `Deposit` keeps its own `ZERO` / `INFINITY` `entry_ref` guard
independently. Dropping the write-time checks (price validity, the
sentinels, the clock sysvar and its future/backdate bounds, the
occupancy and frozen gates) therefore moves no risk while removing the
clock account and most of the hot-path CU.

That argument covers an **invalid** price. A **valid but far-out** one is a
distinct case, and it is *not* parked out of the book: it materializes,
sorts, and matches like any other. Nothing bounds it — not `price_bits`
(any encodable `Price`, spanning ~1e-16 to ~1e16), not
`LiquidityProfile`'s per-level `price_offset_ppm` (any `u32` of ppm), and there
is no band, collar, or tolerance field anywhere in `MarketHeader`. That is
deliberate rather than an omission. A write-time band on the offset would
bound the ladder's *shape*, not its distance from the market, because the
offsets hang off a reference price the same leader chooses — so it is
circumvented by construction, and a band that bit would need an external
price truth this design refuses on purpose (the leader's stamp *is* the
price datum). Nor does anything off-chain substitute for one: the maker
bot's peg band and degraded-regime behavior are the bot policing *itself*,
so they discipline an honest leader's own quoting and place no limit
whatever on a buggy or malicious one. The arithmetic clamps remove only
the degenerate cases and bound neither side's distance from the market: a
bid offset at or above `1e6` ppm — a markdown of 100% or more — floors to
`Price::ZERO` and leaves the book, and a materialized price that escapes
the encoding does likewise on either side. Below that threshold both sides
quote arbitrarily far out, and in ratio terms **bids reach farther than
asks**: an ask factor tops out at `(1e6 + u32::MAX)/1e6`, roughly 4295
times the reference, while a bid offset of `999_999` ppm prices a level six
decades under it and still materializes as valid and matchable.

What bounds the loss is **taker consent**, applied downstream in three
layers — the per-level limit-price filter, the price-time walk that sorts a
far-out level to the tail (reached only once everything better is
exhausted), and the `min_out` soft-revert. The first two both key on price,
so only `min_out` is a genuinely separate instrument. A leader who
misprices their own pooled inventory harms themselves; a taker who crosses
a bad level chose to.

The invariant that follows binds every future consumer of a level price:
**never derive a value bound from a level's own price — only from a price
the taker demonstrably accepted.** A level price is adversary-chosen, and
the taker-consent argument above holds only for value moving through the
priced fill; anything debited *outside* that path escapes all three layers.
The exact-in walk obeys the invariant by giving `LegFill::Exhausted` no
residue field at all: that arm fires precisely when the taker receives
nothing *at that level*, so its price is not one they accepted and
`min_out` is no defense, since residue never reduces output. See **Fill
semantics — the take is exact-in**.

Reads `market.nonce`, writes `Vault.reference_price` as the `stamp`
(`market.nonce | FLUSH_BIT`) plus the three payload `u32`s — `price`,
`quote_slot`, `quote_unix` — laid out contiguously so they land as
adjacent stores. Increments `market.nonce`. Setting `FLUSH_BIT`
arms a pending materialization of `Vault.remaining`, deferred to the
next taker — so the leader write stays at two stores regardless of
`N_LEVELS`. No vault iteration, no reallocations, no profile touch.

**ASM fast path.** Because this is the steady-state hot path, the default
build (the `asm-entrypoint` feature, on by default) handles this
discriminator in a hand-written sBPF entrypoint (`src/asm/entrypoint.s`)
that short-circuits it ahead of Anchor's dispatcher and `call`s the
dispatcher for everything but the two quote writes (`SetLiquidityProfile`
shares the same preamble there). It mirrors the solana-free
`stamp_reference_price` kernel byte-for-byte; the reference build
(feature-off, `dropset_ref.so`) runs the same kernel through the plain
Anchor entrypoint and serves as the parity oracle (`tests/asm_parity.rs`
deploys both and asserts identical stamps and domain error codes). On
litesvm the fast path costs ~47 CU versus ~260 for the Rust entrypoint —
a ~82% saving. The offsets the assembly hardcodes are pinned against the
live layout at **compile time**: `build.rs` lifts the assembly's `.equ`
table and `src/asm_offsets.rs` asserts each symbol against the
`offset_of!`-derived value, so a `layout.rs` change breaks the build
rather than silently mis-stamping. The `.equ` block is now the only place
those offsets are written by hand for the assembly's use; `layout.rs`'s
own size assertions are a separate wire-compatibility pin on the structs,
not a second copy of the assembly's offsets.

**Minimize copies: fuse adjacent 32-bit fields into one 64-bit move.**
Registers are 64-bit, so a word-at-a-time copy of two adjacent `u32`s
wastes half of every load and store. `quote_slot` and `quote_unix` are
adjacent, in the same order, on both sides of the stamp — instruction
data `+9`/`+13` and vault `+124`/`+128` — so the pair moves as a single
`ldxdw`/`stxdw` rather than two `ldxw`/`stxw` pairs. That is worth
exactly the two instructions it removes: adding the `quote_unix` datum
originally cost one extra load/store pair (~47 → ~49 CU), and fusing the
pair gives it back (~49 → ~47), so the second expiry domain is now free
relative to the single-datum baseline.

This is a general rule for the hot path, not a one-off: **when new
fields land here, place same-width ones adjacently and move them
together.** The rest of the entrypoint already obeys it — the
`quote_authority` compare reads 32 bytes as 4×`u64`, and the profile
write is one `sol_memcpy_` rather than 36 hand-rolled pairs — and the
remaining single-word accesses (the discriminator byte, `vault_idx`,
`price`) have no adjacent same-domain partner to pair with, so they are
already minimal.

The adjacency the fusion depends on is **pinned, not conventional**.
`layout.rs` const-asserts `quote_unix == quote_slot + 4` (and the same
for the `Level` and `Position` domain pairs), while `asm_offsets.rs`
asserts the **absolute** offsets the assembly hardcodes — read out of
the `.s` itself rather than re-typed, `base_atoms` included as the fused
store's upper bound. `asm_parity.rs` covers the remaining half at
runtime: that the instruction-data side reads as one little-endian
`u64`, which no const-assert can see. Both are needed: the const-assert
pins adjacency but would stay green if the whole record moved. A
field reorder that split a pair would leave every size assert green and
Rust correct while silently turning the fused store into one that writes
the wall datum into the slot field — so it breaks the build instead.

Off-chain pre-signing: because both datums are supplied by the leader
rather than read from the clock, a quote can be signed at slot N and
relayed at slot M > N, with on-chain expiry math anchored to N.

## Expiry — the dual gate

A level rests only while it is inside **both** of its deadlines:

```text
live  ⇔  now_slot < expires_at_slot  ∧  now_unix < expires_at_unix
```

with `now_slot = Clock.slot` and `now_unix = Clock.unix_timestamp`
(clamped into `u32`: a negative sysvar value would wrap into the far
future and resurrect every expired level). Taking the **min of two
leader-supplied bounds** is never worse than either alone, and the two
answer different failure modes:

- The **wall** bound is what survives a cluster halt. Slots stop ticking
  while the cluster is down, so a slot-only ladder returns at restart
  with its full budget intact against a pre-halt price — hours of price
  movement delivered into one block, against spreads that assume price
  continuity.
- The **slot** bound is what gives a tight level a *fast* deadline,
  which the wall domain cannot express at the resolution required (see
  the ~15 s floor under **LiquidityProfile → Flush**).

**The two domains are typed apart.** A slot count and a unix second are
both `u32`, and the layout deliberately keeps each pair adjacent (see
the ASM note above), so every surface that touches expiry carried two
same-typed values side by side — and a review's mutation experiment
showed a transposition left the whole Rust and TS suites green until the
fixtures were given distinguished values. The guard is now structural
rather than conventional: `dropset-math-core`'s `clock` module defines
`SlotTime`/`SlotSpan` and `WallTime`/`WallSpan` as `repr(transparent)`
newtypes, with branded mirrors in `sdk/ts/src/clock.ts`, and the only
arithmetic offered is `Time + Span → Time` within a domain plus
comparison within a domain. All four ways the domains were confusable —
datum/datum, offset/offset, now/now, and a datum paired with the wrong
offset — are compile errors in **Rust**, pinned by `compile_fail`
doctests. TypeScript catches three of the four: a branded `number` is
still assignable to `number`, so a *relational comparison* across domains
(`slotSpan(a) < wallSpan(b)`) type-checks, while assignment and parameter
passing do not. The `@ts-expect-error` assertions in
`sdk/ts/src/clock.test.ts` pin what TS does catch, and record that gap
explicitly rather than implying parity. The types are
layout- and IDL-invisible: stored fields keep their alignment-1 pod
wrappers and hand these out through typed accessors, and the assembly
never sees them. Instruction arguments and the conformance fixtures stay
raw `u32` — they are wire formats — so the distinguished-fixture-values
convention still covers those.

**Safety.** Both datums can only shorten or lengthen the life of the
leader's *own* levels, so the write path keeps its no-validation stance
and no trust boundary moves. Note the lemma's *shape* differs from a
stored absolute expiry: because every offset is measured **from** its
datum, a far-future datum **extends** the leader's own level lives
rather than merely opting out of the protection. That is still
self-harm-only — a leader can already choose arbitrarily long offsets —
but it is the reason the argument is stated in terms of "the leader's
own quotes" rather than "can only shorten".

**Reshape extends wall life.** `SetLiquidityProfile` writes offsets
against the *existing* datums, so a reshape without a fresh price
lengthens each level's remaining life. That is the leader's own choice;
it is documented, not gated.

**Honest limits.** This is a staleness cap, not halt immunity, and the
binding domain depends on the cluster's clock:

- Under **today's** clock, `unix_timestamp` is a stake-weighted *median*
  of vote-transaction timestamps, each projected to the current slot and
  clamped to an epoch-start-anchored PoH expectation (+25% fast / −150%
  slow). It is clamped, never rejected — there is no block-level
  timestamp stamp and no consensus rejection. The clamp is also what
  allows a post-restart *jump* equal to the accumulated fast headroom,
  which is what kills a pre-halt book in block 1.

- Under a **leader-stamped** clock, there is no post-restart jump:
  cluster time recovers an outage-sized deficit at roughly 2× pace.
  Wall-TIF halt protection weakens there, and the slot conjunct — slots
  resume ticking at restart — becomes the fast protection instead. That
  design also carries its own caveat: a run of byzantine or bribed
  consecutive leaders can hold the clock back by Δ, with ~Δ recovery.

  This is **shipped code awaiting activation**, not a direction. The
  0363-design clock is in the Agave 4.3 line (verified against Agave
  master: `block_component_processor.rs`, `bank.rs`); the mainnet
  activation window opens **2026-09-28**, October is targeted, and the
  feature gate is not yet in the tracker queue. SIMD-0363 itself was
  closed unmerged and SIMD-0307 specifies only the footer field, so the
  *ratified* artifact never matched the implementation — which is why
  the earlier "direction, not decision" framing read the situation
  wrong. SIMD-0326 separately removes the vote transactions today's
  clock is derived from.

  Three refinements matter for expiry:

  - Programs read the **parent block's** footer stamp. The footer
    arrives at block end, so the sysvar is one block stale by
    construction — a bounded, known offset rather than a source of
    drift.
  - The 2× catch-up bound is computed from **actual per-slot
    durations**, not a hardcoded 400 ms. SIMD-0525 stages four gates
    (350 / 300 / 250 / 200 ms), with mainnet 350 ms activating from
    ~2026-08-17.
  - The transition is a **hard switch** — a mid-epoch genesis
    certificate, with one block written twice — not a parallel-operation
    period. Nothing should assume the two clock regimes overlap.

  A **nanosecond clock account** exists in the same code but is
  consensus-internal and **not a design input**: a private PDA (seeded
  `"alpenclock"` off the Alpenglow feature-gate id), system-owned, an
  8-byte wincode `i64`, with no SDK-declared id, no sysvar access path,
  and no ratified SIMD behind it. Do not integrate against it. The
  seconds-granularity `Clock` sysvar remains our only clock interface,
  so the ~15 s wall-TIF floor stands.

The dual gate is therefore robust under **both** regimes, which is why
it is adopted rather than either single-domain design. A residual
remains for slot-*unbounded* deep tiers under a leader-stamped clock
(they survive roughly half their wall TIF of post-restart chain time at
pre-halt prices); that is a tier-policy question for the ladder retune,
not a layout one. Avoid hardcoding a slot duration in either docs or bot
math — SIMD-0525 stages slots 400 → 200 ms without touching
`unix_timestamp`; prefer cluster-provided parameters. Local rehearsal
against the new regime is possible with the validator's opt-in
`--alpenglow` flag (v4.2+).

The unconditional mitigation — bot startup / reconnect quote
invalidation — is independent of all of this and stays required.
