//! How a task reads one market, and the set of markets, on the messaging
//! module's generic reader.

use crate::messaging::Reader;
use crate::model::{MarketId, MarketState};

/// A reader of one market's state. Each read hands back a copy, and the
/// channel underneath never leaves the messaging module, so no reader can
/// make a publish wait.
#[derive(Clone, Debug)]
pub struct MarketReader(Reader<MarketState>);

/// The market's entry is gone from the store.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct MarketGone;

impl MarketReader {
    pub(super) fn new(reader: Reader<MarketState>) -> MarketReader {
        MarketReader(reader)
    }

    /// A copy of the state now, marked seen.
    pub fn latest(&mut self) -> MarketState {
        self.0.latest()
    }

    /// Waits until the state is newer than the last one this reader saw
    /// and returns a copy: a reader busy through five publishes wakes once
    /// and gets the fifth. `MarketGone` once the market's entry is gone.
    pub async fn changed(&mut self) -> Result<MarketState, MarketGone> {
        self.0.changed().await.map_err(|_| MarketGone)
    }
}

/// A reader of the store's set of markets, from `watch_markets`.
#[derive(Clone, Debug)]
#[cfg_attr(not(test), expect(dead_code, reason = "the reload's readers watch it"))]
pub struct MarketsReader(Reader<Vec<MarketId>>);

#[cfg_attr(not(test), expect(dead_code, reason = "the reload's readers watch it"))]
impl MarketsReader {
    pub(super) fn new(reader: Reader<Vec<MarketId>>) -> MarketsReader {
        MarketsReader(reader)
    }

    /// Waits for the next reload that adds or removes a market and
    /// returns the new set; a reader busy through two reloads wakes once,
    /// with the second's. Once the store is gone it waits for good.
    pub async fn changed(&mut self) -> Vec<MarketId> {
        match self.0.changed().await {
            Ok(markets) => markets,
            Err(_) => std::future::pending().await,
        }
    }
}
