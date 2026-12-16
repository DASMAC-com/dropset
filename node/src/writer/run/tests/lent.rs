//! The writer under the supervisor: a run that fails in the sink loses the
//! batch in hand and nothing more, its loss joins the next gap record, its
//! bytes come off the queue's count, and the next run goes on from the
//! queue it was lent.

use std::collections::VecDeque;

use super::*;

/// How the sink fails a batch of records.
#[derive(Clone, Copy)]
enum Fail {
    /// It panics before storing the batch.
    Before,
    /// It stores the batch, then panics before answering.
    After,
}

/// A sink that stores every batch it is handed, failing the next batches
/// of records as `script` says, across runs; a gap record alone fails
/// `Before` while `gap_fails` lasts, and is otherwise stored.
#[derive(Clone, Default)]
struct Failing {
    script: Arc<Mutex<VecDeque<Fail>>>,
    gap_fails: Arc<Mutex<usize>>,
    stored: Arc<Mutex<Vec<Stamped>>>,
}

impl Sink for Failing {
    async fn write(&mut self, batch: &[Stamped]) -> Result<(), SinkError> {
        let gap = matches!(
            batch,
            [Stamped {
                record: Record::Gap { .. },
                ..
            }]
        );
        let fail = if gap {
            let mut left = self.gap_fails.lock().unwrap();
            let fails = *left > 0;
            *left = left.saturating_sub(1);
            fails.then_some(Fail::Before)
        } else {
            self.script.lock().unwrap().pop_front()
        };
        assert!(!matches!(fail, Some(Fail::Before)), "the sink failed");
        self.stored.lock().unwrap().extend_from_slice(batch);
        assert!(!matches!(fail, Some(Fail::After)), "the sink failed late");
        Ok(())
    }
}

/// The writer registered with a supervisor that runs, its sink failing as
/// `script` says.
struct Lent {
    sender: RecordSender,
    sink: Failing,
    _handle: crate::supervisor::run_loop::Handle,
    _running: JoinHandle<()>,
}

impl Lent {
    fn new(script: impl IntoIterator<Item = Fail>) -> Self {
        Self::failing_gaps(script, 0)
    }

    /// As `new`, the first `gap_fails` gap records failing too.
    fn failing_gaps(script: impl IntoIterator<Item = Fail>, gap_fails: usize) -> Self {
        paused::start();
        let journal = Journal::new();
        let (mut supervisor, handle) = Supervisor::with_random(journal.effects(), || 0);
        let log = Arc::new(RecordsKept::default());
        let (sender, receiver) = queue_with_clock(usize::MAX, START, paused::now, log);
        let parts = WriterParts {
            queue: Arc::new(tokio::sync::Mutex::new(receiver)),
            records: sender.clone(),
            storage: supervisor.storage_marks(),
            figures: WriterFigures::default(),
            in_hand: InHandSlot::default(),
            kind_of: Arc::new(|_| None),
        };
        let sink = Failing {
            script: Arc::new(Mutex::new(script.into_iter().collect())),
            gap_fails: Arc::new(Mutex::new(gap_fails)),
            ..Failing::default()
        };
        let making = sink.clone();
        supervisor
            .register(spec(parts, move || making.clone()))
            .unwrap();
        Self {
            sender,
            sink,
            _handle: handle,
            _running: tokio::spawn(supervisor.run()),
        }
    }

    fn send(&self, records: impl IntoIterator<Item = Record>) {
        for record in records {
            self.sender.send(record);
        }
    }

    /// The `seq` of every record stored but the gap records.
    fn stored(&self) -> Vec<u64> {
        let stored = self.sink.stored.lock().unwrap();
        let kept = stored
            .iter()
            .filter(|stamped| !matches!(stamped.record, Record::Gap { .. }));
        kept.map(|stamped| stamped.seq).collect()
    }

    /// Every gap record stored, as (records dropped, bytes, first and last
    /// `seq`).
    fn gaps(&self) -> Vec<(u64, u64, u64, u64)> {
        let stored = self.sink.stored.lock().unwrap();
        let gap = |stamped: &Stamped| match stamped.record {
            Record::Gap {
                dropped_raw,
                dropped_kept,
                dropped_bytes,
                first_seq,
                last_seq,
                ..
            } => Some((
                dropped_raw + dropped_kept,
                dropped_bytes,
                first_seq,
                last_seq,
            )),
            _ => None,
        };
        stored.iter().filter_map(gap).collect()
    }

