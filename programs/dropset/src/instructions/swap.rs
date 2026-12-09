// cspell:word cooldown
// cspell:word unvalidated
//! `swap` (spec's `Take`) — multi-vault taker fill on the ephemeral
//! book.
//!
//! Walks the market's active DLL from `market.head` via `Vault.next`,
//! flushes per-vault on `FLUSH_BIT`, and collects every live level
//! into a `Vec<HeapEntry>` on the program heap — both each consumed-side
//! level's own `size` and each opposite-side level's flipped
//! `flip_size`. Sorts by `(price_key, nonce, sector_idx, level_idx,
//! flipped)` so the spec's cross-vault price-time priority falls out of
//! a single `sort_by_key`, then walks the sorted vec filling the taker
//! leg-by-leg until `amount_in` is exhausted, the limit price is
//! crossed, or the heap is drained. Every fill flips: it debits the
//! consumed counter and credits the same level's other one.
//!
//! `min_out` adds an SDK-composability soft-revert: if the
//! achievable net output (after taker fee) is below the caller's
//! `min_out`, every per-leg snapshot is restored to its pre-swap
//! value and the handler returns `Ok(Vec::new())` so the
//! surrounding tx can survive a no-fill. `min_out == 0` opts out
//! and the legacy any-fill-counts behavior holds.
//!
//! Two fees come off the output leg, in this order: the market's
//! **taker fee** (protocol revenue, ppm, admin-set) and then the
//! caller-declared **platform fee** (integrator revenue, bps, bounded by
//! the market's `max_platform_fee_bps`). The platform fee is permissionless —
//! any caller may route flow and name any beneficiary — and paid out
//! immediately to the integrator's token account, holding zero new
//! protocol state. A swap with no integrator declares `0` and passes no
//! fee accounts.
//!
//! Per spec § **Events and emission**, every filled `(vault, level)`
//! leg emits one bytemuck `FillEvent` via `emit_cpi!`. No
//! truncation: the matcher accumulates a compact `Vec<FilledLeg>` and
//! `lib.rs` widens and dispatches each via the macro one at a time. A
//! fee-bearing swap adds a single `PlatformFeeEvent` alongside them.
//!
//! The walk fills at most `MAX_LEGS_PER_SWAP` legs. The program heap is
//! a 32 KiB bump allocator that never frees, and every filled leg costs
//! it a record here plus the emit path's own allocations, so an unbounded
//! walk would let a book deep in dust legs abort every take. At the cap
//! the walk stops as it does on an exhausted budget.

extern crate alloc;

use anchor_lang::prelude::*;
#[allow(unused_imports)]
use anchor_spl::{
    associated_token::{create_idempotent, AssociatedToken, CreateIdempotent},
    token_2022::{transfer_checked, TransferChecked},
    token_interface::{Mint, TokenAccount, TokenInterface},
};

use dropset_math_core::matching_math::{
    self, level_is_live, platform_fee_atoms, sort_key, taker_fee_atoms,
};

use super::transfer_in_leg;
use crate::{
    errors::DropsetError,
    events::{FillEvent, PlatformFeeEvent, LEG_KIND_FLIPPED, LEG_KIND_PRIMARY},
    state::{Market, VaultAccess, FLUSH_BIT},
    Price, SlotTime, WallTime, MAX_LEGS_PER_SWAP, N_LEVELS,
};

/// Side of a taker fill, shared with the off-chain simulator so the wire
/// encoding is declared once. Its `consumes_asks` predicate drives level
/// selection, the inventory and fee legs, and — together with an entry's
/// `flipped` flag — which `remaining[*]` array a fill touches.
pub use dropset_math_core::matching_math::SwapSide;

// ── Side-keyed matching helpers ──────────────────────────────────────
//
// The `swap` matching loop and settlement branch on `Buy`/`Sell` in ~a
// dozen places — level selection, sort key, limit-cross test, fill math,
// fee leg, snapshot, inventory mutation, taker accounting. These
// `#[inline]` helpers fold every such decision back to a single `match`
// so the Buy and Sell paths can't drift out of lockstep: change a
// matching rule once here and both sides move together. They're inlined
// and branch on the same runtime `side` the caller already holds, so they
// add no per-leg dispatch cost over the original inline matches — the CU
// profile is unchanged. They sit on an extension trait because
// `SwapSide` is declared in math-core and an inherent impl must live in
// the type's own crate.
trait SideMatching {
    fn limit_price_ok(self, limit: Price) -> bool;
    fn price_sort_key(self, price: Price) -> u32;
    fn crosses_limit(self, price: Price, limit: Price) -> bool;
    fn output_atoms(self, fill_base: u64, fill_quote: u64) -> u64;
    fn input_atoms(self, fill_base: u64, fill_quote: u64) -> u64;
    fn compute_fill(
        self,
        price: Price,
        taker_unfilled_in: u128,
        level_size: u64,
        base_atoms: u64,
        quote_atoms: u64,
    ) -> Result<LegFill>;
}

impl SideMatching for SwapSide {
    /// Up-front limit-price sentinel check. `Buy` rejects `ZERO` (it
    /// would reject every ask — a likely caller mistake); `Sell` rejects
    /// `INFINITY` symmetrically. Each accepts the open-ended sentinel for
    /// its own side and any regular price. The rule is shared with the
    /// off-chain simulator through `matching_math::limit_price_ok`.
    #[inline]
    fn limit_price_ok(self, limit: Price) -> bool {
        matching_math::limit_price_ok(limit, self.consumes_asks())
    }

    /// Sort key for the matching heap: asks order by raw `as_u32()`
    /// (cheapest ask fills first); bids order by `bid_key()` (highest
    /// bid fills first). Combined with `(nonce, sector_idx, level_idx)`
    /// this yields the spec's price-time priority from a single sort.
    #[inline]
    fn price_sort_key(self, price: Price) -> u32 {
        sort_key(price, self.consumes_asks())
    }

    /// True when `price` is worse than the taker's `limit`, so the leg
    /// must be skipped. Because the heap is sorted best-first, the first
    /// crossing leg means every later one crosses too, so the caller
    /// `break`s. A `Buy` crosses when the ask exceeds the limit; a
    /// `Sell` crosses when the bid falls below it. The open-ended
    /// sentinel for the side never crosses. Shared with the off-chain
    /// simulator through `matching_math::crosses_limit`.
    #[inline]
    fn crosses_limit(self, price: Price, limit: Price) -> bool {
        matching_math::crosses_limit(price, limit, self.consumes_asks())
    }

    /// The leg the taker **receives** and the vault pays out: base on a
    /// Buy, quote on a Sell. The taker fee is charged on this leg and
    /// `total_out` accumulates it.
    #[inline]
    fn output_atoms(self, fill_base: u64, fill_quote: u64) -> u64 {
        match self {
            SwapSide::Buy => fill_base,
            SwapSide::Sell => fill_quote,
        }
    }

    /// The leg the taker **pays in** and the vault books: quote on a
    /// Buy, base on a Sell. Decrements `taker_unfilled_in`.
    #[inline]
    fn input_atoms(self, fill_base: u64, fill_quote: u64) -> u64 {
        match self {
            SwapSide::Buy => fill_quote,
            SwapSide::Sell => fill_base,
        }
    }

