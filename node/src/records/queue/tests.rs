use std::sync::Arc;
use std::thread;

use super::{queue_with_clock, QueueReceiver, RecordSender, VenueKind};
use crate::model::UnixMicros;
use crate::records::drops::fake::Kept;
use crate::records::{fixtures, Record};

mod drops;

const RUN: UnixMicros = UnixMicros(1_000);
const DROPPED_AT: UnixMicros = UnixMicros(7_000);

fn dropped_at() -> UnixMicros {
    DROPPED_AT
}

fn small(bound: usize) -> (RecordSender, QueueReceiver) {
    queue_with_clock(bound, RUN, dropped_at, Arc::new(Kept::default()))
}

fn queue(bound: usize, run: UnixMicros) -> (RecordSender, QueueReceiver) {
    super::queue(bound, run, Arc::new(Kept::default()))
}

/// A raw message whose `size` is exactly `total`.
fn raw_sized(total: usize) -> Record {
    let least = fixtures::raw_of(0).size();
    fixtures::raw_of(
        total
            .checked_sub(least)
            .expect("no raw message is that small"),
    )
}

/// Everything on the queue now, as `(seq, size)`.
fn drain(receiver: &mut QueueReceiver) -> Vec<(u64, usize)> {
    let mut seen = vec![];
    while let Ok(queued) = receiver.try_recv() {
        assert_eq!(queued.stamped.run, RUN);
        seen.push((queued.stamped.seq, queued.size));
    }
    seen
}

fn seq_order(receiver: &mut QueueReceiver) -> Vec<u64> {
    drain(receiver).into_iter().map(|(seq, _)| seq).collect()
}

#[test]
fn two_threads_take_every_seq_once_in_queue_order() {
    let (sender, mut receiver) = queue(usize::MAX, RUN);
    let threads: Vec<_> = (0..2)
        .map(|_| {
            let sender = sender.clone();
            thread::spawn(move || {
                for _ in 0..10_000 {
                    sender.send(fixtures::status());
                }
            })
        })
        .collect();
    for thread in threads {
        thread.join().unwrap();
    }
    assert_eq!(seq_order(&mut receiver), (1..=20_000).collect::<Vec<u64>>());
    assert!(sender.drops().is_empty());
}

#[test]
fn an_exchange_raw_message_stops_at_ninety_percent() {
    let least = fixtures::raw_of(0).size();
    let (sender, mut receiver) = small(1_000);
    let exchange = sender.for_venue(Some(VenueKind::Exchange));
    exchange.send(raw_sized(900 - least));
    exchange.send(raw_sized(least + 1));
    assert_eq!(sender.bytes().queued(), 900 - least, "901 is past 900");
    exchange.send(raw_sized(least));
    assert_eq!(sender.bytes().queued(), 900, "900 itself is in");
    assert_eq!(seq_order(&mut receiver), [1, 3]);
    assert_eq!(sender.drops().dropped_raw, 1);
}

#[test]
fn a_status_record_is_accepted_up_to_the_whole_bound() {
    let status = fixtures::status().size();
    let (sender, mut receiver) = small(1_000);
    let exchange = sender.for_venue(Some(VenueKind::Exchange));
    // An exchange sender's records other than raw meet the whole bound.
    exchange.send(fixtures::status());
    sender.send(raw_sized(1_000 - 2 * status));
    exchange.send(fixtures::status());
    assert_eq!(sender.bytes().queued(), 1_000);
    sender.send(fixtures::status());
    assert_eq!(seq_order(&mut receiver), [1, 2, 3]);
    let drops = sender.drops();
    assert_eq!((drops.dropped_raw, drops.dropped_kept), (0, 1));
}

#[test]
fn a_task_state_is_refused_only_by_a_full_queue_and_counted_kept() {
    let task_state = fixtures::task_state().size();
    let (sender, mut receiver) = small(1_000);
    sender.send(raw_sized(1_000 - task_state));
    sender.send_while_open(fixtures::task_state());
    assert_eq!(sender.bytes().queued(), 1_000);
    sender.send_while_open(fixtures::task_state());
    assert_eq!(seq_order(&mut receiver), [1, 2]);
    let drops = sender.drops();
    assert_eq!((drops.dropped_raw, drops.dropped_kept), (0, 1));
    assert_eq!(drops.dropped_bytes, task_state as u64);
}