    fn queued(&self) -> usize {
        self.sender.bytes().queued()
    }
}

/// Three raw messages of a quarter of 4 MB each, then one of half: the
/// half does not fit their batch.
fn three_quarters_and_a_half() -> Vec<Record> {
    let mut records: Vec<Record> = (0..3).map(|_| raw_sized(BATCH_BYTES / 4)).collect();
    records.push(raw_sized(BATCH_BYTES / 2));
    records
}

/// The carried size of `n` status records.
fn bytes_of(n: usize) -> u64 {
    u64::try_from(n * fixtures::status().size()).unwrap()
}

#[tokio::test(start_paused = true)]
async fn a_sink_panic_loses_the_batch_in_hand_and_nothing_queued_behind_it() {
    let lent = Lent::new([Fail::Before]);
    // A thousand close the first batch at once; the last waits on the queue.
    lent.send(smalls(1_001));
    sleep(10 * SECOND).await;
    assert_eq!(lent.stored(), [1_001], "written by the next run");
    assert_eq!(lent.gaps(), [(1_000, bytes_of(1_000), 1, 1_000)]);
    assert_eq!(lent.queued(), 0);
}

#[tokio::test(start_paused = true)]
async fn a_record_carried_past_the_lost_batch_opens_the_next_run() {
    let lent = Lent::new([Fail::Before]);
    // The half would take three quarters past 4 MB: it is taken off the
    // queue and carried to the next batch.
    lent.send(three_quarters_and_a_half());
    sleep(10 * SECOND).await;
    assert_eq!(lent.stored(), [4]);
    let three = u64::try_from(3 * (BATCH_BYTES / 4)).unwrap();
    assert_eq!(lent.gaps(), [(3, three, 1, 3)]);
    assert_eq!(lent.queued(), 0);
}

#[tokio::test(start_paused = true)]
async fn a_record_carried_when_the_gap_write_fails_is_kept_for_the_next_run() {
    // The first batch is lost, so a gap is due; the first gap write fails.
    let lent = Lent::failing_gaps([Fail::Before], 1);
    lent.send(smalls(3));
    // Past the lost batch at 250 ms and the restart a second later.
    sleep(1_500 * MS).await;
    // The three quarters are stored and the half carried as the gap write
    // fails.
    lent.send(three_quarters_and_a_half());
    sleep(10 * SECOND).await;
    assert_eq!(lent.stored(), [4, 5, 6, 7]);
    assert_eq!(lent.gaps(), [(3, bytes_of(3), 1, 3)]);
    assert_eq!(lent.queued(), 0);
}

#[tokio::test(start_paused = true)]
async fn repeated_writer_failures_never_drive_the_byte_count_up() {
    let lent = Lent::new([Fail::Before; 3]);
    for _ in 0..3 {
        lent.send(smalls(3));
        // Past the batch's 250 ms and the restart's longest wait here, 4 s.
        sleep(5 * SECOND).await;
        assert_eq!(lent.queued(), 0, "the lost batch's bytes came off");
    }
    lent.send(smalls(3));
    sleep(5 * SECOND).await;
    assert_eq!(lent.queued(), 0);
    let stored = lent.stored();
    assert_eq!(stored.len(), 3, "only the last three: {stored:?}");
    let lost: u64 = lent.gaps().iter().map(|gap| gap.0).sum();
    assert_eq!(lost, 9);
}

#[tokio::test(start_paused = true)]
async fn a_batch_the_sink_stored_before_the_run_failed_is_counted_as_dropped() {
    let lent = Lent::new([Fail::After]);
    lent.send(smalls(3));
    sleep(10 * SECOND).await;
    // The accepted overstatement: stored, and in the gap record as lost.
    assert_eq!(lent.stored(), [1, 2, 3]);
    assert_eq!(lent.gaps(), [(3, bytes_of(3), 1, 3)]);
    assert_eq!(lent.queued(), 0);
}
