//! One fixed value of each record kind, for this module's tests and the
//! queue's and sender's after it.

use std::sync::Arc;

use bytes::Bytes;

use super::{NodeEvent, Record, SampleBody, Stamped, TaskFailure};
use crate::model::{Amount, FeeRate, Level, Mark, PoolSnapshot, Quote, Reason, Side, StateVersion};
use crate::model::{MarketId, VenueId};
use crate::model::{Status, UnixMicros};
use crate::supervisor::{TaskId, TaskKind, TaskState};

pub fn market() -> MarketId {
    MarketId::parse("coinbase:SOL-USDC").unwrap()
}

pub fn venue() -> VenueId {
    VenueId::parse("coinbase").unwrap()
}

pub fn node() -> Record {
    Record::node(NodeEvent::Started, UnixMicros(1_000))
}

pub fn status() -> Record {
    Record::Status {
        market: market(),
        status: Status::Excluded(Reason::Disconnected),
        previous: Some(Status::Live),
        at: UnixMicros(2_000),
    }
}

/// A raw message of `len` bytes from the fixture venue and market.
pub fn raw_of(len: usize) -> Record {
    Record::Raw {
        venue: venue(),
        market: Some(market()),
        received: UnixMicros(2_500),
        bytes: Bytes::from(vec![b'x'; len]),
    }
}

pub fn raw() -> Record {
    Record::Raw {
        venue: venue(),
        market: Some(market()),
        received: UnixMicros(2_500),
        bytes: Bytes::from_static(br#"{"type":"l2update"}"#),
    }
}

/// A sample of the fixture market holding the given level lists.
pub fn sample_of(bids: Arc<[Level]>, asks: Arc<[Level]>) -> Record {
    Record::Sample {
        market: market(),
        version: StateVersion {
            generation: 0,
            count: 6,
            mark: Mark::Sequence(41),
        },
        at: UnixMicros(2_800),
        venue_time: Some(UnixMicros(2_600)),
        received: UnixMicros(2_700),
        base_decimals: 9,
        quote_decimals: 6,
        body: SampleBody::Book {
            price_decimals: 2,
            bids,
            asks,
        },
    }
}

/// Two bids and one ask.
pub fn sample() -> Record {
    sample_of(
        Arc::from([
            Level {
                price: 15_000,
                size: Amount(2_000_000_000),
            },
            Level {
                price: 14_999,
                size: Amount(500_000_000),
            },
        ]),
        Arc::from([Level {
            price: 15_001,
            size: Amount(1_000_000_000),
        }]),
    )
}

/// A good Whirlpool of the fixture market's shape, shared.
pub fn pool() -> Arc<PoolSnapshot> {
    let pool = crate::orca::snapshot::tests::build(|_| {}).unwrap();
    Arc::new(PoolSnapshot::Whirlpool(pool))
}

/// A sample of the fixture market holding `pool` as its body.
pub fn pool_sample_of(pool: Arc<PoolSnapshot>) -> Record {
    Record::Sample {
        market: market(),
        version: *Quote::version(pool.as_ref()),
        at: UnixMicros(2_850),
        venue_time: Quote::venue_time(pool.as_ref()),
        received: Quote::received(pool.as_ref()),
        base_decimals: pool.base_decimals(),
        quote_decimals: pool.quote_decimals(),
        body: SampleBody::Pool(pool),
    }
}

/// A sample of a fresh fixture pool.
pub fn pool_sample() -> Record {
    pool_sample_of(pool())
}

pub fn print() -> Record {
    Record::Print {
        market: market(),
        version: Some(StateVersion {
            generation: 0,
            count: 7,
            mark: Mark::Sequence(42),
        }),
        venue_time: Some(UnixMicros(2_900)),
        received: UnixMicros(3_000),
        side: Side::BuyBase,
        amount_base: Amount(1_500_000_000),
        amount_quote: Amount(225_000_000),
        base_decimals: 9,
        quote_decimals: 6,
        trade_id: Some("trade-1".to_owned()),
    }
}

pub fn gap() -> Record {
    Record::Gap {
        dropped_raw: 3,
        dropped_kept: 1,
        dropped_bytes: 4_096,
        first_seq: 10,
        last_seq: 13,
        from: UnixMicros(4_000),
        to: UnixMicros(5_000),
    }
}

/// The fixture venue's ingest task, panicked from running into backoff.
pub fn task_state() -> Record {
    Record::TaskState {
        task: TaskId::ingest_venue(&venue()),
        kind: TaskKind::Ingest,
        previous: Some(TaskState::Running),
        state: TaskState::Backoff,
        failure: Some(TaskFailure::Panicked),
        error: Some("index out of bounds".to_owned()),
        location: Some("node/src/ingest.rs:7:9".to_owned()),
        failures: 2,
        at: UnixMicros(6_000),
    }
}

/// The fixture market's taker rate as its exchange reported it, 0.26%.
pub fn fee_rate() -> Record {
    Record::FeeRate {
        market: market(),
        rate: FeeRate::from_ppb(2_600_000).unwrap(),
        at: UnixMicros(7_000),
    }
}

/// Every kind once, and a sample of each shape, in declaration order.
pub fn all() -> Vec<Record> {
    vec![
        node(),
        status(),
        raw(),
        sample(),
        pool_sample(),
        print(),
        gap(),
        task_state(),
        fee_rate(),
    ]
}

/// A record stamped as the first send of the run that started at 1,000.
pub fn stamped(record: Record) -> Stamped {
    Stamped {
        run: UnixMicros(1_000),
        seq: 1,
        record,
    }
}