#[test]
fn a_fee_rate_is_stamped_and_refused_only_by_a_full_queue_as_kept() {
    let fee_rate = fixtures::fee_rate().size();
    let (sender, mut receiver) = small(1_000);
    let exchange = sender.for_venue(Some(VenueKind::Exchange));
    sender.send(raw_sized(1_000 - fee_rate));
    exchange.send(fixtures::fee_rate());
    assert_eq!(sender.bytes().queued(), 1_000);
    exchange.send(fixtures::fee_rate());
    receiver.try_recv().expect("the raw message");
    let queued = receiver.try_recv().expect("the fee rate");
    assert_eq!((queued.stamped.run, queued.stamped.seq), (RUN, 2));
    assert_eq!(queued.stamped.record, fixtures::fee_rate());
    assert!(receiver.try_recv().is_err(), "the third send was dropped");
    let drops = sender.drops();
    assert_eq!((drops.dropped_raw, drops.dropped_kept), (0, 1));
    assert_eq!((drops.first_seq, drops.last_seq), (3, 3));
    assert_eq!(drops.dropped_bytes, fee_rate as u64);
}

#[test]
fn a_chain_raw_event_is_accepted_up_to_the_whole_bound() {
    let (sender, mut receiver) = small(1_000);
    for kind in [Some(VenueKind::Chain), None] {
        let chain = sender.for_venue(kind);
        chain.send(raw_sized(1_000));
        assert_eq!(sender.bytes().queued(), 1_000, "{kind:?}");
        let taken = drain(&mut receiver);
        assert_eq!(taken.len(), 1, "{kind:?}");
        sender.bytes().take_off(taken[0].1);
    }
    assert!(sender.drops().is_empty());
}

#[test]
fn a_dropped_record_consumes_a_seq() {
    let (sender, mut receiver) = small(1_000);
    sender.send(fixtures::status());
    sender.send(raw_sized(2_000));
    sender.send(fixtures::status());
    assert_eq!(seq_order(&mut receiver), [1, 3]);
}

#[test]
fn the_count_returns_to_zero_once_every_record_is_taken_off() {
    let (sender, mut receiver) = queue(1 << 20, RUN);
    for record in fixtures::all() {
        sender.send(record);
    }
    let expected: usize = fixtures::all().iter().map(Record::size).sum();
    assert_eq!(sender.bytes().queued(), expected);
    let taken = drain(&mut receiver);
    assert_eq!(taken.len(), fixtures::all().len());
    let bytes = sender.bytes();
    for (_, size) in taken {
        bytes.take_off(size);
    }
    assert_eq!(bytes.queued(), 0);
}

#[test]
fn a_record_larger_than_the_bound_is_dropped_and_noted() {
    let (sender, mut receiver) = small(1_000);
    let exchange = sender.for_venue(Some(VenueKind::Exchange));
    exchange.send(raw_sized(1_001));
    sender.send(raw_sized(1_002));
    assert_eq!(drain(&mut receiver), []);
    assert_eq!(sender.bytes().queued(), 0);
    let drops = sender.drops();
    assert_eq!((drops.dropped_raw, drops.dropped_kept), (1, 1));
    assert_eq!(drops.dropped_bytes, 2_003);
    assert_eq!((drops.first_seq, drops.last_seq), (1, 2));
    assert_eq!((drops.from, drops.to), (DROPPED_AT, DROPPED_AT));
}

#[test]
fn a_send_after_the_receiver_is_gone_is_a_drop() {
    let (sender, receiver) = small(1_000);
    drop(receiver);
    sender.send(fixtures::status());
    assert_eq!(sender.bytes().queued(), 0, "its bytes are not left counted");
    let drops = sender.drops();
    assert_eq!(drops.dropped_kept, 1);
    assert_eq!((drops.first_seq, drops.last_seq), (1, 1));
}

#[test]
fn taking_off_never_goes_below_zero() {
    let (sender, _receiver) = small(1_000);
    sender.bytes().take_off(5);
    assert_eq!(sender.bytes().queued(), 0);
}

#[test]
fn a_queued_entry_never_prints_its_record() {
    let (sender, mut receiver) = small(1_000);
    sender.send(fixtures::raw());
    let printed = format!("{:?}", receiver.try_recv().unwrap());
    assert!(!printed.contains("l2update"), "{printed}");
    assert!(printed.contains("seq: 1"), "{printed}");
}

#[test]
fn after_the_close_a_send_while_open_is_no_drop_and_takes_no_seq() {
    let log = Arc::new(Kept::default());
    let (sender, mut receiver) = queue_with_clock(1_000, RUN, dropped_at, log.clone());
    sender.send_while_open(fixtures::task_state());
    sender.close();
    sender.send_while_open(fixtures::task_state());
    assert!(sender.drops().is_empty(), "no drop noted");
    assert!(log.lines().is_empty(), "no line");
    // A plain send after the close is still a drop, with the next seq.
    sender.send(fixtures::status());
    assert_eq!(sender.drops().first_seq, 2);
    assert_eq!(seq_order(&mut receiver), [1]);
}
