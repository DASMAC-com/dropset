//! The reader over a set of markets: it wakes once when any of them
//! changes, is told which, and reads the newest of each.
//!
//! Each market's writer side keeps one [`Watcher`] for every set reader
//! over it. A publish raises the watcher's flag and wakes its reader,
//! under the market's own lock, which the publish already holds; nothing
//! waits on the reader. A slow reader's pending work is one flag per
//! market, never a queue.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Weak};

use tokio::sync::Notify;

use crate::messaging::Reader;
use crate::model::{MarketId, MarketState, Reason};

/// One reader over the markets it was asked for that the store has.
#[derive(Debug)]
pub struct MarketSetReader {
    /// Sorted and without repeats; a market's index is its flags'.
    markets: Vec<Watched>,
    wake: Arc<SetWake>,
}

#[derive(Debug)]
struct Watched {
    market: MarketId,
    state: Reader<MarketState>,
}

/// What the publishes and the reader share: for each market a changed
/// flag and a gone flag, and the reader's wake.
#[derive(Debug)]
pub(super) struct SetWake {
    flags: Box<[AtomicBool]>,
    /// Set by a reload that removed the market, and never cleared, so a
    /// publish through a writer still holding the old entry cannot bring
    /// it back.
    gone: Box<[AtomicBool]>,
    notify: Notify,
}

/// One set reader's place on one market, kept on the market's writer
/// side. It holds the reader weakly, so a dropped reader stops being
/// flagged.
#[derive(Clone, Debug)]
pub(super) struct Watcher {
    wake: Weak<SetWake>,
    index: usize,
}

impl Watcher {
    /// Raises the flag and wakes the reader; `false` once the reader is
    /// dropped, so the watcher can be let go.
    pub(super) fn flag(&self) -> bool {
        let Some(wake) = self.wake.upgrade() else {
            return false;
        };
        if let Some(flag) = wake.flags.get(self.index) {
            flag.store(true, Ordering::Release);
        }
        wake.notify.notify_one();
        true
    }

    /// Marks the market gone for good, for a reload that removed it, after
    /// the removal's publish has flagged it.
    pub(super) fn remove(&self) {
        let Some(wake) = self.wake.upgrade() else {
            return;
        };
        if let Some(gone) = wake.gone.get(self.index) {
            gone.store(true, Ordering::Release);
        }
    }
}

impl MarketSetReader {
    /// A reader over `markets`, each with its topic's reader, sorted and
    /// without repeats; and the watcher each market's side must keep.
    pub(super) fn new(markets: Vec<(MarketId, Reader<MarketState>)>) -> (Self, Vec<Watcher>) {
        let unset = || markets.iter().map(|_| AtomicBool::new(false)).collect();
        let wake = Arc::new(SetWake {
            flags: unset(),
            gone: unset(),
            notify: Notify::new(),
        });
        let watchers = (0..markets.len())
            .map(|index| Watcher {
                wake: Arc::downgrade(&wake),
                index,
            })
            .collect();
        let markets = markets
            .into_iter()
            .map(|(market, state)| Watched { market, state })
            .collect();
        (MarketSetReader { markets, wake }, watchers)
    }

    /// Waits until at least one of its markets was published since this
    /// last returned, then lists each such market once, however many
    /// times it was published. A market a reload removes is listed once
    /// more: the reload lets go of its watchers, so nothing flags it again.
    /// With no market at all it waits forever.
    pub async fn changed(&mut self) -> Vec<MarketId> {
        loop {
            let listed = self.take_flagged();
            if !listed.is_empty() {
                return listed;
            }
            // A flag raised since the take left a permit, so this wait
            // ends at once.
            self.wake.notify.notified().await;
        }
    }

    fn take_flagged(&self) -> Vec<MarketId> {
        self.markets
            .iter()
            .zip(self.wake.flags.iter())
            .filter(|(_, flag)| flag.swap(false, Ordering::AcqRel))
            .map(|(watched, _)| watched.market.clone())
            .collect()
    }

    /// A copy of one market's state now; nothing for a market not in the
    /// set or gone.
    pub fn latest(&mut self, market: &MarketId) -> Option<MarketState> {
        let index = self
            .markets
            .binary_search_by(|watched| watched.market.cmp(market))
            .ok()?;
        self.markets.get_mut(index)?.current(&self.wake, index)
    }
}

impl Watched {
    /// The state now; nothing once a reload has removed the market: its
    /// gone flag is set, or its state is still the removal's own.
    fn current(&mut self, wake: &SetWake, index: usize) -> Option<MarketState> {
        let gone = wake
            .gone
            .get(index)
            .is_some_and(|gone| gone.load(Ordering::Acquire));
        if gone {
            return None;
        }
        match self.state.latest() {
            MarketState::Excluded {
                reason: Reason::Removed,
                ..
            } => None,
            state => Some(state),
        }
    }
}
