//! An allocation-free exact-in quote: a take ladder precomputed at state
//! update and walked per quote.
//!
//! [`simulate_swap`](crate::matching::simulate_swap) rebuilds and sorts the
//! book on every call, which allocates. A router that quotes under a
//! no-allocation rule (Titan's `TradingVenue::quote` and `bounds` run under
//! `assert_no_alloc`) builds a [`TakeLadder`] once per state update instead,
//! and [`TakeLadder::quote`] walks it with scalar arithmetic only.
//!
//! The ladder rests on one property of the walk. Every leg the walk passes
//! *before* the taker's budget binds fills `min(level allowance, vault
//! output inventory)`, which does not depend on the input amount. So each
//! rung stores that depth and its full-fill input, output and fee, computed
//! once. The one leg that depends on the amount, the taker-bound last leg,
//! is computed in the quote with the simulator's own arithmetic. The result
//! equals `simulate_swap` with the no-bound limit and no platform fee; the
//! differential test below holds them equal.
//!
//! The ladder is a snapshot at the clock passed to [`TakeLadder::rebuild`]:
//! a quote takes no clock. A level that expires between that read and the
//! swap landing is skipped on chain, so the take fills worse levels, or
//! short-fills and reverts (`ExactInShortFill`). The quote cannot see it.
//! Rebuilding at a later clock drops soon-to-expire levels, which is
//! conservative but no longer equal to the engine at the read clock.

use std::collections::BTreeMap;

use crate::clock::{SlotTime, WallTime};
use crate::layout::MarketView;
use crate::matching::{collect_side_levels, SwapSide, MAX_LEGS_PER_SWAP};
use crate::matching_math::taker_fee_atoms;
use crate::price::Price;

/// The fee denominator `taker_fee_ppm` is expressed against.
const PPM: f64 = 1_000_000.0;

/// One live level the walk can reach, in price-time priority.
#[derive(Copy, Clone, Debug, PartialEq, Eq)]
struct Rung {
    price: Price,
    /// Output-leg atoms a fill here can take: the level's allowance capped
    /// by its vault's output inventory left after the earlier rungs.
    depth: u64,
    /// Input atoms a full fill of `depth` costs. Zero marks a rung the
    /// engine skips when it is not taker-bound (`compute_fill` guard 1f:
    /// the leg would cost nothing).
    full_in: u64,
    /// Taker fee on a full fill (output-leg atoms).
    full_fee: u64,
}

/// A side's book precomputed for allocation-free exact-in quotes.
#[derive(Clone, Debug)]
pub struct TakeLadder {
    side: SwapSide,
    taker_fee_ppm: u128,
    rungs: Vec<Rung>,
}

/// One quote from a [`TakeLadder`].
#[derive(Copy, Clone, Debug, PartialEq, Eq)]
pub struct LadderQuote {
    /// Input atoms the walk consumed, the sub-atom residue included.
    pub in_amount: u64,
    /// Output atoms delivered, net of the taker fee.
    pub out_amount: u64,
    /// Taker fee (output-leg atoms).
    pub fee_amount: u64,
    /// Filled legs.
    pub legs: u32,
    /// The walk consumed the whole input, so `swap_exact_in` would not
    /// short-fill against the same book at the same clock.
    pub filled: bool,
    /// The level the marginal input atom trades at: the last rung the walk
    /// filled, or the spot level ([`TakeLadder::spot`]) when no leg fills,
    /// a zero input included. `None` only when the ladder is empty.
    pub marginal: Option<Price>,
}

impl TakeLadder {
    /// An empty ladder for `side`; [`TakeLadder::rebuild`] fills it.
    pub fn new(side: SwapSide) -> Self {
        Self {
            side,
            taker_fee_ppm: 0,
            rungs: Vec::new(),
        }
    }

    /// Build `side`'s ladder from `market` at `(now_slot, now_unix)`.
    pub fn build(
        market: &MarketView<'_>,
        side: SwapSide,
        now_slot: SlotTime,
        now_unix: WallTime,
    ) -> Self {
        let mut ladder = Self::new(side);
        ladder.rebuild(market, now_slot, now_unix);
        ladder
    }

    /// The side this ladder quotes.
    pub fn side(&self) -> SwapSide {
        self.side
    }

