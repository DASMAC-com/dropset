//! An exchange's order book as the node holds it: the rules an order must
//! meet, the price levels on each side, and the checks a copy passes before
//! it is held (`docs/node/model.md`, "The model").

use std::fmt;
use std::sync::Arc;

use super::{
    Amount, CostState, Costs, FeeCharge, FeeRounding, FeeSide, Fill, MarketId, MinUnit,
    PartialReason, Quote, QuoteAnswer, QuoteError, QuoteRequest, Side, Specified, StateVersion,
    UnixMicros, VenueFee,
};
use crate::orca::snapshot::WhirlpoolSnapshot;

/// The highest power of ten a level's value may be scaled by.
const MAX_SCALE: i16 = 19;
/// The lowest power of ten a level's value may be scaled by.
const MIN_SCALE: i16 = -38;

/// The rules an exchange sets on the size of an order in one market.
///
/// The largest order and the price step are left out on purpose.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct OrderRules {
    /// An order's size is a multiple of this, in base units. Above zero.
    pub size_step: Amount,
    /// The smallest order, in base units. Zero means the exchange states
    /// none.
    pub min_size: Amount,
    /// The smallest order by value, in quote units, before any fee. `None`
    /// where the exchange has none.
    pub min_value: Option<Amount>,
}

/// One price on one side of the book.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Level {
    /// The price, in ticks.
    pub price: u64,
    /// The size resting at it, in base units.
    pub size: Amount,
}

/// Everything a [`BookSnapshot`] is built from, as plain fields.
#[derive(Clone, Debug)]
pub struct BookParts {
    /// The market the book is for.
    pub market: MarketId,
    /// The label on this copy.
    pub version: StateVersion,
    /// The exchange's own time on the last message applied.
    pub venue_time: Option<UnixMicros>,
    /// When the node received that message.
    pub received: UnixMicros,
    /// A price is its ticks divided by ten to this power, in whole quote per
    /// one whole base.
    pub price_decimals: u8,
    /// The rules an order must meet.
    pub rules: OrderRules,
    /// The decimals this exchange counts sizes in for this market.
    pub base_decimals: u8,
    /// The decimals this exchange counts costs in for this market.
    pub quote_decimals: u8,
    /// The bids, best (highest) first.
    pub bids: Vec<Level>,
    /// The asks, best (lowest) first.
    pub asks: Vec<Level>,
    /// The depth subscribed to, where the exchange sends only that many
    /// levels a side; `None` where it sends the whole book.
    pub depth_limit: Option<u16>,
}

/// Why a book cannot be built. When more than one applies, the one given
/// is the first found: the rules, then the scale, then the bids' levels in
/// the order declared here, then the asks' levels the same way, and
/// `Crossed` last.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum BookError {
    /// The size step is zero.
    BadRules,
    /// The power of ten a level's value is scaled by is above 19 or below
    /// -38.
    BadScale,
    /// A level's price is zero.
    ZeroPrice,
    /// A level's size is zero.
    ZeroSize,
    /// The bids are not strictly falling in price, or the asks not strictly
    /// rising.
    Unsorted,
    /// The best bid is at or above the best ask.
    Crossed,
}

impl fmt::Display for BookError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            BookError::BadRules => "the size step is zero",
            BookError::BadScale => "the book's decimals give a scale out of range",
            BookError::ZeroPrice => "a level's price is zero",
            BookError::ZeroSize => "a level's size is zero",
            BookError::Unsorted => "a side's levels are not strictly in order",
            BookError::Crossed => "the best bid is at or above the best ask",
        })
    }
}

impl std::error::Error for BookError {}

/// The power of ten a level's size times its price is scaled by to give
/// its value in quote units.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Scale {
    /// Multiply by this power of ten.
    Up(u128),
    /// Divide by this power of ten.
    Down(u128),
}

impl Scale {
    /// The scale for `e = quote_decimals - base_decimals - price_decimals`,
    /// or `None` when `e` is above 19 or below -38.
    fn new(price_decimals: u8, base_decimals: u8, quote_decimals: u8) -> Option<Scale> {
        let e = i16::from(quote_decimals)
            .checked_sub(i16::from(base_decimals))?
            .checked_sub(i16::from(price_decimals))?;
        if !(MIN_SCALE..=MAX_SCALE).contains(&e) {
            return None;
        }
        let factor = 10_u128.checked_pow(u32::from(e.unsigned_abs()))?;
        Some(if e < 0 {
            Scale::Down(factor)
        } else {
            Scale::Up(factor)
        })
    }

    /// What `size` base at `price` is worth in quote units: `size × price`
    /// times or over the power of ten, exact when it multiplies and rounded
    /// as `rounding` says when it divides. `Overflow` past 128 bits.
    fn value(self, price: u64, size: Amount, rounding: Rounding) -> Result<Amount, QuoteError> {
        let price = u128::from(price);
        match (self, rounding) {
            (Scale::Up(factor), _) => price
                .checked_mul(factor)
                .and_then(|per_unit| size.mul_div_down(per_unit, 1)),
            (Scale::Down(factor), Rounding::Down) => size.mul_div_down(price, factor),
            (Scale::Down(factor), Rounding::Up) => size.mul_div_up(price, factor),
        }
        .ok_or(QuoteError::Overflow)
    }

    /// The most base at `price` whose value, rounded up, is at most
    /// `budget`; `None` when that is past 128 bits, more than any level.
    fn most_within(self, price: u64, budget: Amount) -> Option<Amount> {
        let price = u128::from(price);
        match self {
            // Never reached while the scale is at most 10^19, since a u64
            // price times that fits; a unit worth more would fit no budget.
            Scale::Up(factor) => match price.checked_mul(factor) {
                Some(per_unit) => budget.mul_div_down(1, per_unit),
                None => Some(Amount::ZERO),
            },
            // ⌈t × price ÷ f⌉ ≤ budget exactly when t × price ≤ budget × f.
            Scale::Down(factor) => budget.mul_div_down(factor, price),
        }
    }

    /// The least base at `price` whose value, rounded down, is at least
    /// `target`; `None` when that is past 128 bits, more than any level.
    fn least_reaching(self, price: u64, target: Amount) -> Option<Amount> {
        let price = u128::from(price);
        match self {
            // Never reached while the scale is at most 10^19, since a u64
            // price times that fits; a unit worth more would cover any target.
            Scale::Up(factor) => match price.checked_mul(factor) {
                Some(per_unit) => target.mul_div_up(1, per_unit),
                None if target.is_zero() => Some(Amount::ZERO),
                None => Some(Amount(1)),
            },
            // ⌊t × price ÷ f⌋ ≥ target exactly when t × price ≥ target × f.
            Scale::Down(factor) => target.mul_div_up(factor, price),
        }
    }
}

/// Which way a level's value is rounded when the scale divides: always
/// against the taker.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Rounding {
    /// The taker receives quote: a sale into the bids.
    Down,
    /// The taker pays quote: a purchase from the asks.
    Up,
}

/// What a walk over one side of the book settles on, before any fee or
/// minimum.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
struct Walk {
    /// The base amount taken: a whole number of size steps, never above
    /// the side's reach, and possibly zero.
    order: Amount,
    /// The order's value in quote units, each level rounded on its own.
    value: Amount,
    /// How many levels the order touched.
    levels: usize,
    /// Whether the side was the limit: its reach was less than the base
    /// asked for, all of it cost less than the budget, or the order is worth
    /// less than the target. Rounding to the size step is never running out.
    ran_out: bool,
}

/// A book's answer to a quote, with the venue's fee applied.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct BookQuote {
    /// What the taker gives, with the fee when it is paid on this side.
    pub amount_in: Amount,
    /// What the taker receives, less the fee when it is paid on this side.
    pub amount_out: Amount,
    /// The fee, already inside the amount it names.
    pub fee: FeeCharge,
    /// Whether the book met the whole request.
    pub fill: Fill,
    /// How many levels the order touched.
    pub steps: u32,
}

/// One copy of an exchange's order book, checked when built.
///
/// Its fields are private, so one can be made only by [`BookSnapshot::new`].
#[derive(Clone, Debug)]
pub struct BookSnapshot {
    market: MarketId,
    version: StateVersion,
    venue_time: Option<UnixMicros>,
    received: UnixMicros,
    price_decimals: u8,
    rules: OrderRules,
    base_decimals: u8,
    quote_decimals: u8,
    bids: Arc<[Level]>,
    asks: Arc<[Level]>,
    depth_limit: Option<u16>,
    scale: Scale,
}

