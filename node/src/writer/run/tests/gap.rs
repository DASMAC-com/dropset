//! The gap record's write and the stop, on the paused clock against the
//! scripted sink.

use super::*;
use crate::records::NodeEvent;

/// The rig's bound: every status fits, `too_big` never does.
const BOUND: usize = 1 << 20;

fn too_big() -> Record {
    raw_sized(2 * BOUND)
}

impl Rig {
    fn stop(&self) -> WriterStop {
        let queue = Arc::clone(&self.parts.queue);
        WriterStop::new(self.sender.clone(), queue, self.parts.in_hand.clone())
    }

    fn calls(&self) -> Vec<Instant> {
        self.calls.lock().unwrap().clone()
    }
}

/// The gap record's `(seq, first_seq, last_seq, dropped_kept)`.
fn gap_of(stamped: &Stamped) -> (u64, u64, u64, u64) {
    match stamped.record {
        Record::Gap {
            first_seq,
            last_seq,
            dropped_kept,
            ..
        } => (stamped.seq, first_seq, last_seq, dropped_kept),
        ref other => panic!("not a gap: {other:?}"),
    }
}

#[tokio::test(start_paused = true)]
async fn drops_then_a_quiet_queue_give_one_gap_within_two_seconds() {
    let rig = Rig::bounded(BOUND, [Answer::Accept]);
    let start = Instant::now();
    rig.send([too_big()]);
    sleep(2 * SECOND).await;
    let batches = rig.seen.batches();
    assert_eq!(rig.lengths(), [1], "a batch of one");
    assert_eq!(gap_of(&batches[0][0]), (2, 1, 1, 1));
    assert!(rig.calls()[0] - start <= 2 * SECOND);
    assert_eq!(
        rig.records_lines.msgs(),
        ["records dropped", "records gap closed"]
    );
    assert!(rig.sender.drops().is_empty());
    // The gap added nothing to the count, so nothing came off it.
    assert_eq!(rig.queued(), 0);
    assert_eq!(rig.parts.in_hand.read(), None, "no note for a gap");
    sleep(10 * SECOND).await;
    assert_eq!(rig.lengths(), [1], "one gap, and no more");
}

#[tokio::test(start_paused = true)]
async fn an_unavailable_gap_is_retried_byte_for_byte_and_later_drops_form_the_next() {
    let script = [
        Answer::Unavailable,
        Answer::Unavailable,
        Answer::Accept,
        Answer::Accept,
    ];
    let rig = Rig::bounded(BOUND, script);
    rig.send([too_big()]);
    sleep(1_500 * MS).await;
    // After the gap was made, while it is retried.
    assert_eq!(rig.lengths(), [1]);
    rig.send([too_big()]);
    sleep(10 * SECOND).await;
    let batches = rig.seen.batches();
    assert_eq!(batches.len(), 4);
    assert!(batches[..3].iter().all(|batch| *batch == batches[0]));
    assert_eq!(gap_of(&batches[0][0]), (2, 1, 1, 1));
    assert_eq!(gap_of(&batches[3][0]), (4, 3, 3, 1));
    let intervals: Vec<u64> = rig.intervals().iter().map(Duration::as_secs).collect();
    assert_eq!(&intervals[..2], [1, 2], "the batch's waits");
    assert_eq!(
        rig.records_lines.msgs(),
        [
            "records dropped",
            "records gap closed",
            "records dropped",
            "records gap closed",
        ]
    );
    assert!(rig.storage_lines.lines()[0].starts_with("storage down"));
    assert!(rig.sender.drops().is_empty());
}

#[tokio::test(start_paused = true)]
async fn a_rejected_gap_keeps_the_drops_and_a_new_gap_follows_after_30_seconds() {
    let rig = Rig::bounded(BOUND, [Answer::Rejected, Answer::Accept]);
    rig.send([too_big()]);
    sleep(2 * SECOND).await;
    assert_eq!(rig.lengths(), [1]);
    assert_eq!(rig.sender.drops().dropped_kept, 1, "kept whole");
    assert_eq!(
        rig.records_lines.msgs(),
        ["records dropped", "batch rejected"]
    );
    sleep(28 * SECOND).await;
    assert_eq!(rig.lengths(), [1], "none sooner than 30 s");
    sleep(2 * SECOND).await;
    let batches = rig.seen.batches();
    assert_eq!(batches.len(), 2);
    assert_eq!(gap_of(&batches[1][0]), (3, 1, 1, 1), "a new seq");
    assert!(rig.intervals()[0] >= GAP_AFTER_REJECTION);
    assert!(rig.sender.drops().is_empty());
    assert_eq!(
        rig.records_lines.msgs(),
        ["records dropped", "batch rejected", "records gap closed"]
    );
}

