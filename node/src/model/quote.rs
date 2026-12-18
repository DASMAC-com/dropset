//! The plain data a quote is built from: what it is asked, the fee a venue
//! charges and how an answer lists it, whether a fill was partial, every
//! way a quote can fail, the answer a quote returns and the trait every
//! snapshot quotes through (`docs/node/model.md`, "The model").

use std::fmt;

use super::{Amount, CostState, Costs, FeeRate, MarketId, Side, StateVersion, UnixMicros};

/// What a quote is asked. `now` is passed in; nothing here reads a clock.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct QuoteRequest {
    /// The way the taker trades.
    pub side: Side,
    /// The amount the taker fixes, and which end of the trade it is.
    pub amount: Specified,
    /// The time the quote is asked at.
    pub now: UnixMicros,
}

/// Which end of the trade the taker fixes.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Specified {
    /// The most the taker will give; no answer takes more.
    ExactIn(Amount),
    /// The amount the taker wants; a full answer never delivers less.
    ExactOut(Amount),
}

/// The token a venue's fee is paid in, stated as data per market and never
/// assumed in code.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum FeeToken {
    /// The market's base token.
    Base,
    /// The market's quote token.
    Quote,
    /// Whatever the taker gives.
    Input,
    /// Whatever the taker receives.
    Output,
}

impl FeeToken {
    /// Which of an answer's two amounts holds the fee when trading `side`.
    /// Selling base gives base and receives quote; buying base gives quote
    /// and receives base.
    pub fn side_for(self, side: Side) -> FeeSide {
        match (self, side) {
            (FeeToken::Input, _)
            | (FeeToken::Base, Side::SellBase)
            | (FeeToken::Quote, Side::BuyBase) => FeeSide::Input,
            (FeeToken::Output, _)
            | (FeeToken::Base, Side::BuyBase)
            | (FeeToken::Quote, Side::SellBase) => FeeSide::Output,
        }
    }
}

/// How a venue rounds its fee.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum FeeRounding {
    /// Up: used wherever the venue's rule is not known exactly.
    Up,
    /// Down: used only where the venue's rule is known exactly.
    Down,
}

/// Which of an answer's two amounts holds the fee.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum FeeSide {
    /// The amount the taker gives.
    Input,
    /// The amount the taker receives.
    Output,
}

/// Where a fee came from.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum FeeSource {
    /// Set by hand in the manifest.
    Setting,
    /// Read from the venue in this run.
    Venue,
    /// Stored from an earlier run.
    Stored,
}

/// The fee the cost state holds for one market.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct VenueFee {
    /// The rate charged.
    pub rate: FeeRate,
    /// The token the fee is paid in.
    pub paid_in: FeeToken,
    /// How the venue rounds it.
    pub rounds: FeeRounding,
    /// Where the fee came from.
    pub source: FeeSource,
    /// When it was read.
    pub observed: UnixMicros,
}

/// The fee as an answer lists it.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct FeeCharge {
    /// The fee, in the token `of` names. It is already inside the answer's
    /// amount on that side.
    pub amount: Amount,
    /// Which of the answer's two amounts holds it.
    pub of: FeeSide,
    /// The rate charged.
    pub rate: FeeRate,
    /// Where the fee came from.
    pub source: FeeSource,
    /// When it was read.
    pub observed: UnixMicros,
}

/// Whether an answer meets the whole request.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Fill {
    /// The request is met.
    Full,
    /// The state the node holds ran out before the request was met.
    Partial(PartialReason),
}

/// Why a fill was partial. Rounding to a size step is never a partial fill.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum PartialReason {
    /// The whole side was consumed, and the node holds the whole book.
    BookExhausted,
    /// The side was consumed and is as long as the subscribed depth, so the
    /// real book may be deeper.
    DepthLimit,
    /// A pool's held range was consumed.
    TicksExhausted,
}

/// The unit a venue's minimum is stated in.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum MinUnit {
    /// The market's base token.
    Base,
    /// The market's quote token.
    Quote,
}

/// Why a quote has no answer. When more than one error applies, the one
/// reported is the first in the order declared here.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum QuoteError {
    /// The request's amount is zero.
    ZeroAmount,
    /// The cost state has no fee for this market.
    FeeUnknown,
    /// A fee read from the chain is older than the market's limit. Pools
    /// only.
    FeeStale {
        /// The fee's age, in seconds.
        age_secs: u32,
    },
    /// A pool quoted before its chain's first cost reading. Never raised by
    /// a book.
    ChainCostUnknown,
    /// A pool the model refuses, and why.
    Unsupported(&'static str),
    /// The side to be walked has no levels.
    EmptyBook,
    /// Under the venue's smallest size or value, or rounded to nothing by
    /// the size step.
    BelowMinimum {
        /// The smallest amount that would pass, in `unit`.
        min: Amount,
        /// The token `min` is counted in.
        unit: MinUnit,
    },
    /// A result does not fit 128 bits.
    Overflow,
    /// A pool model failed internally. The text is the node's own words,
    /// never a venue's bytes, since it reaches a log unescaped.
    Model(String),
}

