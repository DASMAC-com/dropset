//! How a task reads one market, on the messaging module's generic reader.

use crate::messaging::Reader;
use crate::model::MarketState;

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
