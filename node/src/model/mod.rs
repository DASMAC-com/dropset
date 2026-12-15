//! The types every other part of the node counts in: an amount of a
//! token's smallest unit and its two rounding functions, a fee rate, a
//! time, a side, the names of assets, chains, exchanges, venues and
//! markets, and the parser that turns a venue's decimal text into a
//! whole number and back; the label on each copy of a market, its status
//! and the error a task returns; what a quote is asked, the fee it lists
//! and how it fails; an exchange's order book, checked when it is built;
//! and a market's state, the update an adapter publishes and the trait
//! every adapter implements (`docs/node.md`, "The model").
//!
//! Nothing in this module may panic or lose a value quietly. So beyond the
//! crate's own settings it refuses plain integer arithmetic that could
//! overflow and every `as` conversion (each sum is a checked call, each
//! conversion a `try_from`), and it forbids float arithmetic outright, so
//! no line here can allow it again. The panicking shortcuts are denied for
//! the same reason; a test may allow them, since a test panics to fail.

#![forbid(clippy::float_arithmetic)]
#![deny(
    clippy::arithmetic_side_effects,
    clippy::as_conversions,
    clippy::expect_used,
    clippy::indexing_slicing,
    clippy::panic,
    clippy::todo,
    clippy::unimplemented,
    clippy::unreachable,
    clippy::unwrap_used
)]

mod adapter;
mod amount;
mod book;
mod cost;
mod decimal;
mod error;
mod fee;
mod id;
#[cfg_attr(
    test,
    expect(dead_code, reason = "only the quote trait and its answer build these")
)]
mod quote;
mod side;
mod state;
mod status;
mod time;
mod version;

#[expect(unused_imports, reason = "implemented by the venue adapters")]
pub use adapter::Adapter;
pub use amount::Amount;
#[expect(
    unused_imports,
    reason = "used by the book adapters and the market state"
)]
pub use book::{BookError, BookParts, BookSnapshot, Level, OrderRules, Snapshot};
#[cfg_attr(
    not(test),
    expect(unused_imports, reason = "built by the cost board, read by the quote")
)]
pub use cost::{Cost, CostSource, CostState, Costs, FeeTable};
#[expect(unused_imports, reason = "used by the adapters")]
pub use decimal::{format_decimal, parse_amount, parse_decimal, parse_price, DecimalError};
pub use error::AdapterError;
pub use fee::FeeRate;
/// The shape test the names are parsed by, shared with the manifest's
/// checks so each shape has one definition.
pub(crate) use id::{is_letter_or_digit, is_lower, is_lower_or_digit, shaped};
pub use id::{AssetId, ChainName, Exchange, MarketId, Token, VenueId};
pub use quote::{
    FeeCharge, FeeRounding, FeeSide, FeeSource, FeeToken, Fill, MinUnit, PartialReason, QuoteError,
    QuoteRequest, Specified, VenueFee,
};
#[expect(unused_imports, reason = "implemented by the market snapshots")]
pub use quote::{Quote, QuoteAnswer};
pub use side::Side;
#[expect(unused_imports, reason = "held and published by the state store")]
pub use state::{MarketState, Publish};
pub use status::{Reason, Status};
pub use time::UnixMicros;
#[cfg_attr(
    not(test),
    expect(unused_imports, reason = "`Mark` is used by the market state")
)]
pub use version::{Mark, StateVersion};