impl fmt::Display for QuoteError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            QuoteError::ZeroAmount => f.write_str("quote amount is zero"),
            QuoteError::FeeUnknown => f.write_str("no fee is known for this market"),
            QuoteError::FeeStale { age_secs } => {
                write!(f, "fee is {age_secs} s old, past the market's limit")
            }
            QuoteError::ChainCostUnknown => f.write_str("no chain cost has been read yet"),
            QuoteError::Unsupported(why) => write!(f, "pool is not supported: {why}"),
            QuoteError::EmptyBook => f.write_str("the side to walk has no levels"),
            QuoteError::BelowMinimum { min, unit } => {
                let unit = match unit {
                    MinUnit::Base => "base",
                    MinUnit::Quote => "quote",
                };
                write!(f, "amount is below the minimum of {min} {unit} units")
            }
            QuoteError::Overflow => f.write_str("quote result does not fit 128 bits"),
            QuoteError::Model(why) => write!(f, "pool model failed: {why}"),
        }
    }
}

impl std::error::Error for QuoteError {}

/// What a quote returns.
///
/// Its promises, which every `Quote` implementation keeps:
///
/// - Neither amount is ever zero.
/// - `amount_in` rounds up and `amount_out` rounds down.
/// - `Full` with `ExactIn`: `amount_in` is at most the request, under it by
///   less than one size step's worth.
/// - `Full` with `ExactOut`: `amount_out` is at least the request, over it by
///   less than one size step's worth.
/// - `Partial` with `ExactIn`: `amount_in` is under the request by more than
///   rounding.
/// - `Partial` with `ExactOut`: `amount_out` is under the request.
///
/// Two answers compare equal field by field, so a replay can check one
/// against another.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct QuoteAnswer {
    /// The market quoted.
    pub market: MarketId,
    /// The state quoted.
    pub version: StateVersion,
    /// Everything that leaves the taker's balance at the venue, in the input
    /// token's units, the venue's fee included when it is paid in the input
    /// token.
    pub amount_in: Amount,
    /// Everything that arrives, in the output token's units, after the
    /// venue's fee when it is paid in the output token.
    pub amount_out: Amount,
    /// Whether the request is met.
    pub fill: Fill,
    /// The venue's fee, already inside one of the two amounts.
    pub venue_fee: FeeCharge,
    /// The chain fee and the tip, beside the amounts and never inside them.
    /// On an exchange with no chain both are `None`, meaning "does not
    /// apply".
    pub costs: Costs,
    /// The levels or ticks touched, a diagnostic.
    pub steps: u32,
}

/// A copy of one market's state that can be quoted.
pub trait Quote {
    /// Which market this snapshot is of.
    fn market(&self) -> &MarketId;

    /// The state this snapshot represents.
    fn version(&self) -> &StateVersion;

    /// When the node received the last message applied.
    fn received(&self) -> UnixMicros;

    /// The venue's own time on the last message applied; `None` where the
    /// venue sends none.
    fn venue_time(&self) -> Option<UnixMicros>;

    /// Quotes `req` against this snapshot and `costs`.
    ///
    /// Pure: the same snapshot, request and cost state always give an equal
    /// answer. No network, no clock, no logging. It never panics; every
    /// failure is a `QuoteError`. On a book, the one thing it reads from
    /// `costs` is `CostState::venue_fee`.
    fn quote(&self, req: &QuoteRequest, costs: &CostState) -> Result<QuoteAnswer, QuoteError>;
}

#[cfg(test)]
#[expect(clippy::unwrap_used, reason = "a test panics to fail")]
mod tests {
    use std::sync::Arc;

    use super::super::{FeeTable, Mark};
    use super::*;

    /// A test-only market that trades one for one, less the venue's fee on
    /// the output. It quotes `ExactIn` only, refusing `ExactOut` once the
    /// earlier errors are checked, and its minimum assumes the 0.1% fee the
    /// tests hand it.
    struct Flat {
        market: MarketId,
        version: StateVersion,
        received: UnixMicros,
    }

    impl Quote for Flat {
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
            None
        }

