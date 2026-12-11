//! The writer: the one task that sends the node's records to storage.
//! Its storage signal and its sinks are built so far; the loop and the
//! stop come with the code that needs them. See `docs/node.md`, "The
//! storage signal" and "The sinks".

pub mod signal;
pub mod sink;

#[cfg(test)]
pub use signal::Storage;
pub use signal::{StorageLog, StorageMarks, StorageSetup, StorageSignal};