    /// Compute the [`LegFill`] for one matched leg. The Buy and Sell
    /// arms are mirror images: size the **output** leg the taker
    /// receives as `min(taker input converted to output, level cap,
    /// vault output inventory)`, reverse-convert to the **input** leg,
    /// then apply the guards below.
    ///
    /// **Exact-in.** A take means "I put in these tokens", so on a leg
    /// where the *taker* cap is the binding one — which ends the walk,
    /// since every later level is priced worse — the taker's whole
    /// remaining input is consumed: the priced input leg the vault is
    /// credited, plus a `residue_in` of everything the reverse
    /// conversion floored away. That residue is what the removed 1c
    /// round-trip cap used to strand: it was carried forward in
    /// `taker_unfilled_in` and could never be spent, because at the next
    /// level `base_for_quote` of it floors to `0` and guard 1f skips the
    /// leg.
    ///
    /// It is bounded by the input cost of one output atom **at this
    /// level's price** — and, critically, the taker *received output at
    /// this level*, so that is a price they accepted. On the roster that
    /// is one invisible atom into a 6-decimal token and up to ~one cent
    /// of input into a 2-decimal one. The bound does **not** transfer to
    /// a level the taker gets nothing at, which is why
    /// [`LegFill::Exhausted`] absorbs nothing at all — see that type's
    /// doc.
    ///
    /// The residue is credited to **no** vault: `Fill` reports it
    /// alongside the priced legs precisely so the caller can debit the
    /// taker for it without booking it anywhere, leaving it in the
    /// treasury as unattributed residual. Crediting it to the matched
    /// vault instead would hand that one leader a windfall the price it
    /// quoted did not earn, and lift depositor NAV through
    /// `L = isqrt(base · quote)`.
    ///
    /// * **1d (overflow):** guard the reverse-converted input leg
    ///   against `u64::MAX` and reject explicitly rather than silently
    ///   truncate — a clamped input would debit the taker (and book the
    ///   vault) less than the price implies, shattering the treasury
    ///   invariant. This `require!` still cannot fire on a valid price,
    ///   but the 1c cap it used to lean on is gone, so the bound is now
    ///   re-derived from the output cap alone: the output leg is at most
    ///   `base_for_quote(taker_in)` / `quote_for_base(taker_in)`, and
    ///   both decoders are monotone and floor toward zero, so the
    ///   reverse conversion round-trips back to `<= taker_in <=
    ///   u64::MAX` whichever of the three caps binds. Saturation opens
    ///   no escape hatch either, though the two decoders get there
    ///   differently: `quote_for_base` saturates its *numerator*, so a
    ///   clamp shrinks the cap and `taker_bound` simply goes false;
    ///   `base_for_quote` saturates its *denominator* on the `unb >= 0`
    ///   branch, which would enlarge the quotient — but `den` can only
    ///   clamp at `u128::MAX`, against a `num` of at most `u64::MAX`,
    ///   so the quotient is `0`, which ends the walk as `Exhausted`
    ///   (correctly: a denominator that large is an astronomical price,
    ///   and it sorts last). Kept so an
    ///   overflow stays a hard abort if the sizing is ever weakened —
    ///   and so the off-chain simulator's matching guard has an on-chain
    ///   counterpart to mirror.
    /// * **1f (zero input leg):** the same toward-zero truncation can
    ///   floor the reverse-converted input leg to `0` while the output
    ///   leg is legitimate — `base_for_quote(1) == 0` at any price
    ///   above 1, `quote_for_base(1) == 0` at any price below 1. That
    ///   leg would move value in one direction only: the vault pays out
    ///   and the taker pays nothing. Guarding it here keeps the
    ///   both-directions invariant, and skipping is the correct
    ///   outcome — a sub-atom of the input asset is not tradeable, so
    ///   the leg simply goes unfilled and the walk moves on. Note the
    ///   output leg need not be dust for this to fire: the trigger is
    ///   whichever cap binds, so a large taker budget against a 1-atom
    ///   level or vault cap reaches it too, and on the below-1 arm the
    ///   round trip magnifies it — one quote atom buys ~16.5k base at
    ///   0.00006, all of it free without this guard.
    ///
    ///   This guard is deliberately **not** an exact-in residue site: it
    ///   returns [`LegFill::Skip`], leaving the remainder with the
    ///   taker. Absorbing it here would mean charging for a leg that
    ///   pays out nothing while the vault still gives up output — the
    ///   one-directional transfer the guard exists to prevent, merely
    ///   pointed the other way. Nothing visible is stranded: on a
    ///   taker-capped leg the guard can only fire when the remainder is
    ///   a **single** input atom, on either arm. Buy (`P < 1`):
    ///   `fill_b = floor(taker_in / P)` with `fill_b · P < 1` gives
    ///   `taker_in < 1 + P < 2`. Sell (`P > 1`):
    ///   `fill_q = floor(taker_in · P)` with `fill_q < P` gives
    ///   `taker_in < 1 + 1/P < 2`. So one atom of the input asset stays
    ///   with the taker — below the resolution of every listed token.
    ///
    ///   On a taker-capped leg that atom ends the walk (`guard_1f`).
    ///   Every later level is worse, so it floors to zero there too —
    ///   except at a price that is an exact whole ratio, where one atom
    ///   would fill, and that one-atom miss is accepted as dust. Skipping
    ///   on would walk the rest of the book filling nothing. A level- or
    ///   vault-capped 1f leg still skips: the taker keeps budget a later
    ///   level may fill.
    #[inline]
    fn compute_fill(
        self,
        price: Price,
        taker_unfilled_in: u128,
        level_size: u64,
        base_atoms: u64,
        quote_atoms: u64,
    ) -> Result<LegFill> {
        let taker_in = taker_unfilled_in.min(u64::MAX as u128) as u64;
        match self {
            SwapSide::Buy => {
                // level.size is in base; convert the taker's quote
                // budget to base via the level price, then take the
                // tightest of the taker, level, and vault-base caps.
                let cap_by_taker = price.base_for_quote(taker_in);
                let fill_b = cap_by_taker.min(level_size as u128).min(base_atoms as u128);
                if fill_b == 0 {
                    // Tell the two zero-fill causes apart on the taker
                    // cap alone: `cap_by_taker == 0` means the taker
                    // cannot afford one base atom *here*, and every ask
                    // below is dearer, so no later level can fill them
                    // either — stop. An empty level or drained vault
                    // says nothing about the taker's budget: walk on.
                    return Ok(if cap_by_taker == 0 {
                        LegFill::Exhausted
                    } else {
                        LegFill::Skip
                    });
                }
                // Which cap bound decides who owns the change: the
                // taker's own budget ends the walk (every later ask is
                // dearer, so the leftover can't fill anywhere), while a
                // level or vault cap leaves the taker with budget to
                // spend further down the book.
                let taker_bound = fill_b == cap_by_taker;
                let fill_b_u64 = fill_b.min(u64::MAX as u128) as u64;
                let fill_q = price.quote_for_base(fill_b_u64);
                require!(fill_q <= u64::MAX as u128, DropsetError::MathOverflow);
                let fill_q = fill_q as u64;
                if fill_q == 0 {
                    return Ok(guard_1f(taker_bound));
                }
                Ok(LegFill::Fill {
                    base: fill_b_u64,
                    quote: fill_q,
                    residue_in: if taker_bound {
                        taker_in.saturating_sub(fill_q)
                    } else {
                        0
                    },
                })
            }
            SwapSide::Sell => {
                // level.size is in quote; convert the taker's unfilled
                // base to quote via the level price, then take the
                // tightest of the taker, level, and vault-quote caps.
                let cap_by_taker = price.quote_for_base(taker_in);
                let fill_q = cap_by_taker
                    .min(level_size as u128)
                    .min(quote_atoms as u128);
                if fill_q == 0 {
                    // Mirror of the Buy arm: `cap_by_taker == 0` is the
                    // taker's base failing to buy one quote atom here,
                    // and every bid below is lower, so no later level
                    // can fill them either — stop. An empty level or
                    // drained vault is a plain skip.
                    return Ok(if cap_by_taker == 0 {
                        LegFill::Exhausted
                    } else {
                        LegFill::Skip
                    });
                }
                let taker_bound = fill_q == cap_by_taker;
                let fill_q_u64 = fill_q.min(u64::MAX as u128) as u64;
                let fill_b = price.base_for_quote(fill_q_u64);
                require!(fill_b <= u64::MAX as u128, DropsetError::MathOverflow);
                let fill_b = fill_b as u64;
                if fill_b == 0 {
                    return Ok(guard_1f(taker_bound));
                }
                Ok(LegFill::Fill {
                    base: fill_b,
                    quote: fill_q_u64,
                    residue_in: if taker_bound {
                        taker_in.saturating_sub(fill_b)
                    } else {
                        0
                    },
                })
            }
        }
    }
}

/// What guard 1f (a zero input leg) returns. On a taker-capped leg the
/// remainder is a single input atom, so end the walk; on a level- or
/// vault-capped leg the taker still has budget for later levels, so walk
/// on. See `compute_fill`'s 1f bullet.
#[inline(always)]
fn guard_1f(taker_bound: bool) -> LegFill {
    if taker_bound {
        LegFill::Exhausted
    } else {
        LegFill::Skip
    }
}

/// What sizing one matched leg produced. The three arms are the three
/// things the walk can do next, so the caller branches once instead of
/// re-deriving "was that a skip or the end?" from a zero fill.
///
/// `residue_in` is the **exact-in residue**: input atoms the taker pays
/// on top of the priced leg, which no vault is credited. It books to
/// neither vault inventory nor the protocol-fee counters — it lands in
/// the treasury as unattributed residual, the same bucket an unsolicited
/// external transfer occupies (see [`Swap::swap`]'s settlement block and
/// `sweep_residual`).
///
/// **Only [`LegFill::Fill`] carries it, and that is a safety property,
/// not an oversight.** Its residue is bounded by the input cost of one
/// output atom *at a price the taker actually traded at* — they received
/// output from this level, so the level's price is one they accepted.
/// [`LegFill::Exhausted`] has no such warrant: it fires precisely when
/// the taker gets **nothing** at that level, and the level's price is
/// chosen by whoever posted it. Absorbing there would let a vault
/// leader post a valid-but-far-out level at the tail of the book and
/// confiscate the whole unspent budget of any taker whose walk reached
/// it — `min_out` is no defense, since residue never reduces output.
/// So `Exhausted` stops the walk and leaves the remainder with the
/// taker, exactly as the pre-exact-in engine did.
#[derive(Copy, Clone, Debug, PartialEq, Eq)]
enum LegFill {
    /// A priced fill against this level.
    Fill {
        base: u64,
        quote: u64,
        residue_in: u64,
    },
    /// This leg fills nothing and the walk continues. Two causes: the
    /// level or the vault is empty (the taker's budget is untouched and
    /// a later level may well fill it), or guard 1f rejected a level- or
    /// vault-capped leg that would move value in one direction only.
    /// Either way this leg is untouched.
    Skip,
    /// The taker's remaining input cannot buy one whole output atom at
    /// this price — or, on guard 1f's taker-capped leg, it buys one but
    /// pays zero for it. Levels are visited best-price-first, so every
    /// level after this one is worse and cannot fill it either (bar 1f's
    /// whole-ratio dust): stop the walk. The remainder stays with the
    /// taker — see the type's doc for why this arm deliberately absorbs
    /// nothing.
    Exhausted,
}

#[event_cpi]
#[derive(Accounts)]
pub struct Swap {
    /// Taker.
    #[account(mut)]
    pub taker: Signer,
    /// Market the target vault lives on.
    #[account(mut)]
    pub market: Market,
    #[account(address = market.base_mint)]
    pub base_mint: InterfaceAccount<Mint>,
    #[account(address = market.quote_mint)]
    pub quote_mint: InterfaceAccount<Mint>,
    pub base_token_program: Interface<TokenInterface>,
    pub quote_token_program: Interface<TokenInterface>,
    #[account(
        mut,
        associated_token::mint = base_mint,
        associated_token::authority = taker,
        associated_token::token_program = base_token_program,
    )]
    pub taker_base_ata: InterfaceAccount<TokenAccount>,
    #[account(
        mut,
        associated_token::mint = quote_mint,
        associated_token::authority = taker,
        associated_token::token_program = quote_token_program,
    )]
    pub taker_quote_ata: InterfaceAccount<TokenAccount>,
    #[account(
        mut,
        associated_token::mint = base_mint,
        associated_token::authority = market,
        associated_token::token_program = base_token_program,
    )]
    pub market_base_treasury: InterfaceAccount<TokenAccount>,
    #[account(
        mut,
        associated_token::mint = quote_mint,
        associated_token::authority = market,
        associated_token::token_program = quote_token_program,
    )]
    pub market_quote_treasury: InterfaceAccount<TokenAccount>,
    pub clock: Sysvar<Clock>,
    /// Integrator earning the caller-declared platform fee — the owner of
    /// `platform_fee_ata`, not a signer. Permissionless: any caller may
    /// route flow here and name any authority. There is deliberately no admin
    /// onboarding and so nothing to constrain this against.
    ///
    /// `max_platform_fee_bps` bounds the fee itself, but note what it does *not*
    /// bound: because this authority is caller-chosen and never signs, a
    /// caller can name a fresh one on every swap, and each new
    /// `(authority, mint)` pair costs the taker another rent-exempt balance
    /// below. Those lamports are recoverable by whoever closes the account,
    /// so a hostile transaction builder can extract SOL from its own takers
    /// outside both the ceiling and `min_out` (which are denominated in
    /// output-leg atoms). The taker signs the transaction, so this is
    /// consent-bounded rather than an escalation — but "the ceiling is the
    /// only bound" would be the wrong reading.
    ///
    /// Optional, together with `platform_fee_ata`: a swap with no
    /// integrator passes `None` for both and `platform_fee_bps = 0`, so the
    /// direct paths (the TUI, the taker bot, the `sdk/rs` router adapter, and
    /// the tests) carry no fee plumbing at all. Anchor signals `None` by
    /// passing the program id in the slot.
    pub platform_fee_authority: Option<UncheckedAccount>,
    /// The integrator's token account for the swap's **output** mint (base
    /// on a Buy, quote on a Sell), which the fee is transferred into.
    ///
    /// `UncheckedAccount` with no `associated_token::*` constraints
    /// because the output leg is side-dependent and Anchor's account
    /// constraints are static — there is no mint to bind it to at
    /// macro-expansion time. Both properties an
    /// `init_if_needed`-with-constraints field would buy are instead
    /// obtained from the ATA program itself, which the handler CPIs
    /// `create_idempotent` against with the runtime-selected mint: it
    /// derives the canonical ATA and rejects any account that isn't it,
    /// *and* creates it when missing. Deferring to that CPI is both
    /// stronger than a static constraint (the ATA program is the authority
    /// on its own derivation) and the only form that can key off the leg
    /// chosen at runtime. The subsequent `transfer_checked` out of the
    /// output-leg treasury then rejects a fee account on the wrong mint on
    /// the token program's own terms.
    ///
    /// `unsafe(dup)` (which implies `mut`) is **required**, not a shortcut.
    /// Anchor's duplicate-mutable-account guard on an optional `mut` field
    /// fires on the `None` slot too, and `None` *is* the program id — which
    /// `#[event_cpi]` also passes in its trailer and which the sibling
    /// `platform_fee_authority` slot carries when absent. A plain
    /// `#[account(mut)]` therefore rejects **every** no-integrator swap with
    /// `ConstraintDuplicateMutableAccount`, the overwhelmingly common path.
    ///
    /// Waiving the guard is sound here because the two things it protects
    /// against are both already covered:
    ///
    /// * **Aliased `&mut` account data.** Impossible — this is an
    ///   `UncheckedAccount`. The handler never takes a typed borrow of its
    ///   data, only hands the raw view to two CPIs.
    /// * **A caller aiming the fee at an account it shouldn't reach** (a
    ///   treasury, the taker's own ATA, another swap account). Rejected by
    ///   `create_idempotent`, which derives the canonical ATA for
    ///   `(platform_fee_authority, output mint, output token program)` and
    ///   refuses anything else. The one case that does derive — a taker
    ///   naming themselves the integrator — pays the fee to the taker, i.e.
    ///   is a zero-fee swap with extra steps.
    #[account(unsafe(dup))]
    pub platform_fee_ata: Option<UncheckedAccount>,
    /// Creates `platform_fee_ata` when the integrator has none yet. Not
    /// optional even though the fee group is: it is one constant address
    /// the direct paths already have on hand, and folding it into the
    /// optional group would trade that for a second `None` slot to reason
    /// about on every non-fee swap.
    pub associated_token_program: Program<AssociatedToken>,
    /// Funds the `platform_fee_ata` rent-exempt balance on first use. See
    /// `associated_token_program` on why this isn't optional either.
    pub system_program: Program<System>,
}

