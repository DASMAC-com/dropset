//! The plain data a quote is built from: what it is asked, the fee a venue
//! charges and how an answer lists it, whether a fill was partial, and every
//! way a quote can fail (`docs/node.md`, "The model").

use std::fmt;

use super::{Amount, FeeRate, Side, UnixMicros};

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

#[cfg(test)]
mod tests {
    use super::*;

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