impl BookSnapshot {
    /// Builds a snapshot, or says why the parts are refused.
    ///
    /// The rules are checked first, then the scale, then the bids and then
    /// the asks, each side for a zero price, then a zero size, then its
    /// order, and last whether the book is crossed. A
    /// level's size need not be a multiple of the size step, and a side may
    /// be longer than `depth_limit`.
    pub fn new(parts: BookParts) -> Result<BookSnapshot, BookError> {
        if parts.rules.size_step.is_zero() {
            return Err(BookError::BadRules);
        }
        let scale = Scale::new(
            parts.price_decimals,
            parts.base_decimals,
            parts.quote_decimals,
        )
        .ok_or(BookError::BadScale)?;
        check_side(&parts.bids, |better, worse| better > worse)?;
        check_side(&parts.asks, |better, worse| better < worse)?;
        if let (Some(bid), Some(ask)) = (parts.bids.first(), parts.asks.first()) {
            if bid.price >= ask.price {
                return Err(BookError::Crossed);
            }
        }
        Ok(BookSnapshot {
            market: parts.market,
            version: parts.version,
            venue_time: parts.venue_time,
            received: parts.received,
            price_decimals: parts.price_decimals,
            rules: parts.rules,
            base_decimals: parts.base_decimals,
            quote_decimals: parts.quote_decimals,
            bids: parts.bids.into(),
            asks: parts.asks.into(),
            depth_limit: parts.depth_limit,
            scale,
        })
    }

    /// The market the book is for.
    pub fn market(&self) -> &MarketId {
        &self.market
    }

    /// The label on this copy.
    pub fn version(&self) -> StateVersion {
        self.version
    }

    /// The exchange's own time on the last message applied.
    pub fn venue_time(&self) -> Option<UnixMicros> {
        self.venue_time
    }

    /// When the node received that message.
    pub fn received(&self) -> UnixMicros {
        self.received
    }

    /// A price is its ticks divided by ten to this power.
    pub fn price_decimals(&self) -> u8 {
        self.price_decimals
    }

    /// The rules an order must meet.
    pub fn rules(&self) -> OrderRules {
        self.rules
    }

    /// The decimals sizes are counted in.
    pub fn base_decimals(&self) -> u8 {
        self.base_decimals
    }

    /// The decimals costs are counted in.
    pub fn quote_decimals(&self) -> u8 {
        self.quote_decimals
    }

    /// The bids, best (highest) first.
    pub fn bids(&self) -> &[Level] {
        &self.bids
    }

    /// The asks, best (lowest) first.
    pub fn asks(&self) -> &[Level] {
        &self.asks
    }

    /// Both level lists, bids then asks, shared with this copy and not
    /// copied.
    pub fn levels(&self) -> (Arc<[Level]>, Arc<[Level]>) {
        (Arc::clone(&self.bids), Arc::clone(&self.asks))
    }

    /// The depth subscribed to, or `None` where the whole book is sent.
    pub fn depth_limit(&self) -> Option<u16> {
        self.depth_limit
    }

    /// The best `n` bids, then the best `n` asks, lent rather than copied.
    /// A side shorter than `n` gives all it has.
    pub fn top(&self, n: usize) -> (&[Level], &[Level]) {
        (first(&self.bids, n), first(&self.asks, n))
    }

    /// Answers `req` with `fee` applied: what the taker gives and receives,
    /// the fee, whether the book ran out and how many levels it took. Pure:
    /// it reads no clock and never panics.
    ///
    /// The fee is worked out once, on the traded amount of the token it is
    /// paid in. A fee on the fixed end moves the walk's input: a budget
    /// shrinks to leave room for it, a target grows to net it. The minimums apply to the order and its value before
    /// any fee. The errors come in the order `ZeroAmount`, `EmptyBook`,
    /// `BelowMinimum`, `Overflow`, save a sum that does not fit before a
    /// minimum can be judged, which is `Overflow`.
    pub fn quote_with(&self, req: &QuoteRequest, fee: &VenueFee) -> Result<BookQuote, QuoteError> {
        let (requested, exact_in) = match req.amount {
            Specified::ExactIn(amount) => (amount, true),
            Specified::ExactOut(amount) => (amount, false),
        };
        if requested.is_zero() {
            return Err(QuoteError::ZeroAmount);
        }
        let (side, unit_in, unit_out) = match req.side {
            Side::SellBase => (&self.bids, MinUnit::Base, MinUnit::Quote),
            Side::BuyBase => (&self.asks, MinUnit::Quote, MinUnit::Base),
        };
        if side.is_empty() {
            return Err(QuoteError::EmptyBook);
        }
        let of = fee.paid_in.side_for(req.side);
        let rate = fee.rate;
        let down = fee.rounds == FeeRounding::Down;
        let given = match (exact_in, of, down) {
            (true, FeeSide::Input, false) => rate.value_within(requested),
            (true, FeeSide::Input, true) => rate.value_within_down(requested),
            (false, FeeSide::Output, false) => {
                rate.value_to_net(requested).ok_or(QuoteError::Overflow)?
            }
            (false, FeeSide::Output, true) => rate
                .value_to_net_down(requested)
                .ok_or(QuoteError::Overflow)?,
            _ => requested,
        };
        let walk = match (req.side, exact_in) {
            (Side::SellBase, true) => self.walk_sell_base(given),
            (Side::BuyBase, false) => self.walk_buy_base(given),
            (Side::BuyBase, true) => self.walk_buy_quote(given),
            (Side::SellBase, false) => self.walk_sell_quote(given),
        }?;
        self.check_minimums(&walk)?;
        let (traded_in, traded_out) = match req.side {
            Side::SellBase => (walk.order, walk.value),
            Side::BuyBase => (walk.value, walk.order),
        };
        let charged = match of {
            FeeSide::Input => traded_in,
            FeeSide::Output => traded_out,
        };
        let amount = if down {
            rate.of_down(charged)
        } else {
            rate.of_up(charged)
        };
        let (amount_in, amount_out) = match of {
            FeeSide::Input => (traded_in.checked_add(amount), traded_out),
            // Never short: the rate is at most 100%, so the fee is at most
            // the amount it is taken from.
            FeeSide::Output => (
                Some(traded_in),
                traded_out.checked_sub(amount).unwrap_or(Amount::ZERO),
            ),
        };
        let nothing = |unit| QuoteError::BelowMinimum {
            min: Amount(1),
            unit,
        };
        if amount_in == Some(Amount::ZERO) {
            return Err(nothing(unit_in));
        }
        if amount_out.is_zero() {
            return Err(nothing(unit_out));
        }
        let amount_in = amount_in.ok_or(QuoteError::Overflow)?;
        let fill = if !walk.ran_out {
            Fill::Full
        } else if self
            .depth_limit
            .is_some_and(|limit| side.len() >= usize::from(limit))
        {
            Fill::Partial(PartialReason::DepthLimit)
        } else {
            Fill::Partial(PartialReason::BookExhausted)
        };
        Ok(BookQuote {
            amount_in,
            amount_out,
            fee: FeeCharge {
                amount,
                of,
                rate,
                source: fee.source,
                observed: fee.observed,
            },
            fill,
            steps: u32::try_from(walk.levels).map_err(|_| QuoteError::Overflow)?,
        })
    }

    /// Refuses an order under the smallest size, then one whose value is
    /// under the smallest value. Each `min` is the smallest order that
    /// passes; where a smallest size stepped up passes 128 bits, no order
    /// passes, and `min` is the largest multiple of the step.
    fn check_minimums(&self, walk: &Walk) -> Result<(), QuoteError> {
        let rules = self.rules;
        if walk.order.is_zero() || walk.order < rules.min_size {
            let min = step_up(rules.min_size, rules.size_step)
                .unwrap_or_else(|| step_down(Amount(u128::MAX), rules.size_step));
            return Err(QuoteError::BelowMinimum {
                min: min.max(rules.size_step),
                unit: MinUnit::Base,
            });
        }
        match rules.min_value {
            Some(min) if walk.value < min => Err(QuoteError::BelowMinimum {
                min,
                unit: MinUnit::Quote,
            }),
            _ => Ok(()),
        }
    }