/// One entry on the ephemeral matching heap. Built per-`(vault,
/// level)` pair during the active-DLL walk; sorted by
/// `(price_key, nonce, sector_idx, level_idx)` so the canonical
/// price-time priority falls out of a single `sort_by_key`. `nonce` is
/// `stamp & !FLUSH_BIT` from the vault's reference price — i.e. the
/// `market.nonce` snapshot at the most recent quote write, which is
/// the spec's price-time tiebreaker.
#[derive(Copy, Clone)]
struct HeapEntry {
    /// Sort key: `price.as_u32()` for asks, `price.bid_key()` for bids.
    price_key: u32,
    /// Original `Price` for fill math.
    price: crate::Price,
    /// `stamp & !FLUSH_BIT` — older nonce wins on equal-price ties.
    nonce: u64,
    /// Sector index of the source vault.
    sector_idx: u32,
    /// Level index within the source vault.
    level_idx: u32,
    /// Which counter this entry consumes: `false` is the level's own
    /// `size` on the taker's consumed side, `true` is the **flipped**
    /// side of the opposite array's level — its `flip_size`, priced at
    /// its `flip_price`. A Buy reads asks' `size` and bids' `flip_size`;
    /// a Sell the mirror. Also the last sort component, so a level whose
    /// two counters land at one price orders deterministically.
    flipped: bool,
    /// The consumed counter at heap-build time, used directly as the
    /// per-leg level cap (`cap_by_level`) in the fill loop. Each
    /// `(vault, level, counter)` entry is pushed once and visited once,
    /// so the snapshot needs no re-read: a fill credits only the
    /// level's *other* counter, which sits on the side this taker does
    /// not consume. Only the vault inventory (`base_atoms`/`quote_atoms`)
    /// is re-read per leg to reflect prior-leg decrements.
    size: u64,
}

/// One filled leg as the walk records it: the per-leg part of its
/// `FillEvent`, which [`Swap::fill_event`] widens into the event at emit
/// time. The per-swap constants (market, taker, side) and the vault-scoped
/// ones (leader, quote authority, `seq`) are left out, since a swap
/// rewrites none of them, so a record is 80 bytes against the event's 256
/// — the difference is heap a deep take no longer spends.
pub struct FilledLeg {
    sector_idx: u32,
    level_idx: u32,
    fill_price: crate::Price,
    flip_price: crate::Price,
    fill_base: u64,
    fill_quote: u64,
    /// The consumed counter after the debit, in that side's atoms.
    remaining_after: u64,
    base_atoms_after: u64,
    quote_atoms_after: u64,
    nonce_after: u64,
    taker_fee_atoms: u64,
    /// `true` when the leg consumed the flipped counter.
    flipped: bool,
}

