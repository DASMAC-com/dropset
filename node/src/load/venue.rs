//! The load counters of one venue instance, shared by every market of the
//! venue. The state store will record into them inside `publish`, so no
//! adapter carries telemetry code, and the heartbeat's loop will read them;
//! neither caller is built yet.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use super::histogram::{Histogram, Taken};
use crate::model::UnixMicros;

/// A count that can only be added to and read, never reset. A reader
/// wanting the count since its last look subtracts the total it last saw.
#[derive(Debug, Default)]
pub struct Total(AtomicU64);

impl Total {
    fn add_one(&self) {
        self.0.fetch_add(1, Ordering::Relaxed);
    }

    /// The count so far.
    pub fn get(&self) -> u64 {
        self.0.load(Ordering::Relaxed)
    }
}

/// The numbers both sides share.
#[derive(Debug, Default)]
struct Counters {
    updates: Total,
    resyncs: Total,
    update_lag: Histogram,
    venue_lag: Histogram,
}

/// The store's side: cloned to every market of the venue, it only records.
#[derive(Clone, Debug)]
pub struct VenueLoad(Arc<Counters>);

/// The heartbeat's side: not `Clone`, and taking needs `&mut`, so only its
/// one holder takes the histograms.
#[derive(Debug)]
pub struct VenueLoadReader(Arc<Counters>);

/// A venue instance's counters, as the store's side and the heartbeat's.
pub fn venue_load() -> (VenueLoad, VenueLoadReader) {
    let counters = Arc::new(Counters::default());
    (VenueLoad(Arc::clone(&counters)), VenueLoadReader(counters))
}

impl VenueLoad {
    /// Counts one live copy published at `published`, the clock reading of
    /// the publish. Update lag is `published` less `received`; venue lag
    /// is `received` less `venue_time`, and a copy with none adds nothing
    /// to it. A negative lag, from a clock stepping back, counts as zero.
    pub fn record_live(
        &self,
        published: UnixMicros,
        received: UnixMicros,
        venue_time: Option<UnixMicros>,
    ) {
        let counters = &self.0;
        counters.updates.add_one();
        counters.update_lag.record(published.since(received));
        if let Some(venue_time) = venue_time {
            counters.venue_lag.record(received.since(venue_time));
        }
    }

    /// Counts one change into syncing.
    pub fn record_resync(&self) {
        self.0.resyncs.add_one();
    }
}

impl VenueLoadReader {
    /// Every live copy counted since the venue instance began.
    pub fn updates(&self) -> &Total {
        &self.0.updates
    }

    /// Every change into syncing since the venue instance began.
    pub fn resyncs(&self) -> &Total {
        &self.0.resyncs
    }

    /// The update lag recorded since the last take, zeroing it.
    pub fn take_update_lag(&mut self) -> Taken {
        self.0.update_lag.take()
    }

    /// The venue lag recorded since the last take, zeroing it.
    pub fn take_venue_lag(&mut self) -> Taken {
        self.0.venue_lag.take()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_live_copy_counts_an_update_and_both_lags() {
        let (load, mut reader) = venue_load();
        load.record_live(
            UnixMicros(10_000),
            UnixMicros(9_000),
            Some(UnixMicros(8_000)),
        );
        assert_eq!(reader.updates().get(), 1);
        assert_eq!(reader.resyncs().get(), 0);
        let update_lag = reader.take_update_lag();
        assert_eq!(update_lag.count(), 1);
        assert_eq!(update_lag.p99_micros(), Some(1_024));
        assert_eq!(reader.take_venue_lag().p99_micros(), Some(1_024));
    }

    #[test]
    fn no_venue_time_leaves_venue_lag_empty() {
        let (load, mut reader) = venue_load();
        load.record_live(UnixMicros(10_000), UnixMicros(9_000), None);
        assert_eq!(reader.take_update_lag().count(), 1);
        assert_eq!(reader.take_venue_lag().p99_micros(), None);
    }

    #[test]
    fn a_negative_lag_counts_as_zero() {
        let (load, mut reader) = venue_load();
        // The publish reads earlier than the copy's receipt, and the venue
        // stamps it later still.
        load.record_live(
            UnixMicros(5_000),
            UnixMicros(9_000),
            Some(UnixMicros(20_000)),
        );
        assert_eq!(reader.take_update_lag().p99_micros(), Some(1));
        assert_eq!(reader.take_venue_lag().p99_micros(), Some(1));
    }

    #[test]
    fn totals_are_shared_by_every_market_and_never_reset() {
        let (load, mut reader) = venue_load();
        let other_market = load.clone();
        load.record_live(UnixMicros(2), UnixMicros(1), None);
        other_market.record_live(UnixMicros(2), UnixMicros(1), None);
        other_market.record_resync();
        assert_eq!(reader.take_update_lag().count(), 2);
        assert_eq!(reader.updates().get(), 2);
        load.record_resync();
        assert_eq!(reader.updates().get(), 2);
        assert_eq!(reader.resyncs().get(), 2);
    }
}
