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
pub mod command;
// Scaffolding: the reload that compares two manifests is not built yet, so
// only the comparison's own tests call it; that build removes this and
// re-exports `diff`, `ingest_inputs`, `IngestInput` and `ManifestDiff`.
#[cfg_attr(not(test), expect(dead_code, reason = "called by the reload"))]
mod diff;
mod rows;
mod spec;
mod store;
mod validate;

pub use address::Address;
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
