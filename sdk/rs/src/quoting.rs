//! Native-vs-relative quoting.
//!
//! The program quotes *relatively*: a single `reference_price` plus a
//! [`LiquidityProfile`] of per-level ppm offsets and bps sizes
//! (program/liquidity-profile.md § LiquidityProfile). This module adds the **native
//! CLOB** direction — a leader (or MM bot) specifies a full book of
//! absolute price levels and atom sizes, and
//! [`NativeBook::to_profile`] translates it into the relative profile the
//! program stores, anchored to a chosen reference price.
//!
//! The translation is the inverse of the on-chain flush
//! (`matching_math::flush_level_price`): an ask at absolute price `P` against
//! reference `R` becomes a ppm offset `(P/R - 1)·1e6`; a level of `size`
//! atoms against an inventory leg of `leg` atoms becomes `size/leg·10000`
//! bps. Sizes are bounded by the per-side `Σ size_bps ≤ 10000` invariant
//! the program enforces **at match time** — `set_liquidity_profile` stores
//! whatever ladder it is handed, and the flush then drops an over-cap side
//! from the book — so this module applies the bound itself, up front, rather
//! than relying on the write to reject one (see
//! [`NativeBook::to_profile`]).

use solana_instruction::Instruction;
use solana_pubkey::Pubkey;

use crate::clock::{SlotSpan, WallSpan};
use crate::cluster::Deployment;
use crate::generated::instructions::{
    SetLiquidityProfile, SetLiquidityProfileInstructionArgs, SetReferencePrice,
    SetReferencePriceInstructionArgs,
};
use crate::layout::{Level, LiquidityProfile, BPS, N_LEVELS, PPM};
use crate::price::Price;

/// Common scale for decoding a `Price` to an integer value before taking
/// ratios — `value × 10^9`, matching `Price::weighted_average`.
const SCALE: u64 = 1_000_000_000;

/// On-wire width of the serialized profile blob. Derived from the layout
/// mirror rather than written as a literal, so a `Level` widening moves
/// it in step.
pub const PROFILE_BYTES: usize = core::mem::size_of::<LiquidityProfile>();

/// One level of a native (absolute-price) book.
#[derive(Clone, Copy, Debug)]
pub struct NativeLevel {
    /// Absolute price for this level.
    pub price: Price,
    /// Allowance in atoms: **base** atoms for asks, **quote** atoms for
    /// bids (matching the on-chain materialized `Position.size`).
    pub size: u64,
    /// Per-level expiry, in **seconds** after the reference's
    /// `quote_unix` wall-clock datum. [`WallSpan::DEAD`] is dead; use
    /// [`WallSpan::UNBOUNDED`] to leave a level bounded only in slot
    /// time.
    pub expiry_offset_secs: WallSpan,
    /// Per-level expiry, in **slots** after the reference's `quote_slot`
    /// datum — the second, independent bound. [`SlotSpan::DEAD`] is
    /// dead; use [`SlotSpan::UNBOUNDED`] to leave a level bounded only
    /// in wall time.
    pub expiry_offset_slots: SlotSpan,
    /// Flip spread in ppm off this level's own `price`: once filled, its
    /// proceeds rest on the opposite side that far back toward the
    /// reference. `0` does not flip.
    pub flip_spread_ppm: u32,
}

/// A native book: absolute-price bid/ask ladders, top-of-book first. At
/// most [`N_LEVELS`] per side.
#[derive(Clone, Debug, Default)]
pub struct NativeBook {
    pub bids: Vec<NativeLevel>,
    pub asks: Vec<NativeLevel>,
}

/// Errors translating a native book into a relative profile.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum QuotingError {
    /// More than [`N_LEVELS`] levels on a side.
    TooManyLevels,
    /// Reference price is a sentinel / zero — no ratio is defined.
    InvalidReference,
    /// An ask priced at or below the reference (offsets are unsigned;
    /// asks sit above, bids below).
    AskBelowReference,
    /// A bid priced at or above the reference.
    BidAboveReference,
    /// A level (or per-side total) exceeds the inventory leg
    /// (`size_bps > 10000`), or the inventory leg is zero.
    SizeExceedsInventory,
    /// The ppm offset overflowed `Ppm32` (u32).
    OffsetOverflow,
}