impl BookWalk {
    /// The matching walk `swap` and `swap_exact_in` share: build the book
    /// from the active DLL, sort it into price-time priority and fill the
    /// taker leg by leg, mutating vault inventory, level counters, the
    /// nonce and the protocol-fee accumulators as it goes. It moves no
    /// tokens and decides nothing about a short fill — each caller settles
    /// or reverts on its own terms: `swap` through [`WalkUndo::restore`],
    /// `swap_exact_in` by erroring, which reverts the transaction.
    pub(crate) fn walk(
        market: &mut Market,
        side: SwapSide,
        amount_in: u64,
        limit_price: Price,
        now_unix: WallTime,
        now_slot: SlotTime,
    ) -> Result<Self> {
        let taker_fee_ppm = market.taker_fee_ppm.get() as u64;
        let head = market.head.get();

        // Walk the active DLL from `market.head` via `Vault.next`.
        // Per the spec § Order matching → Book construction: for
        // each active vault, range-check `reference_price.price`,
        // flush from `LiquidityProfile` if `FLUSH_BIT` is armed, then
        // push the chosen side's live levels onto an ephemeral heap.
        // Tombstoned vaults sit on a separate DLL and are skipped by
        // construction.
        //
        // Pre-sized to its bound — two entries (own and flipped) per level
        // per active vault — in one allocation: the runtime's bump
        // allocator never reclaims, so growing by doubling would leak
        // every outgrown buffer into the 32 KiB heap the per-leg fill
        // bookkeeping below also draws on. Sized by `active_count`, never
        // the slab length: tombstoned and free sectors sit in the slab
        // too and are not walked, so a slab-sized reservation would let
        // dead sectors exhaust the heap. Clamped to the slab so a corrupt
        // count can only under-reserve, which a `push` regrows past.
        let active_vaults = (market.active_count.get() as usize).min(market.len());
        let mut heap: alloc::vec::Vec<HeapEntry> =
            alloc::vec::Vec::with_capacity(2 * N_LEVELS * active_vaults);
        let mut cur = head;
        // Bound the walk by `market.len()` so a corrupt `next` ptr
        // that creates a cycle can't burn CU indefinitely. Each live
        // sector should appear at most once on the active DLL.
        let mut steps_remaining = market.len();
        // Track which vaults' `FLUSH_BIT` got cleared so the soft-
        // revert path can re-arm them. The materialized
        // `remaining[*]` arrays stay in place — they're derived from
        // the (now-restored) inventory, so the next flush against
        // current state will overwrite anyway.
        let mut flushed_sectors: alloc::vec::Vec<u32> = alloc::vec::Vec::new();
        while cur != crate::state::NULL_SECTOR {
            require!(steps_remaining > 0, DropsetError::CorruptVaultList);
            steps_remaining -= 1;
            // Sanity: bounds-check before borrowing the sector. A
            // corrupt `next` would have already broken the DLL ops
            // that produced it, but the matching engine reads the
            // pointer adversarially.
            require!(
                (cur as usize) < market.len(),
                DropsetError::CorruptVaultList
            );
            let next_sector = {
                // `cur` was just range-checked above (CorruptVaultList),
                // so the accessor's own bounds check never fires here —
                // it is the same named borrow the slab index performed.
                let v = market.read_vault(cur)?;
                v.next.get()
            };
            // Read vault meta + decide whether to flush. A vault on
            // the active DLL must have a non-default leader by
            // construction (free-list sectors live elsewhere). An
            // invalid / sentinel reference price skips the vault
            // (rather than aborting) — spec § Order matching → Book
            // construction.
            let (vault_active, stamp) = {
                let v = market.read_vault(cur)?;
                // Spec § Vault → Frozen and tombstoned vaults: frozen
                // vaults stay on the active DLL but are skipped
                // entirely from the matching set here, so the admin's
                // freeze is enforced from the first instruction after
                // it lands; no per-level expiry is involved.
                let frozen = v.frozen.get();
                (
                    v.has_valid_reference_price() && !frozen,
                    v.reference_price.stamp.get(),
                )
            };
            if !vault_active {
                cur = next_sector;
                continue;
            }
            if stamp & FLUSH_BIT != 0 {
                // Materialize `remaining` from the stored profile +
                // current inventory and clear FLUSH_BIT. The transform and
                // its per-side `Σ size_bps ≤ BPS` gate live behind
                // `Vault::materialize_remaining` (all inputs are
                // vault-local), so this handler no longer open-codes the
                // slab-touching flush loop.
                market.mutate_vault(cur)?.materialize_remaining();
                flushed_sectors.push(cur);
            }
            // Collect this vault's live entries on the taker's side: each
            // consumed-side level's own `size` at its `price`, plus each
            // opposite-side level's flipped `flip_size` at its
            // `flip_price` — a filled ask rests its proceeds as a bid, a
            // filled bid as an ask.
            let nonce = stamp & !FLUSH_BIT;
            {
                let v = market.read_vault(cur)?;
                for i in 0..N_LEVELS {
                    let (own, opposite) = if side.consumes_asks() {
                        (v.remaining.asks[i], v.remaining.bids[i])
                    } else {
                        (v.remaining.bids[i], v.remaining.asks[i])
                    };
                    for (flipped, lvl) in [(false, own), (true, opposite)] {
                        let (price, size) = if flipped {
                            (lvl.flip_price, lvl.flip_size.get())
                        } else {
                            (lvl.price, lvl.size.get())
                        };
                        // Live only inside BOTH deadlines — the min of the
                        // two leader-supplied bounds. Zero in either domain
                        // is dead, which materialization already encoded as
                        // a zero deadline, so each domain is one compare.
                        // `is_live_at` is domain-typed, so the two
                        // conjuncts cannot be crossed over (see
                        // `crate::clock`). A level has one deadline pair,
                        // so it governs both counters. The gate is
                        // `matching_math::level_is_live`, shared with the
                        // off-chain simulator, which collects the same two
                        // counters, so displayed depth equals filled depth.
                        if !level_is_live(
                            price,
                            size,
                            lvl.wall_deadline(),
                            lvl.slot_deadline(),
                            now_unix,
                            now_slot,
                        ) {
                            continue;
                        }
                        heap.push(HeapEntry {
                            price_key: side.price_sort_key(price),
                            price,
                            nonce,
                            sector_idx: cur,
                            level_idx: i as u32,
                            flipped,
                            size,
                        });
                    }
                }
            }
            cur = next_sector;
        }
        // Sort by (price_key, nonce, sector_idx, level_idx, flipped) —
        // best price first; on ties, older quote (lower nonce) wins; on
        // further ties, lower sector_idx wins; finally lower
        // level_idx, and the level's own counter before its flipped one.
        // This is the spec's price-time priority over a single
        // materialized snapshot of the book.
        heap.sort_by_key(|e| (e.price_key, e.nonce, e.sector_idx, e.level_idx, e.flipped));

        // The caller supplies one side's "input" amount. The other
        // side's effective amount comes from filling against levels.
        // Convention:
        //   Buy:  `amount_in` is quote atoms (the taker's spend budget)
        //   Sell: `amount_in` is base atoms (the taker's sell amount)
        let mut taker_unfilled_in: u128 = amount_in as u128;
        let mut total_out: u128 = 0;
        let mut total_fee: u128 = 0;
        let mut filled_legs: u32 = 0;
        // Pre-sized, like `heap`, so the bump allocator never leaks an
        // outgrown buffer: no take fills more than `MAX_LEGS_PER_SWAP` legs
        // nor more than the book has entries, and each filled leg pushes
        // one record here and one snapshot below, so the smaller bound is
        // never exceeded. The records are compact (`FilledLeg`, not the 256-byte
        // `FillEvent`): `lib.rs` builds each event from one at emit time.
        let leg_bound = heap.len().min(MAX_LEGS_PER_SWAP as usize);
        let mut filled: alloc::vec::Vec<FilledLeg> = alloc::vec::Vec::with_capacity(leg_bound);
        let mut snapshots: alloc::vec::Vec<LegSnapshot> = alloc::vec::Vec::with_capacity(leg_bound);
        let nonce_at_start = market.nonce.get();
        // Pre-swap protocol-fee accumulators. The per-leg increments below
        // are — with the nonce — the only header writes the matching walk
        // makes, so restoring both counters to these values in
        // [`WalkUndo::restore`] is the whole accrual unwind: a
        // soft-reverted or nonce-overflowed swap can't leave phantom
        // accrued fees behind.
        let accrued_base_at_start = market.accrued_base_fee_atoms.get();
        let accrued_quote_at_start = market.accrued_quote_fee_atoms.get();
        // Set if a per-leg `market.nonce` bump would overflow `u64`.
        // Practically unreachable (the spec sizes `nonce` to never wrap
        // over a market's lifetime), but we reject it as a hard error —
        // and this is now the *only* nonce-bumping path that does. Both
        // quote writes go through the shared ASM-mirrored kernel
        // (`state/market/quote_write.rs`), which deliberately
        // `wrapping_add`s instead, since its assembly twin can't cheaply
        // raise a custom overflow error. The walk stops and reports it in
        // `BookWalk::nonce_overflow`; each caller then errors, `swap` after
        // restoring the pre-swap state, so a wrap leaves no partial fill
        // behind.
        let mut nonce_overflow = false;

        for &HeapEntry {
            sector_idx,
            level_idx,
            flipped,
            price,
            size: level_size,
            ..
        } in heap.iter()
        {
            // Limit-price filter — also the review's "early-exit when
            // the best level can't fill" gate (WARNING 1a). The heap
            // is sorted best-price-first, so the first level that
            // crosses the taker's limit means every remaining level
            // crosses too: `break` bails before any snapshot or fill
            // work, and the caller's zero-fill path (`swap`'s soft revert,
            // which re-arms FLUSH_BIT, or `swap_exact_in`'s error) takes
            // over. (The INF-limit /
            // MAX-`min_out` soft-revert that crosses zero levels and
            // walks the whole book is deliberately not metered: the
            // walk is bounded by `market.len()`, the revert restores
            // inventory and level sizes and re-arms FLUSH_BIT so no
            // book state advances, and the caller pays its full CU +
            // base/priority fees, so the spam is self-funded. A
            // protocol fee or per-slot cooldown would tax honest
            // price-moved no-fill
            // takers identically and still not address the only
            // residual — Market write-lock contention, which is
            // architectural, not a per-swap concern. Accepted risk.)
            if side.crosses_limit(price, limit_price) {
                break;
            }
            if taker_unfilled_in == 0 {
                break;
            }
            // The leg cap ends the walk as `Exhausted` does: the remainder
            // stays unspent and the caller decides — `swap`'s `min_out`
            // check gives a bounded partial fill or a clean soft-revert,
            // `swap_exact_in` errors — never a heap abort. Counts filled
            // legs, so a skipped level spends none.
            // Mirrored in the simulator (`dropset_interface::matching`).
            if filled_legs >= MAX_LEGS_PER_SWAP {
                break;
            }

            // Snapshot the matched vault's current inventory — each
            // leg debits/credits it, so we read fresh.
            let (base_atoms, quote_atoms) = {
                let v = market.read_vault(sector_idx)?;
                (v.base_atoms.get(), v.quote_atoms.get())
            };

            // Size the leg (mirror-symmetric across sides; see
            // `compute_fill`). A zero fill skips the leg entirely;
            // `Exhausted` means the taker's remainder can't buy an
            // output atom here or at any worse level below, so the walk
            // stops and the remainder stays with the taker. That arm
            // absorbs nothing on purpose — the taker traded at no price
            // here, so this level's price is not one they accepted; only
            // `Fill` carries a `residue_in`. See [`LegFill::Exhausted`].
            let (fill_base, fill_quote, residue_in) = match side.compute_fill(
                price,
                taker_unfilled_in,
                level_size,
                base_atoms,
                quote_atoms,
            )? {
                LegFill::Fill {
                    base,
                    quote,
                    residue_in,
                } => (base, quote, residue_in),
                LegFill::Skip => continue,
                LegFill::Exhausted => break,
            };

            // Apply taker fee on the *output* leg (base on a Buy, quote
            // on a Sell). Where it lands is the inventory write below.
            let fee = taker_fee_atoms(
                side.output_atoms(fill_base, fill_quote),
                taker_fee_ppm as u128,
            );
            let fee_u64 = fee.min(u64::MAX as u128) as u64;

            // Snapshot the pre-leg state so `swap`'s soft revert
            // ([`WalkUndo::restore`]) can roll back every mutation
            // cleanly. One level
            // is touched per leg — the consumed-side array's for an own
            // entry, the opposite array's for a flipped one — and both of
            // its counters move, so both are recorded.
            let is_ask_side = side.consumes_asks();
            let on_asks = is_ask_side != flipped;
            {
                let v = market.read_vault(sector_idx)?;
                let lvl = if on_asks {
                    v.remaining.asks[level_idx as usize]
                } else {
                    v.remaining.bids[level_idx as usize]
                };
                snapshots.push(LegSnapshot {
                    sector_idx,
                    level_idx,
                    on_asks,
                    base_before: v.base_atoms.get(),
                    quote_before: v.quote_atoms.get(),
                    size_before: lvl.size.get(),
                    flip_size_before: lvl.flip_size.get(),
                });
            }

            // Update vault inventory and the consumed level's remaining
            // size, written once in input/output terms. The output
            // inventory debit is the **gross** `output_atoms`, so the
            // vault trades at exactly the price it quoted; the input
            // inventory is credited the full input leg. The fee slice
            // stays physically in the treasury but is booked to the
            // market's protocol-fee accumulator just below rather than
            // left inside the vault — where it would lift depositor NAV
            // and, through `L = isqrt(base · quote)`, read as leader edge
            // the next `Realize` pays a performance fee on. That makes
            // the treasury-vs-vault invariant `treasury.amount >= Σ
            // vault.<leg>_atoms + accrued_<leg>_fee_atoms` per leg: the
            // treasury sends the taker `output - fee` while the vault
            // gives up `output`, and the gap is the unattributed
            // residual (exact-in residue, unsolicited transfers) that
            // `sweep_residual` collects. The consumed counter shrinks by
            // the gross output fill, since the fee slice was still
            // liquidity the taker consumed.
            //
            // **The flip.** The same level's *other* counter is credited
            // with exactly the input atoms inventory was credited, so the
            // proceeds rest on the opposite side at once, on every
            // partial fill: an ask fill of `dx` base for `dq` quote does
            // `size -= dx, flip_size += dq`, and a fill of that flipped
            // bid for `dq'` quote does `flip_size -= dq'`,
            // `size += dq' / flip_price`. Equal atoms move on both
            // ledgers, so the level's allowance never outgrows the
            // inventory backing it. The forward credit is gated on
            // `flip_price` being matchable — the flush writes
            // `Price::ZERO` there at a zero spread, so a non-flipping
            // level keeps `flip_size == 0` and its bytes are unchanged.
            // The reverse credit needs no gate: a flipped entry exists
            // only where that forward credit ran. Neither credit can be
            // consumed later in this swap — it lands on the side the
            // taker is not consuming.
            let output_atoms = side.output_atoms(fill_base, fill_quote);
            let input_atoms = side.input_atoms(fill_base, fill_quote);
            let (new_base, new_quote, level_flip_price, remaining_after) = {
                let v = market.mutate_vault(sector_idx)?;
                // On a Buy the output leg is base and the input leg is
                // quote; on a Sell the legs swap. `is_ask_side` (Buy)
                // selects which.
                let (b, q) = if is_ask_side {
                    (
                        v.base_atoms.get().saturating_sub(output_atoms),
                        v.quote_atoms.get().saturating_add(input_atoms),
                    )
                } else {
                    (
                        v.base_atoms.get().saturating_add(input_atoms),
                        v.quote_atoms.get().saturating_sub(output_atoms),
                    )
                };
                v.base_atoms = b.into();
                v.quote_atoms = q.into();
                let level = if on_asks {
                    &mut v.remaining.asks[level_idx as usize]
                } else {
                    &mut v.remaining.bids[level_idx as usize]
                };
                // The consumed counter after the debit is the event's
                // `remaining_after`, in that side's atoms.
                let remaining_after = if flipped {
                    let left = level.flip_size.get().saturating_sub(output_atoms);
                    level.flip_size = left.into();
                    level.size = level.size.get().saturating_add(input_atoms).into();
                    left
                } else {
                    let left = level.size.get().saturating_sub(output_atoms);
                    level.size = left.into();
                    if level.flip_price.is_matchable() {
                        level.flip_size = level.flip_size.get().saturating_add(input_atoms).into();
                    }
                    left
                };
                // Copied raw: on a level that fills, the flush leaves the
                // flip price either matchable or exactly `Price::ZERO`
                // (`flip_level_price` falls back to it for a zero spread
                // and for any result the encoding cannot hold).
                (b, q, level.flip_price, remaining_after)
            };

            // Book the fee slice as protocol revenue on the output leg —
            // a header borrow, so it runs after the tail mutation above
            // completes, like the nonce bump below. `saturating_add` is
            // unreachable-by-construction: the counter is bounded by the
            // treasury balance, itself a `u64` token amount.
            if is_ask_side {
                let accrued = market.accrued_base_fee_atoms.get();
                market.accrued_base_fee_atoms = accrued.saturating_add(fee_u64).into();
            } else {
                let accrued = market.accrued_quote_fee_atoms.get();
                market.accrued_quote_fee_atoms = accrued.saturating_add(fee_u64).into();
            }

            // Bump market.nonce per leg (header borrow after the tail
            // mutation completes). Reject an overflowing bump the same
            // way the quote paths do; the current leg's inventory
            // mutation is already snapshotted above, so breaking here
            // lets the caller roll it (and every prior leg) back before
            // it returns the error — `swap` through
            // [`WalkUndo::restore`], `swap_exact_in` by the transaction
            // revert its error causes.
            let nonce = market.nonce.get();
            let Some(new_nonce) = nonce.checked_add(1) else {
                nonce_overflow = true;
                break;
            };
            market.nonce = new_nonce.into();

            // Decrement the taker's remaining input by the input leg
            // and accumulate the output leg they receive. The exact-in
            // `residue_in` comes off the same budget but is credited to
            // no vault — it is non-zero only on a taker-bound leg, so
            // this zeroes the remainder and the walk stops at the
            // `taker_unfilled_in == 0` check above.
            taker_unfilled_in = taker_unfilled_in
                .saturating_sub(input_atoms as u128)
                .saturating_sub(residue_in as u128);
            total_out += output_atoms as u128;
            total_fee = total_fee.saturating_add(fee);
            filled_legs = filled_legs.saturating_add(1);

            // Record the leg for its one event per matched (vault, level).
            filled.push(FilledLeg {
                sector_idx,
                level_idx,
                fill_price: price,
                flip_price: level_flip_price,
                fill_base,
                fill_quote,
                remaining_after,
                base_atoms_after: new_base,
                quote_atoms_after: new_quote,
                nonce_after: new_nonce,
                taker_fee_atoms: fee_u64,
                flipped,
            });
        }

        Ok(Self {
            filled,
            taker_unfilled_in,
            total_out,
            total_fee,
            nonce_overflow,
            undo: WalkUndo {
                snapshots,
                flushed_sectors,
                nonce_at_start,
                accrued_base_at_start,
                accrued_quote_at_start,
            },
        })
    }
}

