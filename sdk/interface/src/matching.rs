//! Off-chain book reconstruction + fill simulation.
//!
//! A faithful port of the on-chain matcher in
//! programs/dropset/src/instructions/swap.rs: walk the active DLL,
//! materialize each vault's live levels (flushing from the
//! `LiquidityProfile` when `FLUSH_BIT` is armed, else reading
//! `remaining`, flipped counters included), sort by cross-vault
//! price-time priority, then fill the taker leg-by-leg until the input is
//! exhausted, the limit price is crossed or [`MAX_LEGS_PER_SWAP`] legs
//! have filled.
//!
//! Used by the router quoting adapters (e.g. DFlow) and any depth/quote
//! endpoint. Part of the consensus-critical logic is shared with the
//! on-chain engine *by construction* via [`crate::matching_math`]:
//! flush-level pricing, the size-bps fill cap, the price-time sort key,
//! both fees, the limit-price checks and the level-liveness gate.
//!
//! The rest is **not** shared. Besides the iteration / IO (reconstructing
//! a book vs. walking the live slab), the per-leg sizing kernel — the
//! three-cap min, the taker-bound test, the reverse conversion, the
//! zero-input guard and the skip / exhausted / residue split — is
//! duplicated arithmetic, written once here and once in `swap.rs`
//! `compute_fill`, and held equal by test rather than by construction.
//! The test that ties it to the engine is the litesvm differential in
//! programs/dropset/tests/sdk_conformance.rs. The shared conformance
//! vectors (see `sdk/conformance`) pin the WASM binding and the TS
//! clients to *this* native matcher, not to the program; only the price
//! vectors also reach the program, through its `price_conformance.rs`.

use crate::clock::{SlotTime, WallTime};
use crate::layout::{MarketView, Vault, BPS, N_LEVELS};
use crate::matching_math::{
    crosses_limit, flush_level_price, level_fill_atoms, level_is_live, limit_price_ok,
    platform_fee_atoms, sort_key, taker_fee_atoms,
};
use crate::price::Price;

/// Taker side, re-exported from [`crate::matching_math`] so the engine and
/// the simulator share one declaration of the `swap` instruction's `side`
/// encoding.
pub use crate::matching_math::SwapSide;

/// The engine's per-swap leg cap, re-exported from math-core so the walk
/// below stops on the same leg `swap.rs` does.
pub use dropset_math_core::MAX_LEGS_PER_SWAP;

/// Result of simulating a take against the current book.
#[derive(Copy, Clone, Debug, Default, PartialEq, Eq)]
pub struct Quote {
    /// Input atoms actually consumed (`<= amount_in`; quote for Buy, base
    /// for Sell). DFlow requires `in_amount <= requested`.
    ///
    /// The take is **exact-in**: on a leg the taker's own budget is what
    /// the fill runs out against, this equals `amount_in` — including
    /// the sub-atom change that leg could not price, which the engine
    /// consumes into the treasury as unattributed residual rather than
    /// leaving stranded.
    ///
    /// It is short of `amount_in` when something *else* stopped the
    /// walk, and those cases are deliberate, not rounding: thin depth,
    /// the limit price, or a remainder that cannot buy one output atom
    /// at the next level (which is left with the taker — the engine
    /// absorbs change only at a price they actually traded at). Guard 1f
    /// can also strand a single input atom. So treat this as the
    /// authoritative consumed figure rather than assuming `amount_in`.
    pub in_amount: u64,
    /// Net output atoms delivered to the taker after **both** fees (base
    /// for Buy, quote for Sell) — what actually lands in their token
    /// account, and so what a caller should size `min_out` against.
    pub out_amount: u64,
    /// Taker fee charged on this take (output-leg atoms). Accrued to the
    /// market as protocol revenue — **not** retained by the matched
    /// vaults, whose inventory is debited the gross output.
    pub fee_amount: u64,
    /// Caller-declared platform fee paid through to the integrator
    /// (output-leg atoms), charged on the output net of `fee_amount`.
    /// Zero unless the caller passed a non-zero `platform_fee_bps`.
    ///
    /// Reported separately from `fee_amount` rather than summed into it
    /// because the two are owed to different parties and only one of them
    /// is the integrator's own revenue — a frontend showing "our fee"
    /// must not display the protocol's cut alongside it.
    pub platform_fee_amount: u64,
    /// Number of `(vault, level)` legs that filled.
    pub legs: u32,
}

/// A live, matchable level pulled from a vault during book construction.
#[derive(Copy, Clone)]
pub(crate) struct Lvl {
    /// Sort key: `price.as_u32()` (asks) or `price.bid_key()` (bids).
    key: u32,
    pub(crate) price: Price,
    nonce: u64,
    pub(crate) sector: u32,
    level: u32,
    /// `false` for the consumed side's own `size`, `true` for the opposite
    /// array's flipped `flip_size` at the same index. The last sort
    /// component, so a level's own counter orders before its flipped one.
    flipped: bool,
    /// Allowance on the taker's output leg: base atoms on a Buy (an ask's
    /// `size`, a bid's `flip_size`), quote atoms on a Sell.
    pub(crate) size: u64,
}

/// A resting level in the reconstructed book: an absolute `price` and the
/// matchable depth at it expressed in **base atoms**, before the taker fee.
/// (Internally an ask carries base atoms and a bid carries quote atoms;
/// [`resting_levels`] normalizes the bid leg to base at the level price so
/// both sides are comparable.)
///
/// `size` is therefore base-denominated on **both** sides — unlike the
/// layout's per-level `size` fields, which carry each side's own leg.
/// A bid's base figure **saturates at `u64::MAX`**: one quoted far enough
/// below the market can convert to more base than a `u64` holds, and it is
/// clamped rather than widened. That is deliberate. It affects depth
/// display only — [`simulate_swap`] and the engine never make this
/// conversion, so fills stay exact. Saturating needs a price below
/// `quote_atoms / u64::MAX` — a bid quoted far off the market — and
/// whether a level saturates depends on its own quote size as well as its
/// price, so saturated levels need not be contiguous. Every level above the
/// first saturated one (best first), and the running total through those,
/// is exact; from the first saturated level down, the cumulative figure
/// understates the true depth.
#[derive(Copy, Clone, Debug, PartialEq, Eq)]
pub struct BookLevel {
    pub price: Price,
    pub size: u64,
}