    /// Replace the ladder with `market`'s book at `(now_slot, now_unix)`,
    /// reusing its storage. Allocates (the book reconstruction sorts); run
    /// it at state update, never in a quote. A book the engine
    /// hard-rejects (a corrupt active list) leaves the ladder empty, so
    /// every non-zero quote reports nothing filled.
    pub fn rebuild(&mut self, market: &MarketView<'_>, now_slot: SlotTime, now_unix: WallTime) {
        self.rungs.clear();
        self.taker_fee_ppm = market.header.taker_fee_ppm.get() as u128;
        let is_buy = self.side.consumes_asks();
        let Some(levels) = collect_side_levels(market, is_buy, now_slot, now_unix) else {
            return;
        };
        // Output-leg inventory per touched vault: base on a Buy, quote on a
        // Sell. The input leg a fill credits is never read by a later leg.
        let mut inventory: BTreeMap<u32, u64> = BTreeMap::new();
        let mut legs = 0u32;
        for lvl in &levels {
            if legs >= MAX_LEGS_PER_SWAP {
                break;
            }
            let v = &market.sectors()[lvl.sector as usize];
            let left = inventory.entry(lvl.sector).or_insert(if is_buy {
                v.base_atoms.get()
            } else {
                v.quote_atoms.get()
            });
            let depth = lvl.size.min(*left);
            // An empty level or drained vault never fills. Dropping it is
            // exact: where the walk would stop at it (the budget cannot buy
            // one atom), it stops at the next rung too, which is no cheaper.
            if depth == 0 {
                continue;
            }
            let full_in = input_for_output(lvl.price, depth, is_buy);
            // A full fill costing more than a u64 is never reached: a budget
            // that could pass it would need more than u64::MAX input. Every
            // quote stops on this rung, so nothing after it is reachable.
            if full_in > u64::MAX as u128 {
                self.rungs.push(Rung {
                    price: lvl.price,
                    depth,
                    full_in: u64::MAX,
                    full_fee: 0,
                });
                break;
            }
            let full_in = full_in as u64;
            let full_fee = taker_fee_atoms(depth, self.taker_fee_ppm) as u64;
            self.rungs.push(Rung {
                price: lvl.price,
                depth,
                full_in,
                full_fee,
            });
            if full_in > 0 {
                *left -= depth;
                legs += 1;
            }
        }
    }

    /// Quote an exact-in take of `amount_in` atoms. Allocates nothing.
    ///
    /// Equal to `simulate_swap(market, side, amount_in, no-bound limit,
    /// clock, clock, 0)` at the clock the ladder was built with. A zero
    /// input is an empty, filled quote carrying the spot level.
    pub fn quote(&self, amount_in: u64) -> LadderQuote {
        let mut q = LadderQuote {
            in_amount: 0,
            out_amount: 0,
            fee_amount: 0,
            legs: 0,
            filled: amount_in == 0,
            marginal: None,
        };
        if amount_in == 0 {
            q.marginal = self.spot();
            return q;
        }
        let is_buy = self.side.consumes_asks();
        let mut left = amount_in;
        let mut out: u128 = 0;
        let mut fee: u128 = 0;
        for rung in &self.rungs {
            // The most output the remaining budget buys here (the
            // simulator's `cap_by_taker_quote` / `taker_implied_quote`).
            let cap = output_for_input(rung.price, left, is_buy);
            if cap == 0 {
                break;
            }
            if cap > rung.depth as u128 {
                // Not taker-bound: the precomputed full fill, or the guard-1f
                // skip, exactly as the walk takes it.
                if rung.full_in == 0 {
                    continue;
                }
                q.marginal = Some(rung.price);
                left -= rung.full_in;
                out += rung.depth as u128;
                fee += rung.full_fee as u128;
                q.legs += 1;
                continue;
            }
            // Taker-bound: the last leg. `cap <= depth`, so it fills `cap`.
            let fill_out = cap as u64;
            let fill_in = input_for_output(rung.price, fill_out, is_buy);
            // Unreachable (the round trip floors to at most `left`); the
            // engine aborts on it, so refuse as the simulator does.
            if fill_in > u64::MAX as u128 {
                return LadderQuote {
                    marginal: self.spot(),
                    ..LadderQuote::empty()
                };
            }
            // Guard 1f on a taker-bound leg ends the walk unfilled.
            if fill_in == 0 {
                break;
            }
            q.marginal = Some(rung.price);
            out += fill_out as u128;
            fee += taker_fee_atoms(fill_out, self.taker_fee_ppm);
            q.legs += 1;
            // The sub-atom residue is consumed with the leg.
            left = 0;
            break;
        }
        // No leg filled: report the spot level, so the rate stays positive
        // on any non-empty book and never rises with size.
        if q.legs == 0 {
            return LadderQuote {
                marginal: self.spot(),
                ..LadderQuote::empty()
            };
        }
        q.in_amount = amount_in - left;
        q.out_amount = out.saturating_sub(fee).min(u64::MAX as u128) as u64;
        q.fee_amount = fee.min(u64::MAX as u128) as u64;
        q.filled = left == 0;
        q
    }