impl Swap {
    /// Returns the filled legs for `lib.rs` to dispatch via `emit_cpi!`,
    /// each widened by [`Swap::fill_event`]. The matching engine can't
    /// call `emit_cpi!` directly — the macro requires `ctx` in scope,
    /// which the `&mut self` handler can't see. Accumulating and emitting
    /// at the lib.rs layer preserves the spec's per-leg-fill rule
    /// (§ Events and emission → Granularity).
    pub fn swap(
        &mut self,
        side_u8: u8,
        amount_in: u64,
        limit_price_bits: u32,
        min_out: u64,
        platform_fee_bps: u16,
    ) -> Result<(alloc::vec::Vec<FilledLeg>, Option<PlatformFeeEvent>)> {
        let (side, limit_price) = take_args(side_u8, amount_in, limit_price_bits)?;

        // Gate the caller-declared platform fee before any matching work.
        // Both checks are hard errors rather than a clamp-and-continue: a
        // caller asking for a fee the market won't allow, or naming a fee
        // without a destination to pay it to, has mis-built the
        // instruction. Silently filling at a different fee than declared
        // would hand the integrator a quote they never agreed to and give
        // the taker no signal at all.
        require!(
            platform_fee_bps <= self.market.max_platform_fee_bps.get(),
            DropsetError::PlatformFeeTooHigh
        );
        // A zero rate is the no-integrator path and needs no accounts. A
        // non-zero one needs both, or the fee has nowhere to go — and
        // proceeding would silently pocket it for the taker, i.e. quote a
        // fee and not pay it.
        let fee_accounts_present =
            self.platform_fee_authority.is_some() && self.platform_fee_ata.is_some();
        require!(
            platform_fee_bps == 0 || fee_accounts_present,
            DropsetError::MissingPlatformFeeAccounts
        );

        // Snapshot the market constants settlement needs, then run the
        // matching walk `swap_exact_in` shares (see [`BookWalk::walk`]).
        let market_addr = *self.market.address();
        let (mint_seeds, bump_arr) = self.market.signer_seed_parts();
        let (now_unix, now_slot) = clock_now(self.clock.unix_timestamp, self.clock.slot);
        let BookWalk {
            filled,
            taker_unfilled_in,
            total_out,
            total_fee,
            nonce_overflow,
            undo,
        } = BookWalk::walk(
            &mut self.market,
            side,
            amount_in,
            limit_price,
            now_unix,
            now_slot,
        )?;
        let filled_legs = filled.len();

        // Build the market PDA signer seeds (for the return-leg CPI).
        let signer_seeds_inner: [&[u8]; 3] =
            [mint_seeds[0].as_ref(), mint_seeds[1].as_ref(), &bump_arr];
        let signer_seeds: [&[&[u8]]; 1] = [&signer_seeds_inner];

        // Compose the two fees in program order — fill → taker fee →
        // platform fee — mirroring
        // `dropset_math_core::matching_math::platform_fee_atoms`, whose doc
        // spells out why the integrator's cut is charged on the
        // already-net-of-taker-fee leg rather than the gross one. Both
        // round down, so the taker keeps every dust atom neither fee
        // claims.
        let net_after_taker_fee = total_out.saturating_sub(total_fee).min(u64::MAX as u128) as u64;
        let platform_fee =
            platform_fee_atoms(net_after_taker_fee, platform_fee_bps).min(u64::MAX as u128) as u64;

        // Soft-revert check: if the net output the taker would receive
        // is below the caller-specified `min_out`, roll back every
        // mutation and return `Ok(Vec::new())`. The instruction
        // doesn't error — the surrounding transaction survives, which
        // is the contract SDK callers rely on when bundling a swap
        // with other instructions. `min_out == 0` opts out (the
        // legacy fail-on-zero-fill behavior is recovered by passing
        // any non-zero `min_out`).
        //
        // The floor is checked against the output net of **both** fees —
        // what actually lands in the taker's ATA. Checking it against the
        // taker-fee-net figure would leave the taker's slippage protection
        // loose by exactly the platform fee: a route could declare the
        // market's maximum fee and still clear a `min_out` the taker sized
        // against a quote that never contemplated it.
        let achievable_net_out = net_after_taker_fee.saturating_sub(platform_fee);
        if nonce_overflow || filled_legs == 0 || achievable_net_out < min_out {
            // Restore every per-leg snapshot, re-arm each flushed
            // vault's `FLUSH_BIT` and unwind the nonce and fee accrual —
            // see [`WalkUndo::restore`].
            undo.restore(&mut self.market)?;
            // A nonce overflow is a hard error, not a soft revert: the
            // state is fully restored above, but the swap could not be
            // applied, so surface it like the quote paths do rather
            // than silently returning an empty fill.
            if nonce_overflow {
                return Err(DropsetError::MathOverflow.into());
            }
            return Ok((alloc::vec::Vec::new(), None));
        }

        // Net taker transfer: pay the input leg in, receive the output
        // leg out. Both legs are aggregated across all matched levels
        // — one SPL transfer per side. The atom counts are side-agnostic
        // here (input = budget consumed, output = `total_out`); only the
        // CPI account selection below is keyed on `side`.
        //
        // "Budget consumed" is exact-in: it is the sum of the priced
        // input legs **plus** the residue the walk absorbed, because
        // `compute_fill`'s `residue_in` was decremented from
        // `taker_unfilled_in` alongside them. So a taker whose own
        // budget was the binding cap pays in exactly the `amount_in`
        // they typed, while one stopped by thin depth or their limit
        // price still pays only for what filled — the leftover budget
        // is theirs and is never transferred.
        //
        // The residue is credited to no vault and to neither accrued-fee
        // counter, so it lands in the treasury as unattributed residual.
        // That relaxes the per-leg custody invariant from equality to
        // `treasury.amount >= Σ vault.<leg>_atoms +
        // accrued_<leg>_fee_atoms` — which it always had to be anyway,
        // since anyone may transfer into the treasury ATA unsolicited.
        // `sweep_residual` computes exactly that difference and is what
        // collects it; exact-in makes that bucket accrue routinely
        // rather than only on a stray external send.
        let taker_in_atoms = (amount_in as u128 - taker_unfilled_in) as u64;

        // Input leg: taker → treasury, through the same `transfer_in_leg`
        // the deposit paths use, so the treasury must receive exactly
        // `taker_in_atoms` — the priced input the matching loop credited
        // to vault inventory plus the exact-in residue it left as
        // unattributed residual. A transfer-fee mint would otherwise leave
        // the treasury short of the vault credits. The check reads the
        // treasury's live balance, so it costs no reload.
        //
        // The two settlement legs (this and the output leg below) are
        // kept as explicit `match side` arms: each selects a distinct set
        // of token accounts (quote vs base ATA, mint, treasury, program),
        // so the duplication is account wiring, not matching logic. The
        // Buy and Sell arms here MUST stay mirror images — Buy pays quote
        // in / base out, Sell pays base in / quote out.
        match side {
            SwapSide::Buy => transfer_in_leg(
                self.quote_token_program.address(),
                self.taker_quote_ata.cpi_handle_mut(),
                self.quote_mint.cpi_handle(),
                &mut self.market_quote_treasury,
                self.taker.cpi_handle(),
                taker_in_atoms,
                self.quote_mint.decimals(),
            )?,
            SwapSide::Sell => transfer_in_leg(
                self.base_token_program.address(),
                self.taker_base_ata.cpi_handle_mut(),
                self.base_mint.cpi_handle(),
                &mut self.market_base_treasury,
                self.taker.cpi_handle(),
                taker_in_atoms,
                self.base_mint.decimals(),
            )?,
        }
        // Output leg: treasury → taker, then treasury → integrator, both
        // signed by the market PDA and both drawn from the same output-leg
        // treasury. Their sum is `net_after_taker_fee`.
        //
        // That is **not** the whole amount the matching loop debited from
        // vault inventory — the loop debits the *gross* output and books the
        // taker fee into `accrued_<leg>_fee_atoms`, so the debit exceeds this
        // payout by exactly the accrued fee. Which is the point: the custody
        // invariant is `treasury >= Σ vault + accrued_<leg>_fee_atoms`, and
        // paying out `gross − accrued` is what keeps the output leg from
        // adding slack of its own. Do not "correct"
        // this to `total_out` — that would pay the accrued protocol revenue
        // straight back out, over-drawing a treasury shared by every vault on
        // the market.
        //
        // What the split adds is nothing: the two destinations sum to the
        // same figure a single taker transfer paid before, so the platform
        // fee moves no vault state and accrues none of its own — which is why
        // it needs no `LegSnapshot` entry and no rollback in the soft-revert
        // block above.
        //
        // Ordering matters only in one direction: the fee is skimmed from
        // what remains *after* the taker's transfer, so the taker's leg
        // goes first and can never be short-changed by a fee larger than
        // the market's ceiling permits.
        //
        // Both arms MUST stay mirror images, on the same reasoning as the
        // input leg above — Buy pays base out, Sell pays quote out.
        // `Some` exactly when a fee is charged: the up-front gate rejected a
        // non-zero rate without the accounts, so this is `None` only on the
        // no-integrator path. Carried as an `Option` rather than defaulted to
        // a zero address so the event below can only be built where a real
        // beneficiary exists — a defaulted address would put a zero
        // beneficiary on the integrator's only on-chain receipt if this
        // gating ever drifted.
        let fee_authority_addr = self.platform_fee_authority.as_ref().map(|a| *a.address());
        let charge_platform_fee = platform_fee > 0 && fee_accounts_present;

        // Defense-in-depth, in the same spirit as `compute_fill`'s overflow
        // guards: unreachable today, kept so a weakened bound is a hard abort
        // rather than a silent over-draw. `platform_fee <= net_after_taker_fee`
        // holds because every write path range-checks `max_platform_fee_bps <= BPS`
        // (`set_max_platform_fee`, `set_registry_defaults`, and the registry
        // default `create_market` copies). Were a header ever to carry a
        // ceiling above `BPS`, the fee would exceed what the matching loop
        // debited and the transfer would reach past this swap's own output
        // into the *shared* treasury — other vaults' inventory. Assert the
        // bound where it is consumed, not only where it is written.
        require!(
            platform_fee <= net_after_taker_fee,
            DropsetError::MathOverflow
        );
        if achievable_net_out > 0 || charge_platform_fee {
            match side {
                SwapSide::Buy => {
                    let decimals = self.base_mint.decimals();
                    if achievable_net_out > 0 {
                        let cpi = CpiContext::new_with_signer(
                            self.base_token_program.address(),
                            TransferChecked {
                                from: self.market_base_treasury.cpi_handle_mut(),
                                mint: self.base_mint.cpi_handle(),
                                to: self.taker_base_ata.cpi_handle_mut(),
                                authority: self.market.cpi_handle(),
                            },
                            &signer_seeds,
                        );
                        transfer_checked(cpi, achievable_net_out, decimals)?;
                    }
                    if charge_platform_fee {
                        self.pay_platform_fee_base(&signer_seeds, platform_fee, decimals)?;
                    }
                }
                SwapSide::Sell => {
                    let decimals = self.quote_mint.decimals();
                    if achievable_net_out > 0 {
                        let cpi = CpiContext::new_with_signer(
                            self.quote_token_program.address(),
                            TransferChecked {
                                from: self.market_quote_treasury.cpi_handle_mut(),
                                mint: self.quote_mint.cpi_handle(),
                                to: self.taker_quote_ata.cpi_handle_mut(),
                                authority: self.market.cpi_handle(),
                            },
                            &signer_seeds,
                        );
                        transfer_checked(cpi, achievable_net_out, decimals)?;
                    }
                    if charge_platform_fee {
                        self.pay_platform_fee_quote(&signer_seeds, platform_fee, decimals)?;
                    }
                }
            }
        }

        // One event per fee-bearing swap, and none at all when the rate is
        // zero or rounds the fee to zero atoms — see `PlatformFeeEvent`.
        // Built from the beneficiary `Option` itself, so an event can only
        // exist where a real one was named.
        let platform_fee_event =
            fee_authority_addr
                .filter(|_| charge_platform_fee)
                .map(|fee_authority| PlatformFeeEvent {
                    market: market_addr,
                    taker: *self.taker.address(),
                    fee_authority,
                    mint: match side {
                        SwapSide::Buy => *self.base_mint.address(),
                        SwapSide::Sell => *self.quote_mint.address(),
                    },
                    atoms: platform_fee,
                    platform_fee_bps,
                });
        Ok((filled, platform_fee_event))
    }