/// Simulate a take. Returns the achievable [`Quote`] against the book in
/// `market` at `(now_slot, now_unix)`, capping the consumed input when the
/// book cannot fully absorb `amount_in` — see [`Quote::in_amount`] for
/// what "fully" means under exact-in.
///
/// Level expiry is **dual-domain** — each level carries a slot deadline
/// and a wall-clock deadline and rests only inside both — so both clocks
/// are required. They are domain-typed ([`SlotTime`] / [`WallTime`],
/// see [`crate::clock`]) because passing one where the other belongs
/// used to compile and would silently show depth the engine will not
/// fill; it is now a type error. Construct them at the point the raw
/// numbers arrive — `SlotTime::new(rpc_slot)`,
/// `WallTime::new(unix_seconds)`.
///
/// `taker_fee_ppm` is read from the market header; `limit_price` is the
/// worst acceptable fill (use [`Price::INFINITY`] for a Buy / [`Price::ZERO`]
/// for a Sell to disable the bound).
///
/// `platform_fee_bps` is the integrator fee the caller intends to declare on
/// the `swap` instruction — pass `0` for an unrouted quote. It is modelled
/// here, rather than subtracted by the caller afterwards, because the engine
/// composes the two fees in a fixed order (fill → taker fee → platform fee)
/// with a truncating division at each step: netting it off outside would
/// round differently and drift the quote from execution by a few atoms.
///
/// Every up-front rejection the engine makes on these arguments returns an
/// empty [`Quote`] rather than a best-effort one — quoting a fill the
/// engine would refuse is the one answer guaranteed to be wrong. Mirrored
/// from `swap.rs`, in its order:
///
/// - `limit_price` not a valid encoding (`InvalidPrice`);
/// - `limit_price` the wrong side's sentinel — [`Price::ZERO`] on a Buy,
///   [`Price::INFINITY`] on a Sell (`InvalidLimitPrice`);
/// - `amount_in == 0` (`InvalidAmountIn`);
/// - a rate above the market's `max_platform_fee_bps` (`PlatformFeeTooHigh`).
///
/// The engine's remaining up-front checks have nothing to mirror here: the
/// side discriminant is a typed [`SwapSide`], and the platform-fee accounts
/// are a transaction-building concern. Same "refuse to quote" convention
/// the corrupt-DLL and overflow paths already use.
pub fn simulate_swap(
    market: &MarketView<'_>,
    side: SwapSide,
    amount_in: u64,
    limit_price: Price,
    now_slot: SlotTime,
    now_unix: WallTime,
    platform_fee_bps: u16,
) -> Quote {
    let is_buy = side.consumes_asks();
    if !limit_price.is_valid() || !limit_price_ok(limit_price, is_buy) || amount_in == 0 {
        return Quote::default();
    }
    let taker_fee_ppm = market.header.taker_fee_ppm.get() as u128;
    if platform_fee_bps > market.header.max_platform_fee_bps.get() {
        return Quote::default();
    }

    // Reconstruct the chosen side's book in cross-vault price-time priority.
    // `None` means the book is in a state the engine hard-rejects (a corrupt
    // active DLL) — refuse to quote, matching `swap.rs`. An oversized flush
    // side is not a hard reject: it's skipped per-vault inside
    // [`collect_side_levels`], mirroring the engine zeroing that side.
    let Some(mut levels) = collect_side_levels(market, is_buy, now_slot, now_unix) else {
        return Quote::default();
    };

    // ── Fill loop. Track per-touched-sector inventory so a vault whose
    //    multiple levels match decrements consistently (cap_by_vault). ──
    let mut inv: std::collections::BTreeMap<u32, (u64, u64)> = std::collections::BTreeMap::new();
    let mut unfilled: u128 = amount_in as u128;
    let mut total_out: u128 = 0;
    let mut total_fee: u128 = 0;
    let mut legs: u32 = 0;

    for lvl in &mut levels {
        if unfilled == 0 {
            break;
        }
        // Limit-price filter — levels are best-first, so the first cross
        // means every remaining level crosses too.
        if crosses_limit(lvl.price, limit_price, is_buy) {
            break;
        }
        // The leg cap ends the walk like an exhausted budget: the remainder
        // stays with the taker. Mirrors the engine's check, which counts
        // filled legs only, so a skipped level never spends one.
        if legs >= MAX_LEGS_PER_SWAP {
            break;
        }

        let v = &market.sectors()[lvl.sector as usize];
        let (base_atoms, quote_atoms) = *inv
            .entry(lvl.sector)
            .or_insert((v.base_atoms.get(), v.quote_atoms.get()));

        let taker_in = unfilled.min(u64::MAX as u128) as u64;
        // `residue_in` is the exact-in residue: input the taker pays that
        // no vault is credited, because it cannot buy a whole output atom
        // at any price still reachable. It is charged only when the
        // *taker's own* budget is the binding cap — which also ends the
        // walk, since levels are best-first and every later one is worse.
        // Mirrors `swap.rs` `compute_fill`'s `LegFill`.
        let (fill_base, fill_quote, residue_in): (u64, u64, u64) = if is_buy {
            let cap_by_taker_quote = lvl.price.base_for_quote(taker_in);
            let fill_b = cap_by_taker_quote
                .min(lvl.size as u128)
                .min(base_atoms as u128);
            if fill_b == 0 {
                // `cap_by_taker_quote == 0` is the taker failing to
                // afford one base atom here, and every ask below is
                // dearer — stop, leaving the remainder with them (the
                // engine's `LegFill::Exhausted`, which deliberately
                // absorbs nothing: see its doc). An empty level or
                // drained vault says nothing about the budget, so walk
                // on.
                if cap_by_taker_quote == 0 {
                    break;
                }
                continue;
            }
            let taker_bound = fill_b == cap_by_taker_quote;
            let fill_b = fill_b.min(u64::MAX as u128) as u64;
            let fill_q = lvl.price.quote_for_base(fill_b);
            // A reverse leg past u64::MAX makes the on-chain engine abort
            // the whole take (swap.rs `compute_fill` `require!`s
            // `MathOverflow`), so refuse to quote rather than return the
            // partial accumulated from earlier legs — mirroring the
            // `collect_side_levels` early returns above. Unreachable in
            // practice: `fill_b <= base_for_quote(unfilled)` and
            // `base_for_quote` is monotone and floors, so the round trip
            // gives `fill_q <= unfilled <= u64::MAX`. Kept to stay in
            // lockstep with the engine should the taker cap change.
            if fill_q > u64::MAX as u128 {
                return Quote::default();
            }
            let fill_q = fill_q as u64;
            // The reverse conversion truncates toward zero, so a base
            // leg at any price below 1 can cost zero quote — and the
            // cap makes that leg large, not dust: at 0.00006 one quote
            // atom buys ~16.5k base. The engine skips such a leg
            // (`compute_fill` guard 1f) rather than hand out free base,
            // so skip it here too — quoting it would promise output the
            // chain won't deliver. It charges no residue either, for the
            // symmetric reason: the leg pays out nothing. On a
            // taker-capped leg the remainder is one quote atom, which no
            // later ask fills bar an exact whole ratio, so the engine
            // ends the walk there (`guard_1f`) and so must this.
            if fill_q == 0 {
                if taker_bound {
                    break;
                }
                continue;
            }
            let residue = if taker_bound {
                taker_in.saturating_sub(fill_q)
            } else {
                0
            };
            (fill_b, fill_q, residue)
        } else {
            let taker_implied_quote = lvl.price.quote_for_base(taker_in);
            let fill_q = taker_implied_quote
                .min(lvl.size as u128)
                .min(quote_atoms as u128);
            if fill_q == 0 {
                // Mirror of the Buy arm above.
                if taker_implied_quote == 0 {
                    break;
                }
                continue;
            }
            let taker_bound = fill_q == taker_implied_quote;
            let fill_q = fill_q.min(u64::MAX as u128) as u64;
            let fill_b = lvl.price.base_for_quote(fill_q);
            // Symmetric to the Buy guard: the engine aborts the whole take
            // on a u64 overflow, so refuse to quote rather than return the
            // partial. Unreachable for the same reason
            // (`fill_q <= quote_for_base(unfilled)` ⟹ `fill_b <= unfilled`);
            // kept to mirror the engine.
            if fill_b > u64::MAX as u128 {
                return Quote::default();
            }
            let fill_b = fill_b as u64;
            // Symmetric to the Buy zero-input guard above: a one-atom
            // quote leg at any price above 1 costs zero base. (Bounded
            // near one atom on this arm, unlike the Buy side, since the
            // price is above 1.) As on the Buy side, a taker-capped leg
            // ends the walk and a level- or vault-capped one is skipped.
            if fill_b == 0 {
                if taker_bound {
                    break;
                }
                continue;
            }
            let residue = if taker_bound {
                taker_in.saturating_sub(fill_b)
            } else {
                0
            };
            (fill_b, fill_q, residue)
        };

        // Taker fee on the output leg (base on a Buy, quote on a Sell).
        let fee = taker_fee_atoms(if is_buy { fill_base } else { fill_quote }, taker_fee_ppm);

        // Decrement simulated vault inventory + this level's allowance,
        // mirroring the on-chain per-leg mutation: the vault gives up the
        // **gross** output leg (the fee slice is booked to the market's
        // `accrued_<leg>_fee_atoms`, not retained by the vault), so a
        // multi-level fill against one vault runs out of inventory at
        // exactly the point the engine does. The engine also credits the
        // filled level's *other* counter with the input atoms (the flip);
        // that credit lands on the side this take is not consuming, so no
        // later leg can read it and it is not modelled here.
        let entry = inv.get_mut(&lvl.sector).unwrap();
        if is_buy {
            entry.0 = entry.0.saturating_sub(fill_base);
            entry.1 = entry.1.saturating_add(fill_quote);
            lvl.size = lvl.size.saturating_sub(fill_base);
            unfilled = unfilled.saturating_sub(fill_quote as u128);
            total_out += fill_base as u128;
        } else {
            entry.0 = entry.0.saturating_add(fill_base);
            entry.1 = entry.1.saturating_sub(fill_quote);
            lvl.size = lvl.size.saturating_sub(fill_quote);
            unfilled = unfilled.saturating_sub(fill_base as u128);
            total_out += fill_quote as u128;
        }
        // The residue comes off the same budget but is credited to no
        // vault, so it is subtracted here rather than inside the arms
        // above. Non-zero only on a taker-bound leg, so this zeroes the
        // remainder and the loop stops at its `unfilled == 0` check.
        unfilled = unfilled.saturating_sub(residue_in as u128);
        total_fee += fee;
        legs += 1;
    }

    // A take that matched no level is soft-reverted whole by the engine
    // (`filled_legs == 0`), which transfers nothing. Redundant with the
    // arithmetic today — every accumulator only moves on a fill, so they
    // are already zero here — and kept anyway as a backstop on the one
    // invariant this file must never break: nothing consumed without a
    // leg to show for it. An earlier draft of the exact-in change zeroed
    // `unfilled` on the walk-ending path, which quoted the taker's whole
    // `amount_in` as consumed against no output at all; this is what
    // would have contained it.
    if legs == 0 {
        return Quote::default();
    }

    // Compose the two fees exactly as the engine does — see `swap.rs`'s
    // settlement block. The platform fee is charged on the output already
    // net of the taker fee, and both truncate, so the order and the
    // intermediate rounding are load-bearing for quote/execution parity.
    let net_after_taker_fee = total_out.saturating_sub(total_fee).min(u64::MAX as u128) as u64;
    let platform_fee =
        platform_fee_atoms(net_after_taker_fee, platform_fee_bps).min(u64::MAX as u128) as u64;
    Quote {
        in_amount: (amount_in as u128 - unfilled).min(u64::MAX as u128) as u64,
        out_amount: net_after_taker_fee.saturating_sub(platform_fee),
        fee_amount: total_fee.min(u64::MAX as u128) as u64,
        platform_fee_amount: platform_fee,
        legs,
    }
}

