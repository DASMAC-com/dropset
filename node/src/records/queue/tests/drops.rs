//! The drop state through the sender: the run of drops from both sources,
//! the gap that closes it, and the totals the heartbeat reads.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use super::{dropped_at, raw_sized, DROPPED_AT, RUN};
use crate::logger::Line;
use crate::model::{UnixMicros, VenueId};
use crate::records::drops::fake::Kept;
use crate::records::drops::RUN_ENDS_AFTER_MICROS;
use crate::records::queue::{queue_with_clock, QueueReceiver, Queued, RecordSender, VenueKind};
use crate::records::{fixtures, Record, RecordTotals, Stamped};

/// A queue bounded at 1,000 bytes, with the lines it writes kept.
fn kept() -> (RecordSender, QueueReceiver, Kept) {
    let log = Kept::default();
    let (sender, receiver) = queue_with_clock(1_000, RUN, dropped_at, Arc::new(log.clone()));
    (sender, receiver, log)
}

fn entries(receiver: &mut QueueReceiver) -> Vec<Queued> {
    let mut seen = vec![];
    while let Ok(queued) = receiver.try_recv() {
        seen.push(queued);
    }
    seen
}

fn every_venue(kind: Option<VenueKind>) -> impl Fn(&VenueId) -> Option<VenueKind> {
    move |_| kind
}

/// `batch_lost` over queue entries, split into records and sizes as the
/// writer holds a batch.
fn lose(sender: &RecordSender, batch: &[Queued], kind_of: impl Fn(&VenueId) -> Option<VenueKind>) {
    let records: Vec<Stamped> = batch.iter().map(|queued| queued.stamped.clone()).collect();
    let sizes: Vec<usize> = batch.iter().map(|queued| queued.size).collect();
    sender.batch_lost(&records, &sizes, kind_of);
}

/// A drop that cannot fit: the bound is 1,000 bytes.
fn too_big() -> Record {
    raw_sized(2_000)
}

fn after(micros: u64) -> UnixMicros {
    UnixMicros(DROPPED_AT.0 + micros)
}

#[test]
fn drops_at_send_and_from_a_lost_batch_join_one_run() {
    let (sender, mut receiver, log) = kept();
    let exchange = sender.for_venue(Some(VenueKind::Exchange));
    exchange.send(fixtures::status());
    exchange.send(fixtures::raw());
    exchange.send(too_big());
    let batch = entries(&mut receiver);
    assert!(sender.bytes().queued() > 0);

    // The writer failed holding `seq` 1 and 2, older than the drop at 3.
    lose(&sender, &batch, every_venue(Some(VenueKind::Exchange)));
    assert_eq!(sender.bytes().queued(), 0, "the batch's bytes came off");
    let drops = sender.drops();
    assert_eq!((drops.dropped_raw, drops.dropped_kept), (2, 1));
    assert_eq!((drops.first_seq, drops.last_seq), (1, 3));
    let bytes: usize = batch.iter().map(|q| q.size).sum::<usize>() + 2_000;
    assert_eq!(drops.dropped_bytes, bytes as u64);
    assert_eq!(log.msgs(), ["records dropped"], "one line for the run");
}

#[test]
fn a_lost_raw_message_is_kept_for_good_unless_its_venue_is_an_exchange() {
    for (kind, split) in [
        (Some(VenueKind::Exchange), (1, 0)),
        (Some(VenueKind::Chain), (0, 1)),
        (None, (0, 1)),
    ] {
        let (sender, mut receiver, _) = kept();
        sender.send(fixtures::raw());
        lose(&sender, &entries(&mut receiver), every_venue(kind));
        let drops = sender.drops();
        assert_eq!((drops.dropped_raw, drops.dropped_kept), split, "{kind:?}");
    }
}

#[test]
fn a_gap_record_in_a_lost_batch_is_not_a_drop() {
    let (sender, mut receiver, _) = kept();
    sender.send(too_big());
    let stamped = sender.take_gap_at_stop().expect("a run is open");
    sender.send(fixtures::status());
    sender.send(fixtures::status());
    // Only the first status is lost; the second stays counted.
    let mut batch = entries(&mut receiver);
    batch.truncate(1);
    batch.push(Queued { stamped, size: 64 });
    lose(&sender, &batch, every_venue(None));
    assert_eq!(sender.drops().dropped_kept, 2, "the drop and one status");
    assert_eq!(sender.figures().read().dropped_total, 2);
    assert_eq!(
        sender.bytes().queued(),
        fixtures::status().size(),
        "the gap's size was not taken off"
    );
}

/// The clock of the stepped-back test alone, which no other test reads.
static STEPPED: AtomicU64 = AtomicU64::new(0);

fn stepped() -> UnixMicros {
    UnixMicros(STEPPED.load(Ordering::Relaxed))
}

#[test]
fn a_clock_stepped_back_is_followed_not_waited_out() {
    let (sender, _receiver) = queue_with_clock(1_000, RUN, stepped, Arc::new(Kept::default()));
    let before = 100 * RUN_ENDS_AFTER_MICROS;
    STEPPED.store(before, Ordering::Relaxed);
    sender.send(too_big());
    // The wall clock steps back five seconds, and one more drop comes.
    let after = before - 5 * RUN_ENDS_AFTER_MICROS;
    STEPPED.store(after, Ordering::Relaxed);
    sender.send(too_big());
    let gap = sender.take_gap(UnixMicros(after + RUN_ENDS_AFTER_MICROS));
    assert!(
        gap.is_some(),
        "one second after the last drop, by the clock now"
    );
}