fn level_to_relative(
    lvl: &NativeLevel,
    leg_atoms: u64,
    reference: Price,
    is_ask: bool,
) -> Result<Level, QuotingError> {
    let ref_val = reference.quote_for_base(SCALE);
    if ref_val == 0 || reference.is_infinity() {
        return Err(QuotingError::InvalidReference);
    }
    let p_val = lvl.price.quote_for_base(SCALE);
    let ratio_ppm = p_val.saturating_mul(PPM as u128) / ref_val;
    let offset = if is_ask {
        if ratio_ppm < PPM as u128 {
            return Err(QuotingError::AskBelowReference);
        }
        ratio_ppm - PPM as u128
    } else {
        if ratio_ppm > PPM as u128 {
            return Err(QuotingError::BidAboveReference);
        }
        PPM as u128 - ratio_ppm
    };
    if offset > u32::MAX as u128 {
        return Err(QuotingError::OffsetOverflow);
    }
    if leg_atoms == 0 {
        return Err(QuotingError::SizeExceedsInventory);
    }
    let size_bps = lvl.size as u128 * BPS as u128 / leg_atoms as u128;
    if size_bps > BPS as u128 {
        return Err(QuotingError::SizeExceedsInventory);
    }
    Ok(Level {
        price_offset_ppm: (offset as u32).into(),
        flip_spread_ppm: lvl.flip_spread_ppm.into(),
        size_bps: (size_bps as u16).into(),
        expiry_offset_secs: lvl.expiry_offset_secs.get().into(),
        expiry_offset_slots: lvl.expiry_offset_slots.get().into(),
    })
}

impl NativeBook {
    /// Translate this native book into a relative [`LiquidityProfile`],
    /// anchored to `reference` and sized against the vault's current
    /// `(base_atoms, quote_atoms)`. Ask sizes are fractions of
    /// `base_atoms`, bid sizes fractions of `quote_atoms`.
    pub fn to_profile(
        &self,
        reference: Price,
        base_atoms: u64,
        quote_atoms: u64,
    ) -> Result<LiquidityProfile, QuotingError> {
        use bytemuck::Zeroable;
        if self.bids.len() > N_LEVELS || self.asks.len() > N_LEVELS {
            return Err(QuotingError::TooManyLevels);
        }
        let mut profile = LiquidityProfile::zeroed();
        for (i, lvl) in self.asks.iter().enumerate() {
            profile.asks[i] = level_to_relative(lvl, base_atoms, reference, true)?;
        }
        for (i, lvl) in self.bids.iter().enumerate() {
            profile.bids[i] = level_to_relative(lvl, quote_atoms, reference, false)?;
        }
        // Canonical per-side `Σ size_bps ≤ BPS` gate — the same threshold the
        // on-chain matcher applies at flush time to decide whether a side is
        // materialized or thrown out. Routing every builder through it keeps
        // an honest client from emitting a side the engine would silently
        // skip (a no-fill). `level_to_relative` already floors each level and
        // rejects any single one `> BPS`; this bounds the per-side sum.
        profile
            .validate_size_sums()
            .map_err(|_| QuotingError::SizeExceedsInventory)?;
        Ok(profile)
    }

    /// Translate and serialize to the `profile_bytes` arg for
    /// `set_liquidity_profile`.
    pub fn to_profile_bytes(
        &self,
        reference: Price,
        base_atoms: u64,
        quote_atoms: u64,
    ) -> Result<[u8; PROFILE_BYTES], QuotingError> {
        Ok(profile_bytes(&self.to_profile(
            reference,
            base_atoms,
            quote_atoms,
        )?))
    }
}

/// Serialize a [`LiquidityProfile`] to the instruction arg.
pub fn profile_bytes(profile: &LiquidityProfile) -> [u8; PROFILE_BYTES] {
    let mut out = [0u8; PROFILE_BYTES];
    out.copy_from_slice(bytemuck::bytes_of(profile));
    out
}

