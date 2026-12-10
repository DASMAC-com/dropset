use std::mem::size_of;

use super::fixtures;
use super::{amount_digits, NodeEvent, Record, Stamped};
use crate::model::{Amount, Status, UnixMicros};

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

#[test]
fn status_holds_nothing_on_the_heap() {
    assert_eq!(fixtures::status().size(), BASE);
    let first = Record::Status {
        market: fixtures::market(),
        status: Status::Syncing,
        previous: None,
        at: UnixMicros(1),
    };
    assert_eq!(first.size(), BASE);
}

#[test]
fn raw_counts_its_bytes() {
    assert_eq!(fixtures::raw_of(0).size(), BASE);
    assert!(fixtures::raw_of(1_000).size() >= fixtures::raw_of(0).size() + 1_000);
    assert_eq!(
        fixtures::raw().size(),
        BASE + r#"{"type":"l2update"}"#.len()
    );
}

#[test]
fn raw_counts_shared_bytes_in_full() {
    let Record::Raw { bytes, .. } = fixtures::raw_of(64) else {
        panic!("not a raw record");
    };
    let shared = Record::Raw {
        venue: fixtures::venue(),
        market: None,
        received: UnixMicros(1),
        bytes: bytes.clone(),
    };
    assert_eq!(shared.size(), BASE + 64);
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
    assert_eq!(with(None).size(), BASE);
    assert_eq!(with(Some(String::new())).size(), BASE);
    assert_eq!(with(Some("x".repeat(40))).size(), BASE + 40);
}

#[test]
fn gap_holds_nothing_on_the_heap() {
    assert_eq!(fixtures::gap().size(), BASE);
}

#[test]
fn every_fixture_is_at_least_a_stamp() {
    let records = fixtures::all();
    assert_eq!(records.len(), 5);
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