#[test]
fn a_gap_waits_out_one_second_unless_forced() {
    let (sender, _receiver, _) = kept();
    assert_eq!(
        sender.take_gap(after(RUN_ENDS_AFTER_MICROS)),
        None,
        "no drop"
    );
    assert_eq!(sender.take_gap_at_stop(), None, "no drop, even forced");
    sender.send(too_big());
    assert_eq!(sender.take_gap(DROPPED_AT), None);
    assert_eq!(sender.take_gap(after(RUN_ENDS_AFTER_MICROS - 1)), None);
    assert!(sender.take_gap(after(RUN_ENDS_AFTER_MICROS)).is_some());

    let (sender, _receiver, _) = kept();
    sender.send(too_big());
    assert!(sender.take_gap_at_stop().is_some(), "forced, at once");
}

#[test]
fn the_gap_takes_the_next_seq_and_adds_no_bytes() {
    let (sender, mut receiver, _) = kept();
    sender.send(fixtures::status());
    sender.send(too_big());
    let queued = sender.bytes().queued();
    let gap = sender.take_gap_at_stop().expect("a run is open");
    assert_eq!((gap.run, gap.seq), (RUN, 3));
    assert_eq!(
        gap.record,
        Record::Gap {
            dropped_raw: 0,
            dropped_kept: 1,
            dropped_bytes: 2_000,
            first_seq: 2,
            last_seq: 2,
            from: DROPPED_AT,
            to: DROPPED_AT,
        }
    );
    assert_eq!(sender.bytes().queued(), queued);
    sender.send(fixtures::status());
    let queued: Vec<u64> = entries(&mut receiver)
        .iter()
        .map(|q| q.stamped.seq)
        .collect();
    assert_eq!(queued, [1, 4]);
}

#[test]
fn a_drop_after_the_take_survives_the_clear_as_the_next_run() {
    let (sender, _receiver, log) = kept();
    sender.send(too_big());
    sender.take_gap_at_stop().expect("a run is open");
    sender.send(too_big());
    sender.gap_stored();

    let drops = sender.drops();
    assert_eq!(drops.dropped_kept, 1, "only the drop after the take");
    assert_eq!((drops.first_seq, drops.last_seq), (3, 3));
    assert_eq!(
        log.msgs(),
        ["records dropped", "records gap closed", "records dropped"]
    );
    let lines = log.lines();
    assert!(
        matches!(
            lines[1],
            Line::RecordsGapClosed {
                dropped_kept: 1,
                first_seq: 1,
                last_seq: 1,
                ..
            }
        ),
        "the closed gap is the one taken: {:?}",
        lines[1]
    );
    assert!(matches!(
        lines[2],
        Line::RecordsDropped {
            dropped_kept: 1,
            first_seq: 3,
            ..
        }
    ));
}

#[test]
fn two_takes_without_a_clear_are_one_gap() {
    let (sender, _receiver, log) = kept();
    sender.send(too_big());
    sender.take_gap_at_stop().expect("a run is open");
    // The gap was never accepted: the next drops join the same run.
    sender.send(too_big());
    sender.send(too_big());
    let gap = sender.take_gap_at_stop().expect("a run is open");
    assert_eq!(gap.seq, 5);
    assert!(matches!(
        gap.record,
        Record::Gap {
            dropped_kept: 3,
            first_seq: 1,
            last_seq: 4,
            ..
        }
    ));
    sender.gap_stored();
    assert!(sender.drops().is_empty());
    assert_eq!(log.msgs(), ["records dropped", "records gap closed"]);
}

#[test]
fn a_clear_with_no_take_does_nothing() {
    let (sender, _receiver, log) = kept();
    sender.send(too_big());
    sender.gap_stored();
    assert_eq!(sender.drops().dropped_kept, 1);
    assert_eq!(log.msgs(), ["records dropped"]);
}

#[test]
fn one_records_dropped_line_per_run() {
    let (sender, _receiver, log) = kept();
    let exchange = sender.for_venue(Some(VenueKind::Exchange));
    exchange.send(too_big());
    for _ in 0..4 {
        sender.send(too_big());
    }
    let lines = log.lines();
    assert_eq!(lines.len(), 1);
    assert!(matches!(
        lines[0],
        Line::RecordsDropped {
            dropped_raw: 1,
            dropped_kept: 0,
            first_seq: 1,
        }
    ));
    sender.take_gap_at_stop().expect("a run is open");
    sender.gap_stored();
    sender.send(too_big());
    assert_eq!(
        log.msgs(),
        ["records dropped", "records gap closed", "records dropped"],
        "a new run, its own line"
    );
}

#[test]
fn the_totals_never_fall() {
    let (sender, mut receiver, _) = kept();
    let figures = sender.figures();
    let exchange = sender.for_venue(Some(VenueKind::Exchange));
    exchange.send(too_big());
    sender.send(fixtures::status());
    lose(&sender, &entries(&mut receiver), every_venue(None));
    let totals = RecordTotals {
        queue_bytes: 0,
        dropped_total: 2,
        dropped_kept_total: 1,
    };
    assert_eq!(figures.read(), totals);
    sender.take_gap_at_stop().expect("a run is open");
    sender.gap_stored();
    assert!(sender.drops().is_empty());
    assert_eq!(figures.read(), totals, "a clear leaves the totals");
    sender.send(fixtures::status());
    let read = figures.read();
    assert_eq!(read.queue_bytes, fixtures::status().size() as u64);
    assert_eq!((read.dropped_total, read.dropped_kept_total), (2, 1));
}
