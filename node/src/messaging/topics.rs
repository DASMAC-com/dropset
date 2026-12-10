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
    /// The handle over each owner's reader.
    pub fn new(storage: StorageSignal) -> Self {
        Self { storage }
    }

    /// Whether storage is up: a reader that has seen the state now, so
    /// its `changed` waits for the next change, however long ago this
    /// handle was built.
    pub fn storage(&self) -> StorageSignal {
        let mut storage = self.storage.clone();
        storage.latest();
        storage
    }
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use tokio::time::{timeout, Instant};

    use super::*;
    use crate::writer::signal::fake::{setup, Kept};
    use crate::writer::{Storage, StorageMarks};

    #[tokio::test(start_paused = true)]
    async fn a_reader_handed_out_after_a_change_waits_for_the_next() {
        let marks = StorageMarks::new(setup(Instant::now(), &Kept::default()));
        let topics = Topics::new(marks.signal());
        marks.accepted();
        // A run started after the change: it sees no change yet.
        let mut storage = topics.storage();
        let waited = timeout(Duration::from_secs(60), storage.changed()).await;
        assert!(waited.is_err(), "a change before the run must not wake it");
        assert_eq!(storage.latest(), Storage::Up);
    }
}
