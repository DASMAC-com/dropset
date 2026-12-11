//! The manifest in memory: the checked copy of the manifest the running
//! node holds, its types, the one place address text is parsed, and the
//! lines that say what was loaded (`docs/node.md`, "The manifest in
//! memory"). The rows it is checked from and the rules that check them
//! are built beside it.
//!
//! As in the model, nothing here may panic: the parsers take any text.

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

mod address;
mod spec;

pub use address::Address;
pub use spec::{
    ChainKind, ChainSpec, DataFee, HandFee, Keep, LeftOut, Manifest, MarketSpec, PoolRef,
    RetentionRule, Table, V4Key, VenueSpec,
};
