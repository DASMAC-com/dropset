//! The writer's running totals: batches and records accepted, the time of
//! every `write`, and bytes accepted per venue. None is ever reset; the
//! heartbeat keeps what it last printed and takes the difference.

use std::collections::BTreeMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use crate::load::histogram::{Histogram, Taken};
use crate::model::VenueId;
use crate::records::{Record, Stamped};

/// The writer's totals, shared by every run of the writer and read by the
/// heartbeat with no lock. Cheap to clone; every clone is the same totals.
#[derive(Clone, Debug, Default)]
pub struct WriterFigures(Arc<Totals>);

#[derive(Debug, Default)]
struct Totals {
    batches: AtomicU64,
    records: AtomicU64,
    /// Every `write`'s time, whatever its answer, in microseconds.
    writes: Histogram,
    /// Each venue's carried bytes in accepted batches.
    venue_bytes: Mutex<BTreeMap<VenueId, u64>>,
}

/// One reading of the totals the heartbeat prints. Each is read on its own,
/// with no lock, so a beat can count a batch's records before the batch
/// itself; the next beat evens it out.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct WriterTotals {
    pub batches_total: u64,
    pub records_total: u64,
    pub writes: Taken,
}

impl WriterFigures {
    /// One `write` took `took`, from the call to its answer.
    pub fn write_timed(&self, took: Duration) {
        let micros = u64::try_from(took.as_micros()).unwrap_or(u64::MAX);
        self.0.writes.record(micros);
    }

    /// The sink accepted `records`, with their carried `sizes`.
    pub fn accepted(&self, records: &[Stamped], sizes: &[usize]) {
        let count = u64::try_from(records.len()).unwrap_or(u64::MAX);
        let mut by_venue = self
            .0
            .venue_bytes
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        for (stamped, &size) in records.iter().zip(sizes) {
            if let Some(venue) = venue_of(&stamped.record) {
                let total = by_venue.entry(venue).or_default();
                *total = total.saturating_add(u64::try_from(size).unwrap_or(u64::MAX));
            }
        }
        drop(by_venue);
        self.0.records.fetch_add(count, Ordering::Relaxed);
        self.0.batches.fetch_add(1, Ordering::Relaxed);
    }

    /// The totals now, for the heartbeat.
    pub fn read(&self) -> WriterTotals {
        WriterTotals {
            batches_total: self.0.batches.load(Ordering::Relaxed),
            records_total: self.0.records.load(Ordering::Relaxed),
            writes: self.0.writes.read(),
        }
    }

    /// Each venue's bytes accepted since start, copied out.
    #[cfg_attr(not(test), expect(dead_code, reason = "read by the venue counters"))]
    pub fn venue_bytes(&self) -> BTreeMap<VenueId, u64> {
        self.0
            .venue_bytes
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
    }
}

/// The venue a record belongs to: a raw message's own, or its market's.
/// The node record and a gap belong to none.
fn venue_of(record: &Record) -> Option<VenueId> {
    match record {
        Record::Raw { venue, .. } => Some(venue.clone()),
        Record::Status { market, .. }
        | Record::Sample { market, .. }
        | Record::Print { market, .. } => Some(market.venue()),
        Record::Node { .. } | Record::Gap { .. } => None,
    }
}