        fn quote(&self, req: &QuoteRequest, costs: &CostState) -> Result<QuoteAnswer, QuoteError> {
            let (Specified::ExactIn(amount) | Specified::ExactOut(amount)) = req.amount;
            if amount.is_zero() {
                return Err(QuoteError::ZeroAmount);
            }
            let fee = costs
                .venue_fee(&self.market)
                .ok_or(QuoteError::FeeUnknown)?;
            if matches!(req.amount, Specified::ExactOut(_)) {
                return Err(QuoteError::Unsupported(
                    "the flat test market quotes ExactIn only",
                ));
            }
            let charged = fee.rate.of_up(amount);
            // At 0.1% rounded up, one unit's fee is the whole unit, so two is
            // the smallest amount that leaves an output.
            let amount_out = amount
                .checked_sub(charged)
                .filter(|out| !out.is_zero())
                .ok_or(QuoteError::BelowMinimum {
                    min: Amount(2),
                    unit: MinUnit::Base,
                })?;
            Ok(QuoteAnswer {
                market: self.market.clone(),
                version: self.version,
                amount_in: amount,
                amount_out,
                fill: Fill::Full,
                venue_fee: FeeCharge {
                    amount: charged,
                    of: FeeSide::Output,
                    rate: fee.rate,
                    source: fee.source,
                    observed: fee.observed,
                },
                costs: Costs::NONE,
                steps: 1,
            })
        }
    }

    fn flat() -> Flat {
        Flat {
            market: MarketId::parse("coinbase:EURC-USDC").unwrap(),
            version: StateVersion {
                generation: 0,
                count: 3,
                mark: Mark::Sequence(41),
            },
            received: UnixMicros(1_000),
        }
    }

    fn costs_for(market: &MarketId) -> CostState {
        let fee = VenueFee {
            rate: FeeRate::from_millionths(1_000).unwrap(),
            paid_in: FeeToken::Output,
            rounds: FeeRounding::Up,
            source: FeeSource::Setting,
            observed: UnixMicros(500),
        };
        let fees: FeeTable = [(market.clone(), fee)].into_iter().collect();
        CostState::new(Arc::new(fees), Arc::default())
    }

    fn request(amount: u128) -> QuoteRequest {
        QuoteRequest {
            side: Side::SellBase,
            amount: Specified::ExactIn(Amount(amount)),
            now: UnixMicros(2_000),
        }
    }

    #[test]
    fn the_same_inputs_give_an_equal_answer() {
        let snapshot = flat();
        let costs = costs_for(snapshot.market());
        let first = snapshot.quote(&request(10_000), &costs).unwrap();
        let second = snapshot.quote(&request(10_000), &costs).unwrap();
        assert_eq!(first, second);
        assert_eq!(first.amount_in, Amount(10_000));
        assert_eq!(first.amount_out, Amount(9_990));
        assert_eq!(first.venue_fee.amount, Amount(10));
        assert_eq!(&first.market, snapshot.market());
        assert_eq!(&first.version, snapshot.version());
    }

    #[test]
    fn a_zero_amount_is_an_error_not_a_panic() {
        let snapshot = flat();
        let costs = costs_for(snapshot.market());
        assert_eq!(
            snapshot.quote(&request(0), &costs),
            Err(QuoteError::ZeroAmount)
        );
        let exact_out_zero = QuoteRequest {
            amount: Specified::ExactOut(Amount::ZERO),
            ..request(0)
        };
        assert_eq!(
            snapshot.quote(&exact_out_zero, &costs),
            Err(QuoteError::ZeroAmount)
        );
    }

    #[test]
    fn a_market_with_no_fee_is_fee_unknown() {
        let snapshot = flat();
        assert_eq!(
            snapshot.quote(&request(10_000), &CostState::default()),
            Err(QuoteError::FeeUnknown)
        );
    }

    #[test]
    fn side_for_maps_every_token_and_side() {
        let rows = [
            (FeeToken::Input, Side::SellBase, FeeSide::Input),
            (FeeToken::Input, Side::BuyBase, FeeSide::Input),
            (FeeToken::Output, Side::SellBase, FeeSide::Output),
            (FeeToken::Output, Side::BuyBase, FeeSide::Output),
            (FeeToken::Quote, Side::SellBase, FeeSide::Output),
            (FeeToken::Quote, Side::BuyBase, FeeSide::Input),
            (FeeToken::Base, Side::SellBase, FeeSide::Input),
            (FeeToken::Base, Side::BuyBase, FeeSide::Output),
        ];
        for (token, side, want) in rows {
            assert_eq!(token.side_for(side), want, "{token:?} {side:?}");
        }
    }

    #[test]
    fn every_error_has_its_own_text() {
        let rows = [
            (QuoteError::ZeroAmount, "quote amount is zero"),
            (QuoteError::FeeUnknown, "no fee is known for this market"),
            (
                QuoteError::FeeStale { age_secs: 90 },
                "fee is 90 s old, past the market's limit",
            ),
            (
                QuoteError::ChainCostUnknown,
                "no chain cost has been read yet",
            ),
            (
                QuoteError::Unsupported("no tick arrays"),
                "pool is not supported: no tick arrays",
            ),
            (QuoteError::EmptyBook, "the side to walk has no levels"),
            (
                QuoteError::BelowMinimum {
                    min: Amount(500),
                    unit: MinUnit::Base,
                },
                "amount is below the minimum of 500 base units",
            ),
            (
                QuoteError::BelowMinimum {
                    min: Amount(7),
                    unit: MinUnit::Quote,
                },
                "amount is below the minimum of 7 quote units",
            ),
            (QuoteError::Overflow, "quote result does not fit 128 bits"),
            (
                QuoteError::Model("sqrt price out of range".to_owned()),
                "pool model failed: sqrt price out of range",
            ),
        ];
        for (error, want) in rows {
            assert_eq!(error.to_string(), want);
        }
    }
}