    /// The spot level: the first rung a fill can reach, skipping rungs the
    /// engine passes over when not taker-bound. A ladder of only such rungs,
    /// where no input fills, falls back to its first rung, so the spot is
    /// `None` only for an empty ladder.
    pub fn spot(&self) -> Option<Price> {
        self.rungs
            .iter()
            .find(|r| r.full_in > 0)
            .or(self.rungs.first())
            .map(|r| r.price)
    }

    /// The marginal rate at `level` in raw output atoms per raw input atom,
    /// net of the taker fee: `1 / price` on a Buy, `price` on a Sell, each
    /// times `1 - fee`. Display and routing only; never fill math.
    pub fn rate_at(&self, level: Price) -> f64 {
        let keep = 1.0 - self.taker_fee_ppm as f64 / PPM;
        let p = level.to_f64();
        if self.side.consumes_asks() {
            if p > 0.0 {
                keep / p
            } else {
                0.0
            }
        } else {
            keep * p
        }
    }
}

impl LadderQuote {
    fn empty() -> Self {
        Self {
            in_amount: 0,
            out_amount: 0,
            fee_amount: 0,
            legs: 0,
            filled: false,
            marginal: None,
        }
    }
}

/// Input atoms that buy `output` output-leg atoms at `price`.
fn input_for_output(price: Price, output: u64, is_buy: bool) -> u128 {
    if is_buy {
        price.quote_for_base(output)
    } else {
        price.base_for_quote(output)
    }
}

/// Output-leg atoms `input` atoms buy at `price`.
fn output_for_input(price: Price, input: u64, is_buy: bool) -> u128 {
    if is_buy {
        price.base_for_quote(input)
    } else {
        price.quote_for_base(input)
    }
}

#[cfg(test)]
mod tests {
    use super::{LadderQuote, TakeLadder};
    use crate::clock::{SlotTime, WallTime};
    use crate::layout::{
        MarketHeader, MarketView, Position, ReferencePrice, Vault, ACCOUNT_DISCRIMINATOR_LEN,
        NULL_SECTOR, N_LEVELS, VAULT_ALIGN,
    };
    use crate::matching::{simulate_swap, SwapSide};
    use crate::price::Price;
    use bytemuck::{bytes_of, cast_slice, Zeroable};

    const SLOT: SlotTime = SlotTime::new(100);
    const UNIX: WallTime = WallTime::new(1_700_000_000);

