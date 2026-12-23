//! The manifest in memory: the checked copy of the manifest the running
//! node holds, its types, the one place address text is parsed, and the
//! lines that say what was loaded (`docs/node/manifest.md`, "The manifest in
//! memory"), and the rows it is checked from with the rules that check
//! them (`docs/node/manifest.md`, "The manifest rows").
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
mod columns;
pub mod command;
mod diff;
mod rows;
mod spec;
mod store;
mod validate;

pub use address::Address;
pub use diff::{diff, ingest_inputs, IngestInput};
pub use spec::{
    ChainKind, ChainSpec, DataFee, HandFee, Keep, LeftOut, Manifest, MarketSpec, PoolRef,
    RetentionRule, Table, V4Key, VenueSpec,
};
pub use store::{load, LoadError};
pub use validate::{validate, Violation};

// The binary reads the rows through the load and the `manifest` commands,
// and the retention job reads them itself at each run.
pub use rows::ManifestRows;
pub use store::read;
#[cfg(test)]
pub use validate::Rule;

// The rows, their columns and the writes, for the store's database test.
#[cfg(test)]
pub(crate) use columns::entry;
#[cfg(test)]
pub(crate) use rows::Row;
#[cfg(test)]
pub(crate) use store::{
    batch, delete_fee, delete_retention, insert, read_in, record, revision_in, update, ChangeRecord,
};

/// The first pass's violations of the retention rows alone, sorted: what
/// the retention job holds a venue's rules to, at each run, without
/// judging the rest of the manifest.
pub fn retention_violations(rows: &ManifestRows) -> Vec<Violation> {
    validate::every_row(rows)
        .into_iter()
        .filter(|violation| violation.table == Table::Retention)
        .collect()
}

/// The valid rows and the cases that break them, for the database's
/// agreement test.
#[cfg(test)]
pub(crate) use validate::cases;
/// Rows that load, for the manifest commands' database test.
#[cfg(test)]
pub(crate) use validate::loadable;