    /// Selling `base` into the bids: `base` stepped down, or the reach if
    /// that is less, when the side ran out.
    fn walk_sell_base(&self, base: Amount) -> Result<Walk, QuoteError> {
        let step = self.rules.size_step;
        let reach = step_down(depth(&self.bids)?, step);
        let wanted = step_down(base, step);
        let order = wanted.min(reach);
        self.take(&self.bids, order, Rounding::Down, reach < wanted)
    }

    /// Buying `base` from the asks: `base` stepped up, or the reach if that
    /// is less, when the side ran out.
    fn walk_buy_base(&self, base: Amount) -> Result<Walk, QuoteError> {
        let step = self.rules.size_step;
        let reach = step_down(depth(&self.asks)?, step);
        let (order, ran_out) = within_reach(step_up(base, step), reach);
        self.take(&self.asks, order, Rounding::Up, ran_out)
    }

    /// Buying from the asks for a value of at most `budget`: the most base
    /// it pays for, stepped down. The side ran out if all of it costs less
    /// than `budget`.
    fn walk_buy_quote(&self, budget: Amount) -> Result<Walk, QuoteError> {
        let mut left = budget;
        let mut base = Amount::ZERO;
        let mut covered = false;
        for level in self.asks.iter() {
            let cost = self.scale.value(level.price, level.size, Rounding::Up)?;
            let part = match left.checked_sub(cost) {
                Some(rest) => {
                    left = rest;
                    level.size
                }
                None => {
                    covered = true;
                    self.scale
                        .most_within(level.price, left)
                        .map_or(level.size, |most| most.min(level.size))
                }
            };
            base = base.checked_add(part).ok_or(QuoteError::Overflow)?;
            if covered {
                break;
            }
        }
        let order = step_down(base, self.rules.size_step);
        let ran_out = !covered && !left.is_zero();
        self.take(&self.asks, order, Rounding::Up, ran_out)
    }

    /// Selling into the bids for a value of at least `target`: the least
    /// base they pay that for, stepped up, or the reach if that is less.
    /// The side ran out if the order's value is under `target`.
    fn walk_sell_quote(&self, target: Amount) -> Result<Walk, QuoteError> {
        let mut missing = target;
        let mut base = Amount::ZERO;
        let mut depth = Amount::ZERO;
        let mut covered = false;
        for level in self.bids.iter() {
            depth = depth.checked_add(level.size).ok_or(QuoteError::Overflow)?;
            if covered {
                continue;
            }
            let worth = self.scale.value(level.price, level.size, Rounding::Down)?;
            let part = match missing.checked_sub(worth) {
                Some(rest) if !rest.is_zero() => {
                    missing = rest;
                    level.size
                }
                _ => {
                    covered = true;
                    self.scale
                        .least_reaching(level.price, missing)
                        .map_or(level.size, |least| least.min(level.size))
                }
            };
            base = base.checked_add(part).ok_or(QuoteError::Overflow)?;
        }
        let step = self.rules.size_step;
        let (order, _) = within_reach(step_up(base, step), step_down(depth, step));
        let walk = self.take(&self.bids, order, Rounding::Down, false)?;
        Ok(Walk {
            ran_out: walk.value < target,
            ..walk
        })
    }

    /// Takes `order` from `side`, best level first: each level whole until
    /// the last, which gives what is still missing, each valued on its own.
    /// The order is never above the side's depth.
    fn take(
        &self,
        side: &[Level],
        order: Amount,
        rounding: Rounding,
        ran_out: bool,
    ) -> Result<Walk, QuoteError> {
        let mut missing = order;
        let mut value = Amount::ZERO;
        let mut levels = 0;
        for (touched, level) in (1..).zip(side) {
            if missing.is_zero() {
                break;
            }
            let part = level.size.min(missing);
            let worth = self.scale.value(level.price, part, rounding)?;
            value = value.checked_add(worth).ok_or(QuoteError::Overflow)?;
            // Never short: `part` is at most `missing`.
            missing = missing.checked_sub(part).unwrap_or(Amount::ZERO);
            levels = touched;
        }
        Ok(Walk {
            order,
            value,
            levels,
            ran_out,
        })
    }
}

/// The first `n` levels of a side, or all of it when it is shorter.
fn first(side: &[Level], n: usize) -> &[Level] {
    side.get(..n).unwrap_or(side)
}

/// The sum of a side's sizes; `Overflow` past 128 bits.
fn depth(side: &[Level]) -> Result<Amount, QuoteError> {
    side.iter().try_fold(Amount::ZERO, |sum, level| {
        sum.checked_add(level.size).ok_or(QuoteError::Overflow)
    })
}

/// `amount` rounded down to a multiple of `step`, which is above zero.
fn step_down(amount: Amount, step: Amount) -> Amount {
    // The fallback is never reached: the step is not zero and the result
    // is at most `amount`.
    amount
        .mul_div_down(1, step.0)
        .and_then(|steps| steps.mul_div_down(step.0, 1))
        .unwrap_or(Amount::ZERO)
}

/// `amount` rounded up to a multiple of `step`, which is above zero; `None`
/// past 128 bits.
fn step_up(amount: Amount, step: Amount) -> Option<Amount> {
    amount
        .mul_div_up(1, step.0)
        .and_then(|steps| steps.mul_div_down(step.0, 1))
}

/// The order wanted, or the reach if that is less, and whether the reach
/// was the lesser. A `wanted` of `None` is past 128 bits, beyond any reach.
fn within_reach(wanted: Option<Amount>, reach: Amount) -> (Amount, bool) {
    match wanted {
        Some(wanted) if wanted <= reach => (wanted, false),
        _ => (reach, true),
    }
}

/// Checks one side: no zero price, then no zero size, then each price
/// strictly behind the one before it, as `ahead` judges.
fn check_side(side: &[Level], ahead: impl Fn(u64, u64) -> bool) -> Result<(), BookError> {
    if side.iter().any(|level| level.price == 0) {
        return Err(BookError::ZeroPrice);
    }
    if side.iter().any(|level| level.size.is_zero()) {
        return Err(BookError::ZeroSize);
    }
    let sorted = side.windows(2).all(|pair| match pair {
        [better, worse] => ahead(better.price, worse.price),
        _ => true,
    });
    if sorted {
        Ok(())
    } else {
        Err(BookError::Unsorted)
    }
}

/// A copy of one market's state, whatever kind of venue it comes from.
#[derive(Clone, Debug)]
#[expect(
    clippy::large_enum_variant,
    reason = "a snapshot is held behind an `Arc`, so the larger book costs no copy"
)]
pub enum Snapshot {
    /// An exchange's order book.
    Book(BookSnapshot),
    /// A pool on a chain, of whichever kind. Shared, so a sample holds the
    /// live copy and not a clone of it.
    Pool(Arc<PoolSnapshot>),
}

/// A copy of one pool, by the pool's kind.
#[derive(Clone, Debug)]
pub enum PoolSnapshot {
    /// An Orca Whirlpool.
    Whirlpool(WhirlpoolSnapshot),
}

impl PoolSnapshot {
    /// The base token's decimals.
    pub fn base_decimals(&self) -> u8 {
        match self {
            PoolSnapshot::Whirlpool(pool) => pool.base_decimals(),
        }
    }

    /// The quote token's decimals.
    pub fn quote_decimals(&self) -> u8 {
        match self {
            PoolSnapshot::Whirlpool(pool) => pool.quote_decimals(),
        }
    }

    /// The bytes the copy holds on the heap, as its kind counts them.
    pub fn heap_len(&self) -> usize {
        match self {
            PoolSnapshot::Whirlpool(pool) => pool.heap_len(),
        }
    }
}

impl Quote for PoolSnapshot {
    fn market(&self) -> &MarketId {
        match self {
            PoolSnapshot::Whirlpool(pool) => Quote::market(pool),
        }
    }

    fn version(&self) -> &StateVersion {
        match self {
            PoolSnapshot::Whirlpool(pool) => Quote::version(pool),
        }
    }

    fn received(&self) -> UnixMicros {
        match self {
            PoolSnapshot::Whirlpool(pool) => Quote::received(pool),
        }
    }

    fn venue_time(&self) -> Option<UnixMicros> {
        match self {
            PoolSnapshot::Whirlpool(pool) => Quote::venue_time(pool),
        }
    }

    fn quote(&self, req: &QuoteRequest, costs: &CostState) -> Result<QuoteAnswer, QuoteError> {
        match self {
            PoolSnapshot::Whirlpool(pool) => pool.quote(req, costs),
        }
    }
}

