//! Pure, consensus-critical share / NAV / PnL accounting kernels.
//!
//! These are the scalar formulas behind the program's deposit, withdraw,
//! and perf-fee accrual paths — seven kernels: the seeding `isqrt`,
//! single-leg deposit sizing, the skin-in-the-game floor predicate, the
//! pro-rata withdrawal slice, the performance-fee mint, the realized-PnL
//! crystallization, and the shares-weighted cost-basis merge. They all
//! **run on-chain**, so a bug here is a consensus bug. The program reaches
//! them three ways: [`realize_perf_fee`], [`crystallize_pnl`] and
//! [`merge_entry_basis`] through `&mut Vault` / `&mut VaultDepositorHeader`
//! wrappers that read state, call the kernel, and write state back;
//! [`single_leg_basket`] through a scalar wrapper that only maps the error;
//! and [`isqrt_u128`], [`compute_pro_rata_slice`] and
//! [`min_leader_share_ok`] re-exported unchanged and called from handlers.
//!
//! Every kernel is a total function: each divisor is guarded and no input
//! panics. A precondition a caller is expected to uphold is stated on the
//! kernel, and its violation either fails typed, clamps, or truncates as
//! that kernel documents. Callers' own guards are defense in depth, not the
//! only line.
//!
//! The off-chain TS SDK (`sdk/ts/src/share.ts`) is a hand port of six of
//! these — every kernel except [`min_leader_share_ok`], which is on-chain
//! only — held to them solely by the share conformance vectors, so
//! behavior outside the pinned vectors is unguarded. Anything typed
//! against the on-chain `Vault` / `VaultDepositorHeader` (Anchor `Pod`
//! wrappers) stays in the program; only the pure scalar formula lives here,
//! keeping this module solana-free and WASM-compatible.

use crate::price::Price;
use crate::{PPM, Q32_SHIFT};

/// Integer square root via Newton's method, on `u128` because every caller
/// passes a `base × quote` product of two `u64` atom counts. Used for the
/// seeding-deposit share formula `total_shares := isqrt(base × quote)` and
/// for `Realize` (`L = isqrt(base × quote)`).
#[inline]
pub fn isqrt_u128(n: u128) -> u128 {
    if n < 2 {
        return n;
    }
    // Seed with `x = n` and `y = ceil(n/2)`; Newton's iteration
    // (`y = (x + n/x)/2`) descends monotonically until `y >= x`, at
    // which point `x` is `floor(sqrt(n))`.
    let mut x = n;
    let mut y = x.div_ceil(2);
    while y < x {
        x = y;
        y = (x + n / x) / 2;
    }
    x
}

/// Why a [`single_leg_basket`] sizing was rejected. Mapped back onto the
/// program's `DropsetError` by the thin wrapper that calls this kernel, so
/// the on-chain error surface is unchanged.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BasketError {
    /// Neither or both legs supplied — exactly one is required.
    SingleLegRequired,
    /// Derived `shares_out` overflows `u64`.
    MathOverflow,
    /// The rounded-up basket exceeds the caller's `max_*_in` bound.
    BasketSlippage,
    /// The supplied leg is empty in the vault (its atom count is zero), so
    /// the vault's ratio prices it at nothing. Deposit the other leg; a
    /// drained leg is restored only by a swap crediting it back.
    EmptyLeg,
    /// Derived `shares_out` floors to zero — the deposit is too small to
    /// buy one whole share.
    ZeroShares,
}

/// Single-leg subsequent-deposit sizing — spec invariant I1
/// (VPS-preserving). Shared by `deposit` (outside) and `deposit_leader`'s
/// non-seeding top-up arm so the rounding direction and slippage semantics
/// stay identical across both; a divergence here is a silent value-leak,
/// not a compile error.
///
/// Exactly one leg is supplied (`base_in XOR quote_in`); the matching
/// leg is derived from the vault's current ratio. Shares are **floored**
/// (`shares_out = leg × total_shares / atoms`) and the basket is rounded
/// **up** (`ceil(shares_out × atoms / total_shares)`) so the vault never
/// under-collects. Both finals are bounded by the caller's `max_*_in`
/// (returning [`BasketError::BasketSlippage`] otherwise).
///
/// Returns `(shares_out, base_in_final, quote_in_final)`. Callers reject
/// seeding before this point (the seeding share formula is the `isqrt`
/// basket, not this path); a `total_shares == 0` input floors `shares_out`
/// to zero and returns [`BasketError::ZeroShares`] rather than dividing by
/// it.
///
/// A vault whose supplied leg holds zero atoms — reachable permissionlessly
/// when a swap fills a level sized at the whole leg — returns
/// [`BasketError::EmptyLeg`]. The other leg still deposits (its derived
/// basket on the empty side is zero), so a drained leg **cannot be topped
/// up by any deposit**; only a swap crediting it back restores it.
#[allow(clippy::too_many_arguments)]
pub fn single_leg_basket(
    total_shares: u64,
    base_atoms: u64,
    quote_atoms: u64,
    base_in: u64,
    quote_in: u64,
    max_base_in: u64,
    max_quote_in: u64,
) -> Result<(u64, u64, u64), BasketError> {
    if (base_in > 0) == (quote_in > 0) {
        return Err(BasketError::SingleLegRequired);
    }
    let ts = total_shares as u128;
    let b = base_atoms as u128;
    let q = quote_atoms as u128;
    let (leg_in, leg_atoms) = if base_in > 0 {
        (base_in as u128, b)
    } else {
        (quote_in as u128, q)
    };
    if leg_atoms == 0 {
        return Err(BasketError::EmptyLeg);
    }
    let shares_out_u128 = (leg_in * ts) / leg_atoms;
    if shares_out_u128 == 0 {
        return Err(BasketError::ZeroShares);
    }
    if shares_out_u128 > u64::MAX as u128 {
        return Err(BasketError::MathOverflow);
    }
    // Basket = ceil(shares_out × leg / total_shares). u128 intermediates;
    // the final values fit in u64 by construction (basket ≤ caller's
    // input + 1).
    let base_in_final = (shares_out_u128 * b).div_ceil(ts);
    let quote_in_final = (shares_out_u128 * q).div_ceil(ts);
    if base_in_final > max_base_in as u128 || quote_in_final > max_quote_in as u128 {
        return Err(BasketError::BasketSlippage);
    }
    Ok((
        shares_out_u128 as u64,
        base_in_final as u64,
        quote_in_final as u64,
    ))
}