/// Build the `set_reference_price` instruction (relative-quoting hot path).
///
/// `quote_slot` is taken as the natural `u64` RPC slot and narrowed to the
/// on-chain `u32` field here — the single truncation boundary. The
/// horizon before a live slot exceeds `u32::MAX` is ~a decade (tracked as
/// a follow-up to widen the field); until then the cast is lossless.
///
/// `quote_unix` is the wall-clock datum every level's
/// `expiry_offset_secs` is measured from — an `i64` (the shape of both `Clock.unix_timestamp` and
/// a `SystemTime` epoch delta), clamped into the on-chain `u32` here so a
/// pre-epoch or post-2106 value can never wrap into a live-looking one.
/// A caller wanting a fresh quote passes `now_unix`; a stale or zero
/// value is stored raw and simply kills the leader's own levels.
///
/// The two arrive in **different** native widths (`u64` slot, `i64`
/// unix), which is the one thing that already made a transposition here
/// hard to write by accident — the narrowing differs per domain, so this
/// signature is deliberately left in the wire shapes rather than the
/// [`crate::clock`] newtypes. The instruction arguments below are the
/// wire format and stay raw `u32` for the same reason: they are what the
/// IDL and the generated client speak. This is the boundary the
/// distinguished-fixture convention still covers.
pub fn set_reference_price_ix(
    deployment: Deployment,
    signer: Pubkey,
    market: Pubkey,
    vault_idx: u32,
    reference: Price,
    quote_slot: u64,
    quote_unix: i64,
) -> Instruction {
    SetReferencePrice { signer, market }.instruction(
        deployment,
        SetReferencePriceInstructionArgs {
            vault_idx,
            price_bits: reference.as_u32(),
            quote_slot: quote_slot as u32,
            quote_unix: quote_unix.clamp(0, u32::MAX as i64) as u32,
        },
    )
}