/// A book answers through `quote_with`, with the market's venue fee read
/// from the cost state. The request's `now` is not read.
impl Quote for BookSnapshot {
    fn market(&self) -> &MarketId {
        &self.market
    }

    fn version(&self) -> &StateVersion {
        &self.version
    }

    fn received(&self) -> UnixMicros {
        self.received
    }

    fn venue_time(&self) -> Option<UnixMicros> {
        self.venue_time
    }

    /// The errors come in the order `ZeroAmount`, `FeeUnknown`, then
    /// whatever `quote_with` gives.
    fn quote(&self, req: &QuoteRequest, costs: &CostState) -> Result<QuoteAnswer, QuoteError> {
        let (Specified::ExactIn(amount) | Specified::ExactOut(amount)) = req.amount;
        if amount.is_zero() {
            return Err(QuoteError::ZeroAmount);
        }
        let fee = costs
            .venue_fee(&self.market)
            .ok_or(QuoteError::FeeUnknown)?;
        let answer = self.quote_with(req, &fee)?;
        Ok(QuoteAnswer {
            market: self.market.clone(),
            version: self.version,
            amount_in: answer.amount_in,
            amount_out: answer.amount_out,
            fill: answer.fill,
            venue_fee: answer.fee,
            costs: Costs::NONE,
            steps: answer.steps,
        })
    }
}

impl Quote for Snapshot {
    fn market(&self) -> &MarketId {
        match self {
            Snapshot::Book(book) => Quote::market(book),
            Snapshot::Pool(pool) => Quote::market(pool.as_ref()),
        }
    }

    fn version(&self) -> &StateVersion {
        match self {
            Snapshot::Book(book) => Quote::version(book),
            Snapshot::Pool(pool) => Quote::version(pool.as_ref()),
        }
    }

    fn received(&self) -> UnixMicros {
        match self {
            Snapshot::Book(book) => Quote::received(book),
            Snapshot::Pool(pool) => Quote::received(pool.as_ref()),
        }
    }

    fn venue_time(&self) -> Option<UnixMicros> {
        match self {
            Snapshot::Book(book) => Quote::venue_time(book),
            Snapshot::Pool(pool) => Quote::venue_time(pool.as_ref()),
        }
    }

    fn quote(&self, req: &QuoteRequest, costs: &CostState) -> Result<QuoteAnswer, QuoteError> {
        match self {
            Snapshot::Book(book) => book.quote(req, costs),
            Snapshot::Pool(pool) => pool.quote(req, costs),
        }
    }
}

#[cfg(test)]
#[expect(
    clippy::indexing_slicing,
    clippy::unwrap_used,
    reason = "a test panics to fail"
)]
#[allow(
    clippy::arithmetic_side_effects,
    reason = "the slow reference's arithmetic is plain on purpose"
)]
mod tests {
    use super::super::{FeeRate, FeeSource, FeeToken, Mark};
    use super::*;

    fn level(price: u64, size: u128) -> Level {
        Level {
            price,
            size: Amount(size),
        }
    }

    /// A good book: two bids under two asks, with decimals giving `e` of
    /// 6 - 8 - 2 = -4.
    fn parts() -> BookParts {
        BookParts {
            market: MarketId::parse("coinbase:EURC-USDC").unwrap(),
            version: StateVersion {
                generation: 0,
                count: 3,
                mark: Mark::Sequence(41),
            },
            venue_time: Some(UnixMicros(1_000)),
            received: UnixMicros(1_200),
            price_decimals: 2,
            rules: OrderRules {
                size_step: Amount(100),
                min_size: Amount(0),
                min_value: None,
            },
            base_decimals: 8,
            quote_decimals: 6,
            bids: vec![level(105, 500), level(104, 700)],
            asks: vec![level(107, 300), level(109, 900)],
            depth_limit: Some(50),
        }
    }

    fn build(change: impl FnOnce(&mut BookParts)) -> Result<BookSnapshot, BookError> {
        let mut parts = parts();
        change(&mut parts);
        BookSnapshot::new(parts)
    }

    #[test]
    fn a_good_book_keeps_every_part() {
        let book = build(|_| {}).unwrap();
        let want = parts();
        assert_eq!(book.market(), &want.market);
        assert_eq!(book.version(), want.version);
        assert_eq!(book.venue_time(), want.venue_time);
        assert_eq!(book.received(), want.received);
        assert_eq!(book.price_decimals(), 2);
        assert_eq!(book.rules(), want.rules);
        assert_eq!(book.base_decimals(), 8);
        assert_eq!(book.quote_decimals(), 6);
        assert_eq!(book.bids(), want.bids.as_slice());
        assert_eq!(book.asks(), want.asks.as_slice());
        assert_eq!(book.depth_limit(), Some(50));
        assert_eq!(book.scale, Scale::Down(10_000));
        let held = Snapshot::Book(book);
        assert!(matches!(&held, Snapshot::Book(book) if book.bids().len() == 2));
    }

    #[test]
    fn each_error_has_its_own_text() {
        let errors = [
            BookError::BadRules,
            BookError::BadScale,
            BookError::ZeroPrice,
            BookError::ZeroSize,
            BookError::Unsorted,
            BookError::Crossed,
        ];
        let mut texts: Vec<_> = errors.iter().map(ToString::to_string).collect();
        texts.sort();
        texts.dedup();
        assert_eq!(texts.len(), errors.len());
    }

    #[test]
    fn a_zero_size_step_is_bad_rules() {
        let got = build(|p| p.rules.size_step = Amount(0));
        assert_eq!(got.unwrap_err(), BookError::BadRules);
    }

    #[test]
    fn zero_minimums_are_not_refused() {
        let got = build(|p| {
            p.rules.min_size = Amount(0);
            p.rules.min_value = Some(Amount(0));
        });
        assert!(got.is_ok());
    }

    #[test]
    fn the_scale_is_built_inside_its_range_only() {
        // e = quote - base - price.
        let rows = [
            (0, 0, 19, Some(Scale::Up(10_u128.pow(19)))),
            (0, 0, 20, None),
            (0, 38, 0, Some(Scale::Down(10_u128.pow(38)))),
            (1, 38, 0, None),
            (0, 0, 0, Some(Scale::Up(1))),
            (255, 255, 0, None),
        ];
        for (price, base, quote, want) in rows {
            let got = build(|p| {
                p.price_decimals = price;
                p.base_decimals = base;
                p.quote_decimals = quote;
            });
            match want {
                Some(scale) => assert_eq!(got.unwrap().scale, scale, "{price} {base} {quote}"),
                None => assert_eq!(got.unwrap_err(), BookError::BadScale),
            }
        }
    }

    #[test]
    fn a_zero_price_on_either_side_is_refused() {
        let bid = build(|p| p.bids[1].price = 0);
        let ask = build(|p| p.asks[1].price = 0);
        assert_eq!(bid.unwrap_err(), BookError::ZeroPrice);
        assert_eq!(ask.unwrap_err(), BookError::ZeroPrice);
    }

    #[test]
    fn a_zero_size_on_either_side_is_refused() {
        let bid = build(|p| p.bids[0].size = Amount(0));
        let ask = build(|p| p.asks[1].size = Amount(0));
        assert_eq!(bid.unwrap_err(), BookError::ZeroSize);
        assert_eq!(ask.unwrap_err(), BookError::ZeroSize);
    }

    #[test]
    fn a_side_out_of_order_or_repeating_a_price_is_unsorted() {
        let rows: [fn(&mut BookParts); 4] = [
            |p| p.bids = vec![level(104, 1), level(105, 1)],
            |p| p.bids = vec![level(105, 1), level(105, 1)],
            |p| p.asks = vec![level(109, 1), level(107, 1)],
            |p| p.asks = vec![level(107, 1), level(107, 1)],
        ];
        for change in rows {
            assert_eq!(build(change).unwrap_err(), BookError::Unsorted);
        }
    }

    #[test]
    fn a_best_bid_at_or_above_the_best_ask_is_crossed() {
        let at = build(|p| p.asks[0].price = 105);
        let above = build(|p| p.bids = vec![level(108, 1)]);
        assert_eq!(at.unwrap_err(), BookError::Crossed);
        assert_eq!(above.unwrap_err(), BookError::Crossed);
    }

