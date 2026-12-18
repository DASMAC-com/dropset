//! What the node keeps: every record it sends to storage, the stamp each
//! one carries, how many bytes a record holds in memory, and the queue
//! those bytes bound (`docs/node/records.md`, "The records").
//!
//! The sender assigns the stamp; no task sends a record yet, only stage
//! 3 of the stop its `Node Stopped`.

pub mod drops;
#[cfg(test)]
pub mod fixtures;
pub mod queue;
#[cfg(test)]
mod tests;

pub use drops::{RecordFigures, RecordTotals, RecordsLog};
pub use queue::{queue, QueueReceiver, RecordSender};

use std::mem::size_of;
use std::sync::Arc;

use bytes::Bytes;

use crate::model::{
    Amount, Level, MarketId, Side, StateVersion, Status as MarketStatus, UnixMicros, VenueId,
};

/// One record with the stamp that makes it unique: `(run, seq)` is the key
/// of a stored record.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Stamped {
    /// The time of this run's `Node Started` record, the same on every
    /// record of a run.
    pub run: UnixMicros,
    /// From 1 in each run, one higher per send.
    pub seq: u64,
    pub record: Record,
}

/// Every kind of record the node keeps.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Record {
    /// The node started or stopped.
    Node {
        event: NodeEvent,
        at: UnixMicros,
        /// The node crate's version.
        version: String,
        /// The commit the binary was built from, fixed at compile time.
        build: String,
    },
    /// A market's status changed.
    Status {
        market: MarketId,
        status: MarketStatus,
        /// `None` on a market's first status in a run.
        previous: Option<MarketStatus>,
        at: UnixMicros,
    },
    /// One message exactly as the venue sent it. No field says whether the
    /// venue is an exchange or a chain.
    Raw {
        venue: VenueId,
        market: Option<MarketId>,
        received: UnixMicros,
        bytes: Bytes,
    },
    /// A copy of one book taken by the sampler. `at` is when the sampler
    /// took it; `received` and `venue_time` are the copy's own. The level
    /// lists are the snapshot's, shared and not copied.
    Sample {
        market: MarketId,
        version: StateVersion,
        at: UnixMicros,
        venue_time: Option<UnixMicros>,
        received: UnixMicros,
        price_decimals: u8,
        base_decimals: u8,
        quote_decimals: u8,
        bids: Arc<[Level]>,
        asks: Arc<[Level]>,
    },
    /// One trade. `side` is the taker's; there is no fee field.
    Print {
        market: MarketId,
        version: Option<StateVersion>,
        venue_time: Option<UnixMicros>,
        received: UnixMicros,
        side: Side,
        amount_base: Amount,
        amount_quote: Amount,
        base_decimals: u8,
        quote_decimals: u8,
        trade_id: Option<String>,
    },
    /// One per run of drops. `dropped_raw` counts exchange raw messages
    /// lost; `dropped_kept` counts every other record lost, chain events
    /// among them.
    Gap {
        dropped_raw: u64,
        dropped_kept: u64,
        dropped_bytes: u64,
        first_seq: u64,
        last_seq: u64,
        from: UnixMicros,
        to: UnixMicros,
    },
}

/// What a `Node` record marks.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NodeEvent {
    Started,
    Stopped,
}

impl Record {
    /// A `Node` record, its version and build filled from the binary, so no
    /// caller passes them.
    pub fn node(event: NodeEvent, at: UnixMicros) -> Self {
        Record::Node {
            event,
            at,
            version: env!("CARGO_PKG_VERSION").to_owned(),
            build: crate::build().to_owned(),
        }
    }

    /// The bytes this record holds once stamped: the size of `Stamped`
    /// plus the length of everything it holds on the heap (the raw bytes,
    /// each level list as its length times the size of `Level`, each
    /// string, each id's text). Lengths, not what the allocator set aside;
    /// a part shared with another holder is counted in full.
    pub fn size(&self) -> usize {
        // No wildcard arm: a new kind must not compile without a size.
        let heap = match self {
            Record::Node { version, build, .. } => version.len().saturating_add(build.len()),
            Record::Status { market, .. } => market.as_str().len(),
            Record::Raw {
                venue,
                market,
                bytes,
                ..
            } => venue
                .as_str()
                .len()
                .saturating_add(market.as_ref().map_or(0, |m| m.as_str().len()))
                .saturating_add(bytes.len()),
            Record::Sample {
                market, bids, asks, ..
            } => market
                .as_str()
                .len()
                .saturating_add(levels_len(bids))
                .saturating_add(levels_len(asks)),
            Record::Print {
                market, trade_id, ..
            } => market
                .as_str()
                .len()
                .saturating_add(trade_id.as_ref().map_or(0, String::len)),
            Record::Gap { .. } => 0,
        };
        size_of::<Stamped>().saturating_add(heap)
    }
}

/// The bytes a level list holds: its length times the size of `Level`.
fn levels_len(levels: &[Level]) -> usize {
    levels.len().saturating_mul(size_of::<Level>())
}

/// An amount as storage takes it: a string of decimal digits, never a
/// number, read with the decimals carried on the same record.
pub fn amount_digits(amount: Amount) -> String {
    amount.0.to_string()
}
