//! What the node keeps: every record it sends to storage, the stamp each
//! one carries, how many bytes a record holds in memory, and the queue
//! those bytes bound (`docs/node/records.md`, "The records").
//!
//! The sender assigns the stamp. The sampler sends its samples, and stage
//! 3 of the stop its `Node Stopped`. The task-state record is built and
//! sent by the sender setup wires into the supervisor's effects.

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
    Amount, FeeRate, Level, MarketId, PoolSnapshot, Side, StateVersion, Status as MarketStatus,
    UnixMicros, VenueId,
};
use crate::supervisor::{ErrorKind, TaskId, TaskKind, TaskState};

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
    /// A copy of one live market taken by the sampler. `at` is when the
    /// sampler took it; `received` and `venue_time` are the copy's own.
    /// What is a book's or a pool's own is in `body`.
    Sample {
        market: MarketId,
        version: StateVersion,
        at: UnixMicros,
        venue_time: Option<UnixMicros>,
        received: UnixMicros,
        base_decimals: u8,
        quote_decimals: u8,
        body: SampleBody,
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
    /// A supervised task's state changed. `error` is always scrubbed, then
    /// cut, before the record is built, and never `Some("")`.
    TaskState {
        /// The task's id as the log lines show it (`ingest:kraken`).
        task: TaskId,
        kind: TaskKind,
        /// `None` when the task was just added, at the node's start or by a
        /// reload.
        previous: Option<TaskState>,
        state: TaskState,
        /// Why the run ended: set exactly when a running task went to
        /// backoff or parked.
        failure: Option<TaskFailure>,
        /// A returned error's text or a panic's kept message.
        error: Option<String>,
        /// Where the task panicked, `file:line:column`; only with a
        /// `Panicked` failure the panic hook noted a location for.
        location: Option<String>,
        /// The task's failures in a row after this change.
        failures: u32,
        at: UnixMicros,
    },
    /// The taker fee rate an exchange says it charges on a market: a
    /// reported rate, never a fee paid. Always the exchange's own figure,
    /// never a hand-set fee, so no field says where it came from.
    FeeRate {
        market: MarketId,
        rate: FeeRate,
        /// The node's clock when the exchange's answer arrived.
        at: UnixMicros,
    },
}

/// A sample's shape: a book's levels, or a pool, which carries its kind.
/// The level lists and the pool are the live snapshot's, shared and not
/// copied.
#[derive(Clone, Debug)]
pub enum SampleBody {
    /// An exchange's book: its price decimals and both level lists, best
    /// first.
    Book {
        price_decimals: u8,
        bids: Arc<[Level]>,
        asks: Arc<[Level]>,
    },
    /// A pool on a chain, the live copy itself.
    Pool(Arc<PoolSnapshot>),
}

/// Two bodies are equal when their books' fields are, or when they share
/// one pool copy: a pool snapshot has no equality of its own.
impl PartialEq for SampleBody {
    fn eq(&self, other: &Self) -> bool {
        match (self, other) {
            (
                SampleBody::Book {
                    price_decimals,
                    bids,
                    asks,
                },
                SampleBody::Book {
                    price_decimals: other_decimals,
                    bids: other_bids,
                    asks: other_asks,
                },
            ) => price_decimals == other_decimals && bids == other_bids && asks == other_asks,
            (SampleBody::Pool(pool), SampleBody::Pool(other_pool)) => Arc::ptr_eq(pool, other_pool),
            (SampleBody::Book { .. }, SampleBody::Pool(_))
            | (SampleBody::Pool(_), SampleBody::Book { .. }) => false,
        }
    }
}

impl Eq for SampleBody {}

/// What a `Node` record marks.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NodeEvent {
    Started,
    Stopped,
}

/// Why a task's run ended, on a task-state record: the supervisor's four
/// error kinds, and a panic, said rather than inferred.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TaskFailure {
    Config,
    Auth,
    Failed,
    Returned,
    Panicked,
}

impl TaskFailure {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Config => "config",
            Self::Auth => "auth",
            Self::Failed => "failed",
            Self::Returned => "returned",
            Self::Panicked => "panicked",
        }
    }
}

impl From<ErrorKind> for TaskFailure {
    fn from(kind: ErrorKind) -> Self {
        match kind {
            ErrorKind::Config => Self::Config,
            ErrorKind::Auth => Self::Auth,
            ErrorKind::Failed => Self::Failed,
            ErrorKind::Returned => Self::Returned,
        }
    }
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
    /// each level list as its length times the size of `Level`, a pool
    /// sample's snapshot and what it holds, each string, each id's text).
    /// Lengths, not what the allocator set aside; a part shared with
    /// another holder is counted in full.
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
            Record::Sample { market, body, .. } => {
                let body = match body {
                    SampleBody::Book { bids, asks, .. } => {
                        levels_len(bids).saturating_add(levels_len(asks))
                    }
                    SampleBody::Pool(pool) => {
                        size_of::<PoolSnapshot>().saturating_add(pool.heap_len())
                    }
                };
                market.as_str().len().saturating_add(body)
            }
            Record::Print {
                market, trade_id, ..
            } => market
                .as_str()
                .len()
                .saturating_add(trade_id.as_ref().map_or(0, String::len)),
            Record::Gap { .. } => 0,
            Record::TaskState {
                task,
                error,
                location,
                ..
            } => task
                .as_str()
                .len()
                .saturating_add(error.as_ref().map_or(0, String::len))
                .saturating_add(location.as_ref().map_or(0, String::len)),
            Record::FeeRate { market, .. } => market.as_str().len(),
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
