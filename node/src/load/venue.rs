//! The load counters of one venue instance, shared by every market of the
//! venue. The state store records into them inside `publish`, so no adapter
//! carries telemetry code, and the heartbeat's loop reads them (`beat`).

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use super::histogram::{Histogram, Taken};
use crate::model::{Status, UnixMicros};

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

/// How many of a venue's markets are in each status now.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct StatusCounts {
    pub live: u64,
    pub syncing: u64,
    pub excluded: u64,
}

/// The numbers both sides share.
#[derive(Debug, Default)]
struct Counters {
    updates: Total,
    resyncs: Total,
    update_lag: Histogram,
    /// The update lag again, never taken: the heartbeat zeroes the one
    /// above at each beat, and the load test reads the whole run's.
    #[cfg(test)]
    update_lag_so_far: Histogram,
    venue_lag: Histogram,
    live: AtomicU64,
    syncing: AtomicU64,
    excluded: AtomicU64,
}

impl Counters {
    fn of(&self, status: Status) -> &AtomicU64 {
        match status {
            Status::Live => &self.live,
            Status::Syncing => &self.syncing,
            Status::Excluded(_) => &self.excluded,
        }
    }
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
        let lag = published.since(received);
        counters.update_lag.record(lag);
        #[cfg(test)]
        counters.update_lag_so_far.record(lag);
        if let Some(venue_time) = venue_time {
            counters.venue_lag.record(received.since(venue_time));
        }
    }

    /// Every update lag recorded since the venue instance began, read and
    /// left as it is; the heartbeat's takes do not reach it.
    #[cfg(test)]
    pub fn update_lag_so_far(&self) -> Taken {
        self.0.update_lag_so_far.read()
    }

    /// Counts one change into syncing.
    pub fn record_resync(&self) {
        self.0.resyncs.add_one();
    }

    /// Moves one market from `previous`, `None` for its first state, into
    /// `status`, counting the new status before taking off the old. Neither
    /// gauge waits on the other, so a reader may be off by one meanwhile.
    pub fn record_status(&self, previous: Option<Status>, status: Status) {
        self.0.of(status).fetch_add(1, Ordering::Relaxed);
        if let Some(previous) = previous {
            self.0.of(previous).fetch_sub(1, Ordering::Relaxed);
        }
    }

    /// Takes one market in `status` off the counts: the store removed it,
    /// so it is no longer one of the venue's markets.
    pub fn record_removed(&self, status: Status) {
        self.0.of(status).fetch_sub(1, Ordering::Relaxed);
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

    /// How many of the venue's markets are in each status now, each read
    /// on its own, so a market changing meanwhile can be counted twice or
    /// not at all.
    pub fn statuses(&self) -> StatusCounts {
        let read = |counter: &AtomicU64| counter.load(Ordering::Relaxed);
        StatusCounts {
            live: read(&self.0.live),
            syncing: read(&self.0.syncing),
            excluded: read(&self.0.excluded),
        }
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

    #[test]
    fn statuses_follow_each_market_across_changes() {
        let (load, reader) = venue_load();
        let other_market = load.clone();
        load.record_status(None, Status::Syncing);
        other_market.record_status(None, Status::Syncing);
        load.record_status(Some(Status::Syncing), Status::Live);
        let gap = Status::Excluded(crate::model::Reason::Gap);
        other_market.record_status(Some(Status::Syncing), gap);
        let halted = Status::Excluded(crate::model::Reason::Disconnected);
        other_market.record_status(Some(gap), halted);
        let counts = StatusCounts {
            live: 1,
            syncing: 0,
            excluded: 1,
        };
        assert_eq!(reader.statuses(), counts);
    }
}