/// Reconstruct the **resting book** on one `side` at `(now_slot,
/// now_unix)`: the
/// live, matchable levels across every active vault, in cross-vault
/// price-time priority (best price first). This is the same book
/// [`simulate_swap`] fills against, exposed for depth / order-book views;
/// the fill itself is not run.
///
/// Each [`BookLevel`]'s `size` is normalized to **base atoms** — an ask
/// carries base atoms directly, a bid's matchable quote leg is converted to
/// base at the level price, saturating at `u64::MAX` (see [`BookLevel`]) —
/// so the two sides are directly comparable. An
/// empty `Vec` means either no live levels or a book the engine would reject
/// (a router must not show depth the engine won't fill).
pub fn resting_levels(
    market: &MarketView<'_>,
    side: SwapSide,
    now_slot: SlotTime,
    now_unix: WallTime,
) -> Vec<BookLevel> {
    let is_buy = side.consumes_asks();
    let Some(levels) = collect_side_levels(market, is_buy, now_slot, now_unix) else {
        return Vec::new();
    };
    levels
        .into_iter()
        .map(|l| {
            // Asks already carry base atoms; convert a bid's matchable quote
            // leg to base at the level price so depth is base-denominated on
            // both sides.
            let size = if is_buy {
                l.size
            } else {
                l.price.base_for_quote(l.size).min(u64::MAX as u128) as u64
            };
            BookLevel {
                price: l.price,
                size,
            }
        })
        .collect()
}

/// Collect the live, matchable levels of one side (`is_buy` ⇒ asks) across
/// all active vaults, sorted into cross-vault price-time priority: best
/// price first; on ties, older quote (lower nonce) wins, then lower sector,
/// then lower level, then a level's own counter before its flipped one.
/// Shared by [`simulate_swap`] (which then fills against the levels) and
/// [`resting_levels`] (which exposes them) so the canonical book
/// reconstruction lives in one place.
///
/// Returns `None` only when the book is in a state the on-chain engine
/// hard-rejects, so both callers can refuse rather than quote/show a fill
/// the engine won't honor:
///
/// - **Corrupt active DLL.** `swap.rs` bounds its walk by `market.len()`
///   steps and rejects the whole `swap` (`CorruptVaultList`) when a
///   `Vault.next` pointer cycles or points out of bounds; the bounded
///   `active_vaults` iterator instead *silently truncates* at the same
///   budget and would otherwise quote whatever it collected first.
///
/// An **oversized flush side** (`Σ size_bps > BPS`) is *not* a hard reject:
/// `swap.rs` zeroes that side's `remaining` at flush time so it contributes
/// nothing while the rest of the book still matches, and this collector
/// mirrors that by skipping the offending vault's contribution on the
/// collected side (see [`flush_side_sum_exceeds_bps`]) rather than returning
/// `None`. The two conditions are reachable differently: a corrupt DLL only
/// from account bytes the program never wrote (see
/// [`MarketView::active_dll_is_corrupt`]), but an oversized flush side from
/// an ordinary, correctly-signed profile write, since the profile is stored
/// raw.
pub(crate) fn collect_side_levels(
    market: &MarketView<'_>,
    is_buy: bool,
    now_slot: SlotTime,
    now_unix: WallTime,
) -> Option<Vec<Lvl>> {
    if market.active_dll_is_corrupt() {
        return None;
    }

    let mut levels: Vec<Lvl> = Vec::new();
    for (sector, v) in market.active_vaults() {
        let reference = v.reference_price.price();
        // Skip vaults the matcher won't touch: a reference price that is not
        // `is_matchable`, or frozen (frozen vaults stay on the active DLL but
        // are skipped from the matching set — see swap.rs).
        if !reference.is_matchable() || v.frozen != 0 {
            continue;
        }
        let nonce = v.reference_price.nonce();
        let flush = v.reference_price.flush_armed();
        // Match-time per-side gate (mirrors `swap.rs`'s flush): when a flush
        // is armed, a side whose `Σ size_bps > BPS` is thrown out of
        // matching — the engine zeroes that side's `remaining`, so it
        // contributes nothing — rather than aborting the whole take. Skip
        // just this vault's contribution on the collected side. When no
        // flush is armed we read `remaining`, already gated at the last
        // flush, so no check is needed there.
        if flush && flush_side_sum_exceeds_bps(v, is_buy) {
            continue;
        }
        let base_atoms = v.base_atoms.get();
        let quote_atoms = v.quote_atoms.get();

        for i in 0..N_LEVELS {
            let own = level_state(v, i, is_buy, flush, reference, base_atoms, quote_atoms);
            // Both counters of every level, as `swap.rs` collects them: the
            // consumed side's own `size`, plus the opposite side's flipped
            // `flip_size` at its `flip_price` (a filled bid's proceeds rest
            // as an ask, and the mirror). A flush zeroes every `flip_size`,
            // so only a vault with no flush armed rests a flipped counter.
            let flip = (!flush).then(|| flipped_state(v, i, is_buy));
            for (flipped, state) in [(false, Some(own)), (true, flip)] {
                let Some((price, size, wall_deadline, slot_deadline)) = state else {
                    continue;
                };
                // The same gate `swap.rs` applies, shared through
                // `matching_math`: a level is live only inside its wall
                // deadline AND its slot deadline, non-empty and at a
                // matchable price. Each counter is gated by the deadlines of
                // the Position it lives on: the own counter by `asks[i]`'s on
                // a Buy, the flipped one by `bids[i]`'s. The deadlines are
                // domain-typed, so a transposed pair does not compile (see
                // `crate::clock`).
                if !level_is_live(
                    price,
                    size,
                    wall_deadline,
                    slot_deadline,
                    now_unix,
                    now_slot,
                ) {
                    continue;
                }
                let key = sort_key(price, is_buy);
                levels.push(Lvl {
                    key,
                    price,
                    nonce,
                    sector,
                    level: i as u32,
                    flipped,
                    size,
                });
            }
        }
    }

    levels.sort_by_key(|e| (e.key, e.nonce, e.sector, e.level, e.flipped));
    Some(levels)
}

/// True when the flush profile's *collected* side (`is_buy` ⇒ asks) sums
/// past `BPS` — `Σ size_bps > BPS` on that side, which subsumes any single
/// level `> BPS`. The on-chain matcher zeroes such a side's `remaining` at
/// flush time (`Vault::materialize_remaining`), dropping it from matching
/// without aborting the take, so the simulator mirrors that by skipping
/// this vault's contribution on the collected side. The sums come from
/// [`LiquidityProfile::size_bps_sums`](crate::layout::LiquidityProfile::size_bps_sums),
/// the same helper the client-side pre-submit check uses.
///
/// This gate is **load-bearing**, not a corruption backstop. Nothing bounds
/// the sum at write time — `set_liquidity_profile` stores the profile raw,
/// and its ASM fast path validates nothing — so an over-cap side is
/// reachable from an ordinary, correctly-signed leader write. The per-side
/// bound is enforced solely at match time, by `Vault::materialize_remaining`
/// on-chain and by this mirror off-chain; removing it would show depth the
/// engine zeroes.
fn flush_side_sum_exceeds_bps(v: &Vault, is_buy: bool) -> bool {
    let (bid_sum, ask_sum) = v.profile.size_bps_sums();
    let sum = if is_buy { ask_sum } else { bid_sum };
    sum > BPS as u32
}

/// Resolve a single level's `(price, size, wall_deadline, slot_deadline)`
/// for the chosen side: materialize from the `LiquidityProfile` if a
/// flush is armed (mirroring `Vault::materialize_remaining`), else read
/// the stored `remaining` state.
///
/// The two reference datums are no longer parameters. They are read from
/// `v.reference_price` through `Level::deadlines`, which takes the
/// whole record — so the two same-width `u32`s a caller used to pass
/// positionally, and could transpose without the suite noticing, are
/// gone from this signature entirely. What it returns is domain-typed
/// for the same reason.
fn level_state(
    v: &Vault,
    i: usize,
    is_buy: bool,
    flush: bool,
    reference: Price,
    base_atoms: u64,
    quote_atoms: u64,
) -> (Price, u64, WallTime, SlotTime) {
    if flush {
        if is_buy {
            let a = v.profile.asks[i];
            let price = flush_level_price(reference, a.price_offset_ppm.get(), true);
            // A side that sums past BPS is skipped whole by the
            // [`flush_side_sum_exceeds_bps`] gate in `collect_side_levels`
            // before this runs, so on a collected side every level is
            // `≤ Σ ≤ BPS` and `unwrap_or(0)` is an unreachable total-function
            // fallback, not a silent level drop.
            let size = level_fill_atoms(a.size_bps.get(), base_atoms).unwrap_or(0);
            let (wall, slot) = a.deadlines(&v.reference_price);
            (price, size, wall, slot)
        } else {
            let b = v.profile.bids[i];
            let price = flush_level_price(reference, b.price_offset_ppm.get(), false);
            let size = level_fill_atoms(b.size_bps.get(), quote_atoms).unwrap_or(0);
            let (wall, slot) = b.deadlines(&v.reference_price);
            (price, size, wall, slot)
        }
    } else {
        let p = if is_buy {
            v.remaining.asks[i]
        } else {
            v.remaining.bids[i]
        };
        (
            Price::from_bits(p.price.get()),
            p.size.get(),
            p.wall_deadline(),
            p.slot_deadline(),
        )
    }
}

