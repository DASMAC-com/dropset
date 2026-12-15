//! The manifest in memory: the checked copy of the manifest the running
//! node holds, its types, the one place address text is parsed, and the
//! lines that say what was loaded (`docs/node.md`, "The manifest in
//! memory"), and the rows it is checked from with the rules that check
//! them (`docs/node.md`, "The manifest rows").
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
mod rows;
mod spec;
mod validate;

pub use address::Address;
pub use rows::{
    AssetRow, ChainRow, FeeRow, ManifestRows, MarketRow, RetentionRow, TokenRow, VenueRow,
};
pub use spec::{
    ChainKind, ChainSpec, DataFee, HandFee, Keep, LeftOut, Manifest, MarketSpec, PoolRef,
    RetentionRule, Table, V4Key, VenueSpec,
};
pub use validate::{validate, Rule, Violation};

/// The valid rows and the cases that break them, for the database's
/// agreement test.
#[cfg(test)]
pub(crate) use validate::cases;
