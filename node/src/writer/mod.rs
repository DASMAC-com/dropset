//! The writer: the one task that sends the node's records to storage.
//! Only its storage signal is built so far; the loop, the sinks and the
//! stop come with the code that needs them. See `docs/node.md`, "The
//! storage signal".

pub mod signal;

#[cfg(test)]
pub use signal::Storage;
pub use signal::{StorageLog, StorageMarks, StorageSetup, StorageSignal, UnixMicros};