/// Skin-in-the-game floor predicate: whether the leader still holds at
/// least `min_leader_share` (in PPM) of the vault *after* an operation.
/// `true` iff `leader_shares_after / total_shares_after ≥
/// min_leader_share / PPM`, evaluated as the cross-multiplied
/// `leader_shares_after × PPM ≥ min_leader_share × total_shares_after`
/// in `u128` so neither side overflows at u64 share scales.
///
/// On-chain only: the TS fork carries no counterpart and the share vectors
/// do not pin it.
///
/// Shared by `deposit` (outside) and `withdraw_leader` so the floor is
/// single-sourced — a future `>` vs `≥` / rounding / rescale edit can't
/// silently loosen it on only one path. The conditions the floor does
/// **not** cover stay with the caller: `withdraw_leader`'s winding-down
/// bypass (a frozen / tombstoned vault lets the leader drain their final
/// stake) and its `total_shares_after == 0` full-drain skip.
#[inline]
pub fn min_leader_share_ok(
    leader_shares_after: u64,
    total_shares_after: u64,
    min_leader_share: u32,
) -> bool {
    let lhs = (leader_shares_after as u128) * (PPM as u128);
    let rhs = (min_leader_share as u128) * (total_shares_after as u128);
    lhs >= rhs
}

/// Floored pro-rata basket slice for a withdrawal of `shares_in` out of
/// `total_shares` against a `(base_atoms, quote_atoms)` inventory:
///
/// ```text
/// slice_base  = floor(shares_in × base_atoms  / total_shares)
/// slice_quote = floor(shares_in × quote_atoms / total_shares)
/// ```
///
/// Rounding **down** keeps the dust in the vault for the benefit of the
/// remaining depositors (spec § Depositor operations → Withdraw). Shared
/// by every withdraw path (`withdraw`, `withdraw_leader`, and both
/// `force_withdraw` arms) so the rounding direction stays identical — a
/// divergence here would be a silent value-leak, not a compile error.
/// Callers apply their own `min_*_out` slippage check on the returned
/// slices.
///
/// `total_shares > 0` is the caller's precondition — every path rejects
/// an empty vault upstream — and an empty vault slices to `(0, 0)` rather
/// than dividing by zero. Each result is bounded by its atom input
/// (`shares_in ≤ total_shares`), so both fit back into `u64`.
pub fn compute_pro_rata_slice(
    shares_in: u64,
    total_shares: u64,
    base_atoms: u64,
    quote_atoms: u64,
) -> (u64, u64) {
    if total_shares == 0 {
        return (0, 0);
    }
    let ts = total_shares as u128;
    let s_in = shares_in as u128;
    let slice_base = (s_in * (base_atoms as u128)) / ts;
    let slice_quote = (s_in * (quote_atoms as u128)) / ts;
    (slice_base as u64, slice_quote as u64)
}

/// New share/HWM state produced by [`realize_perf_fee`]. The wrapper writes
/// these back onto the vault; in the no-op branches every `*_after` equals
/// the corresponding input so the write is a harmless identity.
#[derive(Copy, Clone, Debug, Default, PartialEq, Eq)]
pub struct RealizeResult {
    /// New shares minted into `leader_shares` (and `total_shares`).
    pub shares_minted: u64,
    /// HWM after this call.
    pub hwm_after: u64,
    /// `total_shares` after this call (input + `shares_minted`).
    pub total_shares_after: u64,
    /// `leader_shares` after this call (input + `shares_minted`).
    pub leader_shares_after: u64,
}

/// Performance-fee accrual — the pure scalar core of the program's
/// `realize_in_place`. When `VPS = L / total_shares` exceeds the
/// high-water mark, mint `m` new shares to the leader and bump HWM;
/// otherwise no-op (still trailing HWM up to VPS when there is excess but
/// no fee, so a later fee change can't claw back past historical highs).
///
/// The vault-state guards that gate this in the program — `frozen` /
/// `tombstoned` pin the HWM and skip accrual entirely — read on-chain flags
/// and stay in the wrapper; this kernel sees only the scalar share state.
/// It is a no-op (returns the inputs unchanged) when `total_shares == 0`,
/// `L == 0`, or `VPS <= HWM`. Otherwise HWM advances whether or not shares
/// are minted: at a zero fee, a VPS past the mark's ceiling (below), a
/// sub-quantum gain, a zero denominator (`f == 100%` against an HWM that
/// rounds to zero at atom scale, `hwm × s < 2^32`), or an `m` that floors
/// to zero.
///
/// `perf_fee_rate` is in PPM and must be `≤ PPM`; the program's two writers
/// (`CreateVault` and `SetPerfFeeRate`) enforce that, and the kernel clamps
/// a larger rate to `PPM` so `1 − f` cannot underflow.
///
/// `L`, `HWM`, and the intermediate share math run in `u128`. The
/// numerator `f · s · (L − hwm·s)` can exceed `u128` once `L` passes
/// roughly `1.2e17` at a 10% fee and VPS 2.0 over an HWM of 1.0 (higher
/// nearer VPS 1.0), so it is divided through a full-width
/// `mul_div_floor` rather than formed directly. `m` is capped at the
/// headroom both share counts have left below `u64::MAX`, so
/// `total_shares` and `leader_shares` always move by exactly
/// `shares_minted`. The stored HWM never moves below the incoming `hwm`, so
/// the ratchet is monotone by construction.
///
/// A VPS above `u64::MAX` in Q32.32 is past what the stored mark can hold,
/// so such a realize mints nothing, at any fee rate, and stores the mark at
/// `u64::MAX`. That holds on the crossing realize too: a mark below the
/// ceiling earns no fee on the band up to it, and no realize ever charges
/// against a value the mark cannot hold. A mark at `u64::MAX` therefore
/// never earns a performance fee again.
pub fn realize_perf_fee(
    base_atoms: u64,
    quote_atoms: u64,
    total_shares: u64,
    leader_shares: u64,
    hwm: u64,
    perf_fee_rate: u32,
) -> RealizeResult {
    let s = total_shares;
    // No-op result: inputs echoed back unchanged.
    let noop = RealizeResult {
        shares_minted: 0,
        hwm_after: hwm,
        total_shares_after: s,
        leader_shares_after: leader_shares,
    };
    if s == 0 {
        return noop;
    }
    let f_ppm = (perf_fee_rate as u128).min(PPM as u128);
    let b = base_atoms as u128;
    let q = quote_atoms as u128;
    let l = isqrt_u128(b.saturating_mul(q));
    if l == 0 {
        return noop;
    }
    // `vps` in Q32.32, same encoding as `hwm`.
    let vps = (l << Q32_SHIFT) / (s as u128);
    if vps <= hwm as u128 {
        return noop;
    }
    // Advance HWM up to VPS without minting (no fee, a VPS past the mark's
    // ceiling, or a sub-quantum gain).
    let advanced = RealizeResult {
        hwm_after: ratchet_hwm(vps, hwm),
        ..noop
    };
    if f_ppm == 0 || vps > u64::MAX as u128 {
        // No perf fee — HWM still trails VPS upwards so a later fee
        // change can't claw back past historical highs. A VPS the stored
        // mark cannot hold earns no fee either: the mark would saturate
        // below it, and every later realize would charge the same excess
        // again.
        return advanced;
    }
    // m = f · s · (L − hwm·s) / ((1 − f) · L + f · hwm·s)
    //
    // Working in Q32.32 for the `hwm × s` term, then shifting back
    // before the division so we don't compound the Q32.32 scale across
    // numerator and denominator.
    let s_u = s as u128;
    let hwm_u = hwm as u128;
    let hwm_s = (hwm_u * s_u) >> Q32_SHIFT; // back to atom scale
    if l <= hwm_s {
        // VPS rose by sub-quantum (rounding error) — skip.
        return advanced;
    }
    let one_minus_f = PPM as u128 - f_ppm;
    let denom = one_minus_f * l + f_ppm * hwm_s;
    if denom == 0 {
        // Only `f == 100%` against an HWM that rounds to zero at atom
        // scale (`hwm × s < 2^32`): VPS still exceeds the HWM,
        // so the advance is earned even though no fee is computable.
        return advanced;
    }
    // `f · s` fits u128 (`2^20 · 2^64`); only the third factor can push
    // the product past it.
    let m_wide = mul_div_floor(f_ppm * s_u, l - hwm_s, denom).unwrap_or(u128::MAX);
    // Cap at the headroom both counts share, so neither saturates alone.
    let headroom = (u64::MAX - s).min(u64::MAX.saturating_sub(leader_shares));
    let m = m_wide.min(headroom as u128) as u64;
    if m == 0 {
        return advanced;
    }
    let s_after = s + m;
    RealizeResult {
        shares_minted: m,
        hwm_after: ratchet_hwm((l << Q32_SHIFT) / s_after as u128, hwm),
        total_shares_after: s_after,
        leader_shares_after: leader_shares + m,
    }
}

