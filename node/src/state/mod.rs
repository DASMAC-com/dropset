//! The state store: the one current copy of every market the node keeps.
//! An adapter publishes through its [`StateWriter`]; each reader is woken
//! to read the latest state and never receives every update. See
//! `docs/node.md`, "The state store".

mod reader;
#[cfg(test)]
mod tests;
mod writer;

#[cfg_attr(
    not(test),
    expect(unused_imports, reason = "`MarketGone` is matched by the readers")
)]
pub use reader::{MarketGone, MarketReader};
pub use writer::StateWriter;

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use crate::load::venue::VenueLoad;
use crate::logger::Line;
use crate::messaging::{topic, Publisher};
use crate::model::{MarketId, MarketState, Publish, Reason, Status, UnixMicros, VenueId};
use crate::records::{Record, RecordSender, RecordsLog};

/// The clock a store reads once per publish.
pub type Clock = Arc<dyn Fn() -> UnixMicros + Send + Sync>;

/// Every market's current state, shared as `Arc<StateStore>`. The
/// supervisor builds it once, before any task starts.
pub struct StateStore {
    markets: BTreeMap<MarketId, Arc<Entry>>,
    shared: Arc<Shared>,
}

/// What every market's publish shares: the record sender and where the
/// `market status` line goes, whose two locks (the queue's and the
/// logger's) are the only ones all markets take, and only on a change of
/// status; and the clock.
struct Shared {
    records: RecordSender,
    log: Arc<dyn RecordsLog>,
    clock: Clock,
}

/// One market: its state, its venue and its load counters, and the
/// writer's side behind the market's own lock.
struct Entry {
    market: MarketId,
    venue: VenueId,
    state: Publisher<MarketState>,
    load: VenueLoad,
    side: Mutex<WriterSide>,
}

/// The writer's side of one market: the labels and the rebuild check's
/// notes. Its lock is held across the whole of a publish, so two clones of
/// a handle publishing one market keep their records in order.
#[derive(Debug, Default)]
struct WriterSide {
    /// `None` until the first `new_generation` of this run of the node.
    generation: Option<u32>,
    /// The count the next `next_version` hands out.
    next_count: u64,
    /// The generation the last live copy carried.
    last_live: Option<u32>,
    /// Since its last live copy the market has changed into syncing, or
    /// into excluded for any reason but a halt, or its task has ended, so
    /// the next live copy must carry a higher generation.
    rebuild_due: bool,
}

impl Entry {
    /// The writer's side, through a poisoned lock too: every panic under
    /// it comes before the side or the state is changed.
    fn lock(&self) -> MutexGuard<'_, WriterSide> {
        self.side.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl StateStore {
    /// The store for `markets`, each with its venue's load counters, its
    /// records sent through `records` and its `market status` lines
    /// written to `log`. Build it only after the `Node Started` record is
    /// sent, so that one stays `seq` 1.
    #[cfg_attr(
        test,
        expect(dead_code, reason = "the tests build the store on their clock")
    )]
    pub fn new(
        markets: impl IntoIterator<Item = (MarketId, VenueLoad)>,
        records: RecordSender,
        log: Arc<dyn RecordsLog>,
    ) -> StateStore {
        StateStore::with_clock(markets, records, log, Arc::new(UnixMicros::now))
    }

    /// `new`, with the clock each publish reads.
    pub(crate) fn with_clock(
        markets: impl IntoIterator<Item = (MarketId, VenueLoad)>,
        records: RecordSender,
        log: Arc<dyn RecordsLog>,
        clock: Clock,
    ) -> StateStore {
        // One reading for every market's first state.
        let since = clock();
        let markets: BTreeMap<_, _> = markets
            .into_iter()
            .map(|(market, load)| {
                let entry = Entry {
                    venue: market.venue(),
                    market: market.clone(),
                    state: topic(MarketState::Syncing { since }),
                    load,
                    side: Mutex::default(),
                };
                (market, Arc::new(entry))
            })
            .collect();
        // A first state sends its record and writes no line.
        for market in markets.keys() {
            records.send(Record::Status {
                market: market.clone(),
                status: Status::Syncing,
                previous: None,
                at: since,
            });
        }
        let shared = Arc::new(Shared {
            records,
            log,
            clock,
        });
        StateStore { markets, shared }
    }

    /// The handle for one run of a task owning `markets`. A market the
    /// store does not have is left out, so a publish for it panics.
    pub fn writer(&self, markets: &[MarketId]) -> StateWriter {
        let owned = markets
            .iter()
            .filter_map(|market| {
                let entry = self.markets.get(market)?;
                Some((market.clone(), Arc::clone(entry)))
            })
            .collect();
        StateWriter::new(owned, Arc::clone(&self.shared))
    }

    /// The supervisor's call once a task has ended: each of its markets
    /// not already excluded is published as excluded, disconnected,
    /// record and line included. One already excluded keeps its reason
    /// and its time. Each must be rebuilt before it is live again.
    pub fn task_ended(&self, markets: &[MarketId]) {
        for entry in markets.iter().filter_map(|market| self.markets.get(market)) {
            let mut side = entry.lock();
            side.rebuild_due = true;
            if !matches!(entry.state.value(), MarketState::Excluded { .. }) {
                let update = Publish::Excluded(Reason::Disconnected);
                writer::publish_locked(&self.shared, entry, &mut side, update);
            }
        }
    }

    /// A reader of one market, which has seen its state now; `None` for a
    /// market the store does not have.
    pub fn subscribe(&self, market: &MarketId) -> Option<MarketReader> {
        let entry = self.markets.get(market)?;
        Some(MarketReader::new(entry.state.reader()))
    }

    /// One market's state now, with no subscription.
    pub fn get(&self, market: &MarketId) -> Option<MarketState> {
        Some(self.markets.get(market)?.state.value())
    }
}

/// The `market status` line for a change from `previous` to `state`.
fn status_line(entry: &Entry, previous: &MarketState, state: &MarketState) -> Line {
    const MICROS_PER_SEC: u64 = 1_000_000;
    let lasted = state.since().since(previous.since());
    Line::MarketStatus {
        market: entry.market.as_str().to_owned(),
        venue: entry.venue.as_str().to_owned(),
        status: state.status(),
        previous: previous.status(),
        previous_secs: lasted.checked_div(MICROS_PER_SEC).unwrap_or(0),
    }
}