    #[test]
    fn the_first_error_in_order_is_given() {
        // Rules before scale.
        let got = build(|p| {
            p.rules.size_step = Amount(0);
            p.quote_decimals = 60;
        });
        assert_eq!(got.unwrap_err(), BookError::BadRules);
        // Scale before the levels.
        let got = build(|p| {
            p.quote_decimals = 60;
            p.bids[0].price = 0;
        });
        assert_eq!(got.unwrap_err(), BookError::BadScale);
        // Inside one side, a zero price before a zero size before the order.
        let got = build(|p| p.bids = vec![level(1, 0), level(0, 1), level(5, 1)]);
        assert_eq!(got.unwrap_err(), BookError::ZeroPrice);
        let got = build(|p| p.bids = vec![level(1, 1), level(3, 0)]);
        assert_eq!(got.unwrap_err(), BookError::ZeroSize);
        // The bids before the asks.
        let got = build(|p| {
            p.bids = vec![level(104, 1), level(105, 1)];
            p.asks[0].price = 0;
        });
        assert_eq!(got.unwrap_err(), BookError::Unsorted);
        let got = build(|p| {
            p.bids[0].size = Amount(0);
            p.asks[0].price = 0;
        });
        assert_eq!(got.unwrap_err(), BookError::ZeroSize);
        // Crossed last.
        let got = build(|p| {
            p.bids = vec![level(108, 1)];
            p.asks = vec![level(107, 1), level(106, 1)];
        });
        assert_eq!(got.unwrap_err(), BookError::Unsorted);
    }

    #[test]
    fn a_book_with_an_empty_side_is_built() {
        let rows: [fn(&mut BookParts); 3] = [
            |p| p.bids.clear(),
            |p| p.asks.clear(),
            |p| {
                p.bids.clear();
                p.asks.clear();
            },
        ];
        for change in rows {
            assert!(build(change).is_ok());
        }
    }

    #[test]
    fn a_size_off_the_step_and_a_side_past_the_depth_are_built() {
        let got = build(|p| {
            p.bids[0].size = Amount(150);
            p.depth_limit = Some(1);
        });
        assert!(got.is_ok());
    }

    /// The walks' fixture: base at 8 decimals, quote at 4, prices at 1
    /// decimal, so `e` is -5; a size step of 1,000.
    fn walk_book() -> BookSnapshot {
        build(|p| {
            p.price_decimals = 1;
            p.base_decimals = 8;
            p.quote_decimals = 4;
            p.rules.size_step = Amount(1_000);
            p.bids = vec![
                level(970_005, 50_000_000),
                level(970_000, 120_000_000),
                level(969_990, 12_345),
            ];
            p.asks = vec![level(970_010, 60_000_000), level(970_025, 200_000_000)];
        })
        .unwrap()
    }

    fn walk(order: u128, value: u128, levels: usize, ran_out: bool) -> Walk {
        Walk {
            order: Amount(order),
            value: Amount(value),
            levels,
            ran_out,
        }
    }

    #[test]
    fn the_worked_walks() {
        let book = walk_book();
        let rows = [
            (
                book.walk_sell_base(Amount(80_000_000)),
                walk(80_000_000, 776_002_500, 2, false),
            ),
            (
                book.walk_buy_quote(Amount(997_406_742)),
                walk(102_823_000, 997_399_806, 2, false),
            ),
            (
                book.walk_sell_quote(Amount(601_564_067)),
                walk(62_017_000, 601_567_400, 2, false),
            ),
            (
                book.walk_buy_base(Amount(75_000_000)),
                walk(75_000_000, 727_509_750, 2, false),
            ),
            (
                book.walk_sell_base(Amount(500_000_000)),
                walk(170_012_000, 1_649_118_898, 3, true),
            ),
        ];
        for (got, want) in rows {
            assert_eq!(got.unwrap(), want);
        }
    }

    #[test]
    fn one_level_is_rounded_against_the_taker() {
        let scale = walk_book().scale;
        let size = Amount(12_345);
        assert_eq!(
            scale.value(969_990, size, Rounding::Down),
            Ok(Amount(119_745))
        );
        assert_eq!(
            scale.value(969_990, size, Rounding::Up),
            Ok(Amount(119_746))
        );
    }

    #[test]
    fn a_level_value_matches_a_slow_reference() {
        // The value by repeated addition, then by repeated scaling.
        fn slow(scale: Scale, price: u64, size: u128, rounding: Rounding) -> u128 {
            let mut product = 0_u128;
            for _ in 0..size {
                product += u128::from(price);
            }
            match scale {
                Scale::Up(factor) => (0..factor).map(|_| product).sum(),
                Scale::Down(factor) => {
                    let mut whole = 0;
                    while (whole + 1) * factor <= product {
                        whole += 1;
                    }
                    let exact = whole * factor == product;
                    whole + u128::from(rounding == Rounding::Up && !exact)
                }
            }
        }
        let scales = [
            Scale::Up(1_000),
            Scale::Up(10),
            Scale::Up(1),
            Scale::Down(10),
            Scale::Down(1_000),
        ];
        for scale in scales {
            for price in [1, 7, 999, 1_001] {
                for size in [0, 1, 3, 10, 999, 1_000] {
                    for rounding in [Rounding::Down, Rounding::Up] {
                        let got = scale.value(price, Amount(size), rounding).unwrap();
                        let want = slow(scale, price, size, rounding);
                        assert_eq!(got.0, want, "{scale:?} {price} {size} {rounding:?}");
                    }
                }
            }
        }
    }

    #[test]
    fn a_value_past_128_bits_is_overflow() {
        let top = Amount(u128::MAX);
        assert_eq!(
            Scale::Up(10).value(2, top, Rounding::Down),
            Err(QuoteError::Overflow)
        );
        assert_eq!(
            Scale::Down(10).value(u64::MAX, top, Rounding::Up),
            Err(QuoteError::Overflow)
        );
        let book = build(|p| {
            p.price_decimals = 0;
            p.base_decimals = 0;
            p.quote_decimals = 0;
            p.bids = vec![level(2, u128::MAX), level(1, 1)];
        })
        .unwrap();
        assert_eq!(book.walk_sell_base(top), Err(QuoteError::Overflow));
        assert_eq!(book.walk_sell_quote(top), Err(QuoteError::Overflow));
    }

    #[test]
    fn an_order_is_whole_steps_within_the_reach() {
        let book = walk_book();
        let sell = book.walk_sell_base(Amount(80_000_999)).unwrap();
        assert_eq!(sell.order, Amount(80_000_000));
        let buy = book.walk_buy_base(Amount(75_000_001)).unwrap();
        assert_eq!(buy.order, Amount(75_001_000));
        // Past the asks' 260,000,000: the reach, and the side ran out.
        let buy = book.walk_buy_base(Amount(u128::MAX)).unwrap();
        assert_eq!((buy.order, buy.ran_out), (Amount(260_000_000), true));
        // Just past the reach but stepping down to it is not running out.
        let sell = book.walk_sell_base(Amount(170_012_345)).unwrap();
        assert_eq!((sell.order, sell.ran_out), (Amount(170_012_000), false));
        // A target the bids cannot pay is the reach, short.
        let sell = book.walk_sell_quote(Amount(u128::MAX)).unwrap();
        assert_eq!(
            (sell.order, sell.levels, sell.ran_out),
            (Amount(170_012_000), 3, true)
        );
        // A budget past the whole side buys all of it.
        let buy = book.walk_buy_quote(Amount(u128::MAX)).unwrap();
        assert_eq!(
            (buy.order, buy.levels, buy.ran_out),
            (Amount(260_000_000), 2, true)
        );
    }

    #[test]
    fn a_budget_spent_exactly_has_not_run_out() {
        let book = walk_book();
        // The asks cost 582,006,000 and 1,940,050,000 whole.
        let buy = book.walk_buy_quote(Amount(2_522_056_000)).unwrap();
        assert_eq!(buy, walk(260_000_000, 2_522_056_000, 2, false));
        let sell = book.walk_sell_quote(Amount(485_002_500)).unwrap();
        assert_eq!(sell, walk(50_000_000, 485_002_500, 1, false));
    }