/// The HWM to store for a Q32.32 `vps` computed in `u128`: saturated into
/// `u64` (a wrapping cast could land it below the previous mark and make
/// the band between fee-eligible twice) and floored at the incoming `hwm`.
/// Saturation happens only on a branch that mints nothing: a mint's VPS
/// fits the mark, and a VPS past `u64::MAX` is refused the fee, so a
/// saturated mark is never charged against.
#[inline]
fn ratchet_hwm(vps: u128, hwm: u64) -> u64 {
    (vps.min(u64::MAX as u128) as u64).max(hwm)
}

/// `floor(a × b / d)` with a full 256-bit intermediate product, or `None`
/// when the quotient does not fit `u128`. Requires `d > 0`. Takes the
/// single `checked_mul` fast path whenever the product fits, so the wide
/// long division runs only at extreme atom scales.
fn mul_div_floor(a: u128, b: u128, d: u128) -> Option<u128> {
    if let Some(p) = a.checked_mul(b) {
        return Some(p / d);
    }
    // 128 × 128 → 256 schoolbook product over 64-bit limbs.
    const LO: u128 = u64::MAX as u128;
    let (a1, a0) = (a >> 64, a & LO);
    let (b1, b0) = (b >> 64, b & LO);
    let p00 = a0 * b0;
    let p01 = a0 * b1;
    let p10 = a1 * b0;
    let p11 = a1 * b1;
    let mid = (p00 >> 64) + (p01 & LO) + (p10 & LO);
    let lo = (p00 & LO) | (mid << 64);
    let hi = p11 + (p01 >> 64) + (p10 >> 64) + (mid >> 64);
    if hi >= d {
        return None;
    }
    // Restoring long division of `hi:lo` by `d`; `rem < d` on entry to
    // every step, and the shifted-out top bit means `rem + 2^128 ≥ d`.
    let mut rem = hi;
    let mut quot = 0u128;
    for i in (0..128).rev() {
        let carry = rem >> 127;
        rem = (rem << 1) | ((lo >> i) & 1);
        quot <<= 1;
        if carry == 1 || rem >= d {
            rem = rem.wrapping_sub(d);
            quot |= 1;
        }
    }
    Some(quot)
}

/// Why a [`crystallize_pnl`] call failed. Mapped back onto the program's
/// `DropsetError` by the thin wrapper, so the on-chain error surface is
/// unchanged.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CrystallizeError {
    /// `shares_in` exceeds the position's `shares`, or the position holds
    /// no shares at all.
    InsufficientShares,
    /// Defense in depth — unreachable for any `u64` input: a `u64 × u64`
    /// product always fits `u128`, and `released_basis ≤ net_deposits`
    /// whenever `shares_in ≤ shares`. Kept so the two checked operations
    /// fail typed rather than panic if either bound is ever loosened.
    MathOverflow,
}

/// New cost-basis state produced by [`crystallize_pnl`]. The wrapper writes
/// these back onto the depositor header and returns `pnl_delta` for the
/// `WithdrawEvent`.
#[derive(Copy, Clone, Debug, Default, PartialEq, Eq)]
pub struct CrystallizeResult {
    /// Signed price component (the base leg against its entry reference) after this call.
    pub realized_price: i64,
    /// Signed yield (ex-price) component after this call.
    pub realized_yield: i64,
    /// Total signed realized PnL after this call.
    pub realized_pnl: i64,
    /// `shares` after burning `shares_in`.
    pub shares_after: u64,
    /// `net_deposits` after releasing the proportional basis slice.
    pub net_deposits_after: u64,
    /// The `realized_pnl` move this call produced (the `WithdrawEvent` value).
    pub pnl_delta: i64,
}