    /// Widen one [`FilledLeg`] into its `FillEvent`, for `lib.rs` to emit.
    /// The market and taker come from the accounts, `side` from the caller,
    /// and the vault-scoped fields (`leader`, `quote_authority`, `seq`)
    /// from the leg's sector: a
    /// swap rewrites none of them, so reading them now gives what the walk
    /// would have read when the leg filled.
    pub fn fill_event(&self, leg: &FilledLeg, side: u8) -> Result<FillEvent> {
        fill_event(&self.market, self.taker.address(), leg, side)
    }

    /// Pay the platform fee out of the **base** treasury (the output leg on
    /// a Buy). The quote-leg twin is [`Swap::pay_platform_fee_quote`].
    ///
    /// Split out per-leg rather than parameterized over the accounts: each
    /// leg names a distinct fixed set of fields, and Anchor's account
    /// handles borrow `self` field-wise, so a single generic helper would
    /// have to take six already-borrowed handles as arguments — more
    /// wiring, not less. The pair MUST stay mirror images.
    ///
    /// Both steps defer their validation to the CPI they invoke, which is
    /// the whole reason the fee ATA is an `UncheckedAccount`:
    ///
    /// * `create_idempotent` derives the canonical ATA for
    ///   `(fee_authority, mint, token_program)` and rejects any account
    ///   that isn't it — so this call is what pins the destination address,
    ///   and it also creates the account when the integrator has none yet.
    ///   The taker funds that rent (~0.002 SOL, once per integrator/mint
    ///   pair), the same tradeoff `deposit`'s first-time depositor makes.
    ///   Called unconditionally rather than behind a "does it exist?"
    ///   pre-check: the check that would let us skip the CPI is itself an
    ///   on-chain ATA derivation, so it buys nothing and would leave the
    ///   address unvalidated on the already-exists path.
    /// * `transfer_checked` out of the base treasury rejects a fee account
    ///   whose mint isn't the base mint, on the token program's own terms.
    ///   That is the check that makes an explicit output-mint constraint
    ///   unnecessary here.
    #[inline(always)]
    fn pay_platform_fee_base(
        &mut self,
        signer_seeds: &[&[&[u8]]; 1],
        atoms: u64,
        decimals: u8,
    ) -> Result<()> {
        // Both are `Some` — `fee_accounts_present` gated the call site.
        let (Some(fee_authority), Some(fee_ata)) = (
            self.platform_fee_authority.as_ref(),
            self.platform_fee_ata.as_mut(),
        ) else {
            return Err(DropsetError::MissingPlatformFeeAccounts.into());
        };
        create_idempotent(CpiContext::new(
            self.associated_token_program.address(),
            CreateIdempotent {
                payer: self.taker.cpi_handle_mut(),
                associated_token: fee_ata.cpi_handle_mut(),
                authority: fee_authority.cpi_handle(),
                mint: self.base_mint.cpi_handle(),
                system_program: self.system_program.cpi_handle(),
                token_program: self.base_token_program.cpi_handle(),
            },
        ))?;
        let cpi = CpiContext::new_with_signer(
            self.base_token_program.address(),
            TransferChecked {
                from: self.market_base_treasury.cpi_handle_mut(),
                mint: self.base_mint.cpi_handle(),
                to: fee_ata.cpi_handle_mut(),
                authority: self.market.cpi_handle(),
            },
            signer_seeds,
        );
        transfer_checked(cpi, atoms, decimals)?;
        Ok(())
    }

    /// Pay the platform fee out of the **quote** treasury (the output leg
    /// on a Sell). Mirror of [`Swap::pay_platform_fee_base`] — see that
    /// method for why the fee ATA carries no static constraints and what
    /// each CPI validates.
    #[inline(always)]
    fn pay_platform_fee_quote(
        &mut self,
        signer_seeds: &[&[&[u8]]; 1],
        atoms: u64,
        decimals: u8,
    ) -> Result<()> {
        let (Some(fee_authority), Some(fee_ata)) = (
            self.platform_fee_authority.as_ref(),
            self.platform_fee_ata.as_mut(),
        ) else {
            return Err(DropsetError::MissingPlatformFeeAccounts.into());
        };
        create_idempotent(CpiContext::new(
            self.associated_token_program.address(),
            CreateIdempotent {
                payer: self.taker.cpi_handle_mut(),
                associated_token: fee_ata.cpi_handle_mut(),
                authority: fee_authority.cpi_handle(),
                mint: self.quote_mint.cpi_handle(),
                system_program: self.system_program.cpi_handle(),
                token_program: self.quote_token_program.cpi_handle(),
            },
        ))?;
        let cpi = CpiContext::new_with_signer(
            self.quote_token_program.address(),
            TransferChecked {
                from: self.market_quote_treasury.cpi_handle_mut(),
                mint: self.quote_mint.cpi_handle(),
                to: fee_ata.cpi_handle_mut(),
                authority: self.market.cpi_handle(),
            },
            signer_seeds,
        );
        transfer_checked(cpi, atoms, decimals)?;
        Ok(())
    }
}

/// Decode and gate the three take arguments `swap` and `swap_exact_in`
/// share, before any matching work.
pub(crate) fn take_args(
    side_u8: u8,
    amount_in: u64,
    limit_price_bits: u32,
) -> Result<(SwapSide, Price)> {
    let side = SwapSide::from_u8(side_u8).ok_or(DropsetError::InvalidSwapSide)?;
    let limit_price = Price::from_bits(limit_price_bits);
    require!(limit_price.is_valid(), DropsetError::InvalidPrice);
    // Sentinel semantics per side — see `price.rs` for the
    // `ZERO`/`INFINITY` definitions:
    //   * `Buy` accepts `INFINITY` (no upper bound on ask price)
    //     and any regular price; `ZERO` would reject every ask
    //     and is rejected up front as a likely caller mistake.
    //   * `Sell` accepts `ZERO` (no lower bound on bid price)
    //     and any regular price; `INFINITY` would reject every
    //     bid and is rejected symmetrically.
    require!(
        side.limit_price_ok(limit_price),
        DropsetError::InvalidLimitPrice
    );
    require!(amount_in > 0, DropsetError::InvalidAmountIn);
    Ok((side, limit_price))
}

/// The two clock-domain readings the walk's expiry gate compares against,
/// taken from the `Clock` sysvar's bare integers.
///
/// Level expiry is dual-domain: each level carries a slot deadline
/// and a wall deadline, both anchored on the quote's own datums,
/// and matches only while it is inside both (see `layout.rs`).
/// `unix_timestamp` is an `i64`: clamp below at 0 (a negative
/// sysvar value would wrap into the far future and resurrect every
/// expired level) and above at `u32::MAX`, the width
/// `Position.expires_at_unix` stores.
///
/// Both are wrapped into their clock domain right here, at the one
/// point the sysvar's bare integers enter the matcher, so the rest
/// of the walk cannot confuse them (see `crate::clock`).
#[inline(always)]
pub(crate) fn clock_now(unix_timestamp: i64, slot: u64) -> (WallTime, SlotTime) {
    let now_unix = WallTime::new(unix_timestamp.clamp(0, u32::MAX as i64) as u32);
    // Saturate rather than truncate, for the same reason the clamp
    // above exists: a bare `as u32` past 2^32 wraps to a small value
    // and resurrects every expired level. ~54 years out at today's
    // pace, but the two casts should not disagree on the point.
    let now_slot = SlotTime::new(slot.min(u32::MAX as u64) as u32);
    (now_unix, now_slot)
}

/// Widen one [`FilledLeg`] into its `FillEvent`. Shared by `swap` and
/// `swap_exact_in`, which emit identical events for the legs they fill.
pub(crate) fn fill_event(
    market: &Market,
    taker: &Address,
    leg: &FilledLeg,
    side: u8,
) -> Result<FillEvent> {
    let v = market.read_vault(leg.sector_idx)?;
    Ok(FillEvent {
        market: *market.address(),
        taker: *taker,
        leader: v.leader,
        quote_authority: v.quote_authority,
        sector_idx: leg.sector_idx.into(),
        level_idx: leg.level_idx.into(),
        vault_seq: v.seq.get().into(),
        fill_price: leg.fill_price,
        flip_price: leg.flip_price,
        fill_base: leg.fill_base.into(),
        fill_quote: leg.fill_quote.into(),
        remaining_after: leg.remaining_after.into(),
        base_atoms_after: leg.base_atoms_after.into(),
        quote_atoms_after: leg.quote_atoms_after.into(),
        nonce_after: leg.nonce_after.into(),
        taker_fee_atoms: leg.taker_fee_atoms.into(),
        side,
        leg_kind: if leg.flipped {
            LEG_KIND_FLIPPED
        } else {
            LEG_KIND_PRIMARY
        },
        _reserved: [0; 46],
    })
}

