use super::*;
use crate::load::histogram::Histogram;
use crate::load::venue::{venue_load, VenueLoad};
use crate::model::{Reason, Status, UnixMicros};
use crate::records::fixtures;

/// A bound of 1,000 bytes: the queue is behind above 500.
const BOUND: u64 = 1_000;

/// Two venues, `coinbase` (the record fixtures' own) then `kraken`, each
/// with one market counted from its first state.
fn rig() -> (Load, [VenueLoad; 2]) {
    let names = ["coinbase", "kraken"];
    let mut loads = Vec::new();
    let mut readers = Vec::new();
    for name in names {
        let (load, reader) = venue_load();
        load.record_status(None, Status::Syncing);
        loads.push(load);
        readers.push((VenueId::parse(name).unwrap(), reader));
    }
    let loads: [VenueLoad; 2] = loads.try_into().unwrap();
    (Load::new(readers, BOUND), loads)
}

/// One live copy with an update lag of `lag_micros` and no venue time.
fn publish(load: &VenueLoad, lag_micros: u64) {
    load.record_live(
        UnixMicros(1_000_000 + lag_micros),
        UnixMicros(1_000_000),
        None,
    );
}

/// The p99 in whole milliseconds that one value of `micros` reads as.
fn p99_ms(micros: u64) -> Option<u64> {
    let histogram = Histogram::default();
    histogram.record(micros);
    histogram.take().p99_millis()
}

fn venue_lines(lines: &[Line]) -> Vec<VenueBeat> {
    lines
        .iter()
        .filter_map(|line| match line {
            Line::HeartbeatVenue(beat) => Some(beat.clone()),
            _ => None,
        })
        .collect()
}

/// The `falling behind` and `caught up` lines, in order.
fn changes(lines: &[Line]) -> Vec<Line> {
    lines
        .iter()
        .filter(|line| !matches!(line, Line::HeartbeatVenue(_)))
        .cloned()
        .collect()
}

#[test]
fn beat_zero_writes_every_venue_with_zero_counts_and_no_percentile() {
    let (mut load, _loads) = rig();
    let lines = load.beat(0, 0, &WriterFigures::default());
    let quiet = |venue: &str| VenueBeat {
        venue: venue.to_owned(),
        syncing: 1,
        ..VenueBeat::default()
    };
    assert_eq!(
        lines,
        [
            Line::HeartbeatVenue(quiet("coinbase")),
            Line::HeartbeatVenue(quiet("kraken")),
        ]
    );
}

#[test]
fn a_quiet_venue_gets_its_line_with_zero_counts() {
    let (mut load, loads) = rig();
    load.beat(0, 0, &WriterFigures::default());
    publish(&loads[0], 1_000);
    let lines = venue_lines(&load.beat(1, 0, &WriterFigures::default()));
    assert_eq!(
        lines[1],
        VenueBeat {
            n: 1,
            venue: "kraken".to_owned(),
            syncing: 1,
            ..VenueBeat::default()
        }
    );
}

#[test]
fn counts_subtract_across_three_beats() {
    let (mut load, loads) = rig();
    let writer = WriterFigures::default();
    let coinbase = &loads[0];
    let mut seen = Vec::new();
    // What comes before beat 0 is kept off every line, beat 1's included.
    for (updates, resyncs, records) in [(4, 4, 4), (2, 1, 1), (0, 0, 0), (3, 2, 2)] {
        for _ in 0..updates {
            publish(coinbase, 1_000);
        }
        for _ in 0..resyncs {
            coinbase.record_resync();
        }
        let batch: Vec<_> = (0..records)
            .map(|_| fixtures::stamped(fixtures::status()))
            .collect();
        writer.accepted(&batch, &vec![40; records]);
        let line = venue_lines(&load.beat(seen.len() as u64, 0, &writer))[0].clone();
        seen.push((line.updates, line.resyncs, line.bytes_recorded));
    }
    assert_eq!(seen, [(0, 0, 0), (2, 1, 40), (0, 0, 0), (3, 2, 80)]);
}

#[test]
fn percentiles_round_up_and_are_left_out_with_nothing_measured() {
    let (mut load, loads) = rig();
    load.beat(0, 0, &WriterFigures::default());
    // A 1 ms lag lands in the bucket topped at 1,024 microseconds: 2 ms.
    publish(&loads[0], 1_000);
    let lines = venue_lines(&load.beat(1, 0, &WriterFigures::default()));
    assert_eq!(lines[0].lag_ms_p99, Some(2));
    // No venue time: no venue lag, though there was an update.
    assert_eq!(lines[0].venue_lag_ms_p99, None);
    loads[0].record_live(
        UnixMicros(3_000),
        UnixMicros(2_000),
        Some(UnixMicros(1_000)),
    );
    let lines = venue_lines(&load.beat(2, 0, &WriterFigures::default()));
    assert_eq!(
        (lines[0].lag_ms_p99, lines[0].venue_lag_ms_p99),
        (Some(2), Some(2))
    );
    let quiet = venue_lines(&load.beat(3, 0, &WriterFigures::default()));
    assert_eq!(
        (quiet[0].lag_ms_p99, quiet[0].venue_lag_ms_p99),
        (None, None)
    );
}

#[test]
fn statuses_are_printed_as_they_are_now() {
    let (mut load, loads) = rig();
    loads[0].record_status(Some(Status::Syncing), Status::Live);
    loads[1].record_status(Some(Status::Syncing), Status::Live);
    // A second kraken market, excluded since its first state.
    let second_market = loads[1].clone();
    second_market.record_status(None, Status::Syncing);
    second_market.record_status(Some(Status::Syncing), Status::Excluded(Reason::Gap));
    let lines = venue_lines(&load.beat(0, 0, &WriterFigures::default()));
    let counts: Vec<_> = lines
        .iter()
        .map(|b| (b.live, b.syncing, b.excluded))
        .collect();
    assert_eq!(counts, [(1, 0, 0), (1, 0, 1)]);
}

