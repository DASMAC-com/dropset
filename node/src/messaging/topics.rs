//! The one handle through which every task reaches every topic.

use std::sync::Arc;

use super::Reader;
use crate::manifest::Manifest;
use crate::writer::StorageSignal;

/// Every topic's reader, one method each. Cheap to clone. The supervisor
/// builds it once, before any task starts, and puts it in every task's
/// context. It holds no logic and no writing end: each method hands back
/// a reader the topic's owner made.
#[derive(Clone, Debug)]
pub struct Topics {
    storage: StorageSignal,
    manifest: Reader<Arc<Manifest>>,
}

impl Topics {
    /// The handle over each owner's reader.
    pub fn new(storage: StorageSignal, manifest: Reader<Arc<Manifest>>) -> Self {
        Self { storage, manifest }
    }

    /// Whether storage is up: a reader that has seen the state now, so
    /// its `changed` waits for the next change, however long ago this
    /// handle was built.
    pub fn storage(&self) -> StorageSignal {
        let mut storage = self.storage.clone();
        storage.latest();
        storage
    }

    /// The current manifest, whose one owner is the loader: a reader that
    /// has seen it now, so its `changed` waits for the next load.
    pub fn manifest(&self) -> Reader<Arc<Manifest>> {
        let mut manifest = self.manifest.clone();
        manifest.latest();
        manifest
    }
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use tokio::time::{timeout, Instant};

    use super::*;
    use crate::messaging::topic;
    use crate::writer::signal::fake::{setup, Kept};
    use crate::writer::{Storage, StorageMarks};

    #[tokio::test(start_paused = true)]
    async fn a_reader_handed_out_after_a_change_waits_for_the_next() {
        let marks = StorageMarks::new(setup(Instant::now(), &Kept::default()));
        let manifest = topic(Arc::new(Manifest::for_test()));
        let topics = Topics::new(marks.signal(), manifest.reader());
        marks.accepted();
        // A run started after the change: it sees no change yet.
        let mut storage = topics.storage();
        let waited = timeout(Duration::from_secs(60), storage.changed()).await;
        assert!(waited.is_err(), "a change before the run must not wake it");
        assert_eq!(storage.latest(), Storage::Up);
        // The same for a load published before the run.
        let mut loaded = Manifest::for_test();
        loaded.revision = 3;
        manifest.publish(Arc::new(loaded));
        let mut reader = topics.manifest();
        let waited = timeout(Duration::from_secs(60), reader.changed()).await;
        assert!(waited.is_err(), "a load before the run must not wake it");
        assert_eq!(reader.value().revision, 3);
    }
}