    /// A small deterministic generator (SplitMix64), so the differential
    /// needs no dependency and every failure reproduces.
    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
            let mut z = self.0;
            z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
            z ^ (z >> 31)
        }

        fn below(&mut self, n: u64) -> u64 {
            self.next() % n
        }
    }

    fn position(price: Price, size: u64, expires_at_slot: u32) -> Position {
        Position {
            price: price.as_u32().into(),
            size: size.into(),
            expires_at_unix: u32::MAX.into(),
            expires_at_slot: expires_at_slot.into(),
            flip_price: 0.into(),
            flip_size: 0.into(),
        }
    }

    /// A random price between 0.0001 and about 100_000.
    fn price(rng: &mut Rng) -> Price {
        let significand = 10_000_000 + rng.below(89_999_999) as u32;
        let exponent = rng.below(9) as i8 - 4;
        Price::encode(significand, exponent).unwrap()
    }

    /// A random market: up to four vaults, each with random inventory and
    /// up to `N_LEVELS` asks and bids, some expired at `SLOT`, some empty;
    /// a random taker fee.
    fn random_market(rng: &mut Rng) -> Vec<u8> {
        let n = 1 + rng.below(4) as u32;
        let mut header = MarketHeader::zeroed();
        header.head = 0u32.into();
        header.tombstone_head = NULL_SECTOR.into();
        header.free_head = NULL_SECTOR.into();
        header.active_count = n.into();
        header.base_mint = [2u8; 32];
        header.quote_mint = [3u8; 32];
        header.taker_fee_ppm = (rng.below(3) as u16 * 1_500).into();
        let size = |rng: &mut Rng| match rng.below(4) {
            0 => 0,
            1 => 1 + rng.below(50),
            _ => 1 + rng.below(5_000_000),
        };
        let vaults: Vec<Vault> = (0..n)
            .map(|s| {
                let mut v = Vault::zeroed();
                v.next = if s + 1 == n { NULL_SECTOR } else { s + 1 }.into();
                v.prev = if s == 0 { NULL_SECTOR } else { s - 1 }.into();
                v.leader = [1u8; 32];
                v.reference_price = ReferencePrice {
                    stamp: u64::from(s + 1).into(),
                    price: Price::encode(10_000_000, 0).unwrap().as_u32().into(),
                    quote_slot: 1u32.into(),
                    quote_unix: 1u32.into(),
                };
                v.base_atoms = (rng.below(20_000_000)).into();
                v.quote_atoms = (rng.below(20_000_000)).into();
                for i in 0..N_LEVELS {
                    let expiry = if rng.below(6) == 0 { 50 } else { u32::MAX };
                    v.remaining.asks[i] = position(price(rng), size(rng), expiry);
                    v.remaining.bids[i] = position(price(rng), size(rng), expiry);
                }
                v
            })
            .collect();
        let mut buf = Vec::new();
        buf.extend_from_slice(&[0u8; ACCOUNT_DISCRIMINATOR_LEN]);
        buf.extend_from_slice(bytes_of(&header));
        buf.extend_from_slice(&n.to_le_bytes());
        while !buf.len().is_multiple_of(VAULT_ALIGN) {
            buf.push(0);
        }
        buf.extend_from_slice(cast_slice(&vaults));
        buf
    }

    fn no_bound(side: SwapSide) -> Price {
        if side.consumes_asks() {
            Price::INFINITY
        } else {
            Price::ZERO
        }
    }

    /// An input drawn log-uniformly from 1 to 2^40 atoms, plus exact rung
    /// boundaries, where off-by-one errors live.
    fn amounts(rng: &mut Rng, ladder: &TakeLadder) -> Vec<u64> {
        let mut out: Vec<u64> = (0..40)
            .map(|_| 1 + (rng.next() >> (24 + rng.below(40))))
            .collect();
        let mut cumulative = 0u64;
        for r in &ladder.rungs {
            cumulative = cumulative.saturating_add(r.full_in);
            out.extend([
                cumulative.saturating_sub(1),
                cumulative,
                cumulative.saturating_add(1),
            ]);
        }
        out
    }

    /// The ladder equals the simulator on every input of every random book,
    /// both sides: consumed input, net output, fee and legs.
    #[test]
    fn ladder_quote_equals_simulate_swap() {
        let mut rng = Rng(0x7469_7461_6e5f_6c64);
        let mut compared = 0usize;
        for _ in 0..400 {
            let data = random_market(&mut rng);
            let market = MarketView::load(&data).unwrap();
            for side in [SwapSide::Buy, SwapSide::Sell] {
                let ladder = TakeLadder::build(&market, side, SLOT, UNIX);
                for amount in amounts(&mut rng, &ladder) {
                    let sim = simulate_swap(&market, side, amount, no_bound(side), SLOT, UNIX, 0);
                    let q = ladder.quote(amount);
                    let got = (q.in_amount, q.out_amount, q.fee_amount, q.legs);
                    let want = (sim.in_amount, sim.out_amount, sim.fee_amount, sim.legs);
                    assert_eq!(got, want, "{side:?} amount {amount}");
                    let whole = amount > 0 && sim.legs > 0 && sim.in_amount == amount;
                    assert_eq!(q.filled, whole || amount == 0, "{side:?} amount {amount}");
                    compared += 1;
                }
            }
        }
        assert!(compared > 20_000, "differential ran only {compared} cases");
    }

    /// Counts heap allocations made on a thread while it is armed, so a test
    /// can prove a call allocates nothing (what Titan's `assert_no_alloc`
    /// checks) without the dependency. Other threads are never counted.
    struct CountingAlloc;

    std::thread_local! {
        static ARMED: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
        static ALLOCS: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
    }

    // SAFETY: every call forwards unchanged to the system allocator; the
    // counter is a const-initialized thread-local, which never allocates.
    unsafe impl std::alloc::GlobalAlloc for CountingAlloc {
        unsafe fn alloc(&self, layout: std::alloc::Layout) -> *mut u8 {
            if ARMED.with(|a| a.get()) {
                ALLOCS.with(|n| n.set(n.get() + 1));
            }
            // SAFETY: the caller's contract for `alloc` is passed through.
            unsafe { std::alloc::System.alloc(layout) }
        }

        unsafe fn dealloc(&self, ptr: *mut u8, layout: std::alloc::Layout) {
            // SAFETY: `ptr` came from `System.alloc` with this `layout`.
            unsafe { std::alloc::System.dealloc(ptr, layout) }
        }
    }

    #[global_allocator]
    static GLOBAL: CountingAlloc = CountingAlloc;

    /// Allocations `f` makes on this thread.
    fn allocations(f: impl FnOnce()) -> usize {
        ALLOCS.with(|n| n.set(0));
        ARMED.with(|a| a.set(true));
        f();
        ARMED.with(|a| a.set(false));
        ALLOCS.with(|n| n.get())
    }

    /// A quote allocates nothing, filled or not, at zero input and past the
    /// book's depth. The counter itself is checked against a `Vec`.
    #[test]
    fn quote_allocates_nothing() {
        assert_eq!(allocations(|| drop(std::hint::black_box(vec![1u8]))), 1);
        let mut rng = Rng(0x6e6f_616c);
        for _ in 0..50 {
            let data = random_market(&mut rng);
            let market = MarketView::load(&data).unwrap();
            for side in [SwapSide::Buy, SwapSide::Sell] {
                let ladder = TakeLadder::build(&market, side, SLOT, UNIX);
                let inputs = amounts(&mut rng, &ladder);
                let n = allocations(|| {
                    for &amount in inputs.iter().chain(&[0, u64::MAX]) {
                        let q = std::hint::black_box(ladder.quote(amount));
                        if let Some(level) = q.marginal {
                            std::hint::black_box(ladder.rate_at(level));
                        }
                    }
                });
                assert_eq!(n, 0, "{side:?} quote allocated");
            }
        }
    }

    /// Average quote latency over one random book (18 rungs a side at this
    /// seed).
    /// Timing is machine-bound, so this prints rather than asserts; run it
    /// in release with `--ignored`, showing output, to measure.
    #[test]
    #[ignore = "measurement; run in release with --ignored"]
    fn quote_latency() {
        const QUOTES: u64 = 100_000;
        let mut rng = Rng(0x6c61_7465);
        let data = random_market(&mut rng);
        let market = MarketView::load(&data).unwrap();
        for side in [SwapSide::Buy, SwapSide::Sell] {
            let ladder = TakeLadder::build(&market, side, SLOT, UNIX);
            let depth = ladder
                .rungs
                .iter()
                .fold(0u64, |sum, r| sum.saturating_add(r.full_in))
                .max(2);
            let inputs: Vec<u64> = (0..QUOTES).map(|_| 1 + rng.below(depth)).collect();
            let start = std::time::Instant::now();
            for &amount in &inputs {
                std::hint::black_box(ladder.quote(std::hint::black_box(amount)));
            }
            let avg = start.elapsed().as_nanos() as f64 / QUOTES as f64;
            println!(
                "{side:?}: {} rungs, {avg:.1} ns per quote",
                ladder.rungs.len()
            );
        }
    }

    /// A rebuild replaces the old book; it does not append to it.
    #[test]
    fn rebuild_replaces_the_book() {
        let mut rng = Rng(7);
        let first = random_market(&mut rng);
        let second = random_market(&mut rng);
        let view = MarketView::load(&second).unwrap();
        let fresh = TakeLadder::build(&view, SwapSide::Buy, SLOT, UNIX);
        let mut reused = TakeLadder::build(
            &MarketView::load(&first).unwrap(),
            SwapSide::Buy,
            SLOT,
            UNIX,
        );
        reused.rebuild(&view, SLOT, UNIX);
        assert_eq!(reused.rungs, fresh.rungs);
    }

    /// Zero input is a filled, empty quote that still carries the spot
    /// level; an empty book quotes nothing and has no spot.
    #[test]
    fn zero_input_carries_the_spot_level() {
        let mut rng = Rng(11);
        let data = random_market(&mut rng);
        let market = MarketView::load(&data).unwrap();
        let ladder = TakeLadder::build(&market, SwapSide::Sell, SLOT, UNIX);
        let q = ladder.quote(0);
        assert!(q.filled);
        assert_eq!((q.in_amount, q.out_amount, q.legs), (0, 0, 0));
        assert!(ladder.spot().is_some(), "the fixture book must rest bids");
        assert_eq!(q.marginal, ladder.spot());

        let empty = TakeLadder::new(SwapSide::Buy);
        assert_eq!(empty.spot(), None);
        assert_eq!(empty.quote(5), LadderQuote::empty());
    }

    /// A non-zero input that fills no leg (a one-atom budget that cannot buy
    /// one output atom) still carries the spot level, so a non-empty book
    /// never reports a zero rate, and that rate is at least the rate of any
    /// larger quote that fills.
    #[test]
    fn unfilled_dust_carries_the_spot_level() {
        let mut rng = Rng(0x6475_7374);
        let mut unfilled = 0usize;
        for _ in 0..200 {
            let data = random_market(&mut rng);
            let market = MarketView::load(&data).unwrap();
            for side in [SwapSide::Buy, SwapSide::Sell] {
                let ladder = TakeLadder::build(&market, side, SLOT, UNIX);
                let Some(spot) = ladder.spot() else {
                    continue;
                };
                let dust = ladder.quote(1);
                if dust.legs > 0 {
                    continue;
                }
                unfilled += 1;
                assert!(!dust.filled);
                assert_eq!(dust.marginal, Some(spot), "{side:?}");
                let big = ladder.quote(1 << 30);
                if let Some(level) = big.marginal.filter(|_| big.legs > 0) {
                    assert!(ladder.rate_at(level) <= ladder.rate_at(spot), "{side:?}");
                }
            }
        }
        assert!(unfilled > 20, "only {unfilled} unfilled dust quotes");
    }

    /// Over a fillable range the marginal rate is positive and never rises,
    /// and each chord between two quotes sits between the rates at its
    /// ends: the pricing contract a router such as Titan checks.
    ///
    /// The slack is two output atoms (two floors), plus, for each full leg the
    /// interval crosses, one input atom's worth of output and one fee atom. A
    /// full leg's input is floored (`quote_for_base` on a Buy, `base_for_quote`
    /// on a Sell), so its realized rate beats the level price by up to one
    /// input atom. That is the engine's exact arithmetic, which the quote must
    /// match, so no reported price can absorb it. Titan's suite allows the two
    /// atoms only; where one input atom buys many output atoms, an interval
    /// crossing a level boundary can exceed it.
    /// `docs/interface/venues-and-integrators.md` records the limit.
    #[test]
    fn marginal_rate_brackets_every_chord() {
        let mut rng = Rng(0x006d_7674);
        for _ in 0..200 {
            let data = random_market(&mut rng);
            let market = MarketView::load(&data).unwrap();
            for side in [SwapSide::Buy, SwapSide::Sell] {
                let ladder = TakeLadder::build(&market, side, SLOT, UNIX);
                let mut points: Vec<u64> = (0..64)
                    .map(|_| 1 + (rng.next() >> (24 + rng.below(40))))
                    .collect();
                points.sort_unstable();
                points.dedup();
                let quotes: Vec<(u64, LadderQuote)> = points
                    .into_iter()
                    .map(|a| (a, ladder.quote(a)))
                    .filter(|(_, q)| q.filled && q.out_amount > 0)
                    .collect();
                for pair in quotes.windows(2) {
                    let ((a, qa), (b, qb)) = (pair[0], pair[1]);
                    let (ra, rb) = (
                        ladder.rate_at(qa.marginal.unwrap()),
                        ladder.rate_at(qb.marginal.unwrap()),
                    );
                    assert!(ra > 0.0 && rb > 0.0);
                    assert!(rb <= ra, "{side:?} rate rose on [{a}, {b}]");
                    assert!(qb.out_amount >= qa.out_amount, "{side:?} output fell");
                    let chord = (qb.out_amount - qa.out_amount) as f64 / (b - a) as f64;
                    let crossed = (qb.legs - qa.legs) as f64;
                    let slack = (2.0 + crossed * (ra + 1.0)) / (b - a) as f64;
                    let rel = 1e-5;
                    assert!(
                        chord <= ra * (1.0 + rel) + slack,
                        "{side:?} chord {chord} above left rate {ra} on [{a}, {b}]: \
                         out {} -> {}, legs {} -> {}",
                        qa.out_amount,
                        qb.out_amount,
                        qa.legs,
                        qb.legs
                    );
                    assert!(
                        chord >= rb * (1.0 - rel) - 2.0 / (b - a) as f64,
                        "{side:?} chord {chord} below right rate {rb} on [{a}, {b}]"
                    );
                }
            }
        }
    }
}