/// Resolve the flipped counter level `i` rests on the chosen side: the
/// *opposite* array's stored `flip_size` at its `flip_price` (`is_buy` ⇒
/// `bids[i]`, whose filled proceeds rest as an ask), under that level's own
/// deadline pair. Read from `remaining` only — a flush zeroes `flip_size`,
/// so the caller skips this for a vault with a flush armed. A zero-spread
/// level stores `Price::ZERO` here, which the liveness gate rejects.
fn flipped_state(v: &Vault, i: usize, is_buy: bool) -> (Price, u64, WallTime, SlotTime) {
    let p = if is_buy {
        v.remaining.bids[i]
    } else {
        v.remaining.asks[i]
    };
    (
        Price::from_bits(p.flip_price.get()),
        p.flip_size.get(),
        p.wall_deadline(),
        p.slot_deadline(),
    )
}

#[cfg(test)]
mod tests {
    use super::{resting_levels, simulate_swap, BookLevel, Quote, SwapSide};
    use crate::clock::{SlotTime, WallTime};
    use crate::layout::{
        Level, MarketHeader, MarketView, Position, ReferencePrice, Vault,
        ACCOUNT_DISCRIMINATOR_LEN, FLUSH_BIT, NULL_SECTOR, VAULT_ALIGN,
    };
    use crate::price::Price;
    use bytemuck::{bytes_of, cast_slice, Zeroable};

    /// One live `remaining` book level at an explicit exponent. The
    /// sub-1 fixture below needs this: `Price::encode`'s significand
    /// floor is `10_000_000`, so at exponent 0 every representable
    /// price is `>= 1.0` and a below-1 book can't be expressed.
    fn position_at(significand: u32, exponent: i8, size: u64) -> Position {
        Position {
            price: Price::encode(significand, exponent)
                .unwrap()
                .as_u32()
                .into(),
            size: size.into(),
            expires_at_unix: u32::MAX.into(),
            expires_at_slot: u32::MAX.into(),
            flip_price: 0.into(),
            flip_size: 0.into(),
        }
    }

    /// One live `remaining` book level — mirrors the conformance generator.
    fn position(significand: u32, size: u64) -> Position {
        position_at(significand, 0, size)
    }

    /// A one-vault market whose single active vault carries a live EUR/USD
    /// book in its `remaining` positions (no flush armed): two asks (1.0904
    /// ×1.0M, 1.1393 ×0.8M base) and two bids (1.0796 ×2.0M, 1.0416 ×1.5M
    /// quote). Same shape as `examples/gen_simulate_swap.rs`.
    fn market_data() -> Vec<u8> {
        market_data_with(|_| {})
    }

    /// [`market_data`] with `edit` applied to its one vault before
    /// serializing.
    fn market_data_with(edit: impl FnOnce(&mut Vault)) -> Vec<u8> {
        one_vault_market(Price::encode(10_850_000, 0).unwrap(), |v| {
            v.base_atoms = 10_000_000u64.into();
            v.quote_atoms = 10_000_000u64.into();
            v.remaining.asks[0] = position(10_904_000, 1_000_000);
            v.remaining.asks[1] = position(11_393_000, 800_000);
            v.remaining.bids[0] = position(10_796_000, 2_000_000);
            v.remaining.bids[1] = position(10_416_000, 1_500_000);
            edit(v);
        })
    }

    /// A serialized market account holding one live vault (sector 0)
    /// anchored at `reference` with stamp 1 and the fixture quote datums,
    /// every list pointer otherwise `NULL_SECTOR`. `edit` runs last, before
    /// serializing: it supplies the vault's inventory and levels and may
    /// override any field set here (the flush builder re-stamps).
    fn one_vault_market(reference: Price, edit: impl FnOnce(&mut Vault)) -> Vec<u8> {
        let mut header = MarketHeader::zeroed();
        header.head = 0u32.into();
        header.tombstone_head = NULL_SECTOR.into();
        header.free_head = NULL_SECTOR.into();
        header.active_count = 1u32.into();
        header.base_mint = [2u8; 32];
        header.quote_mint = [3u8; 32];

        let mut v = Vault::zeroed();
        v.next = NULL_SECTOR.into();
        v.prev = NULL_SECTOR.into();
        v.leader = [1u8; 32];
        v.reference_price = ReferencePrice {
            stamp: 1u64.into(),
            price: reference.as_u32().into(),
            // Deliberately DISTINCT and nonzero, mirroring the on-chain
            // `materialize_remaining` test: with both at zero a
            // datum transposition in `deadlines` would pass every
            // assertion in this module.
            quote_slot: FIX_QUOTE_SLOT.into(),
            quote_unix: FIX_QUOTE_UNIX.into(),
        };
        edit(&mut v);

        let vaults = [v];
        let mut buf = Vec::new();
        buf.extend_from_slice(&[0u8; ACCOUNT_DISCRIMINATOR_LEN]);
        buf.extend_from_slice(bytes_of(&header));
        buf.extend_from_slice(&(vaults.len() as u32).to_le_bytes());
        while !buf.len().is_multiple_of(VAULT_ALIGN) {
            buf.push(0);
        }
        buf.extend_from_slice(cast_slice(&vaults));
        buf
    }

