//! The adapter's handle: publishing a market's state and handing out the
//! labels its copies carry.

use std::collections::BTreeMap;
use std::fmt;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use super::{status_line, Entry, Shared, Watcher, WriterSide};
use crate::model::{
    Mark, MarketId, MarketState, Publish, Reason, Snapshot, StateVersion, Status, UnixMicros,
};
use crate::records::Record;

/// The handle one run of a task publishes its markets through. Cheap to
/// clone; it reaches its markets without the store's map, and has no
/// read. Any call for a market it does not own panics, in every build:
/// the supervisor's guard turns that into a failed task.
///
/// Every clone shares the label counts, so two clones publishing one
/// market can publish out of label order, with no panic: an adapter that
/// publishes one market from two concurrent places owns that order.
///
/// Once the supervisor has ended the run's handle, no clone of it
/// publishes, and its labels move nothing: a clone a task left running
/// cannot reach a market after `task_ended`.
#[derive(Clone)]
pub struct StateWriter {
    owned: Arc<BTreeMap<MarketId, Arc<Entry>>>,
    shared: Arc<Shared>,
    /// Set once the run has ended; read under a market's lock.
    ended: Arc<AtomicBool>,
}

impl fmt::Debug for StateWriter {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("StateWriter")
            .field("markets", &self.owned.keys().collect::<Vec<_>>())
            .field("ended", &self.is_ended())
            .finish_non_exhaustive()
    }
}

impl StateWriter {
    pub(super) fn new(owned: BTreeMap<MarketId, Arc<Entry>>, shared: Arc<Shared>) -> Self {
        StateWriter {
            owned: Arc::new(owned),
            shared,
            ended: Arc::default(),
        }
    }

    /// The supervisor's call once the run has ended, before `task_ended`.
    /// A publish holding a market's lock now finishes first; every later
    /// one, from any clone, changes nothing.
    pub(crate) fn end(&self) {
        self.ended.store(true, Ordering::Release);
    }

    fn is_ended(&self) -> bool {
        self.ended.load(Ordering::Acquire)
    }

    fn entry(&self, market: &MarketId) -> &Entry {
        match self.owned.get(market) {
            Some(entry) => entry,
            None => panic!("{market} is not a market this task owns"),
        }
    }

    /// Sets the market's state. Never waits. Publishing the status it
    /// already has changes nothing, save that a live copy on a live market
    /// replaces the copy and keeps `since`. A live copy breaking the
    /// rebuild check is not published, and the call panics.
    pub fn publish(&self, market: &MarketId, update: Publish) {
        let entry = self.entry(market);
        let mut side = entry.lock();
        // Read under the lock `task_ended` takes after `end`, so no publish
        // of an ended run lands after its markets are excluded.
        if self.is_ended() {
            return;
        }
        publish_locked(&self.shared, entry, &mut side, update);
    }

    /// The label for the market's next copy: its current generation and
    /// the next count. Panics before the market's first `new_generation`
    /// in this run of the node, and when the count would run out.
    pub fn next_version(&self, market: &MarketId, mark: Mark) -> StateVersion {
        let mut side = self.entry(market).lock();
        let Some(generation) = side.generation else {
            panic!("{market} has no generation: call new_generation first");
        };
        let count = side.next_count;
        let Some(next) = count.checked_add(1) else {
            panic!("{market} ran out of counts in generation {generation}");
        };
        if !self.is_ended() {
            side.next_count = next;
        }
        StateVersion {
            generation,
            count,
            mark,
        }
    }

    /// The label for the first copy of a rebuild: the next generation,
    /// count 0 (generation 0 the first time). Panics when the generation
    /// would run out.
    pub fn new_generation(&self, market: &MarketId, mark: Mark) -> StateVersion {
        let mut side = self.entry(market).lock();
        let generation = match side.generation {
            None => 0,
            Some(current) => match current.checked_add(1) {
                Some(next) => next,
                None => panic!("{market} ran out of generations"),
            },
        };
        // An ended run's label is never published, so it moves nothing the
        // next run's labels read.
        if !self.is_ended() {
            side.generation = Some(generation);
            side.next_count = 1;
        }
        StateVersion {
            generation,
            count: 0,
            mark,
        }
    }
}

