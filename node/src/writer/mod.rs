//! The writer: the one task that sends the node's records to storage.
//! Its storage signal, its sinks, its totals and its loop are built; the
//! gap record's write and the stop come with the code that needs them.
//! See `docs/node.md`, "The storage signal", "The sinks" and "The writer".

pub mod figures;
pub mod run;
pub mod signal;
pub mod sink;

pub use figures::{WriterFigures, WriterTotals};
pub use run::{InHandSlot, WriterParts};
#[cfg(test)]
pub use signal::Storage;
pub use signal::{StorageLog, StorageMarks, StorageSetup, StorageSignal};
