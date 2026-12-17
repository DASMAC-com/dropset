//! The counting sink, compiled for tests only: it stores nothing.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use super::{Sink, SinkError};
use crate::records::Stamped;

/// Accepts every batch, stores nothing and cannot fail; it only counts.
#[derive(Debug, Default)]
pub struct CountingSink {
    counts: SinkCounts,
}

impl CountingSink {
    pub fn new() -> Self {
        Self::default()
    }

    /// A handle that reads this sink's counts from outside. Take it before
    /// the sink is given away; it keeps reading after the sink is dropped.
    pub fn counts(&self) -> SinkCounts {
        self.counts.clone()
    }
}

impl Sink for CountingSink {
    async fn write(&mut self, batch: &[Stamped]) -> Result<(), SinkError> {
        let records = u64::try_from(batch.len()).unwrap_or(u64::MAX);
        self.counts.inner.batches.fetch_add(1, Ordering::Relaxed);
        self.counts
            .inner
            .records
            .fetch_add(records, Ordering::Relaxed);
        Ok(())
    }
}

/// The counts of a `CountingSink`, shared with the sink it was taken from.
#[derive(Clone, Debug, Default)]
pub struct SinkCounts {
    inner: Arc<Counts>,
}

#[derive(Debug, Default)]
struct Counts {
    batches: AtomicU64,
    records: AtomicU64,
}

impl SinkCounts {
    /// The batches accepted so far.
    pub fn batches(&self) -> u64 {
        self.inner.batches.load(Ordering::Relaxed)
    }

    /// The records accepted so far, across every batch.
    pub fn records(&self) -> u64 {
        self.inner.records.load(Ordering::Relaxed)
    }
}