/// Crystallize the realized PnL of withdrawing `shares_in` shares that
/// deliver the `(slice_base, slice_quote)` basket — the pure scalar core of
/// the program's `crystallize_realized_pnl`. Returns the new `realized_*`
/// accumulators, the post-burn `shares` / `net_deposits`, and the
/// `realized_pnl` delta.
///
/// Realized PnL math, per docs/program/depositor-operations.md
/// § Depositor operations → Withdraw (the realized-PnL formula block):
///   realized_price += slice_base × (ref_now − entry_ref)
///   realized_yield += slice_quote + slice_base × entry_ref − released_basis
///   realized_pnl   += slice_quote + slice_base × ref_now    − released_basis
///
/// `ref_now × slice_base` and `entry_ref × slice_base` are decoded via
/// [`Price::quote_for_base`] — both produce a quote-atom value, so the
/// deltas are well-typed in quote-denominated units. All math is in
/// `u128`/`i128` to avoid intermediate overflow; the signed accumulators
/// clamp into `i64`. `entry_ref_price` is read, never returned: a
/// proportional reduction preserves the shares-weighted entry basis, so
/// the wrapper leaves the header's entry fields as they were.
///
/// Requires `shares > 0`: an empty position returns
/// [`CrystallizeError::InsufficientShares`] for any `shares_in`, including
/// zero, rather than dividing the released basis by zero.
#[allow(clippy::too_many_arguments)]
pub fn crystallize_pnl(
    shares_in: u64,
    shares: u64,
    net_deposits: u64,
    slice_base: u64,
    slice_quote: u64,
    entry_ref_price: Price,
    ref_now: Price,
    realized_price: i64,
    realized_yield: i64,
    realized_pnl: i64,
) -> Result<CrystallizeResult, CrystallizeError> {
    if shares == 0 || shares < shares_in {
        return Err(CrystallizeError::InsufficientShares);
    }
    let s_in = shares_in as u128;
    let released_basis = (net_deposits as u128)
        .checked_mul(s_in)
        .ok_or(CrystallizeError::MathOverflow)?
        / (shares as u128);
    let quote_for_ref_now = ref_now.quote_for_base(slice_base).min(i128::MAX as u128) as i128;
    let quote_for_ref_entry = entry_ref_price
        .quote_for_base(slice_base)
        .min(i128::MAX as u128) as i128;
    let slice_quote_i = slice_quote as i128;
    let released_i = released_basis as i128;
    let fx_delta: i128 = quote_for_ref_now.saturating_sub(quote_for_ref_entry);
    let yield_delta: i128 = slice_quote_i
        .saturating_add(quote_for_ref_entry)
        .saturating_sub(released_i);
    let pnl_delta: i128 = slice_quote_i
        .saturating_add(quote_for_ref_now)
        .saturating_sub(released_i);
    let realized_price = ((realized_price as i128).saturating_add(fx_delta))
        .clamp(i64::MIN as i128, i64::MAX as i128) as i64;
    let new_pnl = (realized_pnl as i128).saturating_add(pnl_delta);
    let new_yield = (realized_yield as i128).saturating_add(yield_delta);
    let realized_pnl = new_pnl.clamp(i64::MIN as i128, i64::MAX as i128) as i64;
    let realized_yield = new_yield.clamp(i64::MIN as i128, i64::MAX as i128) as i64;

    // Burn the withdrawn shares and reduce the cost basis by the released
    // slice (`net_deposits' = net_deposits − released_basis`).
    let shares_after = shares - shares_in;
    let net_deposits_after = net_deposits
        .checked_sub(released_basis as u64)
        .ok_or(CrystallizeError::MathOverflow)?;

    Ok(CrystallizeResult {
        realized_price,
        realized_yield,
        realized_pnl,
        shares_after,
        net_deposits_after,
        pnl_delta: pnl_delta.clamp(i64::MIN as i128, i64::MAX as i128) as i64,
    })
}

