//! An exchange's order book as the node holds it: the rules an order must
//! meet, the price levels on each side, and the checks a copy passes before
//! it is held (`docs/node.md`, "The model").

use std::fmt;
use std::sync::Arc;

use super::{Amount, MarketId, StateVersion, UnixMicros};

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

    /// The depth subscribed to, or `None` where the whole book is sent.
    pub fn depth_limit(&self) -> Option<u16> {
        self.depth_limit
    }

    /// The best `n` bids, then the best `n` asks, lent rather than copied.
    /// A side shorter than `n` gives all it has.
    pub fn top(&self, n: usize) -> (&[Level], &[Level]) {
        (first(&self.bids, n), first(&self.asks, n))
    }
}

/// The first `n` levels of a side, or all of it when it is shorter.
fn first(side: &[Level], n: usize) -> &[Level] {
    side.get(..n).unwrap_or(side)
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
pub enum Snapshot {
    /// An exchange's order book.
    Book(BookSnapshot),
}

#[cfg(test)]
#[expect(
    clippy::indexing_slicing,
    clippy::unwrap_used,
    reason = "a test panics to fail"
)]
mod tests {
    use super::super::Mark;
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
        let Snapshot::Book(held) = Snapshot::Book(book);
        assert_eq!(held.bids().len(), 2);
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
}
