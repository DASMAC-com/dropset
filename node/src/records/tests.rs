use std::mem::size_of;
use std::sync::Arc;

use bytes::Bytes;

use super::fixtures;
use super::{amount_digits, NodeEvent, Record, SampleBody, Stamped, TaskFailure};
use crate::model::{Amount, FeeRate, Level, MarketId, PoolSnapshot, Status, UnixMicros, VenueId};

const BASE: usize = size_of::<Stamped>();

#[test]
fn node_fills_version_and_build_from_the_binary() {
    let Record::Node {
        event,
        version,
        build,
        ..
    } = Record::node(NodeEvent::Stopped, UnixMicros(9))
    else {
        panic!("not a node record");
    };
    assert_eq!(event, NodeEvent::Stopped);
    assert_eq!(version, env!("CARGO_PKG_VERSION"));
    assert_eq!(build, crate::build());
}

#[test]
fn node_counts_its_two_strings() {
    let record = Record::Node {
        event: NodeEvent::Started,
        at: UnixMicros(1),
        version: String::new(),
        build: String::new(),
    };
    assert_eq!(record.size(), BASE);
    let record = Record::Node {
        event: NodeEvent::Started,
        at: UnixMicros(1),
        version: "0.2.0".to_owned(),
        build: "abc1234".to_owned(),
    };
    assert_eq!(record.size(), BASE + 5 + 7);
}

/// The length of the fixture market id's text.
fn market_len() -> usize {
    fixtures::market().as_str().len()
}

/// The length of the fixture venue id's text.
fn venue_len() -> usize {
    fixtures::venue().as_str().len()
}

#[test]
fn status_counts_only_its_market_id() {
    assert_eq!(fixtures::status().size(), BASE + market_len());
    let first = Record::Status {
        market: fixtures::market(),
        status: Status::Syncing,
        previous: None,
        at: UnixMicros(1),
    };
    assert_eq!(first.size(), BASE + market_len());
    let short = Record::Status {
        market: MarketId::parse("orca:AB-CD").unwrap(),
        status: Status::Live,
        previous: Some(Status::Syncing),
        at: UnixMicros(1),
    };
    assert_eq!(short.size(), BASE + "orca:AB-CD".len());
}

#[test]
fn raw_counts_its_bytes_and_ids() {
    let ids = venue_len() + market_len();
    assert_eq!(fixtures::raw_of(0).size(), BASE + ids);
    assert!(fixtures::raw_of(1_000).size() >= fixtures::raw_of(0).size() + 1_000);
    assert_eq!(
        fixtures::raw().size(),
        BASE + ids + r#"{"type":"l2update"}"#.len()
    );
    let no_market = Record::Raw {
        venue: VenueId::parse("orca").unwrap(),
        market: None,
        received: UnixMicros(1),
        bytes: Bytes::new(),
    };
    assert_eq!(no_market.size(), BASE + "orca".len());
}

#[test]
fn raw_counts_shared_bytes_in_full() {
    let original = fixtures::raw_of(64);
    let Record::Raw { bytes, .. } = &original else {
        panic!("not a raw record");
    };
    let shared = Record::Raw {
        venue: fixtures::venue(),
        market: Some(fixtures::market()),
        received: UnixMicros(1),
        bytes: bytes.clone(),
    };
    let Record::Raw {
        bytes: shared_bytes,
        ..
    } = &shared
    else {
        panic!("not a raw record");
    };
    assert_eq!(shared_bytes.as_ptr(), bytes.as_ptr());
    let full = BASE + venue_len() + market_len() + 64;
    assert_eq!(original.size(), full);
    assert_eq!(shared.size(), full);
}

/// `n` levels, prices falling from 15,000.
fn levels(n: u64) -> Arc<[Level]> {
    (0..n)
        .map(|i| Level {
            price: 15_000 - i,
            size: Amount(u128::from(i) + 1),
        })
        .collect()
}

#[test]
fn sample_counts_its_market_id_and_both_level_lists() {
    let level = size_of::<Level>();
    let empty = fixtures::sample_of(levels(0), levels(0));
    assert_eq!(empty.size(), BASE + market_len());
    assert_eq!(fixtures::sample().size(), BASE + market_len() + 3 * level);
    let lopsided = fixtures::sample_of(levels(5), levels(0));
    assert_eq!(lopsided.size(), BASE + market_len() + 5 * level);
    let both = fixtures::sample_of(levels(5), levels(2));
    assert_eq!(both.size(), BASE + market_len() + 7 * level);
}

#[test]
fn sample_shares_its_level_lists_and_counts_them_in_full() {
    let bids = levels(4);
    let asks = levels(3);
    let sample = fixtures::sample_of(Arc::clone(&bids), Arc::clone(&asks));
    let Record::Sample {
        body:
            SampleBody::Book {
                bids: held_bids,
                asks: held_asks,
                ..
            },
        ..
    } = &sample
    else {
        panic!("not a book sample");
    };
    assert!(Arc::ptr_eq(held_bids, &bids));
    assert!(Arc::ptr_eq(held_asks, &asks));
    assert_eq!(sample.size(), BASE + market_len() + 7 * size_of::<Level>());
}