    /// A flipped counter rests on the side opposite its array, at its
    /// `flip_price`, and a take fills it like any other level: a filled
    /// bid's base proceeds quote as an ask, a filled ask's quote proceeds
    /// as a bid. A `Price::ZERO` flip price (the zero-spread sentinel) does
    /// not rest whatever `flip_size` says.
    #[test]
    fn flipped_counters_rest_on_the_opposite_side_and_fill() {
        let flip = |p: &mut Position, significand: u32, size: u64| {
            p.flip_price = Price::encode(significand, 0).unwrap().as_u32().into();
            p.flip_size = size.into();
        };
        let data = market_data_with(|v| {
            // bids[0]'s proceeds rest as an ask between the two own asks.
            flip(&mut v.remaining.bids[0], 10_950_000, 300_000);
            // asks[0]'s proceeds rest as a bid between the two own bids.
            flip(&mut v.remaining.asks[0], 10_600_000, 500_000);
            // The sentinel never rests.
            v.remaining.bids[1].flip_size = 9_999u64.into();
        });
        let view = MarketView::load(&data).unwrap();
        let px = |s| Price::encode(s, 0).unwrap();
        let asks = resting_levels(&view, SwapSide::Buy, NOW_SLOT, NOW_WALL);
        assert_eq!(
            asks.iter().map(|l| (l.price, l.size)).collect::<Vec<_>>(),
            vec![
                (px(10_904_000), 1_000_000),
                (px(10_950_000), 300_000),
                (px(11_393_000), 800_000),
            ]
        );
        let bids = resting_levels(&view, SwapSide::Sell, NOW_SLOT, NOW_WALL);
        assert_eq!(
            bids.iter().map(|l| l.price).collect::<Vec<_>>(),
            vec![px(10_796_000), px(10_600_000), px(10_416_000)]
        );

        // A buy that clears the best ask and stops inside the flipped one
        // takes base from both, in that order.
        let spend = px(10_904_000).quote_for_base(1_000_000) as u64
            + px(10_950_000).quote_for_base(100_000) as u64;
        let q = simulate_swap(
            &view,
            SwapSide::Buy,
            spend,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert_eq!(q.legs, 2);
        assert_eq!(q.out_amount, 1_100_000);
        assert_eq!(q.in_amount, spend);
    }

    /// At one price, a level's own counter orders before a flipped one,
    /// and each counter lives or dies by the deadlines of the Position that
    /// holds it, not the index's other side. Hand-written because the
    /// vectors come from this matcher and so cannot catch either inverted.
    #[test]
    fn flipped_counters_tie_after_own_and_keep_their_own_deadlines() {
        let px = |s| Price::encode(s, 0).unwrap();
        let data = market_data_with(|v| {
            // A flip tied on price with `asks[1]`, smaller so the order shows.
            v.remaining.bids[1].flip_price = px(11_393_000).as_u32().into();
            v.remaining.bids[1].flip_size = 77_000u64.into();
            // `bids[0]` has expired with a live flip on it; `asks[0]` is
            // still live. Only the ask may rest.
            v.remaining.bids[0].flip_price = px(10_950_000).as_u32().into();
            v.remaining.bids[0].flip_size = 300_000u64.into();
            v.remaining.bids[0].expires_at_slot = 0.into();
        });
        let view = MarketView::load(&data).unwrap();
        let asks = resting_levels(&view, SwapSide::Buy, NOW_SLOT, NOW_WALL);
        assert_eq!(
            asks.iter().map(|l| (l.price, l.size)).collect::<Vec<_>>(),
            vec![
                (px(10_904_000), 1_000_000),
                (px(11_393_000), 800_000),
                (px(11_393_000), 77_000),
            ]
        );

        // The mirror: `asks[0]` expired, `bids[0]` live, so `bids[0]`'s
        // flip rests and `asks[0]`'s own counter does not.
        let data = market_data_with(|v| {
            v.remaining.bids[0].flip_price = px(10_950_000).as_u32().into();
            v.remaining.bids[0].flip_size = 300_000u64.into();
            v.remaining.asks[0].expires_at_slot = 0.into();
        });
        let view = MarketView::load(&data).unwrap();
        let asks = resting_levels(&view, SwapSide::Buy, NOW_SLOT, NOW_WALL);
        assert_eq!(
            asks.iter().map(|l| l.price).collect::<Vec<_>>(),
            vec![px(10_950_000), px(11_393_000)]
        );
    }

    /// An armed flush zeroes every `flip_size` on-chain, so the simulator
    /// ignores whatever stale flipped state `remaining` still holds.
    #[test]
    fn an_armed_flush_rests_no_flipped_counter() {
        let data = market_data_flush(2_000, 2_000);
        let before = resting_levels(
            &MarketView::load(&data).unwrap(),
            SwapSide::Buy,
            NOW_SLOT,
            NOW_WALL,
        );
        assert_eq!(before.len(), 1);
        // Stamp a live flip into the one vault's stored bid, which is the
        // buffer's tail.
        let mut flipped = data.clone();
        let off = flipped.len() - core::mem::size_of::<Vault>();
        let v: &mut Vault = bytemuck::from_bytes_mut(&mut flipped[off..]);
        v.remaining.bids[0] = position(10_950_000, 0);
        v.remaining.bids[0].flip_price = Price::encode(10_950_000, 0).unwrap().as_u32().into();
        v.remaining.bids[0].flip_size = 300_000u64.into();
        let after = MarketView::load(&flipped).unwrap();
        assert_eq!(
            resting_levels(&after, SwapSide::Buy, NOW_SLOT, NOW_WALL),
            before
        );
    }

    /// Asks come back best-first (lowest price), base-denominated, exactly
    /// as written.
    #[test]
    fn resting_asks_are_best_first_and_base_sized() {
        let data = market_data();
        let view = MarketView::load(&data).unwrap();
        let asks = resting_levels(&view, SwapSide::Buy, NOW_SLOT, NOW_WALL);
        assert_eq!(
            asks,
            vec![
                BookLevel {
                    price: Price::encode(10_904_000, 0).unwrap(),
                    size: 1_000_000,
                },
                BookLevel {
                    price: Price::encode(11_393_000, 0).unwrap(),
                    size: 800_000,
                },
            ]
        );
    }

    /// Bids come back best-first (highest price), with each level's quote
    /// leg normalized to base at the level price.
    #[test]
    fn resting_bids_are_best_first_and_normalized_to_base() {
        let data = market_data();
        let view = MarketView::load(&data).unwrap();
        let bids = resting_levels(&view, SwapSide::Sell, NOW_SLOT, NOW_WALL);
        let best = Price::encode(10_796_000, 0).unwrap();
        let next = Price::encode(10_416_000, 0).unwrap();
        assert_eq!(
            bids,
            vec![
                BookLevel {
                    price: best,
                    size: best.base_for_quote(2_000_000).min(u64::MAX as u128) as u64,
                },
                BookLevel {
                    price: next,
                    size: next.base_for_quote(1_500_000).min(u64::MAX as u128) as u64,
                },
            ]
        );
    }

    /// The reconstructed ask depth is exactly what a take large enough to
    /// clear the book consumes: total ask base = gross out (out + fee).
    #[test]
    fn resting_ask_depth_matches_a_clearing_buy() {
        let data = market_data();
        let view = MarketView::load(&data).unwrap();
        let asks = resting_levels(&view, SwapSide::Buy, NOW_SLOT, NOW_WALL);
        let total_base: u64 = asks.iter().map(|l| l.size).sum();
        assert_eq!(total_base, 1_800_000);

        let q = simulate_swap(
            &view,
            SwapSide::Buy,
            10_000_000,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert_eq!(q.out_amount + q.fee_amount, total_base);
    }

    /// The mirror of [`market_data`] below price 1 — an IDR-scale book
    /// at 0.00006 quote per base. Every market in the FX demo except
    /// EURC quotes here, and it is the only shape that reaches the Buy
    /// arm's zero-input guard: above 1, a dust Buy floors its *output*
    /// leg instead and the pre-existing output guard catches it first.
    fn sub_one_market_data() -> Vec<u8> {
        one_vault_market(Price::encode(60_000_000, -5).unwrap(), |v| {
            // Deep enough that the level cap never binds before the price
            // truncation does.
            v.base_atoms = 1_000_000_000u64.into();
            v.quote_atoms = 60_000u64.into();
            v.remaining.asks[0] = position_at(60_300_000, -5, 1_000_000_000);
            v.remaining.bids[0] = position_at(59_700_000, -5, 60_000);
        })
    }

    /// The Buy-arm half of the guard, which only a below-1 book reaches.
    ///
    /// Here the free leg is *base*, and the round trip magnifies it:
    /// one quote atom converts to ~16.5k base atoms whose reverse
    /// conversion floors back to zero quote. Without the guard the
    /// simulator would quote that base as deliverable output.
    #[test]
    fn dust_buy_below_price_one_quotes_nothing() {
        let data = sub_one_market_data();
        let view = MarketView::load(&data).unwrap();
        let ask = Price::encode(60_300_000, -5).unwrap();
        assert_eq!(ask.base_for_quote(1), 16_583);
        assert_eq!(ask.quote_for_base(16_583), 0);

        let q = simulate_swap(
            &view,
            SwapSide::Buy,
            1,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert_eq!(
            q,
            Quote::default(),
            "a one-atom Buy below price 1 must quote nothing, not free base"
        );

        // Dust-only, as on the Sell arm: a normally-sized Buy still fills.
        let q = simulate_swap(
            &view,
            SwapSide::Buy,
            1_000_000,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert!(q.in_amount > 0 && q.out_amount > 0 && q.legs > 0);
    }

    /// A dust take whose input leg would truncate to zero quotes nothing
    /// rather than free output, matching the engine's WARNING 1f guard.
    ///
    /// One base atom into the 1.0796 bid converts to a single quote atom,
    /// but that atom reverse-converts back to **zero** base — the vault
    /// would pay out against an input of nothing. Both bid levels price
    /// above 1, so the whole walk drains and the dust stays unfilled.
    #[test]
    fn dust_take_with_a_zero_input_leg_quotes_nothing() {
        let data = market_data();
        let view = MarketView::load(&data).unwrap();
        let best_bid = Price::encode(10_796_000, 0).unwrap();
        assert_eq!(best_bid.quote_for_base(1), 1);
        assert_eq!(best_bid.base_for_quote(1), 0);

        let q = simulate_swap(&view, SwapSide::Sell, 1, Price::ZERO, NOW_SLOT, NOW_WALL, 0);
        assert_eq!(
            q,
            Quote::default(),
            "a one-atom Sell must quote nothing, not free quote atoms"
        );

        // The guard is dust-only — a normally-sized take still fills, and
        // consumes input for the output it promises.
        let q = simulate_swap(
            &view,
            SwapSide::Sell,
            1_000_000,
            Price::ZERO,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert!(q.in_amount > 0 && q.out_amount > 0 && q.legs > 0);
    }

    /// Levels expired in *either* domain are dropped — past every level's
    /// `expires_at_unix` / `expires_at_slot` (both `u32::MAX` here), the book
    /// is empty on both sides.
    #[test]
    fn expired_levels_are_excluded() {
        let data = market_data();
        let view = MarketView::load(&data).unwrap();
        assert!(resting_levels(
            &view,
            SwapSide::Buy,
            SlotTime::new(u32::MAX),
            WallTime::new(u32::MAX)
        )
        .is_empty());
        assert!(resting_levels(
            &view,
            SwapSide::Sell,
            SlotTime::new(u32::MAX),
            WallTime::new(u32::MAX)
        )
        .is_empty());
    }

    fn level_bounded(offset_ppm: u32, size_bps: u16, secs: u32, slots: u32) -> Level {
        Level {
            price_offset_ppm: offset_ppm.into(),
            flip_spread_ppm: 0.into(),
            size_bps: size_bps.into(),
            expiry_offset_secs: secs.into(),
            expiry_offset_slots: slots.into(),
        }
    }

    /// The fixture vaults' two expiry datums. Deliberately far apart so a
    /// transposition moves a materialized deadline by ~1.7e9 rather than
    /// by a few units — see [`each_expiry_conjunct_is_independently_live`].
    const FIX_QUOTE_SLOT: u32 = 7;
    const FIX_QUOTE_UNIX: u32 = 1_700_000_000;

    /// The "early now" most fixtures read both clocks at — ahead of no
    /// deadline in either domain, so every level is live and the test is
    /// about something other than expiry.
    ///
    /// Domain-typed, so the pair can no longer be handed over
    /// transposed. The *values* stay distinct anyway, per the module
    /// note on [`FIX_QUOTE_SLOT`]: the types guard the Rust call sites,
    /// but the conformance vectors and the TS mirror cross the wire as
    /// bare numbers, and a fixture that reads `1, 1` teaches the next
    /// person that the two are interchangeable.
    const NOW_SLOT: SlotTime = SlotTime::new(1);
    const NOW_WALL: WallTime = WallTime::new(2);

    /// A one-vault market with `FLUSH_BIT` armed and a single-level profile a
    /// side (`ask_bps` / `bid_bps` set on level 0, ±500 ppm off a 1.0850
    /// reference, 1.0M each leg). The taker's first read materializes
    /// `remaining` from this profile — the path the per-side size gate lives
    /// on.
    fn market_data_flush(ask_bps: u16, bid_bps: u16) -> Vec<u8> {
        market_data_flush_at(ask_bps, bid_bps, u32::MAX, u32::MAX)
    }

    /// [`market_data_flush`] with explicit per-domain expiry offsets, so a
    /// test can put the two deadlines at different, *finite* places. With
    /// the `u32::MAX` offsets of the plain builder both domains saturate,
    /// which hides exactly the datum mix-up this fixture exists to catch.
    fn market_data_flush_at(ask_bps: u16, bid_bps: u16, secs: u32, slots: u32) -> Vec<u8> {
        one_vault_market(Price::encode(10_850_000, 0).unwrap(), |v| {
            v.reference_price.stamp = (FLUSH_BIT | 1).into();
            v.base_atoms = 1_000_000u64.into();
            v.quote_atoms = 1_000_000u64.into();
            v.profile.asks[0] = level_bounded(5_000, ask_bps, secs, slots);
            v.profile.bids[0] = level_bounded(5_000, bid_bps, secs, slots);
        })
    }

    /// Each expiry conjunct kills a level **on its own**, and each is
    /// measured off **its own** datum.
    ///
    /// The two saturating `u32::MAX` offsets every other fixture uses make
    /// both deadlines `u32::MAX` regardless of datum, so those tests would
    /// stay green if the deadline math read the datums in the wrong order.
    /// Here the offsets are finite and the datums are far apart (`7` slots
    /// vs `1_700_000_000` seconds), which puts the two materialized
    /// deadlines at `57` and `1_700_000_600`. Swapping them moves each by
    /// ~1.7e9 and fails the live case immediately.
    ///
    /// Since the clock-domain newtypes landed a transposition here does
    /// not compile at all, so this test now guards the *behavior* — that
    /// each conjunct binds independently — rather than the domain wiring
    /// the type checker took over. It is kept because the conjunction
    /// itself is a semantic choice no type can express: dropping
    /// `&& slot` for `|| slot` type-checks fine and this is what catches
    /// it.
    #[test]
    fn each_expiry_conjunct_is_independently_live() {
        const SECS_OFF: u32 = 600;
        const SLOT_OFF: u32 = 50;
        let wall_deadline = WallTime::new(FIX_QUOTE_UNIX + SECS_OFF);
        let slot_deadline = SlotTime::new(FIX_QUOTE_SLOT + SLOT_OFF);
        let wall_before = WallTime::new(wall_deadline.get() - 1);
        let slot_before = SlotTime::new(slot_deadline.get() - 1);

        let data = market_data_flush_at(5_000, 5_000, SECS_OFF, SLOT_OFF);
        let view = MarketView::load(&data).unwrap();

        // Inside both bounds: the book is there.
        assert!(
            !resting_levels(&view, SwapSide::Buy, slot_before, wall_before).is_empty(),
            "a level inside both deadlines must rest"
        );
        // Slot bound passed, wall bound still open.
        assert!(
            resting_levels(&view, SwapSide::Buy, slot_deadline, wall_before).is_empty(),
            "the slot conjunct must kill the level on its own"
        );
        // Wall bound passed, slot bound still open.
        assert!(
            resting_levels(&view, SwapSide::Buy, slot_before, wall_deadline).is_empty(),
            "the wall conjunct must kill the level on its own"
        );
    }

    /// A zero offset is dead in either domain whatever the datum says —
    /// materialization encodes it as the zero deadline rather than letting
    /// the bare datum stand in. Pinned here on the slot axis against a live
    /// wall TIF, the fail-open direction for a quoter.
    #[test]
    fn a_zero_offset_is_dead_in_either_domain() {
        let data = market_data_flush_at(5_000, 5_000, 600, 0);
        let view = MarketView::load(&data).unwrap();
        assert!(
            resting_levels(
                &view,
                SwapSide::Buy,
                NOW_SLOT,
                WallTime::new(FIX_QUOTE_UNIX)
            )
            .is_empty(),
            "a zero slot offset never rests, however long the wall TIF"
        );

        let data = market_data_flush_at(5_000, 5_000, 0, 600);
        let view = MarketView::load(&data).unwrap();
        assert!(
            resting_levels(
                &view,
                SwapSide::Buy,
                SlotTime::new(FIX_QUOTE_SLOT),
                NOW_WALL
            )
            .is_empty(),
            "a zero wall offset never rests, however long the slot bound"
        );
    }

    /// A flush side whose `Σ size_bps > BPS` is thrown out of matching whole —
    /// its levels don't appear — while the other side still reconstructs and
    /// fills, mirroring the engine zeroing only the offending side rather than
    /// aborting the whole take.
    #[test]
    fn oversize_flush_side_is_skipped_not_the_whole_book() {
        let data = market_data_flush(20_000, 5_000); // asks 200% of leg, bids 50%
        let view = MarketView::load(&data).unwrap();
        assert!(
            resting_levels(&view, SwapSide::Buy, NOW_SLOT, NOW_WALL).is_empty(),
            "oversized ask side contributes no depth"
        );
        assert!(
            !resting_levels(&view, SwapSide::Sell, NOW_SLOT, NOW_WALL).is_empty(),
            "healthy bid side still reconstructs"
        );
        assert_eq!(
            simulate_swap(
                &view,
                SwapSide::Buy,
                500_000,
                Price::INFINITY,
                NOW_SLOT,
                NOW_WALL,
                0
            ),
            Quote::default(),
            "a Buy against the oversized ask side no-fills, it does not abort"
        );
        assert!(
            simulate_swap(
                &view,
                SwapSide::Sell,
                500_000,
                Price::ZERO,
                NOW_SLOT,
                NOW_WALL,
                0
            )
            .out_amount
                > 0,
            "the healthy bid side still fills a Sell"
        );
    }

    /// `Σ == BPS` exactly is valid — the gate is strict (`> BPS`), so a fully
    /// committed side still materializes and fills.
    #[test]
    fn flush_side_sum_at_bps_is_accepted() {
        let data = market_data_flush(10_000, 10_000);
        let view = MarketView::load(&data).unwrap();
        assert!(!resting_levels(&view, SwapSide::Buy, NOW_SLOT, NOW_WALL).is_empty());
        assert!(
            simulate_swap(
                &view,
                SwapSide::Buy,
                500_000,
                Price::INFINITY,
                NOW_SLOT,
                NOW_WALL,
                0
            )
            .out_amount
                > 0
        );
    }

    /// A market whose `max_platform_fee_bps` is zero (every fixture here, since
    /// they build the header from `zeroed()`) refuses any non-zero declared
    /// rate outright rather than clamping it — the engine hard-errors
    /// `PlatformFeeTooHigh` on that swap, so a clamped quote would promise a
    /// fill that cannot happen.
    #[test]
    fn platform_fee_above_market_ceiling_refuses_to_quote() {
        let data = market_data();
        let view = MarketView::load(&data).unwrap();
        assert!(
            simulate_swap(
                &view,
                SwapSide::Buy,
                500_000,
                Price::INFINITY,
                NOW_SLOT,
                NOW_WALL,
                0
            )
            .out_amount
                > 0
        );
        assert_eq!(
            simulate_swap(
                &view,
                SwapSide::Buy,
                500_000,
                Price::INFINITY,
                NOW_SLOT,
                NOW_WALL,
                1
            ),
            Quote::default(),
            "1 bps declared against a 0 bps ceiling must refuse, not clamp to 0"
        );
    }

    /// Each up-front rejection the engine makes before any matching
    /// (`InvalidPrice`, `InvalidLimitPrice`, `InvalidAmountIn`) quotes
    /// nothing, against a book that fills the same take when the arguments
    /// are valid.
    ///
    /// Only the invalid-bits rows exercise the guard itself. An invalid
    /// pattern that does not cross the book would otherwise be quoted in
    /// full for a take the chain refuses outright, so each side gets one
    /// that cannot cross: above every ask for the Buy, below every bid for
    /// the Sell. The wrong-side sentinel and zero-amount rows pin the output
    /// only — those inputs already quoted nothing before the guard (the
    /// sentinel crosses the first level; a zero input matches no leg) — and
    /// the sentinel rule itself is pinned in `matching_math`.
    #[test]
    fn engine_argument_rejections_refuse_to_quote() {
        let data = market_data();
        let view = MarketView::load(&data).unwrap();
        let quote = |side, amount_in, limit| {
            simulate_swap(&view, side, amount_in, limit, NOW_SLOT, NOW_WALL, 0)
        };
        assert!(quote(SwapSide::Buy, 500_000, Price::INFINITY).legs > 0);
        assert!(quote(SwapSide::Sell, 500_000, Price::ZERO).legs > 0);

        // Each significand is outside [10_000_000, 99_999_999]: one sits above
        // every ask, one below every bid.
        let garbage_high = Price::from_bits(0xFFFF_FFF0);
        let garbage_low = Price::from_bits(1);
        assert!(!garbage_high.is_valid() && !garbage_low.is_valid());
        for (side, amount_in, limit, why) in [
            (
                SwapSide::Buy,
                500_000,
                garbage_high,
                "invalid limit bits (Buy)",
            ),
            (
                SwapSide::Sell,
                500_000,
                garbage_low,
                "invalid limit bits (Sell)",
            ),
            (SwapSide::Buy, 500_000, Price::ZERO, "Buy with a ZERO limit"),
            (
                SwapSide::Sell,
                500_000,
                Price::INFINITY,
                "Sell with an INFINITY limit",
            ),
            (SwapSide::Buy, 0, Price::INFINITY, "zero amount_in (Buy)"),
            (SwapSide::Sell, 0, Price::ZERO, "zero amount_in (Sell)"),
        ] {
            assert_eq!(quote(side, amount_in, limit), Quote::default(), "{why}");
        }
    }

    /// With a ceiling in place, the platform fee comes off the output
    /// *after* the taker fee, is reported separately, and leaves the gross
    /// fill untouched — the integrator's cut is carved out of the taker's
    /// proceeds, not conjured from the vault.
    #[test]
    fn platform_fee_splits_the_output_after_the_taker_fee() {
        let mut data = market_data();
        // Seat a 100 bps ceiling and a 1000 ppm (0.1%) taker fee so both
        // fees are live and distinguishable.
        let mut header = *MarketView::load(&data).unwrap().header;
        header.taker_fee_ppm = 1_000u16.into();
        header.max_platform_fee_bps = 100u16.into();
        data[ACCOUNT_DISCRIMINATOR_LEN
            ..ACCOUNT_DISCRIMINATOR_LEN + core::mem::size_of::<MarketHeader>()]
            .copy_from_slice(bytes_of(&header));
        let view = MarketView::load(&data).unwrap();

        let free = simulate_swap(
            &view,
            SwapSide::Buy,
            1_000_000,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        let paid = simulate_swap(
            &view,
            SwapSide::Buy,
            1_000_000,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            100,
        );
        assert_eq!(free.platform_fee_amount, 0);

        // Same book, same input, same gross fill and same taker fee — the
        // platform fee changes only how the taker's share is divided.
        assert_eq!(paid.in_amount, free.in_amount);
        assert_eq!(paid.fee_amount, free.fee_amount);
        assert_eq!(
            paid.out_amount + paid.platform_fee_amount,
            free.out_amount,
            "the two payouts must sum to the taker-fee-net output"
        );
        // 100 bps of the taker-fee-net leg, rounded down.
        assert_eq!(paid.platform_fee_amount, free.out_amount * 100 / 10_000);
        assert!(
            paid.platform_fee_amount > 0,
            "fixture too small to see a fee"
        );
    }

    /// Exact-in, quoted: a take the *taker's own budget* runs out against
    /// reports the whole `amount_in` as consumed, change included. This is
    /// the property the frontend result panel reads — "you typed 10, 10
    /// left your account" — so a mirror that still reported 9.999999 would
    /// under-report execution by exactly the residue.
    #[test]
    fn exact_in_consumes_the_whole_budget_on_a_taker_bound_take() {
        let data = market_data();
        let view = MarketView::load(&data).unwrap();

        // 500_000 quote against a 1.0904 ask worth ~1.09M quote: the taker
        // is the binding cap, so nothing is left behind.
        let q = simulate_swap(
            &view,
            SwapSide::Buy,
            500_000,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert_eq!(q.legs, 1);
        assert_eq!(
            q.in_amount, 500_000,
            "a taker-bound Buy consumes the budget in full"
        );

        // Sell mirror against the 1.0796 bid.
        let q = simulate_swap(
            &view,
            SwapSide::Sell,
            500_000,
            Price::ZERO,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert_eq!(q.legs, 1);
        assert_eq!(
            q.in_amount, 500_000,
            "a taker-bound Sell consumes the budget in full"
        );
    }

    /// The other half of exact-in, and the one a naive "always consume
    /// `amount_in`" reading would get catastrophically wrong: when the walk
    /// stops for a reason that is *not* the taker's budget, the unspent
    /// remainder is still theirs and is never reported as consumed.
    #[test]
    fn a_walk_stopped_by_depth_or_limit_still_reports_a_partial() {
        let data = market_data();
        let view = MarketView::load(&data).unwrap();

        // Dwarfs the ~1.98M-quote ask depth: the book runs dry first.
        let q = simulate_swap(
            &view,
            SwapSide::Buy,
            5_000_000,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert_eq!(q.legs, 2, "both asks cleared");
        assert!(
            q.in_amount < 5_000_000,
            "thin depth must leave the unfilled budget with the taker, got {}",
            q.in_amount
        );

        // A limit between the two asks stops the walk with budget to spare.
        let limit = Price::encode(11_000_000, 0).unwrap();
        let q = simulate_swap(
            &view,
            SwapSide::Buy,
            5_000_000,
            limit,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert_eq!(q.legs, 1, "only the sub-limit ask filled");
        assert!(
            q.in_amount < 5_000_000,
            "a limit-stopped walk must not consume the whole budget, got {}",
            q.in_amount
        );
    }

    /// The commercially interesting case: a **2-decimal** output token.
    /// Price is an atoms ratio, so a 1.129108 rate on a 2-dec base against
    /// a 6-dec quote is 11291.08 quote atoms per base atom — one output
    /// atom costs over a whole quote unit, and the change a taker leaves is
    /// a visible fraction of a cent rather than a rounding atom. A 6-dec
    /// pair cannot show this; that is why the roster's EURCV / IDRX shape
    /// gets its own fixture.
    #[test]
    fn exact_in_residue_scales_with_a_two_decimal_output_token() {
        let data = one_vault_market(Price::encode(11_291_080, 4).unwrap(), |v| {
            v.base_atoms = 10_000_000u64.into();
            v.quote_atoms = 10_000_000u64.into();
            // 11291.08 quote atoms per base atom, 1_000 base atoms deep —
            // far more depth than the take below needs, so the taker is
            // the cap.
            v.remaining.asks[0] = position_at(11_291_080, 4, 1_000);
        });
        let view = MarketView::load(&data).unwrap();

        // 0.1 quote units buys 8 base atoms (0.08 of a 2-dec token), which
        // price back to 90_328 — leaving 9_672 atoms of change, ~0.0097 of
        // a quote unit. Under the old cap that was handed back; under
        // exact-in it is consumed and lands as unattributed residual.
        let q = simulate_swap(
            &view,
            SwapSide::Buy,
            100_000,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert_eq!(q.legs, 1);
        assert_eq!(q.out_amount, 8, "8 whole base atoms is all 0.1 quote buys");
        assert_eq!(
            q.in_amount, 100_000,
            "the whole input is consumed, change included"
        );
        let priced = Price::encode(11_291_080, 4).unwrap().quote_for_base(8);
        assert_eq!(priced, 90_328, "what the vault is actually credited");
        assert!(
            q.in_amount as u128 - priced > 100,
            "a 2-decimal book leaves a visible residue, not a rounding atom"
        );
    }

    /// A one-vault market carrying exactly the asks given, at 6-vs-6
    /// decimals with no fees. Lets a test place a deliberately far-out
    /// level behind an honest one.
    fn market_with_asks(asks: &[Position]) -> Vec<u8> {
        one_vault_market(Price::encode(10_850_000, 0).unwrap(), |v| {
            v.base_atoms = 10_000_000u64.into();
            v.quote_atoms = 10_000_000u64.into();
            v.remaining.asks[..asks.len()].copy_from_slice(asks);
        })
    }

    /// A level the taker cannot afford one output atom at ends the walk
    /// and takes **nothing** — even when honest depth filled ahead of it.
    ///
    /// This is the case that makes exact-in safe. A vault leader may post
    /// any valid price, so a level where one base atom costs more than
    /// the taker's whole remaining budget can rest harmlessly at the tail
    /// of the book. If the engine absorbed the remainder there, reaching
    /// that level would confiscate it — and `min_out` could not object,
    /// because residue never reduces output. So the unspent budget goes
    /// back to the taker, exactly as it did before exact-in.
    #[test]
    fn a_far_out_level_ends_the_walk_without_consuming_the_budget() {
        // Honest ask: 1.0904, only 1_000 base atoms deep, so the taker's
        // budget is NOT the binding cap and it charges no residue.
        // Behind it, the largest representable price.
        let honest = position(10_904_000, 1_000);
        let far_out = position_at(99_999_999, 15, 1_000_000);
        let data = market_with_asks(&[honest, far_out]);
        let view = MarketView::load(&data).unwrap();

        const BUDGET: u64 = 5_000_000;
        let q = simulate_swap(
            &view,
            SwapSide::Buy,
            BUDGET,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            0,
        );

        assert_eq!(q.legs, 1, "only the honest ask is affordable");
        assert_eq!(q.out_amount, 1_000, "the honest ask's full depth");
        let priced = Price::encode(10_904_000, 0).unwrap().quote_for_base(1_000);
        assert_eq!(
            q.in_amount as u128, priced,
            "the taker pays for the honest leg and keeps the rest — a far-out \
             level must not absorb the unspent budget"
        );
        assert!(
            q.in_amount < BUDGET / 100,
            "in_amount {} is nowhere near the {BUDGET} budget",
            q.in_amount
        );
    }

    /// A one-atom remainder left by a level-capped fill ends the walk at
    /// the next level whose zero input leg trips guard 1f taker-capped —
    /// rather than walking on to a later level that could fill it.
    ///
    /// The later level sits at an exact whole ratio (0.5: one quote atom
    /// buys two base for exactly one quote), a price at which the walk
    /// could have filled the atom. Ending the walk forgoes it, the
    /// accepted dust: the alternative is a full-book walk on every dust
    /// remainder for nothing at every other price.
    #[test]
    fn a_dust_remainder_ends_the_walk_at_guard_1f() {
        let data = market_with_asks(&[
            // 10 base at 0.3 costs 3 quote; the level caps the leg.
            position_at(30_000_000, -1, 10),
            // One quote atom buys 2 base at 0.35, which reverse-converts
            // to 0 quote: guard 1f, and the taker cap binds.
            position_at(35_000_000, -1, 1_000_000),
            // One quote atom buys 2 base at 0.5 for exactly 1 quote.
            position_at(50_000_000, -1, 1_000_000),
        ]);
        let view = MarketView::load(&data).unwrap();

        let q = simulate_swap(
            &view,
            SwapSide::Buy,
            4,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert_eq!(q.legs, 1, "the walk ends at guard 1f");
        assert_eq!(q.out_amount, 10, "only the first level fills");
        assert_eq!(q.in_amount, 3, "the remainder atom stays with the taker");
    }

    /// The other half of guard 1f: a leg capped by its LEVEL (not the
    /// taker's budget) whose zero input leg trips the guard is skipped,
    /// not the end of the walk, since the taker still has budget a later
    /// level can fill.
    #[test]
    fn a_level_capped_zero_input_leg_skips_and_the_walk_goes_on() {
        let data = market_with_asks(&[
            // One base atom at 0.35 costs 0 quote, so guard 1f fires; the
            // taker's 5 quote atoms could buy 14 base here, so the level
            // cap, not the taker, binds.
            position_at(35_000_000, -1, 1),
            // 5 quote atoms buy 10 base at 0.5.
            position_at(50_000_000, -1, 1_000_000),
        ]);
        let view = MarketView::load(&data).unwrap();

        let q = simulate_swap(
            &view,
            SwapSide::Buy,
            5,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert_eq!(q.legs, 1, "the dust level is skipped, the next fills");
        assert_eq!(q.out_amount, 10);
        assert_eq!(q.in_amount, 5);
    }

    /// [`market_with_asks`]' Sell-side twin: a one-vault market carrying
    /// exactly the bids given, its vault holding `quote_atoms` of quote.
    fn market_with_bids(quote_atoms: u64, bids: &[Position]) -> Vec<u8> {
        one_vault_market(Price::encode(10_850_000, 0).unwrap(), |v| {
            v.base_atoms = 10_000_000u64.into();
            v.quote_atoms = quote_atoms.into();
            v.remaining.bids[..bids.len()].copy_from_slice(bids);
        })
    }

    /// The Sell over-fill guard: a bid sized above the quote its vault
    /// holds fills only the vault's quote, and the drained vault's next
    /// bid is skipped rather than filled from quote it no longer has.
    #[test]
    fn a_sell_against_a_bid_above_its_vault_quote_fills_the_vault_quote() {
        let data = market_with_bids(
            1_000,
            &[
                // 1M quote at 2.0, a thousand times what the vault holds.
                position(20_000_000, 1_000_000),
                // Same vault, so nothing is left for it once drained.
                position(15_000_000, 1_000_000),
            ],
        );
        let view = MarketView::load(&data).unwrap();

        // 10_000 base would take 20_000 quote at 2.0: neither the
        // taker nor the level binds, the vault's quote does.
        let q = simulate_swap(
            &view,
            SwapSide::Sell,
            10_000,
            Price::ZERO,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert_eq!(q.legs, 1, "the drained vault's second bid is skipped");
        assert_eq!(q.out_amount, 1_000, "the fill stops at the vault's quote");
        assert_eq!(q.in_amount, 500, "1_000 quote at 2.0 costs 500 base");
    }

    /// The Sell guard's taker-bound half: a one-base-atom remainder at a
    /// bid above 1 (one quote atom, which buys zero base back) ends the
    /// walk, even though a later bid at exactly 1.0 could fill it — the
    /// accepted dust of the Buy arm's `a_dust_remainder_ends_the_walk_at_guard_1f`.
    #[test]
    fn a_sell_dust_remainder_ends_the_walk_at_the_zero_base_guard() {
        let data = market_with_bids(
            10_000_000,
            &[
                // 10 quote at 2.0 costs 5 base; the level caps the leg.
                position(20_000_000, 10),
                // One base atom at 1.5 implies one quote atom, which
                // reverse-converts to 0 base, and the taker cap binds.
                position(15_000_000, 1_000_000),
                // One base atom at 1.0 fills for exactly one quote atom.
                position(10_000_000, 1_000_000),
            ],
        );
        let view = MarketView::load(&data).unwrap();

        let q = simulate_swap(&view, SwapSide::Sell, 6, Price::ZERO, NOW_SLOT, NOW_WALL, 0);
        assert_eq!(q.legs, 1, "the walk ends at the zero-base guard");
        assert_eq!(q.out_amount, 10, "only the first bid fills");
        assert_eq!(q.in_amount, 5, "the remainder atom stays with the taker");
    }

    /// The Sell guard's level-capped half: a one-quote-atom bid above 1
    /// fills zero base, so it is skipped, and the walk goes on to a
    /// later bid with the taker's whole budget.
    #[test]
    fn a_level_capped_zero_base_sell_leg_skips_and_the_walk_goes_on() {
        let data = market_with_bids(
            10_000_000,
            &[
                // 5 base would take 7 quote at 1.5, but the level holds
                // one quote atom, which buys back 0 base.
                position(15_000_000, 1),
                // 5 base take 5 quote at 1.0.
                position(10_000_000, 1_000_000),
            ],
        );
        let view = MarketView::load(&data).unwrap();

        let q = simulate_swap(&view, SwapSide::Sell, 5, Price::ZERO, NOW_SLOT, NOW_WALL, 0);
        assert_eq!(q.legs, 1, "the dust bid is skipped, the next fills");
        assert_eq!(q.out_amount, 5);
        assert_eq!(q.in_amount, 5);
    }

    /// The zero-leg early return, reached the only way it can be: a live
    /// best ask the taker cannot afford a single atom at. The engine
    /// soft-reverts that take whole (`filled_legs == 0`) and transfers
    /// nothing, so the quote must report nothing consumed rather than a
    /// total-loss fill.
    #[test]
    fn a_take_too_small_for_the_best_ask_quotes_nothing() {
        // Both levels far out — `collect_side_levels` sorts best-price
        // first, so a cheap level in either slot would be the one the
        // walk reaches and this would not test the zero-leg path.
        let data = market_with_asks(&[
            position_at(99_999_999, 15, 1_000_000),
            position_at(10_000_000, 15, 1_000_000),
        ]);
        let view = MarketView::load(&data).unwrap();

        let q = simulate_swap(
            &view,
            SwapSide::Buy,
            5_000_000,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        assert_eq!(
            q,
            Quote::default(),
            "a zero-leg take consumes nothing and delivers nothing"
        );
    }

    /// Three vaults on one DLL, each resting all eight asks at 1_000 base
    /// atoms, ascending from 1.09 — 24 entries, more than the leg cap.
    fn three_deep_vaults_market() -> Vec<u8> {
        let mut header = MarketHeader::zeroed();
        header.head = 0u32.into();
        header.tombstone_head = NULL_SECTOR.into();
        header.free_head = NULL_SECTOR.into();
        header.active_count = 3u32.into();
        let vaults: Vec<Vault> = (0..3u32)
            .map(|s| {
                let mut v = Vault::zeroed();
                v.next = if s == 2 { NULL_SECTOR } else { s + 1 }.into();
                v.prev = if s == 0 { NULL_SECTOR } else { s - 1 }.into();
                v.leader = [1u8; 32];
                v.reference_price = ReferencePrice {
                    stamp: u64::from(s + 1).into(),
                    price: Price::encode(10_850_000, 0).unwrap().as_u32().into(),
                    quote_slot: FIX_QUOTE_SLOT.into(),
                    quote_unix: FIX_QUOTE_UNIX.into(),
                };
                v.base_atoms = 10_000_000u64.into();
                v.quote_atoms = 10_000_000u64.into();
                for (i, ask) in v.remaining.asks.iter_mut().enumerate() {
                    *ask = position(10_900_000 + 10_000 * (3 * i as u32 + s), 1_000);
                }
                v
            })
            .collect();
        let mut buf = Vec::new();
        buf.extend_from_slice(&[0u8; ACCOUNT_DISCRIMINATOR_LEN]);
        buf.extend_from_slice(bytes_of(&header));
        buf.extend_from_slice(&(vaults.len() as u32).to_le_bytes());
        while !buf.len().is_multiple_of(VAULT_ALIGN) {
            buf.push(0);
        }
        buf.extend_from_slice(cast_slice(&vaults));
        buf
    }

    /// The walk stops at `MAX_LEGS_PER_SWAP` the way the engine's does: a
    /// budget for the whole book fills exactly the cap, the best legs
    /// first, and the input past them stays with the taker.
    #[test]
    fn a_take_deeper_than_the_leg_cap_stops_at_the_cap() {
        let data = three_deep_vaults_market();
        let view = MarketView::load(&data).unwrap();
        let book = resting_levels(&view, SwapSide::Buy, NOW_SLOT, NOW_WALL);
        assert_eq!(book.len(), 24, "every ask rests");

        let budget = 1_000_000_000;
        let q = simulate_swap(
            &view,
            SwapSide::Buy,
            budget,
            Price::INFINITY,
            NOW_SLOT,
            NOW_WALL,
            0,
        );
        let cap = super::MAX_LEGS_PER_SWAP as usize;
        assert_eq!(q.legs as usize, cap, "the walk stops at the cap");
        let cost: u64 = book[..cap]
            .iter()
            .map(|l| l.price.quote_for_base(l.size) as u64)
            .sum();
        assert_eq!(q.in_amount, cost, "only the best `cap` levels are paid for");
        assert!(q.in_amount < budget, "the remainder stays with the taker");
    }
}