/// Shares-weighted merge of a depositor's entry basis on a top-off deposit
/// — the pure scalar core of `VaultDepositorHeader::record_deposit`'s
/// top-off arm. Given the prior position (`prior_shares`, `entry_vps_prev`,
/// `entry_ref_prev`) and the incoming lot (`shares_out`, `vps_after`,
/// `ref_now`), returns the merged `(entry_vps_new, entry_ref_new)`.
///
/// `entry_vps` is Q32.32, so a raw u128 weighted average is exact;
/// `entry_ref` routes through [`Price::weighted_average`] (a custom
/// decimal-float that must decode / average / re-encode). See the spec's
/// **Depositor positions and cost basis → Top-off**.
///
/// Requires `prior_shares + shares_out > 0`. The sole caller takes a
/// separate first-deposit arm at `prior_shares == 0`, so the merge always
/// sees a non-empty prior position; an all-zero input returns the prior
/// basis unchanged rather than dividing by zero.
pub fn merge_entry_basis(
    prior_shares: u64,
    shares_out: u64,
    entry_vps_prev: u64,
    vps_after: u64,
    entry_ref_prev: Price,
    ref_now: Price,
) -> (u64, Price) {
    let s = prior_shares as u128;
    let ds = shares_out as u128;
    let denom = s + ds;
    if denom == 0 {
        return (entry_vps_prev, entry_ref_prev);
    }
    let entry_vps_new = (s * (entry_vps_prev as u128) + ds * (vps_after as u128)) / denom;
    let entry_ref_new = entry_ref_prev.weighted_average(ref_now, s, ds);
    (entry_vps_new as u64, entry_ref_new)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Q32_32_ONE;

    // ── compute_pro_rata_slice ──────────────────────────────────────

    #[test]
    fn pro_rata_slice_exact_division() {
        // Half the shares → exactly half of each leg, no remainder.
        assert_eq!(compute_pro_rata_slice(50, 100, 1_000, 2_000), (500, 1_000));
    }

    #[test]
    fn pro_rata_slice_full_withdraw_drains_both_legs() {
        // Burning every share takes the whole inventory.
        assert_eq!(
            compute_pro_rata_slice(100, 100, 1_000, 2_000),
            (1_000, 2_000)
        );
    }

    #[test]
    fn pro_rata_slice_floors_and_leaves_dust() {
        // 1 of 3 shares against 10 atoms → floor(10/3) = 3, leaving the
        // 1-atom remainder in the vault for the other depositors.
        assert_eq!(compute_pro_rata_slice(1, 3, 10, 10), (3, 3));
    }

    #[test]
    fn pro_rata_slice_empty_vault_slices_nothing() {
        // A zero divisor slices to nothing rather than panicking.
        assert_eq!(compute_pro_rata_slice(0, 0, 1_000, 2_000), (0, 0));
    }

    #[test]
    fn pro_rata_slice_zero_leg_stays_zero() {
        // A vault holding only quote slices an empty base leg as zero.
        assert_eq!(compute_pro_rata_slice(25, 100, 0, 4_000), (0, 1_000));
    }

    #[test]
    fn pro_rata_slice_no_overflow_at_atom_ceiling() {
        // `shares_in × atoms` is computed in u128, so a u64-ceiling
        // inventory withdrawn in full does not overflow and round-trips
        // back into u64.
        assert_eq!(
            compute_pro_rata_slice(u64::MAX, u64::MAX, u64::MAX, u64::MAX),
            (u64::MAX, u64::MAX)
        );
    }

    // ── single_leg_basket ───────────────────────────────────────────

    #[test]
    fn single_leg_requires_exactly_one_leg() {
        // Neither leg, or both legs, is rejected.
        assert_eq!(
            single_leg_basket(100, 1_000, 1_000, 0, 0, u64::MAX, u64::MAX),
            Err(BasketError::SingleLegRequired)
        );
        assert_eq!(
            single_leg_basket(100, 1_000, 1_000, 10, 10, u64::MAX, u64::MAX),
            Err(BasketError::SingleLegRequired)
        );
    }

    #[test]
    fn single_leg_floors_shares_and_ceils_basket() {
        // 100 base into a 1:1 vault of 1000/1000 with 100 shares:
        // shares_out = floor(100 × 100 / 1000) = 10; basket rounds up to
        // ceil(10 × 1000 / 100) = 100 on each leg.
        assert_eq!(
            single_leg_basket(100, 1_000, 1_000, 100, 0, u64::MAX, u64::MAX),
            Ok((10, 100, 100))
        );
    }

    #[test]
    fn single_leg_rejects_slippage() {
        // The rounded-up basket exceeds a tight max_*_in bound.
        assert_eq!(
            single_leg_basket(100, 1_000, 1_000, 100, 0, 50, u64::MAX),
            Err(BasketError::BasketSlippage)
        );
    }

    #[test]
    fn single_leg_rejects_zero_shares() {
        // A leg too small to buy a whole share floors to zero.
        assert_eq!(
            single_leg_basket(100, 1_000_000, 1_000_000, 1, 0, u64::MAX, u64::MAX),
            Err(BasketError::ZeroShares)
        );
    }

    #[test]
    fn single_leg_rejects_drained_leg_and_admits_the_other() {
        // A swap drained `base_atoms` to exactly zero. Depositing base
        // would divide by it; it is rejected typed instead.
        assert_eq!(
            single_leg_basket(100, 0, 1_000, 10, 0, u64::MAX, u64::MAX),
            Err(BasketError::EmptyLeg)
        );
        // The quote leg still deposits, deriving a zero base basket — so
        // the drained leg is not refilled by any deposit.
        assert_eq!(
            single_leg_basket(100, 0, 1_000, 0, 100, u64::MAX, u64::MAX),
            Ok((10, 0, 100))
        );
        // The mirror drain of `quote_atoms` is rejected the same way.
        assert_eq!(
            single_leg_basket(100, 1_000, 0, 0, 10, u64::MAX, u64::MAX),
            Err(BasketError::EmptyLeg)
        );
    }

    #[test]
    fn single_leg_unseeded_vault_floors_to_zero_shares() {
        // `total_shares == 0` never reaches the basket's divide.
        assert_eq!(
            single_leg_basket(0, 1_000, 1_000, 10, 0, u64::MAX, u64::MAX),
            Err(BasketError::ZeroShares)
        );
    }

    // ── min_leader_share_ok ─────────────────────────────────────────

    #[test]
    fn min_leader_share_boundary_is_inclusive() {
        // Floor of 20% (200_000 ppm). Holding exactly 20% satisfies the
        // floor — the boundary is inclusive (`≥`) — while one share below
        // it is a violation.
        assert!(min_leader_share_ok(200, 1_000, 200_000));
        assert!(!min_leader_share_ok(199, 1_000, 200_000));
        assert!(min_leader_share_ok(500, 1_000, 200_000));
    }

    #[test]
    fn min_leader_share_zero_floor_always_ok() {
        // A zero floor (a leader book with no skin requirement) is
        // satisfied by any holding, down to none.
        assert!(min_leader_share_ok(0, 1_000, 0));
        assert!(min_leader_share_ok(0, 0, 0));
    }

    #[test]
    fn min_leader_share_no_overflow_at_u64_ceiling() {
        // The cross-multiplication runs in u128, so a full-PPM (100%)
        // floor against u64-ceiling share counts neither overflows nor
        // mis-compares: leader == total exactly meets a 100% floor.
        assert!(min_leader_share_ok(u64::MAX, u64::MAX, PPM as u32));
        assert!(!min_leader_share_ok(u64::MAX - 1, u64::MAX, PPM as u32));
    }

    // ── realize_perf_fee ────────────────────────────────────────────

    #[test]
    fn realize_noop_on_unseeded_vault() {
        let r = realize_perf_fee(0, 0, 0, 0, 0, 100_000);
        assert_eq!(r.shares_minted, 0);
        assert_eq!(r.hwm_after, 0);
        assert_eq!(r.total_shares_after, 0);
    }

    #[test]
    fn realize_noop_when_vps_at_or_below_hwm() {
        // b · q = 10_000 → L = 100, total_shares = 100, VPS = 1.0 = HWM.
        let r = realize_perf_fee(100, 100, 100, 100, Q32_32_ONE, 100_000);
        assert_eq!(r.shares_minted, 0);
        assert_eq!(r.total_shares_after, 100);
        assert_eq!(r.leader_shares_after, 100);
        assert_eq!(r.hwm_after, Q32_32_ONE);
    }

    #[test]
    fn realize_mints_shares_when_vps_exceeds_hwm() {
        // L = isqrt(400 × 400) = 400, total_shares = 100 → VPS = 4.0, so a
        // 10% perf fee mints new shares to the leader.
        let r = realize_perf_fee(400, 400, 100, 100, Q32_32_ONE, 100_000);
        assert!(r.shares_minted > 0, "expected perf-fee mint at VPS > HWM");
        // total and leader shares move by the same delta.
        assert_eq!(
            r.total_shares_after - 100,
            r.leader_shares_after - 100,
            "perf-fee accrual must move total and leader shares by the same delta"
        );
        assert!(r.hwm_after > Q32_32_ONE);
    }

    #[test]
    fn realize_zero_fee_advances_hwm_only() {
        // With perf_fee_rate = 0 the leader earns no shares, but HWM still
        // trails up so a later fee bump cannot retroactively accrue.
        let r = realize_perf_fee(400, 400, 100, 100, Q32_32_ONE, 0);
        assert_eq!(r.shares_minted, 0);
        assert!(r.hwm_after > Q32_32_ONE);
        assert_eq!(r.leader_shares_after, 100);
        assert_eq!(r.total_shares_after, 100);
    }

    #[test]
    fn realize_clamps_fee_rate_above_ppm() {
        // A rate above 100% would underflow `1 − f`; it is clamped to PPM
        // and so behaves exactly like a 100% fee.
        let over = realize_perf_fee(400, 400, 100, 100, Q32_32_ONE, 3 * PPM as u32);
        let full = realize_perf_fee(400, 400, 100, 100, Q32_32_ONE, PPM as u32);
        assert_eq!(over, full);
    }

    #[test]
    fn realize_wide_numerator_does_not_overflow() {
        // L = u64::MAX and s = L / 2 at VPS 2.0: `f · s · (L − hwm·s)` is
        // ~2^146 at a 10% fee, far past u128. It must mint, not panic.
        let s = u64::MAX / 2;
        let r = realize_perf_fee(u64::MAX, u64::MAX, s, s, Q32_32_ONE, 100_000);
        assert!(r.shares_minted > 0);
        assert_eq!(r.total_shares_after - s, r.shares_minted);
        assert_eq!(r.leader_shares_after - s, r.shares_minted);
    }

    #[test]
    fn realize_saturates_vps_into_hwm_instead_of_wrapping() {
        // One share against L = 10^10 is VPS 10^10, i.e. 10^10 << 32 in
        // Q32.32 — past u64. A wrapping cast would store ~6.06e18, below
        // the prior HWM of 1e19; the stored HWM must saturate instead.
        let hwm = 10_000_000_000_000_000_000u64;
        let r = realize_perf_fee(10_000_000_000, 10_000_000_000, 1, 1, hwm, 0);
        assert_eq!(r.hwm_after, u64::MAX);
        assert!(r.hwm_after >= hwm);
    }

    #[test]
    fn realize_crossing_the_ceiling_mints_nothing() {
        // s = 2^32 − 1 against L = u64::MAX is VPS 2^32 + 1, or
        // 2^64 + 2^32 in Q32.32, past u64: from a mark of one at a non-zero
        // rate, the band up to the ceiling earns no fee.
        let s = (1u64 << 32) - 1;
        let r = realize_perf_fee(u64::MAX, u64::MAX, s, s, Q32_32_ONE, 100_000);
        assert_eq!(r.shares_minted, 0);
        assert_eq!(r.hwm_after, u64::MAX);
        assert_eq!(r.total_shares_after, s);
        assert_eq!(r.leader_shares_after, s);
    }

    #[test]
    fn realize_at_the_ceiling_is_charged_as_before() {
        // s = 2^32 against L = u64::MAX is VPS exactly u64::MAX, the
        // largest value the mark holds: it is charged by the usual formula.
        let s = 1u64 << 32;
        let r = realize_perf_fee(u64::MAX, u64::MAX, s, 0, Q32_32_ONE, 100_000);
        let (f, l, hwm_s) = (100_000u128, u64::MAX as u128, 1u128 << 32);
        let expected = f * s as u128 * (l - hwm_s) / ((PPM as u128 - f) * l + f * hwm_s);
        assert!(expected > 0);
        assert_eq!(r.shares_minted as u128, expected);
        assert_eq!(r.leader_shares_after, r.shares_minted);
        assert!(r.hwm_after < u64::MAX);
    }

    /// An outside reader's reproduction of the fee re-charged past a
    /// saturated high-water mark, its scenarios as received (only the
    /// imports change) and its assertions turned to the closed behavior.
    mod hwm_saturation_repro {
        use super::super::{realize_perf_fee, single_leg_basket};

        const Q32_ONE: u64 = 1_u64 << 32;

        #[test]
        fn end_to_end_from_fresh_vault_hwm_one() {
            // 1. Fresh vault seeded at (10, 10), s=10, leader=10, hwm=1.0, rate=10%.
            //    Inventory reaches (10^11, 10^11) via zero-fee self-swaps (DEFAULT_TAKER_FEE = 0,
            //    Price unbiased exponent range is -16..=+15, deposit_leader has no minimum seed).
            let mut b = 100_000_000_000_u64;
            let mut q = 100_000_000_000_u64;
            let mut s = 10_u64;
            let mut leader = 10_u64;
            let mut hwm = Q32_ONE;
            let mut rate = 100_000_u32;

            // 2. First realize when inventory reaches (10^11, 10^11) (VPS > 2^32).
            let r0 = realize_perf_fee(b, q, s, leader, hwm, rate);
            println!(
                "r0 (from hwm=1.0): minted={} s={}->{} leader={}->{} hwm={} (is_max={})",
                r0.shares_minted,
                s,
                r0.total_shares_after,
                leader,
                r0.leader_shares_after,
                r0.hwm_after,
                r0.hwm_after == u64::MAX
            );
            s = r0.total_shares_after;
            leader = r0.leader_shares_after;
            hwm = r0.hwm_after;

            // 3. Honest outside depositor deposits 10x vault via deposit()
            //    (realize_in_place runs first, then single_leg_basket; leader stays at 9.09% >= 5% default floor).
            let pre = realize_perf_fee(b, q, s, leader, hwm, rate);
            println!(
                "pre_deposit_realize: minted={} s={}->{} hwm_is_max={}",
                pre.shares_minted,
                s,
                pre.total_shares_after,
                pre.hwm_after == u64::MAX
            );
            s = pre.total_shares_after;
            leader = pre.leader_shares_after;
            hwm = pre.hwm_after;

            let (ds, b_in, q_in) =
                single_leg_basket(s, b, q, b * 10, 0, u64::MAX, u64::MAX).unwrap();
            b += b_in;
            q += q_in;
            s += ds;
            let outside = ds;
            println!(
                "after_deposit: b={} q={} s={} leader={} ({:.2}%) outside={} ({:.2}%) b_in={}",
                b,
                q,
                s,
                leader,
                leader as f64 * 100.0 / s as f64,
                outside,
                outside as f64 * 100.0 / s as f64,
                b_in
            );

            // 4. Toggle set_perf_fee_rate between 100_000 and 100_001 PPM with zero new profit.
            let mut calls = 0_u32;
            let mut total_minted = 0_u64;
            loop {
                let r = realize_perf_fee(b, q, s, leader, hwm, rate);
                if r.shares_minted == 0 {
                    println!("stopped_at_call={} minted=0 hwm={}", calls + 1, r.hwm_after);
                    break;
                }
                calls += 1;
                total_minted += r.shares_minted;
                s = r.total_shares_after;
                leader = r.leader_shares_after;
                hwm = r.hwm_after;
                if calls <= 3 {
                    println!(
                        "  call={} rate={} minted={} s={} leader={} hwm_is_max={}",
                        calls,
                        rate,
                        r.shares_minted,
                        s,
                        leader,
                        hwm == u64::MAX
                    );
                }
                rate = if rate == 100_000 { 100_001 } else { 100_000 };
            }
            let claim = (b as u128 * outside as u128) / s as u128;
            let loss = b_in as u128 - claim;
            let loss_pct = loss as f64 * 100.0 / b_in as f64;
            println!(
                "FRESH_VAULT_SUMMARY: calls={} total_minted={} s={} leader={} ({:.2}%) outside={} ({:.2}%) claim={} loss={} ({:.2}%)",
                calls,
                total_minted,
                s,
                leader,
                leader as f64 * 100.0 / s as f64,
                outside,
                outside as f64 * 100.0 / s as f64,
                claim,
                loss,
                loss_pct
            );
            // The unfixed kernel minted on the first realize and on 38
            // toggles after the deposit, a 50.81% loss to the depositor.
            assert_eq!(r0.shares_minted, 0);
            assert_eq!(pre.shares_minted, 0);
            assert_eq!(hwm, u64::MAX);
            assert_eq!(calls, 0);
            assert_eq!(total_minted, 0);
            assert_eq!(claim, b_in as u128);
        }

        #[test]
        fn exact_hwm_max_s10_to_110() {
            // Same vault starting directly at hwm == u64::MAX, s = 10, f = 10%.
            let b = 100_000_000_000_u64;
            let q = 100_000_000_000_u64;
            let mut s = 10_u64;
            let mut leader = 10_u64;
            let mut hwm = u64::MAX;
            let mut rate = 100_000_u32;

            let pre = realize_perf_fee(b, q, s, leader, hwm, rate);
            assert_eq!(pre.shares_minted, 0);
            assert_eq!(pre.hwm_after, u64::MAX);

            let (ds, b_in, q_in) =
                single_leg_basket(s, b, q, b * 10, 0, u64::MAX, u64::MAX).unwrap();
            let total_b = b + b_in;
            let total_q = q + q_in;
            s += ds;
            let outside = ds;

            let mut calls = 0_u32;
            let mut total_minted = 0_u64;
            loop {
                let r = realize_perf_fee(total_b, total_q, s, leader, hwm, rate);
                if r.shares_minted == 0 {
                    break;
                }
                calls += 1;
                total_minted += r.shares_minted;
                s = r.total_shares_after;
                leader = r.leader_shares_after;
                hwm = r.hwm_after;
                rate = if rate == 100_000 { 100_001 } else { 100_000 };
            }
            let claim = (total_b as u128 * outside as u128) / s as u128;
            let loss = b_in as u128 - claim;
            let loss_pct = loss as f64 * 100.0 / b_in as f64;
            println!(
                "S10_TO_110_SUMMARY: calls={} total_minted={} s={} leader={} ({:.2}%) outside={} ({:.2}%) claim={} loss={} ({:.2}%)",
                calls,
                total_minted,
                s,
                leader,
                leader as f64 * 100.0 / s as f64,
                outside,
                outside as f64 * 100.0 / s as f64,
                claim,
                loss,
                loss_pct
            );
            // The unfixed kernel gave 40 fee-charging realizes, s = 246.
            assert_eq!(calls, 0);
            assert_eq!(total_minted, 0);
            assert_eq!(s, 110);
            assert_eq!(leader, 10);
            assert_eq!(hwm, u64::MAX);
            assert_eq!(claim, b_in as u128);
        }

        #[test]
        fn single_call_at_100pct_fee() {
            // At perf_fee_rate = 100% (1_000_000 PPM), a single realize drains >57% immediately.
            let l = 100_000_000_000_000_u64;
            let r = realize_perf_fee(l, l, 10_000, 500, u64::MAX, 1_000_000);
            let outside = 9_500_u64;
            let claim = (l as u128 * outside as u128) / r.total_shares_after as u128;
            let expected_claim = (l as u128 * outside as u128) / 10_000_u128;
            let loss_pct = (expected_claim - claim) as f64 * 100.0 / expected_claim as f64;
            println!(
                "FEE_100PCT_SINGLE_CALL: minted={} s=10000->{} leader=500->{} hwm_is_max={} outside_loss={:.2}%",
                r.shares_minted,
                r.total_shares_after,
                r.leader_shares_after,
                r.hwm_after == u64::MAX,
                loss_pct
            );
            // The unfixed kernel minted 13,283 shares, a 57.05% loss.
            assert_eq!(r.shares_minted, 0);
            assert_eq!(r.hwm_after, u64::MAX);
            assert_eq!(claim, expected_claim);
        }
    }

    #[test]
    fn realize_moves_both_share_counts_by_the_same_delta_near_ceiling() {
        // `total_shares` within a few shares of u64::MAX: independent
        // saturating adds would grow the leader by more than the total.
        // The mint is capped at the shared headroom instead.
        let s = u64::MAX - 10;
        let r = realize_perf_fee(u64::MAX, u64::MAX, s, 0, 0, 100_000);
        assert_eq!(r.shares_minted, 10);
        assert_eq!(r.total_shares_after, u64::MAX);
        assert_eq!(r.leader_shares_after, r.shares_minted);
    }

    #[test]
    fn realize_zero_denominator_still_advances_hwm() {
        // `f == 100%` against a zero HWM zeroes the denominator. VPS is
        // above the HWM, so the advance is kept rather than discarded.
        let r = realize_perf_fee(400, 400, 100, 100, 0, PPM as u32);
        assert_eq!(r.shares_minted, 0);
        assert_eq!(r.hwm_after, 4 * Q32_32_ONE);
    }

    #[test]
    fn realize_post_mint_hwm_never_drops_below_prior_mark() {
        // At a 100% fee the post-mint VPS is `2^32 · hwm_s / s`, and the
        // floored `hwm_s` can land it a quantum below the incoming HWM:
        // here L = 9, s = 3, hwm_s = 3, m = 6, so post-mint VPS is exactly
        // 1.0 against a prior mark of 1.0 + 1 quantum. The stored HWM must
        // stay at the prior mark rather than step back.
        let r = realize_perf_fee(9, 9, 3, 3, Q32_32_ONE + 1, PPM as u32);
        assert_eq!(r.shares_minted, 6);
        assert_eq!(r.hwm_after, Q32_32_ONE + 1);
    }

    #[test]
    fn mul_div_floor_matches_exact_division() {
        assert_eq!(mul_div_floor(6, 7, 4), Some(10));
        assert_eq!(mul_div_floor(1 << 100, 1 << 100, 1 << 80), Some(1 << 120));
        assert_eq!(mul_div_floor(u128::MAX, 2, 4), Some((1 << 127) - 1));
        assert_eq!(
            mul_div_floor(u128::MAX, u128::MAX, u128::MAX),
            Some(u128::MAX)
        );
        assert_eq!(mul_div_floor(u128::MAX, u128::MAX, 1), None);
    }

    // ── crystallize_pnl ─────────────────────────────────────────────

    /// Reference price `value = 1.0` — `quote_for_base(b) == b`.
    fn price_one() -> Price {
        Price::encode(10_000_000, 0).unwrap()
    }

    /// Reference price `value = 2.0` — `quote_for_base(b) == 2b`.
    fn price_two() -> Price {
        Price::encode(20_000_000, 0).unwrap()
    }

    #[test]
    fn crystallize_splits_fx_and_yield_and_reduces_basis() {
        // Enter at ref 1.0, withdraw half (50 of 100 shares) with the
        // reference now at 2.0 and an all-base slice of 100.
        //   released_basis = floor(1000 × 50 / 100)      = 500
        //   fx     = 2×100 − 1×100                        = +100
        //   yield  = 0 + 1×100 − 500                      = −400
        //   pnl    = 0 + 2×100 − 500                      = −300
        let r = crystallize_pnl(50, 100, 1_000, 100, 0, price_one(), price_two(), 0, 0, 0).unwrap();
        assert_eq!(r.pnl_delta, -300, "returned delta is the realized_pnl move");
        assert_eq!(r.realized_price, 100);
        assert_eq!(r.realized_yield, -400);
        assert_eq!(r.realized_pnl, -300);
        // Invariant: realized_yield + realized_price == realized_pnl.
        assert_eq!(r.realized_yield + r.realized_price, r.realized_pnl);
        // Shares burned and basis reduced by exactly the released slice.
        assert_eq!(r.shares_after, 50);
        assert_eq!(r.net_deposits_after, 500);
    }

    #[test]
    fn crystallize_full_drain_zeroes_shares_and_basis() {
        let r =
            crystallize_pnl(100, 100, 1_000, 0, 1_000, price_one(), price_one(), 0, 0, 0).unwrap();
        assert_eq!(r.shares_after, 0);
        assert_eq!(r.net_deposits_after, 0);
        // Flat reference and slice_quote == basis → no realized move.
        assert_eq!(r.realized_pnl, 0);
    }

    #[test]
    fn crystallize_accumulates_across_calls() {
        // Two successive partial withdrawals at a flat 1.0 reference, then
        // a profitable leg. Each call threads the prior accumulators back
        // in (as the wrapper does by reading then writing the header).
        let r1 =
            crystallize_pnl(25, 100, 1_000, 0, 250, price_one(), price_one(), 0, 0, 0).unwrap();
        assert_eq!(r1.shares_after, 75);
        assert_eq!(r1.net_deposits_after, 750);
        // Reference doubled: an all-base slice of 100 against released
        // basis floor(750 × 25 / 75) = 250 → pnl = 2×100 − 250 = −50.
        let r2 = crystallize_pnl(
            25,
            r1.shares_after,
            r1.net_deposits_after,
            100,
            0,
            price_one(),
            price_two(),
            r1.realized_price,
            r1.realized_yield,
            r1.realized_pnl,
        )
        .unwrap();
        assert_eq!(r2.pnl_delta, -50);
        assert_eq!(r2.realized_pnl, -50);
        assert_eq!(r2.shares_after, 50);
        assert_eq!(r2.net_deposits_after, 500);
    }

    #[test]
    fn crystallize_rejects_overdraw() {
        assert_eq!(
            crystallize_pnl(20, 10, 100, 0, 0, price_one(), price_one(), 0, 0, 0),
            Err(CrystallizeError::InsufficientShares)
        );
    }

    #[test]
    fn crystallize_rejects_empty_position() {
        // `shares == shares_in == 0` passes the overdraw test but would
        // divide the released basis by zero.
        assert_eq!(
            crystallize_pnl(0, 0, 100, 0, 0, price_one(), price_one(), 0, 0, 0),
            Err(CrystallizeError::InsufficientShares)
        );
    }

    #[test]
    fn crystallize_saturates_at_i64_ceiling() {
        // A slice_quote near u64::MAX yields a pnl/yield delta far beyond
        // i64::MAX (zero basis, flat reference). The accumulators and the
        // returned delta must saturate at the ceiling, not wrap or panic.
        let r = crystallize_pnl(1, 2, 0, 0, u64::MAX, price_one(), price_one(), 0, 0, 0).unwrap();
        assert_eq!(
            r.pnl_delta,
            i64::MAX,
            "returned delta saturates at i64::MAX"
        );
        assert_eq!(r.realized_pnl, i64::MAX);
        assert_eq!(r.realized_yield, i64::MAX);
        assert_eq!(r.realized_price, 0);
        // A second positive move stays pinned at the ceiling.
        let r2 = crystallize_pnl(
            1,
            r.shares_after,
            r.net_deposits_after,
            0,
            u64::MAX,
            price_one(),
            price_one(),
            r.realized_price,
            r.realized_yield,
            r.realized_pnl,
        )
        .unwrap();
        assert_eq!(r2.pnl_delta, i64::MAX);
        assert_eq!(r2.realized_pnl, i64::MAX);
    }

    // ── merge_entry_basis ───────────────────────────────────────────

    #[test]
    fn merge_entry_basis_shares_weighted_average() {
        // Equal-weight top-off: 100 prior shares entered at VPS 1.0 / ref
        // 1.0, 100 fresh shares entering at VPS 2.0 / ref 2.0. The merged
        // entry VPS is the shares-weighted mean (100·1 + 100·2) / 200 = 1.5
        // in Q32.32, and the merged entry ref blends strictly between the
        // two references.
        let (entry_vps, entry_ref) = merge_entry_basis(
            100,
            100,
            Q32_32_ONE,
            2 * Q32_32_ONE,
            price_one(),
            price_two(),
        );
        assert_eq!(entry_vps, Q32_32_ONE + Q32_32_ONE / 2);
        assert!(entry_ref > price_one() && entry_ref < price_two());
    }

    #[test]
    fn merge_entry_basis_weights_by_share_count() {
        // A tiny fresh lot barely moves a large prior position's basis:
        // 999 prior shares at VPS 1.0, 1 fresh share at VPS 2.0 →
        // (999·1 + 1·2) / 1000 = 1.001, still essentially 1.0.
        let (entry_vps, _) =
            merge_entry_basis(999, 1, Q32_32_ONE, 2 * Q32_32_ONE, price_one(), price_two());
        // (999 + 2) / 1000 of Q32_32_ONE, floored.
        let expected = (999 * (Q32_32_ONE as u128) + 2 * (Q32_32_ONE as u128)) / 1000;
        assert_eq!(entry_vps, expected as u64);
    }

    #[test]
    fn merge_entry_basis_zero_weight_keeps_prior_basis() {
        // No prior shares and no fresh shares: nothing to weight, so the
        // prior basis is returned rather than dividing by zero.
        assert_eq!(
            merge_entry_basis(0, 0, Q32_32_ONE, 2 * Q32_32_ONE, price_one(), price_two()),
            (Q32_32_ONE, price_one())
        );
    }
}
