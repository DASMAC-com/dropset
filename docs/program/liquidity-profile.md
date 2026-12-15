# LiquidityProfile

Each level carries a `price_offset_ppm` in **ppm** (1_000_000 = 100%)
from `reference_price.price`, a `flip_spread_ppm` (also ppm, off the
level's *own* absolute price), a `size_bps` as fraction of vault
inventory in **basis points** (10000 = 100%), and one expiry offset
per domain — `expiry_offset_secs` after `quote_unix` and
`expiry_offset_slots` after `quote_slot`. The two scales differ on
purpose:
prices need sub-bp granularity (so `Ppm32`), sizes do not. Direction
is implicit from which array the level lives in: bids subtract the
price offset from the reference, asks add it.

Nothing in `LiquidityProfile` is in absolute atoms or absolute slots —
the materialization to atoms and absolute slots happens at flush
time (see below). This lets a leader reshape the ladder once via
`SetLiquidityProfile` and then leave it alone: as inventory drifts with
fills, subsequent flushes auto-rescale the level sizes to the
current `(base_atoms, quote_atoms)` without any further input from
the leader.

The byte-exact layout is owned by
[`state/market/layout.rs`](/programs/dropset/src/state/market/layout.rs)
(`LiquidityProfile`, `Level`) — the IDL carries only the profile blob's
width, since the slab is opaque to it: per-side arrays of `N_LEVELS`
`Level`s, top of book first, each carrying
`price_offset_ppm`, `flip_spread_ppm`, `size_bps`, `expiry_offset_secs` and
`expiry_offset_slots` in that order. The load-bearing invariants:

- **Per-side size cap.** `Σ size_bps ≤ 10000` per side. The sum at
  exactly `10000` fully commits that leg; a lower sum leaves a reserve.
  The invariant is enforced **at match time only**: a side whose sum
  exceeds `10000` is skipped (its levels don't materialize) rather than
  aborting the take — see **Order matching → Book construction**.
  `SetLiquidityProfile` stores an over-cap ladder without complaint.
- **Unit asymmetry.** `size_bps` is a fraction of the matching
  inventory leg — `base_atoms` for asks, `quote_atoms` for bids — so a
  materialized **bid** size is denominated in quote atoms (the leader
  allocates their quote pool across bid prices), an **ask** size in
  base atoms.
- **Implicit direction.** `price_offset_ppm` is a ppm spread from
  `reference_price.price` whose sign is implicit: bids subtract, asks
  add. The two expiry offsets are measured from their own datums, and
  `flip_spread_ppm` from the level's own price. All four materialize to
  absolute values at flush (see below).
- **Flip in place.** A level flips when it fills: an ask's proceeds
  rest as a bid at `price × (PPM − flip_spread_ppm) / PPM`, a bid's as
  an ask at `price × (PPM + flip_spread_ppm) / PPM` — relative to the
  level's own absolute price, never the reference, and with no new
  order or allocation, only the level's second allowance (`flip_size`).
  See **Order matching → Book construction** for how a fill credits it.
  A zero `flip_spread_ppm` does not flip, byte-for-byte the behavior of
  a level without it: the flush writes the `ZERO` sentinel into
  `flip_price`, and a fill credits `flip_size` only while `flip_price`
  is matchable.

## Flush

When `SetReferencePrice` or `SetLiquidityProfile` arms the `FLUSH_BIT` on
`reference_price.stamp`, the next taker to hit this vault performs a
one-time materialization across all levels into `Vault.remaining`:

```text
// PPM = 1_000_000. Let a = asks[i], b = bids[i].
// deadline(datum, off) = 0 if off == 0 else datum +sat off

asks_remaining[i].size       = base_atoms × a.size_bps / 10000  // base
asks_remaining[i].price      = ref.price × (PPM + a.price_offset_ppm) / PPM
asks_remaining[i].expires_at_unix = deadline(ref.quote_unix,
                                             a.expiry_offset_secs)
asks_remaining[i].expires_at_slot = deadline(ref.quote_slot,
                                             a.expiry_offset_slots)
asks_remaining[i].flip_price = ZERO if a.flip_spread_ppm == 0
                          else asks_remaining[i].price
                             × (PPM −sat a.flip_spread_ppm) / PPM
asks_remaining[i].flip_size  = 0

bids_remaining[i].size       = quote_atoms × b.size_bps / 10000  // quote
bids_remaining[i].price      = ref.price × (PPM −sat b.price_offset_ppm) / PPM
bids_remaining[i].expires_at_unix = deadline(ref.quote_unix,
                                             b.expiry_offset_secs)
bids_remaining[i].expires_at_slot = deadline(ref.quote_slot,
                                             b.expiry_offset_slots)
bids_remaining[i].flip_price = ZERO if b.flip_spread_ppm == 0
                          else bids_remaining[i].price
                             × (PPM + b.flip_spread_ppm) / PPM
bids_remaining[i].flip_size  = 0
```

**A flush re-centers the flips.** `flip_price` is computed in decoded
space off the level's freshly materialized `price`, exactly like `price`
off the reference, and stored re-encoded; a zero spread, or a result the
encoding cannot hold, falls to the `ZERO` sentinel, which is not
matchable, so that flipped side does not rest. Writing the sentinel at a
zero spread rather than the identity is what keeps a non-flipping level
from resting a same-price reverse order after a fill, and leaves its
flip fields all-zero bytes. `flip_size` is zeroed on every flush, so
whatever has flipped since the last one is folded back into inventory
and re-laddered by `size_bps`.

**Zero is dead, in either domain.** `deadline` maps a zero offset to
zero rather than to the bare datum, so "no life in this domain" survives
the addition instead of collapsing onto the datum — a leader stamping a
future datum cannot give a zero-life level a deadline still ahead of the
clock. Folding the check in at flush time (once per quote) also keeps
the taker's per-level gate a single unconditional compare per domain. A
ladder armed before any reference price is all-zero and dead by the same
encoding.

**Both datums come from the stored quote, never the live clock.** This
flush runs lazily inside the *first taker's swap* after `FLUSH_BIT`
arms, so a clock read here would be **attacker-scheduled**: in the halt
scenario the first post-restart taker is precisely the pick-off flow,
and its own transaction would refresh the very quote it is picking off.
Staleness must anchor at quote-write time. The constraint applies to
both domains, and a future refactor must not "optimize" either stamp
into the flush.

**`ref.price` is decoded here.** `Price` is a comparison key, not an
arithmetic type (see **Price**), so the offset math runs in decoded
space: decode `ref.price`, apply `(PPM ± offset) / PPM`, and store
`remaining[i].price` as the re-encoded absolute `Price`. The matching
fill loop likewise decodes a level's `Price` to a scaled ratio for the
atom arithmetic — a shift plus a base-10 scale, cacheable on the
ephemeral heap entry so a level is never decoded twice in one take.

Note the unit asymmetry: ask `size` is in **base atoms** (the maker
is offering base), bid `size` is in **quote atoms** (the maker is
offering quote). Off-chain renderers that want a base-equivalent bid
size for display compute `size / price`.

A u128 intermediate is used during multiplication to avoid u64
overflow (relevant for both the price and size computations); the
result is truncated back to the native field width. The `−sat`
operator on bids is saturating subtraction — bid `price_offset_ppm`
values ≥ 1_000_000 ppm produce a 0 bid price, which is range-checked
out at match time. The per-side `Σ size_bps ≤ 10000` invariant is
applied here at flush: a side whose sum exceeds `10000` has its
`remaining` sizes written as zero (thrown out of matching, see **Order
matching → Book construction**), so on any side that *is* materialized
the sum never exceeds the inventory leg and no runtime clamp is needed.
`FLUSH_BIT` is then cleared with one `u64` store.

Properties:

- **Per-flush allowance is preserved.** Once `size` decrements to
  zero at level `i`, that level is dead until the next flush —
  even if inventory remains. This caps per-flush drainage and
  prevents takers from chain-draining a stale top-of-book across
  successive instructions.
- **Inventory snapshot is automatic.** The leader doesn't manage
  absolute sizes; the percentages bind to whatever inventory exists
  at flush. After heavy buying drains base, the next flush
  automatically rescales the ladder to the new (smaller) base leg.
- **Deposits and withdrawals carry the snapshot.** They never arm a
  flush (which would zero every `flip_size`, letting any depositor
  wipe the leader's flipped proceeds). Instead both counters, `size`
  and `flip_size`, are scaled by `new_leg / old_leg` of their own leg,
  floored, so a level keeps its fraction of inventory through any
  move. Scaling both directions alike is what makes a deposit then
  full exit neutral; scaling `flip_size` on withdraw only would let a
  depositor's round trip cut the leader's flipped allowance by its
  share each time. Without the rescale, a deposit-flush-withdraw cycle
  can leave a 20% level sized at the whole remaining leg.
- **Per-level expiry stratifies the ladder.** A leader can give
  top-of-book short offsets and deep levels much longer ones, so flush
  cadence is graded by depth instead of forced to the top-of-book rate.
  Having both domains per level is what makes the *tight* end
  expressible: the cluster clock is second-denominated and accurate
  only to a few seconds, which floors any wall TIF at ~15 s, so a
  sub-second dead-man tail behind the quoter's latest stamp can only be
  said in slots.