/// One leg's state, taken BEFORE the leg mutates it, so that
/// [`WalkUndo::restore`] can put back the per-vault inventory and both of
/// the touched level's counters (`size` and `flip_size` — a fill debits
/// one and credits the other) to exactly the pre-swap values, on any of
/// `swap`'s revert paths (a missed `min_out`, a zero fill, a nonce
/// overflow). Walked in reverse so overlapping snapshots of the same
/// `sector_idx` resolve to the earliest captured state.
struct LegSnapshot {
    sector_idx: u32,
    level_idx: u32,
    on_asks: bool,
    base_before: u64,
    quote_before: u64,
    size_before: u64,
    flip_size_before: u64,
}

/// Everything [`WalkUndo::restore`] needs to put the market back exactly
/// as the walk found it: `swap`'s soft-revert and nonce-overflow paths.
pub(crate) struct WalkUndo {
    snapshots: alloc::vec::Vec<LegSnapshot>,
    /// Vaults whose `FLUSH_BIT` the walk cleared, so a revert can re-arm
    /// them. The materialized `remaining[*]` arrays stay in place —
    /// they're derived from the (now-restored) inventory, so the next
    /// flush against current state will overwrite anyway.
    flushed_sectors: alloc::vec::Vec<u32>,
    nonce_at_start: u64,
    accrued_base_at_start: u64,
    accrued_quote_at_start: u64,
}

impl WalkUndo {
    /// Roll back every mutation the walk made.
    pub(crate) fn restore(&self, market: &mut Market) -> Result<()> {
        // Walk snapshots in reverse so two legs that touched the
        // same sector's inventory restore to the earliest
        // captured value.
        for snap in self.snapshots.iter().rev() {
            let v = market.mutate_vault(snap.sector_idx)?;
            v.base_atoms = snap.base_before.into();
            v.quote_atoms = snap.quote_before.into();
            let level = if snap.on_asks {
                &mut v.remaining.asks[snap.level_idx as usize]
            } else {
                &mut v.remaining.bids[snap.level_idx as usize]
            };
            level.size = snap.size_before.into();
            level.flip_size = snap.flip_size_before.into();
        }
        // Re-arm `FLUSH_BIT` on every vault we flushed during
        // the matching walk. Without this, a leader's pending
        // re-materialization would be silently consumed by a
        // failed-`min_out` taker, leaving subsequent legitimate
        // takers reading stale `remaining[*]`.
        for &sector_idx in &self.flushed_sectors {
            let v = market.mutate_vault(sector_idx)?;
            let cur = v.reference_price.stamp.get();
            v.reference_price.stamp = (cur | FLUSH_BIT).into();
        }
        market.nonce = self.nonce_at_start.into();
        // Unwind the protocol-fee accrual too. Without this a
        // failed-`min_out` taker would leave the counters claiming
        // treasury atoms that were never charged, and the residual
        // sweep would read the gap as a bug (or, worse, an admin
        // harvest would have a ceiling above the real revenue).
        market.accrued_base_fee_atoms = self.accrued_base_at_start.into();
        market.accrued_quote_fee_atoms = self.accrued_quote_at_start.into();
        Ok(())
    }
}

/// What one matching walk produced, before any token moves.
pub(crate) struct BookWalk {
    /// One record per filled leg, in fill order.
    pub(crate) filled: alloc::vec::Vec<FilledLeg>,
    /// Input atoms the walk did not spend. Zero exactly when the whole
    /// `amount_in` was consumed, priced legs and exact-in residue together.
    pub(crate) taker_unfilled_in: u128,
    /// Gross output across every leg, before the taker fee.
    pub(crate) total_out: u128,
    /// Taker fee across every leg, already booked to the accumulators.
    pub(crate) total_fee: u128,
    /// A per-leg `market.nonce` bump would have overflowed `u64`; the walk
    /// stopped there with that leg's state already mutated.
    pub(crate) nonce_overflow: bool,
    pub(crate) undo: WalkUndo,
}

#[cfg(test)]
mod tests {
    //! Pin the invariant that makes `compute_fill`'s two `u128`→`u64`
    //! `MathOverflow` guards (WARNING 1d) unreachable, and the exact-in
    //! residue accounting that replaced the 1c round-trip cap.
    //!
    //! Each side sizes the taker's **output** leg first — capped by the
    //! taker's converted budget, the level, and the vault — then
    //! reverse-converts to the **input** leg and guards it against
    //! `u64::MAX`. Because the output leg is capped by
    //! `quote_for_base(taker_in)` / `base_for_quote(taker_in)` and both
    //! decoders are monotone and truncate toward zero, the reverse leg
    //! round-trips back to `<= taker_in <= u64::MAX` — so neither guard
    //! can fire on any reachable state, for either side. That bound is
    //! what the removed 1c cap used to be credited with, so the tests
    //! below now carry it alone. `quote_for_base`
    //! also never saturates for a `u64` input (max exponent gives a
    //! `10^8` factor, so the widest product is `~1.8e35 < u128::MAX`), so
    //! the round-trip bound has no saturation escape hatch.
    //!
    //! The guards are therefore defense-in-depth: kept so an overflow
    //! stays a hard abort if the sizing is ever weakened. These tests pin
    //! the bound so such a regression (or a switch to round-half-up in
    //! the decoders) trips a fast local unit test instead of shipping a
    //! live overflow path. The second test nails the exact case the
    //! hardening review suspected could overflow — a tiny-price `Sell`
    //! with the taker's base budget at `u64::MAX` — and shows it doesn't.

    use super::*;

    /// Valid prices spanning the full exponent range, chosen to stress
    /// both the tiny-price direction (base blows up on `base_for_quote`)
    /// and the large-price direction (quote blows up on `quote_for_base`).
    fn stress_prices() -> [Price; 8] {
        [
            Price::encode(10_000_000, -16).unwrap(), // ~1e-16, smallest
            Price::encode(99_999_999, -16).unwrap(), // ~1e-15
            Price::encode(10_000_000, -2).unwrap(),  // 0.01
            Price::encode(10_000_000, 0).unwrap(),   // 1.0
            Price::encode(10_850_000, 0).unwrap(),   // 1.0850 (FX)
            Price::encode(98_700_000, 2).unwrap(),   // 987
            Price::encode(10_000_000, 15).unwrap(),  // 1e15
            Price::encode(99_999_999, 15).unwrap(),  // ~1e16, largest
        ]
    }

    /// `taker_unfilled_in` values, including the `u64::MAX` extreme and a
    /// `u128` above it to exercise the internal `min(u64::MAX)` clamp.
    const TAKER_INS: [u128; 6] = [
        1,
        1_000_000,
        7_777_777_777,
        u64::MAX as u128 - 1,
        u64::MAX as u128,
        u64::MAX as u128 + 999,
    ];

    /// Level-size and vault-inventory caps, spanning both extremes so the
    /// binding cap is sometimes the taker, sometimes the level, sometimes
    /// the vault inventory.
    const CAPS: [u64; 4] = [1, 1_000_000, u64::MAX / 2, u64::MAX];