#[test]
fn a_late_venue_starts_once_stays_silent_and_ends_once() {
    let (mut load, loads) = rig();
    let writer = WriterFigures::default();
    let late = 300_000;
    let mut all = Vec::new();
    for (n, lag) in [0, late, late, late, 1_000].into_iter().enumerate() {
        if lag > 0 {
            publish(&loads[1], lag);
        }
        all.push(changes(&load.beat(n as u64, 0, &writer)));
    }
    let lag = |lag_ms_p99| Behind::Lag {
        venue: "kraken".to_owned(),
        lag_ms_p99,
    };
    assert_eq!(
        all,
        [
            vec![],
            vec![Line::FallingBehind(lag(p99_ms(late)))],
            vec![],
            vec![],
            vec![Line::CaughtUp(lag(Some(2)))],
        ]
    );
}

#[test]
fn a_beat_with_no_update_ends_it_and_nothing_is_judged_on_beat_zero() {
    let (mut load, loads) = rig();
    let writer = WriterFigures::default();
    // Recorded before beat 0, which takes it, prints no percentile and
    // judges nothing.
    publish(&loads[0], 300_000);
    let zero = load.beat(0, 0, &writer);
    assert_eq!(changes(&zero), []);
    assert_eq!(venue_lines(&zero)[0].lag_ms_p99, None);
    publish(&loads[0], 300_000);
    let lag = |lag_ms_p99| Behind::Lag {
        venue: "coinbase".to_owned(),
        lag_ms_p99,
    };
    let started = changes(&load.beat(1, 0, &writer));
    assert_eq!(started, [Line::FallingBehind(lag(p99_ms(300_000)))]);
    let ended = changes(&load.beat(2, 0, &writer));
    assert_eq!(ended, [Line::CaughtUp(lag(None))]);
}

#[test]
fn the_queue_over_half_its_bound_starts_once_and_ends_once() {
    let (mut load, _loads) = rig();
    let writer = WriterFigures::default();
    let readings = [900, 501, 900, 700, 500, 200];
    let all: Vec<Vec<Line>> = readings
        .iter()
        .enumerate()
        .map(|(n, &bytes)| changes(&load.beat(n as u64, bytes, &writer)))
        .collect();
    let queue = |queue_bytes| Behind::Queue { queue_bytes };
    assert_eq!(
        all,
        [
            // Beat 0 judges nothing, however full the queue.
            vec![],
            vec![Line::FallingBehind(queue(501))],
            vec![],
            vec![],
            // Exactly half is not over it.
            vec![Line::CaughtUp(queue(500))],
            vec![],
        ]
    );
}

#[test]
fn the_venues_changes_come_before_the_queues_after_every_venue_line() {
    let (mut load, loads) = rig();
    let writer = WriterFigures::default();
    load.beat(0, 0, &writer);
    publish(&loads[0], 300_000);
    let lines = load.beat(1, 600, &writer);
    let names: Vec<_> = lines.iter().map(|line| line.msg().as_str()).collect();
    assert_eq!(names[..2], ["heartbeat venue", "heartbeat venue"]);
    let lag = Behind::Lag {
        venue: "coinbase".to_owned(),
        lag_ms_p99: p99_ms(300_000),
    };
    let queue = Behind::Queue { queue_bytes: 600 };
    assert_eq!(
        lines[2..],
        [Line::FallingBehind(lag), Line::FallingBehind(queue)]
    );
}

#[test]
fn no_venues_and_no_bound_write_nothing() {
    let mut load = Load::default();
    assert_eq!(load.beat(1, u64::MAX, &WriterFigures::default()), []);
}

#[test]
fn a_handed_venue_has_its_line_from_the_next_beat_and_a_removed_one_parks() {
    let (load, [coinbase, _]) = rig();
    let inbox = VenueInbox::default();
    let mut load = load.with_inbox(inbox.clone());
    let figures = WriterFigures::default();
    let id = |name: &str| VenueId::parse(name).unwrap();
    let names = |lines: &[Line]| -> Vec<String> {
        venue_lines(lines)
            .into_iter()
            .map(|beat| beat.venue)
            .collect()
    };
    let (orca, reader) = venue_load();
    publish(&orca, 1_000);
    // Two hand-ons before a beat: the later order, both sets of readers.
    inbox.hand(vec![id("coinbase")], vec![]);
    inbox.hand(vec![id("coinbase"), id("orca")], vec![(id("orca"), reader)]);
    let lines = load.beat(1, 0, &figures);
    assert_eq!(names(&lines), ["coinbase", "orca"], "kraken is removed");
    assert_eq!(venue_lines(&lines)[1].updates, 1, "counted since its start");

    publish(&coinbase, 1_000);
    inbox.hand(vec![id("orca")], vec![]);
    assert_eq!(names(&load.beat(2, 0, &figures)), ["orca"]);
    // Coinbase back: its parked line carries on from what it last printed.
    inbox.hand(vec![id("coinbase"), id("orca")], vec![]);
    let lines = load.beat(3, 0, &figures);
    assert_eq!(names(&lines), ["coinbase", "orca"]);
    assert_eq!(venue_lines(&lines)[0].updates, 1);
    assert_eq!(names(&load.beat(4, 0, &figures)), ["coinbase", "orca"]);
}