    #[test]
    fn more_in_never_gives_less_out() {
        let book = walk_book();
        let mut last = (Amount::ZERO, Amount::ZERO, Amount::ZERO, Amount::ZERO);
        for n in (0..300_000_000_u128).step_by(777_777) {
            let amount = Amount(n);
            let sold = book.walk_sell_base(amount).unwrap().value;
            let bought = book.walk_buy_quote(amount).unwrap().order;
            let paid = book.walk_buy_base(amount).unwrap().value;
            let given = book.walk_sell_quote(amount).unwrap().order;
            let now = (sold, bought, paid, given);
            assert!(
                sold >= last.0 && bought >= last.1 && paid >= last.2 && given >= last.3,
                "{n}"
            );
            assert!(book.walk_buy_quote(amount).unwrap().value <= amount, "{n}");
            last = now;
        }
    }

    #[test]
    fn an_empty_side_gives_nothing() {
        let book = build(|p| {
            p.bids.clear();
            p.asks.clear();
        })
        .unwrap();
        let some = Amount(1_000);
        assert_eq!(book.walk_sell_base(some), Ok(walk(0, 0, 0, true)));
        assert_eq!(book.walk_buy_base(some), Ok(walk(0, 0, 0, true)));
        assert_eq!(book.walk_buy_quote(some), Ok(walk(0, 0, 0, true)));
        assert_eq!(book.walk_sell_quote(some), Ok(walk(0, 0, 0, true)));
        assert_eq!(book.walk_sell_base(Amount::ZERO), Ok(walk(0, 0, 0, false)));
        assert_eq!(book.walk_buy_quote(Amount::ZERO), Ok(walk(0, 0, 0, false)));
        assert_eq!(book.walk_buy_base(Amount::ZERO), Ok(walk(0, 0, 0, false)));
        assert_eq!(book.walk_sell_quote(Amount::ZERO), Ok(walk(0, 0, 0, false)));
    }

    #[test]
    fn the_walks_on_a_scale_that_multiplies() {
        // e = 2 - 0 - 0 = 2: a unit at price p is worth 100 × p, exactly.
        let book = build(|p| {
            p.price_decimals = 0;
            p.base_decimals = 0;
            p.quote_decimals = 2;
            p.rules.size_step = Amount(1);
            p.bids = vec![level(5, 10), level(4, 10)];
            p.asks = vec![level(6, 10), level(7, 10)];
        })
        .unwrap();
        assert_eq!(book.scale, Scale::Up(100));
        // 10 at 600 is 6,000; 1,450 more buys 2 at 700 (1,400).
        assert_eq!(
            book.walk_buy_quote(Amount(7_450)),
            Ok(walk(12, 7_400, 2, false))
        );
        // 5,000 from the first bid; 1 at 400 covers the 300 still missing.
        assert_eq!(
            book.walk_sell_quote(Amount(5_300)),
            Ok(walk(11, 5_400, 2, false))
        );
        assert_eq!(
            book.walk_sell_base(Amount(12)),
            Ok(walk(12, 5_800, 2, false))
        );
        assert_eq!(
            book.walk_buy_base(Amount(25)),
            Ok(walk(20, 13_000, 2, true))
        );
    }

    #[test]
    fn top_lends_at_most_n_levels_a_side() {
        let book = build(|p| p.asks.truncate(1)).unwrap();
        let (bids, asks) = book.top(0);
        assert!(bids.is_empty() && asks.is_empty());
        let (bids, asks) = book.top(1);
        assert_eq!((bids, asks), (&book.bids()[..1], book.asks()));
        let (bids, asks) = book.top(2);
        assert_eq!((bids, asks), (book.bids(), book.asks()));
        let (bids, asks) = book.top(9);
        assert_eq!((bids, asks), (book.bids(), book.asks()));
    }

    /// The quote's fixture: the walks' book with a smallest size of 10,000
    /// and a smallest value of 200,000, holding the whole book.
    fn quote_book() -> BookSnapshot {
        let book = walk_book();
        let mut parts = book_parts(&book);
        parts.rules.min_size = Amount(10_000);
        parts.rules.min_value = Some(Amount(200_000));
        parts.depth_limit = None;
        BookSnapshot::new(parts).unwrap()
    }

    /// A snapshot's parts back, to build a changed copy.
    fn book_parts(book: &BookSnapshot) -> BookParts {
        BookParts {
            market: book.market.clone(),
            version: book.version,
            venue_time: book.venue_time,
            received: book.received,
            price_decimals: book.price_decimals,
            rules: book.rules,
            base_decimals: book.base_decimals,
            quote_decimals: book.quote_decimals,
            bids: book.bids.to_vec(),
            asks: book.asks.to_vec(),
            depth_limit: book.depth_limit,
        }
    }

    /// The agreed fee: 2,600,000 ppb, in `paid_in`, rounded as `rounds`.
    fn fee(paid_in: FeeToken, rounds: FeeRounding) -> VenueFee {
        VenueFee {
            rate: FeeRate::from_ppb(2_600_000).unwrap(),
            paid_in,
            rounds,
            source: FeeSource::Setting,
            observed: UnixMicros(77),
        }
    }

    fn request(side: Side, exact_in: bool, amount: u128) -> QuoteRequest {
        QuoteRequest {
            side,
            amount: if exact_in {
                Specified::ExactIn(Amount(amount))
            } else {
                Specified::ExactOut(Amount(amount))
            },
            now: UnixMicros(99),
        }
    }

    fn quote(
        book: &BookSnapshot,
        side: Side,
        exact_in: bool,
        amount: u128,
        fee: &VenueFee,
    ) -> Result<BookQuote, QuoteError> {
        book.quote_with(&request(side, exact_in, amount), fee)
    }

    /// The answer a worked example states, with the fee's other fields
    /// copied from `with`.
    fn answer(
        amounts: (u128, u128),
        charged: u128,
        of: FeeSide,
        fill: Fill,
        steps: u32,
        with: &VenueFee,
    ) -> BookQuote {
        BookQuote {
            amount_in: Amount(amounts.0),
            amount_out: Amount(amounts.1),
            fee: FeeCharge {
                amount: Amount(charged),
                of,
                rate: with.rate,
                source: with.source,
                observed: with.observed,
            },
            fill,
            steps,
        }
    }

    #[test]
    fn the_worked_quotes() {
        let book = quote_book();
        let up = fee(FeeToken::Quote, FeeRounding::Up);
        let in_base = fee(FeeToken::Base, FeeRounding::Up);
        let down = fee(FeeToken::Quote, FeeRounding::Down);
        let rows = [
            // E1
            (
                quote(&book, Side::SellBase, true, 80_000_000, &up),
                answer(
                    (80_000_000, 773_984_893),
                    2_017_607,
                    FeeSide::Output,
                    Fill::Full,
                    2,
                    &up,
                ),
            ),
            // E2
            (
                quote(&book, Side::BuyBase, true, 1_000_000_000, &up),
                answer(
                    (999_993_046, 102_823_000),
                    2_593_240,
                    FeeSide::Input,
                    Fill::Full,
                    2,
                    &up,
                ),
            ),
            // E3
            (
                quote(&book, Side::SellBase, false, 600_000_000, &up),
                answer(
                    (62_017_000, 600_003_324),
                    1_564_076,
                    FeeSide::Output,
                    Fill::Full,
                    2,
                    &up,
                ),
            ),
            // E4
            (
                quote(&book, Side::BuyBase, false, 75_000_000, &up),
                answer(
                    (729_401_276, 75_000_000),
                    1_891_526,
                    FeeSide::Input,
                    Fill::Full,
                    2,
                    &up,
                ),
            ),
            // E5
            (
                quote(&book, Side::SellBase, true, 80_000_000, &in_base),
                answer(
                    (79_999_460, 773_984_900),
                    207_460,
                    FeeSide::Input,
                    Fill::Full,
                    2,
                    &in_base,
                ),
            ),
            // E6
            (
                quote(&book, Side::SellBase, true, 80_000_000, &down),
                answer(
                    (80_000_000, 773_984_894),
                    2_017_606,
                    FeeSide::Output,
                    Fill::Full,
                    2,
                    &down,
                ),
            ),
            // E8
            (
                quote(&book, Side::SellBase, true, 500_000_000, &up),
                answer(
                    (170_012_000, 1_644_831_188),
                    4_287_710,
                    FeeSide::Output,
                    Fill::Partial(PartialReason::BookExhausted),
                    3,
                    &up,
                ),
            ),
        ];
        for (got, want) in rows {
            assert_eq!(got, Ok(want));
        }
    }

