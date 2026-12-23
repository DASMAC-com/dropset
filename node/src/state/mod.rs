//! The state store: the one current copy of every market the node keeps.
//! An adapter publishes through its [`StateWriter`]; each reader is woken
//! to read the latest state and never receives every update. See
//! `docs/node/supervisor.md`, "The state store".

mod reader;
pub mod sampler;
mod set_reader;
#[cfg(test)]
mod tests;
mod writer;

#[cfg_attr(
    not(test),
    expect(unused_imports, reason = "`MarketGone` is matched by the readers")
)]
pub use reader::{MarketGone, MarketReader, MarketsReader};
pub use set_reader::MarketSetReader;
pub use writer::StateWriter;

use set_reader::Watcher;

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, RwLock, RwLockReadGuard, RwLockWriteGuard};

use crate::load::venue::{venue_load, VenueLoad, VenueLoadReader};
use crate::logger::Line;
use crate::manifest::Manifest;
use crate::messaging::{topic, Publisher};
use crate::model::{MarketId, MarketState, Publish, Reason, Status, UnixMicros, VenueId};
use crate::records::{Record, RecordSender, RecordsLog};

/// The clock a store reads once per publish.
pub type Clock = Arc<dyn Fn() -> UnixMicros + Send + Sync>;

/// Every market's current state, shared as `Arc<StateStore>`. Built once,
/// before any task starts, and held by the supervisor.
pub struct StateStore {
    /// Taken by `subscribe`, `get`, `markets`, `market_set`, `writer`,
    /// `task_ended` and `reload`; never by a publish, since a writer holds
    /// its own entries.
    markets: RwLock<Markets>,
    shared: Arc<Shared>,
    /// The current set, for `watch_markets`; published once at build and
    /// once per reload that changes it.
    set: Publisher<Vec<MarketId>>,
}