#[tokio::test(start_paused = true)]
async fn a_stop_with_a_backlog_stores_everything_and_ends_with_the_gap() {
    let rig = Rig::bounded(BOUND, vec![Answer::Accept; 4]);
    rig.send([too_big()]);
    rig.send(smalls(2_500));
    let stop = rig.stop();
    stop.close();
    sleep(MS).await;
    assert!(rig.run.is_finished(), "the closed queue ended the run");
    assert_eq!(rig.lengths(), [1_000, 1_000, 501, 1]);
    // No batch waited out its 250 ms.
    assert!(rig.intervals().iter().all(Duration::is_zero));
    let batches = rig.seen.batches();
    let stopped = batches[2].last().unwrap();
    assert!(matches!(
        stopped.record,
        Record::Node {
            event: NodeEvent::Stopped,
            ..
        }
    ));
    assert_eq!(stopped.seq, 2_502);
    // Taken without waiting out the second, after `Node Stopped`.
    assert_eq!(gap_of(&batches[3][0]), (2_503, 1, 1, 1));
    assert_eq!(stop.unwritten().await, 0);
    assert_eq!(rig.queued(), 0);
    assert!(rig.sender.drops().is_empty());
}

#[tokio::test(start_paused = true)]
async fn a_rejected_batch_is_answered_and_leaves_nothing_unwritten() {
    let script = [Answer::Rejected, Answer::Accept, Answer::Accept];
    let rig = Rig::bounded(BOUND, script);
    rig.send(smalls(3));
    sleep(300 * MS).await;
    let stop = rig.stop();
    stop.close();
    sleep(MS).await;
    assert!(rig.run.is_finished());
    // The rejected batch, `Node Stopped`, then the gap for the three.
    assert_eq!(rig.lengths(), [3, 1, 1]);
    assert_eq!(gap_of(&rig.seen.batches()[2][0]), (5, 1, 3, 3));
    assert_eq!(stop.unwritten().await, 0);
}

#[tokio::test(start_paused = true)]
async fn a_record_carried_to_the_next_batch_is_counted_at_an_abort() {
    let rig = Rig::bounded(64 * BATCH_BYTES, vec![Answer::Unavailable; 20]);
    // Three quarters, then a half that would pass 4 MB: it is carried.
    rig.send((0..3).map(|_| raw_sized(BATCH_BYTES / 4)));
    rig.send([raw_sized(BATCH_BYTES / 2)]);
    sleep(MS).await;
    assert_eq!(rig.lengths(), [3]);
    let stop = rig.stop();
    stop.close();
    sleep(3 * SECOND).await;
    rig.run.abort();
    // The batch's three, the carried half and `Node Stopped` queued.
    assert_eq!(stop.unwritten().await, 5);
}

#[tokio::test(start_paused = true)]
async fn a_stop_with_the_store_down_retries_each_second_and_counts_what_is_left() {
    let rig = Rig::bounded(BOUND, vec![Answer::Unavailable; 40]);
    rig.send(smalls(3));
    sleep(300 * MS).await;
    rig.send(smalls(2));
    sleep(4_700 * MS).await;
    let stop = rig.stop();
    stop.close();
    sleep(10 * SECOND).await;
    let intervals: Vec<u64> = rig.intervals().iter().map(Duration::as_secs).collect();
    // 1 s, 2 s, then the 4 s wait cut short at the first second past the
    // close, then 1 s flat.
    assert_eq!(&intervals[..3], [1, 2, 2]);
    assert!(intervals.len() >= 12, "{intervals:?}");
    assert!(
        intervals[3..].iter().all(|&secs| secs == 1),
        "{intervals:?}"
    );
    assert!(rig.numbers().iter().all(|numbers| *numbers == [1, 2, 3]));
    // Counted straight after the abort, which has not landed yet: the
    // count waits for the writer to let go of the queue.
    rig.run.abort();
    // Two statuses and `Node Stopped` still queued, plus the note's three.
    assert_eq!(stop.unwritten().await, 6);
}
