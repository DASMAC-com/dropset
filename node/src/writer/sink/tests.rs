use std::time::Duration;

use super::scripted::{Answer, ScriptedSink};
use super::{CountingSink, Sink, SinkError};
use crate::records::fixtures;
use crate::records::Stamped;

/// A batch of `len` records with `seq` rising from `first`.
fn batch(first: u64, len: u64) -> Vec<Stamped> {
    (first..first + len)
        .map(|seq| Stamped {
            seq,
            ..fixtures::stamped(fixtures::raw())
        })
        .collect()
}

/// Compiles only when the sink's `write` future can go to a spawned task.
fn assert_send<T: Send>(_: &T) {}

#[tokio::test]
async fn the_counting_sink_counts_batches_and_records() {
    let mut sink = CountingSink::new();
    let counts = sink.counts();
    assert_eq!((counts.batches(), counts.records()), (0, 0));

    for (first, len) in [(1, 3), (4, 1), (5, 1_000)] {
        let records = batch(first, len);
        let call = sink.write(&records);
        assert_send(&call);
        assert_eq!(call.await, Ok(()));
    }
    assert_eq!((counts.batches(), counts.records()), (3, 1_004));

    drop(sink);
    assert_eq!((counts.batches(), counts.records()), (3, 1_004));
}

#[tokio::test(start_paused = true)]
async fn the_scripted_sink_plays_its_script_in_order_and_records_every_batch() {
    let wait = Duration::from_secs(5);
    let mut sink = ScriptedSink::new([
        Answer::Unavailable,
        Answer::Accept,
        Answer::Rejected,
        Answer::after(wait, Answer::Accept),
    ]);
    let seen = sink.seen();
    let batches = [batch(1, 2), batch(1, 2), batch(3, 1), batch(4, 3)];

    assert!(matches!(
        sink.write(&batches[0]).await,
        Err(SinkError::Unavailable(_))
    ));
    assert_eq!(sink.write(&batches[1]).await, Ok(()));
    assert!(matches!(
        sink.write(&batches[2]).await,
        Err(SinkError::Rejected(_))
    ));
    let started = tokio::time::Instant::now();
    assert_eq!(sink.write(&batches[3]).await, Ok(()));
    assert_eq!(started.elapsed(), wait);

    assert_eq!(seen.batches(), batches);
}

#[tokio::test(start_paused = true)]
async fn a_cancelled_scripted_write_is_recorded_and_the_next_call_takes_the_next_answer() {
    let mut sink = ScriptedSink::new([
        Answer::after(Duration::from_secs(60), Answer::Accept),
        Answer::Rejected,
    ]);
    let seen = sink.seen();
    let pending = batch(1, 2);

    let cancelled = tokio::time::timeout(Duration::from_secs(1), sink.write(&pending)).await;
    assert!(cancelled.is_err(), "the scripted wait outlasts the timeout");
    // A replay of the cancelled answer would accept; the next answer rejects.
    assert!(matches!(
        sink.write(&pending).await,
        Err(SinkError::Rejected(_))
    ));

    assert_eq!(seen.batches(), [pending.clone(), pending]);
}

#[test]
fn a_sink_error_logs_its_kind_and_text() {
    let unavailable = SinkError::Unavailable("connection refused".to_owned());
    let rejected = SinkError::Rejected("bad row".to_owned());
    assert_eq!(
        unavailable.to_string(),
        "storage unavailable: connection refused"
    );
    assert_eq!(rejected.to_string(), "batch rejected: bad row");
}