/// The store's map of markets.
#[derive(Default)]
struct Markets {
    current: BTreeMap<MarketId, Arc<Entry>>,
    /// The writer's side of each market removed in this run of the node,
    /// so one added back continues its generation.
    removed: BTreeMap<MarketId, WriterSide>,
    /// Each venue's load counters, kept for the run once the store has
    /// them, so a venue's markets added later, or the venue added back,
    /// count into the set the heartbeat already reads.
    venues: BTreeMap<VenueId, VenueLoad>,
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
#[derive(Clone, Debug, Default)]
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
    /// A reload removed this entry and took it off its venue's load
    /// counters, so a publish through it records no load. The copy kept for
    /// a market added back is taken before this is set.
    off_counts: bool,
    /// One for each set reader over the market, flagged by every
    /// publish that changes the state.
    watchers: Vec<Watcher>,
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
    /// written to `log`. Build a store with a market only after the `Node
    /// Started` record is sent, so that one stays `seq` 1; one with none
    /// sends nothing, and may come first.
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
        let shared = Arc::new(Shared {
            records,
            log,
            clock,
        });
        let store = StateStore {
            markets: RwLock::default(),
            shared,
            set: topic(vec![]),
        };
        // In market order, a market named twice keeping its last load.
        let markets: BTreeMap<_, _> = markets.into_iter().collect();
        store.add(&mut store.write(), markets);
        store.set.publish(store.markets());
        store
    }

    fn read(&self) -> RwLockReadGuard<'_, Markets> {
        self.markets.read().unwrap_or_else(PoisonError::into_inner)
    }

    /// The map, through a poisoned lock too: a removed market leaves the
    /// map only once its publish is done, so a panic in one leaves it.
    fn write(&self) -> RwLockWriteGuard<'_, Markets> {
        self.markets.write().unwrap_or_else(PoisonError::into_inner)
    }

    /// Adds each market the map does not have: syncing since one clock
    /// reading, one record each and no line. Whether any was added.
    fn add(
        &self,
        map: &mut Markets,
        added: impl IntoIterator<Item = (MarketId, VenueLoad)>,
    ) -> bool {
        let since = (self.shared.clock)();
        let mut any = false;
        for (market, load) in added {
            if map.current.contains_key(&market) {
                continue;
            }
            map.venues
                .entry(market.venue())
                .or_insert_with(|| load.clone());
            let side = map.removed.remove(&market);
            // A market removed earlier in this run was last excluded,
            // removed; its generation carries on.
            let previous = side.as_ref().map(|_| Status::Excluded(Reason::Removed));
            // Counted afresh: a removal took the market off the counts.
            load.record_status(None, Status::Syncing);
            let entry = Entry {
                venue: market.venue(),
                market: market.clone(),
                state: topic(MarketState::Syncing { since }),
                load,
                side: Mutex::new(side.unwrap_or_default()),
            };
            map.current.insert(market.clone(), Arc::new(entry));
            self.shared.records.send(Record::Status {
                market,
                status: Status::Syncing,
                previous,
                at: since,
            });
            any = true;
        }
        any
    }

    /// The manifest setter, the hand-on's write at start and at each
    /// reload that loads: the store's markets become those `manifest`
    /// turns on, through `reload`. Each of its venues the store has no
    /// load counters for gets a set, whose reading side is returned, in
    /// the manifest's order, for the heartbeat; a venue's markets share
    /// one set, kept for the run.
    pub fn set_manifest(&self, manifest: &Manifest) -> Vec<(VenueId, VenueLoadReader)> {
        let mut readers = vec![];
        let mut wanted = BTreeMap::new();
        let removed: Vec<MarketId> = {
            let mut map = self.write();
            for (id, venue) in &manifest.venues {
                let load = match map.venues.get(id) {
                    Some(load) => load.clone(),
                    None => {
                        let (load, reader) = venue_load();
                        map.venues.insert(id.clone(), load.clone());
                        readers.push((id.clone(), reader));
                        load
                    }
                };
                for market in &venue.markets {
                    wanted.insert(market.id.clone(), load.clone());
                }
            }
            map.current
                .keys()
                .filter(|market| !wanted.contains_key(*market))
                .cloned()
                .collect()
        };
        // A market the store already has is skipped by the add.
        self.reload(wanted, &removed);
        readers
    }

    /// A manifest change, from `set_manifest`: at start, and at a reload
    /// before its plan is applied, so a task the plan starts finds its
    /// markets. Each market in `removed` is published as excluded,
    /// removed, record and line included, and its entry goes: `subscribe`
    /// and `get` return nothing for it, and a reader still held gets that
    /// last state, then `MarketGone` once its task's writer is dropped; a
    /// writer outliving the change counts no load. Each market in `added`
    /// starts as at start. A reader sees the whole change at once; a
    /// market the reload does not name is not touched.
    pub fn reload(
        &self,
        added: impl IntoIterator<Item = (MarketId, VenueLoad)>,
        removed: &[MarketId],
    ) {
        let mut map = self.write();
        let mut changed = false;
        for market in removed {
            let Some(entry) = map.current.get(market).map(Arc::clone) else {
                continue;
            };
            let mut side = entry.lock();
            let update = Publish::Excluded(Reason::Removed);
            writer::publish_locked(&self.shared, &entry, &mut side, update);
            // No longer one of its venue's markets.
            entry.load.record_removed(entry.state.value().status());
            // That publish was the set readers' last flag: each marks the
            // market gone for good, and one added back is a new entry, in
            // no set.
            for watcher in side.watchers.drain(..) {
                watcher.remove();
            }
            // A copy: a writer outliving its task keeps the rebuild check.
            map.removed.insert(market.clone(), side.clone());
            side.off_counts = true;
            drop(side);
            map.current.remove(market);
            changed = true;
        }
        changed |= self.add(&mut map, added);
        if changed {
            self.set.publish(map.current.keys().cloned().collect());
        }
    }

    /// The handle for one run of a task owning `markets`. A market the
    /// store does not have is left out, so a publish for it panics.
    pub fn writer(&self, markets: &[MarketId]) -> StateWriter {
        let map = self.read();
        let owned = markets
            .iter()
            .filter_map(|market| {
                let entry = map.current.get(market)?;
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
        let map = self.read();
        for entry in markets.iter().filter_map(|market| map.current.get(market)) {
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
        let entry = Arc::clone(self.read().current.get(market)?);
        Some(MarketReader::new(entry.state.reader()))
    }

    /// One reader over `markets`, which wakes once when any of them is
    /// published. A market the store does not have is left out of it.
    pub fn market_set(&self, markets: &[MarketId]) -> MarketSetReader {
        // Held until every watcher is in place, so no reload removes a
        // market between the reader's making and its watcher's push.
        let map = self.read();
        let mut entries: Vec<_> = markets
            .iter()
            .filter_map(|market| map.current.get(market))
            .collect();
        entries.sort_by(|a, b| a.market.cmp(&b.market));
        entries.dedup_by(|a, b| a.market == b.market);
        let watched = entries
            .iter()
            .map(|entry| (entry.market.clone(), entry.state.reader()))
            .collect();
        let (reader, watchers) = MarketSetReader::new(watched);
        for (entry, watcher) in entries.iter().zip(watchers) {
            entry.lock().watchers.push(watcher);
        }
        reader
    }

    /// One market's state now, with no subscription.
    pub fn get(&self, market: &MarketId) -> Option<MarketState> {
        Some(self.read().current.get(market)?.state.value())
    }

    /// The markets the store has now.
    pub fn markets(&self) -> Vec<MarketId> {
        self.read().current.keys().cloned().collect()
    }

    /// A reader of the set of markets, which has seen the set now. Call it
    /// before `markets`: the other order misses a reload between the two.
    #[cfg_attr(not(test), expect(dead_code, reason = "the reload's readers watch it"))]
    pub fn watch_markets(&self) -> MarketsReader {
        MarketsReader::new(self.set.reader())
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

/// A store for a test outside this module.
#[cfg(test)]
pub(crate) mod fake {
    use super::*;
    use crate::records::drops::fake::Kept;
    use crate::records::{queue, QueueReceiver, RecordsLog};

    /// A store over `markets`, its records queued on the receiver and its
    /// lines kept.
    pub fn store(markets: &[MarketId]) -> (Arc<StateStore>, QueueReceiver, Kept) {
        let lines = Kept::default();
        let (store, queued) = logged(markets, Arc::new(lines.clone()));
        (store, queued, lines)
    }

    /// A store over `markets` writing its lines to `lines`.
    pub fn logged(
        markets: &[MarketId],
        lines: Arc<dyn RecordsLog>,
    ) -> (Arc<StateStore>, QueueReceiver) {
        let (records, queued) = queue(1_000_000, UnixMicros(1), Arc::new(Kept::default()));
        let (load, _) = venue_load();
        let markets = markets.iter().map(|market| (market.clone(), load.clone()));
        let store = StateStore::new(markets, records, lines);
        (Arc::new(store), queued)
    }
}
