//! One fixed value of each record kind, for this module's tests and the
//! queue's and sender's after it.

use bytes::Bytes;

use super::{NodeEvent, Record, Stamped};
use crate::model::{Amount, Mark, Reason, Side, StateVersion, Status, UnixMicros};
// STAND-IN(id-types): the supervisor's ids until the core types build's.
use crate::supervisor::task::{MarketId, VenueId};

pub fn market() -> MarketId {
    MarketId::new("coinbase:SOL-USDC")
}

pub fn venue() -> VenueId {
    VenueId::new("coinbase")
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

/// Every kind once, in declaration order.
pub fn all() -> Vec<Record> {
    vec![node(), status(), raw(), print(), gap()]
}

/// A record stamped as the first send of the run that started at 1,000.
pub fn stamped(record: Record) -> Stamped {
    Stamped {
        run: UnixMicros(1_000),
        seq: 1,
        record,
    }
}