    #[test]
    fn compute_fill_never_overflows_for_any_valid_price() {
        for side in [SwapSide::Buy, SwapSide::Sell] {
            for price in stress_prices() {
                for &taker_in in &TAKER_INS {
                    for &level_size in &CAPS {
                        for &inv in &CAPS {
                            let got = side.compute_fill(price, taker_in, level_size, inv, inv);
                            assert!(
                                got.is_ok(),
                                "compute_fill overflowed: side={side:?} price={price:?} \
                                 taker_in={taker_in} level_size={level_size} inv={inv}"
                            );
                            // On a fill, the input leg the taker pays must
                            // never exceed their remaining budget. With
                            // the 1c cap gone this is no longer clamped
                            // into truth — it is the floor round-trip
                            // bound, asserted directly.
                            if let Ok(LegFill::Fill {
                                base: fill_base,
                                quote: fill_quote,
                                residue_in,
                            }) = got
                            {
                                let input = side.input_atoms(fill_base, fill_quote);
                                assert!(
                                    input as u128 <= taker_in,
                                    "input leg {input} exceeded taker budget {taker_in}: \
                                     side={side:?} price={price:?}"
                                );
                                // A matched leg moves value in *both*
                                // directions (WARNING 1f). Either leg at
                                // zero is a one-directional transfer and
                                // must have early-returned `Skip`.
                                assert!(
                                    fill_base > 0 && fill_quote > 0,
                                    "one-directional leg base={fill_base} quote={fill_quote}: \
                                     side={side:?} price={price:?} taker_in={taker_in} \
                                     level_size={level_size} inv={inv}"
                                );
                                // Exact-in: priced input plus residue is
                                // what the taker is debited, and it can
                                // never exceed the budget either.
                                assert!(
                                    input as u128 + residue_in as u128 <= taker_in,
                                    "input {input} + residue {residue_in} exceeded taker budget \
                                     {taker_in}: side={side:?} price={price:?} \
                                     level_size={level_size} inv={inv}"
                                );
                                // Residue is charged ONLY when the
                                // taker's own budget was the binding
                                // cap. A regression widening
                                // `taker_bound` to accept the level or
                                // vault cap would over-debit a taker who
                                // still had budget to spend further down
                                // the book — this catches that on both
                                // arms and all three caps at once, which
                                // the single hand-written level-capped
                                // case below cannot.
                                let clamped = taker_in.min(u64::MAX as u128) as u64;
                                let cap_by_taker = match side {
                                    SwapSide::Buy => price.base_for_quote(clamped),
                                    SwapSide::Sell => price.quote_for_base(clamped),
                                };
                                if side.output_atoms(fill_base, fill_quote) as u128 != cap_by_taker
                                {
                                    assert_eq!(
                                        residue_in, 0,
                                        "residue charged on a leg the taker cap did not bind: \
                                         side={side:?} price={price:?} taker_in={taker_in} \
                                         level_size={level_size} inv={inv}"
                                    );
                                } else {
                                    // And the positive direction, or a
                                    // regression that simply stopped
                                    // charging residue — reverting
                                    // exact-in wholesale — would satisfy
                                    // the branch above on every case and
                                    // pass the whole loop.
                                    //
                                    // Against `clamped`, not `taker_in`:
                                    // the sizing works from the budget
                                    // clamped to `u64`, and this loop
                                    // deliberately feeds it a `u128`
                                    // above that to exercise the clamp.
                                    // The handler cannot (`amount_in` is
                                    // a `u64`), so the two coincide in
                                    // production.
                                    assert_eq!(
                                        input + residue_in,
                                        clamped,
                                        "a taker-bound leg must consume the budget in full: \
                                         side={side:?} price={price:?} taker_in={taker_in} \
                                         level_size={level_size} inv={inv}"
                                    );
                                }
                            }
                            // `Exhausted` absorbs nothing — it is the
                            // arm where the taker receives no output, so
                            // the level's price is not one they accepted
                            // and its one-atom cost is no bound on their
                            // loss. It may fire only on a zero taker cap,
                            // or on guard 1f's taker-capped leg — whose
                            // remainder is then a single input atom that
                            // prices to zero input at the taker cap.
                            if let Ok(LegFill::Exhausted) = got {
                                let clamped = taker_in.min(u64::MAX as u128) as u64;
                                let cap_by_taker = match side {
                                    SwapSide::Buy => price.base_for_quote(clamped),
                                    SwapSide::Sell => price.quote_for_base(clamped),
                                };
                                if cap_by_taker != 0 {
                                    let cap = cap_by_taker.min(u64::MAX as u128) as u64;
                                    let reverse = match side {
                                        SwapSide::Buy => price.quote_for_base(cap),
                                        SwapSide::Sell => price.base_for_quote(cap),
                                    };
                                    assert!(
                                        clamped == 1 && reverse == 0 && cap <= level_size.min(inv),
                                        "Exhausted on a non-zero taker cap outside guard 1f: \
                                         side={side:?} price={price:?} taker_in={taker_in} \
                                         level_size={level_size} inv={inv}"
                                    );
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn pathological_tiny_price_sell_at_max_base_does_not_overflow() {
        // The exact case the hardening review flagged: a `Sell` of
        // `u64::MAX` base into a bottomless bid at the smallest
        // representable price. `quote_for_base(u64::MAX)` at ~1e-16 is
        // only ~1844, so `base_for_quote(1844)` rounds back to ~1.844e19
        // < u64::MAX and the guard stays dormant.
        let price = Price::encode(10_000_000, -16).unwrap();
        let got =
            SwapSide::Sell.compute_fill(price, u64::MAX as u128, u64::MAX, u64::MAX, u64::MAX);
        // `LegFill::Fill`, not just `Ok`: a fill actually occurs, so the
        // reverse `base_for_quote` conversion and its `u64::MAX` guard
        // really ran and cleared — rather than the leg early-returning
        // on a zero fill and never reaching the guard.
        assert!(
            matches!(got, Ok(LegFill::Fill { .. })),
            "tiny-price max-base Sell must fill and clear the guard, got {got:?}"
        );
    }

    /// The dust remainder that used to hand out a free atom (WARNING
    /// 1f), pinned on both arms at the prices that actually reach them.
    ///
    /// Which arm trips depends purely on whether the level price sits
    /// above or below 1, so a demo book quoting only above-1 markets
    /// exercises half the bug. Both are covered here.
    #[test]
    fn compute_fill_rejects_a_leg_whose_input_truncates_to_zero() {
        // Sell arm, price > 1 — the live EURC/USDC bid. One base atom
        // of remainder buys 1 quote atom, and `base_for_quote(1)` at
        // 1.129108 floors to 0: the vault would pay a quote atom for
        // nothing.
        let above_one = Price::encode(11_291_080, 0).unwrap();
        assert_eq!(above_one.quote_for_base(1), 1);
        assert_eq!(above_one.base_for_quote(1), 0);
        // The taker cap binds, so the leg ends the walk rather than
        // skipping on to every lower bid.
        let got = SwapSide::Sell.compute_fill(above_one, 1, u64::MAX, u64::MAX, u64::MAX);
        assert!(
            matches!(got, Ok(LegFill::Exhausted)),
            "one-base-atom Sell remainder above price 1 must end the walk, got {got:?}"
        );

        // Buy arm, price < 1 — an IDR-scale quote. Here the free leg is
        // *base*, and the cap makes it large: one quote atom converts to
        // 16666 base, whose reverse conversion floors back to 0 quote.
        let below_one = Price::encode(60_000_000, -5).unwrap();
        assert_eq!(below_one.base_for_quote(1), 16_666);
        assert_eq!(below_one.quote_for_base(16_666), 0);
        let got = SwapSide::Buy.compute_fill(below_one, 1, u64::MAX, u64::MAX, u64::MAX);
        assert!(
            matches!(got, Ok(LegFill::Exhausted)),
            "one-quote-atom Buy remainder below price 1 must end the walk, got {got:?}"
        );

        // Same arm, same price, with the level and vault capping the
        // base leg at a single atom — the mirror image of the Sell case
        // above rather than the blown-up one. The taker cap does not
        // bind, so the taker keeps budget a later level may fill: skip.
        let got = SwapSide::Buy.compute_fill(below_one, 1, 1, 1, 1);
        assert!(
            matches!(got, Ok(LegFill::Skip)),
            "one-base-atom Buy leg below price 1 must not fill, got {got:?}"
        );
        let got = SwapSide::Sell.compute_fill(above_one, 5, 1, u64::MAX, u64::MAX);
        assert!(
            matches!(got, Ok(LegFill::Skip)),
            "a level-capped one-quote-atom Sell leg must skip, not end the walk, got {got:?}"
        );

        // The guard is dust-only: a remainder large enough to price
        // both legs still fills on either arm.
        let got = SwapSide::Sell.compute_fill(above_one, 1_000, u64::MAX, u64::MAX, u64::MAX);
        assert!(
            matches!(got, Ok(LegFill::Fill { base, quote, .. }) if base > 0 && quote > 0),
            "a well-sized Sell must still fill both legs, got {got:?}"
        );
        let got = SwapSide::Buy.compute_fill(below_one, 1_000, u64::MAX, u64::MAX, u64::MAX);
        assert!(
            matches!(got, Ok(LegFill::Fill { base, quote, .. }) if base > 0 && quote > 0),
            "a well-sized Buy must still fill both legs, got {got:?}"
        );
    }

    /// Exact-in: a taker-bound leg consumes the caller's whole remaining
    /// input, splitting it into the priced leg the vault is credited and
    /// the residue nobody is.
    ///
    /// The 2-decimal case is the one that matters commercially — the
    /// residue scales with the *output* token's granularity, so a
    /// 6-decimal pair hides a bug a EURCV/IDRX pair would show as a
    /// visible cent.
    #[test]
    fn taker_bound_leg_consumes_the_whole_remaining_input() {
        // A 6-dec/6-dec FX pair at 1.0850. Buying with 10_000_001 quote
        // atoms buys 9_216_590 base, which prices back to 10_000_000
        // quote — one atom of change the old 1c cap stranded forever.
        let fx = Price::encode(10_850_000, 0).unwrap();
        let taker_in: u64 = 10_000_001;
        let got = SwapSide::Buy.compute_fill(fx, taker_in as u128, u64::MAX, u64::MAX, u64::MAX);
        let Ok(LegFill::Fill {
            base,
            quote,
            residue_in,
        }) = got
        else {
            panic!("taker-bound Buy must fill, got {got:?}");
        };
        assert_eq!(base as u128, fx.base_for_quote(taker_in));
        assert_eq!(quote as u128, fx.quote_for_base(base));
        assert_eq!(quote + residue_in, taker_in, "input not consumed in full");
        assert!(residue_in > 0, "this fixture is meant to leave change");

        // The same book, but the *level* is the binding cap: the taker
        // still has budget for lower asks, so no residue is charged.
        let got = SwapSide::Buy.compute_fill(fx, taker_in as u128, 1_000, u64::MAX, u64::MAX);
        assert!(
            matches!(got, Ok(LegFill::Fill { residue_in: 0, .. })),
            "a level-capped leg must charge no residue, got {got:?}"
        );

        // Worst case in the live roster: a 2-decimal output token. Price
        // is an atoms ratio, so a 1.129108 rate on a 2-dec base against
        // a 6-dec quote encodes as 11291.08 quote atoms per base atom —
        // one whole output atom costs ~1.13 quote *units*, and the
        // change left behind is a visible fraction of a cent rather than
        // a rounding atom. This is the fixture the demo walkthrough has
        // to show consumed.
        let two_dec = Price::encode(11_291_080, 4).unwrap(); // 11291.08
        let taker_in: u64 = 100_000;
        let got =
            SwapSide::Buy.compute_fill(two_dec, taker_in as u128, u64::MAX, u64::MAX, u64::MAX);
        let Ok(LegFill::Fill {
            base,
            quote,
            residue_in,
        }) = got
        else {
            panic!("2-decimal Buy must fill, got {got:?}");
        };
        assert_eq!(quote + residue_in, taker_in, "input not consumed in full");
        assert!(
            residue_in > 100,
            "the 2-decimal arm is the large-residue case, got {residue_in} on base {base}"
        );

        // Sell mirror: the taker's base is the binding cap, so the whole
        // of it is consumed against the bid.
        let taker_in: u64 = 7_777_777;
        let got = SwapSide::Sell.compute_fill(fx, taker_in as u128, u64::MAX, u64::MAX, u64::MAX);
        let Ok(LegFill::Fill {
            base, residue_in, ..
        }) = got
        else {
            panic!("taker-bound Sell must fill, got {got:?}");
        };
        assert_eq!(base + residue_in, taker_in, "input not consumed in full");
    }

    /// A remainder too small to buy one output atom ends the walk — and
    /// is **left with the taker**, not absorbed.
    ///
    /// This is the arm where the taker receives nothing, so the level's
    /// price is not one they accepted and its one-atom cost is no bound
    /// on what absorbing would cost them. A vault leader may post any
    /// valid price, including one where a single output atom costs more
    /// than a taker's entire budget; absorbing here would let a level
    /// resting harmlessly at the tail of the book confiscate the whole
    /// unspent remainder of any walk that reached it, with `min_out` no
    /// defense (residue never reduces output). So `Exhausted` carries no
    /// residue at all.
    #[test]
    fn an_unaffordable_level_ends_the_walk_without_charging_the_taker() {
        // 987 quote per base: 500 quote atoms can't buy a single base
        // atom, so there is nothing to price and nothing below this ask
        // is cheaper.
        let price = Price::encode(98_700_000, 2).unwrap();
        assert_eq!(price.base_for_quote(500), 0);
        let got = SwapSide::Buy.compute_fill(price, 500, u64::MAX, u64::MAX, u64::MAX);
        assert_eq!(
            got.unwrap(),
            LegFill::Exhausted,
            "an unaffordable level must stop the walk"
        );

        // The confiscation case, pinned directly: a far-out but valid
        // ask where one base atom costs far more than a large budget.
        // The taker must keep every atom of it — `Exhausted` is a
        // fieldless marker precisely so there is nothing here to debit.
        let far_out = Price::encode(99_999_999, 15).unwrap();
        let fat_budget: u128 = 5_000_000_000; // 5,000 units at 6 decimals
        assert_eq!(far_out.base_for_quote(fat_budget as u64), 0);
        let got = SwapSide::Buy.compute_fill(far_out, fat_budget, u64::MAX, u64::MAX, u64::MAX);
        assert_eq!(
            got.unwrap(),
            LegFill::Exhausted,
            "a far-out level must not consume the taker's remaining budget"
        );

        // Sell mirror: a bid so low the taker's whole base buys no quote.
        let floor_bid = Price::encode(10_000_000, -16).unwrap();
        assert_eq!(floor_bid.quote_for_base(1_000), 0);
        let got = SwapSide::Sell.compute_fill(floor_bid, 1_000, u64::MAX, u64::MAX, u64::MAX);
        assert_eq!(
            got.unwrap(),
            LegFill::Exhausted,
            "a far-out bid must not consume the taker's remaining base"
        );

        // An empty level at an affordable price is a plain skip — the
        // taker's budget is intact and the next level may well fill it.
        let got = SwapSide::Buy.compute_fill(price, 500_000_000, 0, u64::MAX, u64::MAX);
        assert_eq!(
            got.unwrap(),
            LegFill::Skip,
            "an empty level must not exhaust a solvent taker"
        );

        // Same for an empty vault behind a live level.
        let got = SwapSide::Buy.compute_fill(price, 500_000_000, u64::MAX, 0, 0);
        assert_eq!(
            got.unwrap(),
            LegFill::Skip,
            "an empty vault must not exhaust a solvent taker"
        );
    }
}
