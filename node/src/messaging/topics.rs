//! The one handle through which every task reaches every topic.

use std::sync::Arc;

use super::Reader;
use crate::manifest::Manifest;
use crate::model::MarketId;
use crate::state::{MarketReader, MarketSetReader, MarketsReader, StateStore};
use crate::writer::StorageSignal;

/// Every topic's reader, one method each. Cheap to clone. The supervisor
/// builds it once, before any task starts, and puts it in every task's
/// context. It holds no logic and hands out no writing end: each method
/// hands back a reader the topic's owner makes or copies.
#[derive(Clone)]
pub struct Topics {
    storage: StorageSignal,
    manifest: Reader<Arc<Manifest>>,
    /// The owner of each market's state and of the market list.
    state: Arc<StateStore>,
}

impl std::fmt::Debug for Topics {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Topics")
            .field("storage", &self.storage)
            .field("manifest", &self.manifest)
            .finish_non_exhaustive()
    }
}

impl Topics {
    /// The handle over each owner's reader.
    pub fn new(
        storage: StorageSignal,
        manifest: Reader<Arc<Manifest>>,
        state: Arc<StateStore>,
    ) -> Self {
        Self {
            storage,
            manifest,
            state,
        }
    }

    /// One market's state, whose one owner is the state store: the
    /// store's own reader, which has seen the state now; `None` for a
    /// market the store does not have.
    pub fn market(&self, market: &MarketId) -> Option<MarketReader> {
        self.state.subscribe(market)
    }

    /// The market list, whose one owner is the state store: its reader,
    /// which has seen the list now, so its `changed` waits for the next
    /// reload that adds or removes a market.
    pub fn markets(&self) -> MarketsReader {
        self.state.watch_markets()
    }

    /// One reader over `markets`, waking once when any of them is published; a
    /// market the store does not have is left out of it.
    pub fn market_set(&self, markets: &[MarketId]) -> MarketSetReader {
        self.state.market_set(markets)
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
    use crate::model::{Publish, Reason, Status};
    use crate::writer::signal::fake::{setup, Kept};
    use crate::writer::{Storage, StorageMarks};

    #[tokio::test(start_paused = true)]
    async fn a_reader_handed_out_after_a_change_waits_for_the_next() {
        let marks = StorageMarks::new(setup(Instant::now(), &Kept::default()));
        let manifest = topic(Arc::new(Manifest::for_test()));
        let (state, _, _) = crate::state::fake::store(&[]);
        let topics = Topics::new(marks.signal(), manifest.reader(), state);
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

    #[tokio::test(start_paused = true)]
    async fn the_market_topics_are_the_store_s_own_readers() {
        let eurc = MarketId::parse("coinbase:EURC-USDC").unwrap();
        let usdt = MarketId::parse("coinbase:USDT-USDC").unwrap();
        let (state, _, _) = crate::state::fake::store(std::slice::from_ref(&eurc));
        let marks = StorageMarks::new(setup(Instant::now(), &Kept::default()));
        let manifest = topic(Arc::new(Manifest::for_test()));
        let topics = Topics::new(marks.signal(), manifest.reader(), Arc::clone(&state));
        assert!(topics.market(&usdt).is_none());
        let mut market = topics.market(&eurc).unwrap();
        let mut set = topics.market_set(&[eurc.clone(), usdt.clone()]);
        let mut markets = topics.markets();
        let (load, _) = crate::load::venue::venue_load();
        state.reload([(usdt.clone(), load)], &[]);
        assert_eq!(markets.changed().await, [eurc.clone(), usdt.clone()]);
        // A market a reload adds is not in an earlier set.
        assert!(set.latest(&usdt).is_none());
        let writer = state.writer(std::slice::from_ref(&eurc));
        writer.publish(&eurc, Publish::Excluded(Reason::Gap));
        assert_eq!(set.changed().await, std::slice::from_ref(&eurc));
        let state_now = market.changed().await.unwrap();
        assert_eq!(state_now.status(), Status::Excluded(Reason::Gap));
    }
}