    #[test]
    fn a_side_as_long_as_the_depth_limit_ran_out_at_it() {
        // E9
        let mut parts = book_parts(&quote_book());
        parts.depth_limit = Some(3);
        let book = BookSnapshot::new(parts).unwrap();
        let up = fee(FeeToken::Quote, FeeRounding::Up);
        let want = answer(
            (170_012_000, 1_644_831_188),
            4_287_710,
            FeeSide::Output,
            Fill::Partial(PartialReason::DepthLimit),
            3,
            &up,
        );
        assert_eq!(
            quote(&book, Side::SellBase, true, 500_000_000, &up),
            Ok(want)
        );
    }

    #[test]
    fn an_order_under_a_minimum_is_refused() {
        let book = quote_book();
        let up = fee(FeeToken::Quote, FeeRounding::Up);
        // E10
        for amount in [5_000, 500] {
            assert_eq!(
                quote(&book, Side::SellBase, true, amount, &up),
                Err(QuoteError::BelowMinimum {
                    min: Amount(10_000),
                    unit: MinUnit::Base,
                })
            );
        }
        // E11
        assert_eq!(
            quote(&book, Side::SellBase, true, 20_000, &up),
            Err(QuoteError::BelowMinimum {
                min: Amount(200_000),
                unit: MinUnit::Quote,
            })
        );
    }

    #[test]
    fn a_zero_request_and_an_empty_side_are_refused() {
        // E12
        let up = fee(FeeToken::Quote, FeeRounding::Up);
        let book = quote_book();
        for (side, exact_in) in all_requests() {
            assert_eq!(
                quote(&book, side, exact_in, 0, &up),
                Err(QuoteError::ZeroAmount)
            );
        }
        let mut parts = book_parts(&book);
        parts.asks.clear();
        let no_asks = BookSnapshot::new(parts).unwrap();
        for exact_in in [true, false] {
            assert_eq!(
                quote(&no_asks, Side::BuyBase, exact_in, 1_000_000, &up),
                Err(QuoteError::EmptyBook)
            );
            assert_eq!(
                quote(&no_asks, Side::BuyBase, exact_in, 0, &up),
                Err(QuoteError::ZeroAmount)
            );
        }
    }

    #[test]
    fn a_smallest_size_off_the_step_is_stepped_up_and_at_least_one_step() {
        let mut parts = book_parts(&quote_book());
        parts.rules.min_size = Amount(10_500);
        let book = BookSnapshot::new(parts.clone()).unwrap();
        let up = fee(FeeToken::Quote, FeeRounding::Up);
        let below = |min| {
            Err(QuoteError::BelowMinimum {
                min: Amount(min),
                unit: MinUnit::Base,
            })
        };
        assert_eq!(
            quote(&book, Side::SellBase, true, 10_900, &up),
            below(11_000)
        );
        parts.rules.min_size = Amount(0);
        parts.rules.min_value = None;
        let book = BookSnapshot::new(parts).unwrap();
        assert_eq!(quote(&book, Side::SellBase, true, 999, &up), below(1_000));
    }

    #[test]
    fn a_smallest_size_past_128_bits_once_stepped_is_still_below_minimum() {
        let mut parts = book_parts(&quote_book());
        parts.rules.min_size = Amount(u128::MAX);
        let book = BookSnapshot::new(parts).unwrap();
        let up = fee(FeeToken::Quote, FeeRounding::Up);
        assert_eq!(
            quote(&book, Side::SellBase, true, 80_000_000, &up),
            Err(QuoteError::BelowMinimum {
                min: Amount(u128::MAX - u128::MAX % 1_000),
                unit: MinUnit::Base,
            })
        );
    }

    #[test]
    fn a_side_shorter_than_the_depth_limit_ran_out_of_book() {
        let mut parts = book_parts(&quote_book());
        parts.depth_limit = Some(4);
        let book = BookSnapshot::new(parts).unwrap();
        let up = fee(FeeToken::Quote, FeeRounding::Up);
        let got = quote(&book, Side::SellBase, true, 500_000_000, &up).unwrap();
        assert_eq!(got.fill, Fill::Partial(PartialReason::BookExhausted));
    }

    #[test]
    fn a_fee_taking_the_whole_output_rounds_it_to_nothing() {
        let book = quote_book();
        let all = VenueFee {
            rate: FeeRate::from_ppb(1_000_000_000).unwrap(),
            ..fee(FeeToken::Output, FeeRounding::Up)
        };
        assert_eq!(
            quote(&book, Side::SellBase, true, 80_000_000, &all),
            Err(QuoteError::BelowMinimum {
                min: Amount(1),
                unit: MinUnit::Quote,
            })
        );
        // Exact-out with the fee on the output has no answer at 100%.
        assert_eq!(
            quote(&book, Side::SellBase, false, 600_000_000, &all),
            Err(QuoteError::Overflow)
        );
    }

    /// The four requests, as (side, whether the input is fixed).
    fn all_requests() -> [(Side, bool); 4] {
        [
            (Side::SellBase, true),
            (Side::BuyBase, true),
            (Side::BuyBase, false),
            (Side::SellBase, false),
        ]
    }

    /// Every fee: each token, each rounding.
    fn all_fees() -> Vec<VenueFee> {
        let tokens = [
            FeeToken::Base,
            FeeToken::Quote,
            FeeToken::Input,
            FeeToken::Output,
        ];
        tokens
            .into_iter()
            .flat_map(|token| [FeeRounding::Up, FeeRounding::Down].map(|r| fee(token, r)))
            .collect()
    }

    #[test]
    fn every_request_with_every_fee() {
        // E13, as agreed: side, input fixed, fee token, rounding, amount_in,
        // amount_out, fee, of.
        use FeeRounding::{Down, Up};
        use FeeSide::{Input as In, Output as Out};
        use FeeToken::{Base, Input, Output, Quote};
        use Side::{BuyBase as Buy, SellBase as Sell};
        let table = [
            (Sell, true, Base, Up, 79_999_460, 773_984_900, 207_460, In),
            (Sell, true, Base, Down, 79_999_459, 773_984_900, 207_459, In),
            (
                Sell,
                true,
                Quote,
                Up,
                80_000_000,
                773_984_893,
                2_017_607,
                Out,
            ),
            (
                Sell,
                true,
                Quote,
                Down,
                80_000_000,
                773_984_894,
                2_017_606,
                Out,
            ),
            (Sell, true, Input, Up, 79_999_460, 773_984_900, 207_460, In),
            (
                Sell,
                true,
                Input,
                Down,
                79_999_459,
                773_984_900,
                207_459,
                In,
            ),
            (
                Sell,
                true,
                Output,
                Up,
                80_000_000,
                773_984_893,
                2_017_607,
                Out,
            ),
            (
                Sell,
                true,
                Output,
                Down,
                80_000_000,
                773_984_894,
                2_017_606,
                Out,
            ),
            (Buy, true, Base, Up, 999_999_473, 102_822_963, 268_037, Out),
            (
                Buy,
                true,
                Base,
                Down,
                999_999_473,
                102_822_964,
                268_036,
                Out,
            ),
            (
                Buy,
                true,
                Quote,
                Up,
                999_993_046,
                102_823_000,
                2_593_240,
                In,
            ),
            (
                Buy,
                true,
                Quote,
                Down,
                999_993_045,
                102_823_000,
                2_593_239,
                In,
            ),
            (
                Buy,
                true,
                Input,
                Up,
                999_993_046,
                102_823_000,
                2_593_240,
                In,
            ),
            (
                Buy,
                true,
                Input,
                Down,
                999_993_045,
                102_823_000,
                2_593_239,
                In,
            ),
            (
                Buy,
                true,
                Output,
                Up,
                999_999_473,
                102_822_963,
                268_037,
                Out,
            ),
            (
                Buy,
                true,
                Output,
                Down,
                999_999_473,
                102_822_964,
                268_036,
                Out,
            ),
            (Buy, false, Base, Up, 729_410_999, 75_000_490, 195_510, Out),
            (
                Buy,
                false,
                Base,
                Down,
                729_410_999,
                75_000_491,
                195_509,
                Out,
            ),
            (
                Buy,
                false,
                Quote,
                Up,
                729_401_276,
                75_000_000,
                1_891_526,
                In,
            ),
            (
                Buy,
                false,
                Quote,
                Down,
                729_401_275,
                75_000_000,
                1_891_525,
                In,
            ),
            (
                Buy,
                false,
                Input,
                Up,
                729_401_276,
                75_000_000,
                1_891_526,
                In,
            ),
            (
                Buy,
                false,
                Input,
                Down,
                729_401_275,
                75_000_000,
                1_891_525,
                In,
            ),
            (
                Buy,
                false,
                Output,
                Up,
                729_410_999,
                75_000_490,
                195_510,
                Out,
            ),
            (
                Buy,
                false,
                Output,
                Down,
                729_410_999,
                75_000_491,
                195_509,
                Out,
            ),
            (Sell, false, Base, Up, 62_016_826, 600_005_700, 160_826, In),
            (
                Sell,
                false,
                Base,
                Down,
                62_016_825,
                600_005_700,
                160_825,
                In,
            ),
            (
                Sell,
                false,
                Quote,
                Up,
                62_017_000,
                600_003_324,
                1_564_076,
                Out,
            ),
            (
                Sell,
                false,
                Quote,
                Down,
                62_017_000,
                600_003_325,
                1_564_075,
                Out,
            ),
            (Sell, false, Input, Up, 62_016_826, 600_005_700, 160_826, In),
            (
                Sell,
                false,
                Input,
                Down,
                62_016_825,
                600_005_700,
                160_825,
                In,
            ),
            (
                Sell,
                false,
                Output,
                Up,
                62_017_000,
                600_003_324,
                1_564_076,
                Out,
            ),
            (
                Sell,
                false,
                Output,
                Down,
                62_017_000,
                600_003_325,
                1_564_075,
                Out,
            ),
        ];
        let book = quote_book();
        for (side, exact_in, token, rounds, amount_in, amount_out, charged, of) in table {
            let requested = match (side, exact_in) {
                (Sell, true) => 80_000_000,
                (Buy, true) => 1_000_000_000,
                (Buy, false) => 75_000_000,
                (Sell, false) => 600_000_000,
            };
            let with = fee(token, rounds);
            let got = quote(&book, side, exact_in, requested, &with).unwrap();
            let want = (Amount(amount_in), Amount(amount_out), Amount(charged), of);
            assert_eq!(
                (got.amount_in, got.amount_out, got.fee.amount, got.fee.of),
                want,
                "{side:?} {exact_in} {token:?} {rounds:?}"
            );
        }
    }