#[test]
fn a_pool_sample_shares_its_snapshot_and_counts_it_in_full() {
    let pool = fixtures::pool();
    let sample = fixtures::pool_sample_of(Arc::clone(&pool));
    let Record::Sample {
        body: SampleBody::Pool(held),
        ..
    } = &sample
    else {
        panic!("not a pool sample");
    };
    assert!(Arc::ptr_eq(held, &pool));
    let expected = BASE + market_len() + size_of::<PoolSnapshot>() + pool.heap_len();
    assert_eq!(sample.size(), expected);
    // The pool's own market text, its boxed account and its held arrays.
    assert!(pool.heap_len() > size_of::<orca_whirlpools_client::Whirlpool>());
}

#[test]
fn two_pool_bodies_are_equal_only_when_they_share_one_copy() {
    let pool = fixtures::pool();
    assert_eq!(
        fixtures::pool_sample_of(Arc::clone(&pool)),
        fixtures::pool_sample_of(Arc::clone(&pool))
    );
    assert_ne!(
        fixtures::pool_sample_of(pool),
        fixtures::pool_sample_of(fixtures::pool())
    );
    assert_ne!(fixtures::sample(), fixtures::pool_sample());
}

#[test]
fn print_counts_its_trade_id() {
    let Record::Print {
        market,
        version,
        venue_time,
        received,
        side,
        amount_base,
        amount_quote,
        base_decimals,
        quote_decimals,
        ..
    } = fixtures::print()
    else {
        panic!("not a print record");
    };
    let with = |trade_id: Option<String>| Record::Print {
        market: market.clone(),
        version,
        venue_time,
        received,
        side,
        amount_base,
        amount_quote,
        base_decimals,
        quote_decimals,
        trade_id,
    };
    let base = BASE + market_len();
    assert_eq!(with(None).size(), base);
    assert_eq!(with(Some(String::new())).size(), base);
    assert_eq!(with(Some("x".repeat(40))).size(), base + 40);
}

#[test]
fn gap_holds_nothing_on_the_heap() {
    assert_eq!(fixtures::gap().size(), BASE);
}

#[test]
fn task_state_counts_its_id_error_and_location() {
    let Record::TaskState {
        task,
        kind,
        previous,
        state,
        failure,
        failures,
        at,
        ..
    } = fixtures::task_state()
    else {
        panic!("not a task-state record");
    };
    let with = |error: Option<&str>, location: Option<&str>| Record::TaskState {
        task: task.clone(),
        kind,
        previous,
        state,
        failure,
        error: error.map(str::to_owned),
        location: location.map(str::to_owned),
        failures,
        at,
    };
    let base = BASE + "ingest:coinbase".len();
    assert_eq!(with(None, None).size(), base);
    assert_eq!(with(Some("x".repeat(30).as_str()), None).size(), base + 30);
    assert_eq!(with(None, Some("a.rs:1:2")).size(), base + 8);
    assert_eq!(
        fixtures::task_state().size(),
        base + "index out of bounds".len() + "node/src/ingest.rs:7:9".len()
    );
}

#[test]
fn fee_rate_counts_only_its_market_id() {
    assert_eq!(fixtures::fee_rate().size(), BASE + market_len());
    let short = Record::FeeRate {
        market: MarketId::parse("kraken:AB-CD").unwrap(),
        rate: FeeRate::ZERO,
        at: UnixMicros(1),
    };
    assert_eq!(short.size(), BASE + "kraken:AB-CD".len());
}

#[test]
fn a_task_failure_has_the_supervisors_words_and_its_own_for_a_panic() {
    use crate::supervisor::ErrorKind;
    for kind in [
        ErrorKind::Config,
        ErrorKind::Auth,
        ErrorKind::Failed,
        ErrorKind::Returned,
    ] {
        assert_eq!(TaskFailure::from(kind).as_str(), kind.as_str());
    }
    assert_eq!(TaskFailure::Panicked.as_str(), "panicked");
}

#[test]
fn every_fixture_is_at_least_a_stamp() {
    let records = fixtures::all();
    assert_eq!(records.len(), 9);
    for record in records {
        let size = record.size();
        let stamped = fixtures::stamped(record);
        assert_eq!(stamped.seq, 1);
        assert!(size >= BASE);
    }
}

#[test]
fn the_largest_amount_survives_as_digits() {
    assert_eq!(
        amount_digits(Amount(u128::MAX)),
        "340282366920938463463374607431768211455"
    );
    assert_eq!(
        amount_digits(Amount(u128::MAX)).parse::<u128>(),
        Ok(u128::MAX)
    );
}

#[test]
fn zero_is_one_digit() {
    assert_eq!(amount_digits(Amount(0)), "0");
}