/// A publish, its market's lock held. Reads the clock once; then compares
/// the statuses, replaces the state (waking the readers), and on a change
/// sends the status record and writes the line; then counts the load.
pub(super) fn publish_locked(
    shared: &Shared,
    entry: &Entry,
    side: &mut WriterSide,
    update: Publish,
) {
    let now = (shared.clock)();
    let current = entry.state.value();
    let status = match &update {
        Publish::Syncing => Status::Syncing,
        Publish::Live(_) => Status::Live,
        Publish::Excluded(reason) => Status::Excluded(*reason),
    };
    let changed = status != current.status();
    let live = match update {
        Publish::Live(snapshot) => Some(snapshot),
        // The status it already has: nothing changes and nobody wakes.
        Publish::Syncing | Publish::Excluded(_) if !changed => return,
        Publish::Syncing | Publish::Excluded(_) => None,
    };
    let copy = live.as_ref().map(|snapshot| {
        let copy = copy_facts(snapshot);
        check_rebuild(&entry.market, side, copy.version);
        copy
    });

    let since = if changed { now } else { current.since() };
    let state = match (live, status) {
        (Some(snapshot), _) => MarketState::Live { snapshot, since },
        (None, Status::Excluded(reason)) => MarketState::Excluded { reason, since },
        (None, _) => MarketState::Syncing { since },
    };
    entry.state.publish(state.clone());
    // Flag every set reader over the market, letting go of the dropped.
    side.watchers.retain(Watcher::flag);

    if changed {
        if needs_rebuild(status) {
            side.rebuild_due = true;
        }
        // A refused record is the queue's drop: the state has changed and
        // the line is written all the same.
        shared.records.send(Record::Status {
            market: entry.market.clone(),
            status,
            previous: Some(current.status()),
            at: since,
        });
        shared.log.write(&status_line(entry, &current, &state));
    }

    if let Some(copy) = &copy {
        side.last_live = Some(copy.version.generation);
        side.rebuild_due = false;
    }
    // A removed entry is off the counts: a writer outliving the reload
    // that removed it counts nothing.
    if side.off_counts {
        return;
    }
    if changed {
        entry.load.record_status(Some(current.status()), status);
    }
    if let Some(copy) = copy {
        entry.load.record_live(now, copy.received, copy.venue_time);
    } else if changed && status == Status::Syncing {
        entry.load.record_resync();
    }
}

/// What a publish reads off a copy.
#[derive(Clone, Copy)]
struct CopyFacts {
    version: StateVersion,
    received: UnixMicros,
    venue_time: Option<UnixMicros>,
}

fn copy_facts(snapshot: &Snapshot) -> CopyFacts {
    match snapshot {
        Snapshot::Book(book) => CopyFacts {
            version: book.version(),
            received: book.received(),
            venue_time: book.venue_time(),
        },
    }
}

/// Whether a change into `status` means the copy must be rebuilt: syncing,
/// or excluded for any reason but a halt, which a venue lifts with the
/// book it had.
fn needs_rebuild(status: Status) -> bool {
    match status {
        Status::Syncing => true,
        Status::Excluded(reason) => reason != Reason::Halted,
        Status::Live => false,
    }
}

/// Panics, before anything is changed, when a live copy does not carry the
/// market's current generation, or carries the same or an older one than
/// the last live copy when a rebuild is due.
fn check_rebuild(market: &MarketId, side: &WriterSide, version: StateVersion) {
    let generation = version.generation;
    if side.generation != Some(generation) {
        panic!(
            "{market}: a live copy of generation {generation} is not of the \
             current generation {:?}",
            side.generation
        );
    }
    if let (true, Some(last)) = (side.rebuild_due, side.last_live) {
        if generation <= last {
            panic!(
                "{market}: a live copy after a rebuild carries generation \
                 {generation}, not above the last live copy's {last}"
            );
        }
    }
}