    /// Request amounts from below the smallest order to past the book's
    /// depth, in base and quote units alike.
    fn sweep() -> Vec<u128> {
        let mut amounts = Vec::new();
        let mut amount = 900;
        while amount < 40_000_000_000 {
            amounts.push(amount);
            amount = amount * 13 / 10 + 7;
        }
        amounts
    }

    #[test]
    fn a_quote_with_more_in_never_gives_less_out() {
        let book = quote_book();
        for (side, exact_in) in all_requests() {
            for with in all_fees() {
                let answers: Vec<BookQuote> = sweep()
                    .into_iter()
                    .filter_map(|amount| quote(&book, side, exact_in, amount, &with).ok())
                    .collect();
                assert!(answers.len() > 10, "{side:?} {exact_in} {with:?}");
                for a in &answers {
                    for b in &answers {
                        if a.amount_in < b.amount_in {
                            assert!(
                                a.amount_out <= b.amount_out,
                                "{side:?} {exact_in} {with:?}: {a:?} then {b:?}"
                            );
                        }
                    }
                }
            }
        }
    }

    /// Each exact-out request is paired with its exact-in twin, so the
    /// round trip covers all 32 combinations of side, fixed end, fee token
    /// and rounding.
    #[test]
    fn an_exact_out_answer_fed_back_as_exact_in_gives_at_least_as_much() {
        let book = quote_book();
        for side in [Side::SellBase, Side::BuyBase] {
            for with in all_fees() {
                let mut checked = 0;
                for amount in sweep() {
                    let Ok(out) = quote(&book, side, false, amount, &with) else {
                        continue;
                    };
                    let back = quote(&book, side, true, out.amount_in.0, &with).unwrap();
                    assert!(
                        back.amount_out >= out.amount_out,
                        "{side:?} {with:?}: {out:?} back as {back:?}"
                    );
                    checked += 1;
                }
                assert!(checked > 10, "{side:?} {with:?}");
            }
        }
    }

    /// A cost state holding `fee` for `book`'s market, or no fee at all.
    fn costs(book: &BookSnapshot, fee: Option<VenueFee>) -> CostState {
        let fees: super::super::FeeTable = fee
            .into_iter()
            .map(|fee| (book.market().clone(), fee))
            .collect();
        CostState::new(Arc::new(fees), Arc::default())
    }

    #[test]
    fn a_quote_through_the_trait_is_quote_with_and_the_snapshots_labels() {
        let book = quote_book();
        let mut answered = 0;
        for side in [Side::SellBase, Side::BuyBase] {
            for exact_in in [true, false] {
                for with in all_fees() {
                    let state = costs(&book, Some(with));
                    for amount in sweep() {
                        let req = request(side, exact_in, amount);
                        let got = Quote::quote(&book, &req, &state);
                        match book.quote_with(&req, &with) {
                            Ok(want) => {
                                let got = got.unwrap();
                                assert_eq!(
                                    got,
                                    QuoteAnswer {
                                        market: book.market().clone(),
                                        version: book.version(),
                                        amount_in: want.amount_in,
                                        amount_out: want.amount_out,
                                        fill: want.fill,
                                        venue_fee: want.fee,
                                        costs: Costs::NONE,
                                        steps: want.steps,
                                    }
                                );
                                answered += 1;
                            }
                            Err(want) => assert_eq!(got, Err(want)),
                        }
                    }
                }
            }
        }
        assert!(answered > 100, "{answered}");
    }

    #[test]
    fn the_trait_returns_the_snapshots_own_fields() {
        let book = build(|_| {}).unwrap();
        assert_eq!(Quote::market(&book), book.market());
        assert_eq!(Quote::version(&book), &book.version());
        assert_eq!(Quote::received(&book), book.received());
        assert_eq!(Quote::venue_time(&book), book.venue_time());
    }

    #[test]
    fn no_fee_is_fee_unknown_and_a_zero_request_comes_first() {
        let book = quote_book();
        let none = costs(&book, None);
        let req = request(Side::SellBase, true, 1_000_000);
        assert_eq!(book.quote(&req, &none), Err(QuoteError::FeeUnknown));
        let zero = request(Side::BuyBase, false, 0);
        assert_eq!(book.quote(&zero, &none), Err(QuoteError::ZeroAmount));
        // A fee for another market is no fee for this one.
        let other = build(|parts| {
            parts.market = MarketId::parse("coinbase:BTC-USDC").unwrap();
        })
        .unwrap();
        let elsewhere = costs(&other, Some(fee(FeeToken::Quote, FeeRounding::Up)));
        assert_eq!(book.quote(&req, &elsewhere), Err(QuoteError::FeeUnknown));
    }

    #[test]
    fn an_unknown_fee_comes_before_an_empty_book() {
        let book = build(|parts| parts.bids.clear()).unwrap();
        let req = request(Side::SellBase, true, 1_000);
        assert_eq!(
            book.quote(&req, &costs(&book, None)),
            Err(QuoteError::FeeUnknown)
        );
        let with = costs(&book, Some(fee(FeeToken::Quote, FeeRounding::Up)));
        assert_eq!(book.quote(&req, &with), Err(QuoteError::EmptyBook));
    }

    #[test]
    fn a_book_ignores_the_requests_clock() {
        let book = quote_book();
        let state = costs(&book, Some(fee(FeeToken::Input, FeeRounding::Up)));
        let early = request(Side::BuyBase, true, 1_000_000);
        let late = QuoteRequest {
            now: UnixMicros(u64::MAX),
            ..early
        };
        let answer = book.quote(&early, &state).unwrap();
        assert_eq!(book.quote(&late, &state), Ok(answer));
    }

    #[test]
    fn a_book_snapshot_quotes_as_the_book_inside_it() {
        let book = quote_book();
        let snapshot = Snapshot::Book(book.clone());
        assert_eq!(snapshot.market(), Quote::market(&book));
        assert_eq!(snapshot.version(), Quote::version(&book));
        assert_eq!(snapshot.received(), book.received());
        assert_eq!(snapshot.venue_time(), book.venue_time());
        for with in [None, Some(fee(FeeToken::Output, FeeRounding::Down))] {
            let state = costs(&book, with);
            for amount in [0, 1, 1_000_000, 10_000_000_000] {
                let req = request(Side::SellBase, true, amount);
                assert_eq!(snapshot.quote(&req, &state), book.quote(&req, &state));
            }
        }
    }
}