/// Build the `set_liquidity_profile` instruction from a serialized profile.
pub fn set_liquidity_profile_ix(
    deployment: Deployment,
    signer: Pubkey,
    market: Pubkey,
    vault_idx: u32,
    profile_bytes: [u8; PROFILE_BYTES],
) -> Instruction {
    SetLiquidityProfile { signer, market }.instruction(
        deployment,
        SetLiquidityProfileInstructionArgs {
            vault_idx,
            profile_bytes,
        },
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn native_book_translates_to_offsets_and_bps() {
        let reference = Price::encode(10_000_000, 0).unwrap(); // 1.0
        let book = NativeBook {
            asks: vec![NativeLevel {
                price: Price::encode(10_100_000, 0).unwrap(), // 1.01 -> +10000 ppm
                size: 100_000,                                // of 1_000_000 base -> 1000 bps
                expiry_offset_secs: WallSpan::new(150),
                expiry_offset_slots: SlotSpan::UNBOUNDED,
                flip_spread_ppm: 0,
            }],
            bids: vec![NativeLevel {
                price: Price::encode(99_000_000, -1).unwrap(), // 0.99 -> -10000 ppm
                size: 200_000,                                 // of 1_000_000 quote -> 2000 bps
                expiry_offset_secs: WallSpan::new(150),
                expiry_offset_slots: SlotSpan::UNBOUNDED,
                flip_spread_ppm: 0,
            }],
        };
        let p = book.to_profile(reference, 1_000_000, 1_000_000).unwrap();
        assert_eq!(p.asks[0].price_offset_ppm.get(), 10_000);
        assert_eq!(p.asks[0].size_bps.get(), 1_000);
        assert_eq!(p.asks[0].wall_span(), WallSpan::new(150));
        assert_eq!(p.asks[0].slot_span(), SlotSpan::UNBOUNDED);
        assert_eq!(p.bids[0].price_offset_ppm.get(), 10_000);
        assert_eq!(p.bids[0].size_bps.get(), 2_000);
        // Unused level slots stay zeroed.
        assert_eq!(p.asks[1].size_bps.get(), 0);

        // Serializes to the full-width instruction arg.
        let bytes = book
            .to_profile_bytes(reference, 1_000_000, 1_000_000)
            .unwrap();
        assert_eq!(bytes.len(), PROFILE_BYTES);
    }

    #[test]
    fn rejects_ask_below_reference() {
        let reference = Price::encode(10_000_000, 0).unwrap(); // 1.0
        let book = NativeBook {
            asks: vec![NativeLevel {
                price: Price::encode(99_000_000, -1).unwrap(), // 0.99 < ref
                size: 1,
                expiry_offset_secs: WallSpan::DEAD,
                expiry_offset_slots: SlotSpan::DEAD,
                flip_spread_ppm: 0,
            }],
            ..Default::default()
        };
        assert_eq!(
            book.to_profile(reference, 1_000_000, 1_000_000)
                .unwrap_err(),
            QuotingError::AskBelowReference
        );
    }

    #[test]
    fn rejects_oversized_side() {
        let reference = Price::encode(10_000_000, 0).unwrap();
        // Two asks each 60% of base -> 120% > 10000 bps per side.
        let lvl = |price| NativeLevel {
            price,
            size: 600_000,
            expiry_offset_secs: WallSpan::DEAD,
            expiry_offset_slots: SlotSpan::DEAD,
            flip_spread_ppm: 0,
        };
        let book = NativeBook {
            asks: vec![
                lvl(Price::encode(10_100_000, 0).unwrap()),
                lvl(Price::encode(10_200_000, 0).unwrap()),
            ],
            ..Default::default()
        };
        assert_eq!(
            book.to_profile(reference, 1_000_000, 1_000_000)
                .unwrap_err(),
            QuotingError::SizeExceedsInventory
        );
    }

    #[test]
    fn per_side_sum_at_bps_exactly_is_accepted() {
        // Two asks 60% + 40% of base = 100% = 10_000 bps exactly — the strict
        // gate accepts `Σ == BPS`, so an honest client sizing to full commit
        // is never silently skipped by the chain.
        let reference = Price::encode(10_000_000, 0).unwrap();
        let book = NativeBook {
            asks: vec![
                NativeLevel {
                    price: Price::encode(10_100_000, 0).unwrap(),
                    size: 600_000,
                    expiry_offset_secs: WallSpan::DEAD,
                    expiry_offset_slots: SlotSpan::DEAD,
                    flip_spread_ppm: 0,
                },
                NativeLevel {
                    price: Price::encode(10_200_000, 0).unwrap(),
                    size: 400_000,
                    expiry_offset_secs: WallSpan::DEAD,
                    expiry_offset_slots: SlotSpan::DEAD,
                    flip_spread_ppm: 0,
                },
            ],
            ..Default::default()
        };
        let p = book.to_profile(reference, 1_000_000, 1_000_000).unwrap();
        let ask: u32 = p.asks.iter().map(|l| l.size_bps.get() as u32).sum();
        assert_eq!(ask, 10_000);
    }

    #[test]
    fn size_bps_floors_and_never_rounds_up_past_bps() {
        // 999_999 / 1_000_000 = 99.9999% → 9999.99 bps, which floors to 9999,
        // never rounding up to 10_000. Flooring is what keeps a per-side sum
        // from overshooting the cap.
        let reference = Price::encode(10_000_000, 0).unwrap();
        let book = NativeBook {
            asks: vec![NativeLevel {
                price: Price::encode(10_100_000, 0).unwrap(),
                size: 999_999,
                expiry_offset_secs: WallSpan::DEAD,
                expiry_offset_slots: SlotSpan::DEAD,
                flip_spread_ppm: 0,
            }],
            ..Default::default()
        };
        let p = book.to_profile(reference, 1_000_000, 1_000_000).unwrap();
        assert_eq!(p.asks[0].size_bps.get(), 9_999);
    }

    #[test]
    fn too_many_levels_rejected() {
        let reference = Price::encode(10_000_000, 0).unwrap();
        let book = NativeBook {
            asks: (0..=N_LEVELS)
                .map(|_| NativeLevel {
                    price: Price::encode(10_100_000, 0).unwrap(),
                    size: 1,
                    expiry_offset_secs: WallSpan::DEAD,
                    expiry_offset_slots: SlotSpan::DEAD,
                    flip_spread_ppm: 0,
                })
                .collect(),
            ..Default::default()
        };
        assert_eq!(
            book.to_profile(reference, 1_000_000, 1_000_000)
                .unwrap_err(),
            QuotingError::TooManyLevels
        );
    }
}
