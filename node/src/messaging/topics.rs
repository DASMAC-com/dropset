//! The one handle through which every task reaches every topic.

use crate::writer::StorageSignal;

/// Every topic's reader, one method each. Cheap to clone. The supervisor
/// builds it once, before any task starts, and puts it in every task's
/// context. It holds no logic and no writing end: each method hands back
/// a reader the topic's owner made.
#[derive(Clone, Debug)]
pub struct Topics {
    storage: StorageSignal,
}

impl Topics {
    pub fn new(storage: StorageSignal) -> Self {
        Self { storage }
    }

    /// Whether storage is up. A new reader calls `latest` first.
    pub fn storage(&self) -> StorageSignal {
        self.storage.clone()
    }
}
