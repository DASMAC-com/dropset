//! The writer's loop on the paused clock, against the scripted sink.

mod gap;
mod lent;

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use tokio::task::JoinHandle;
use tokio::time::{sleep, Instant};

use super::*;
use crate::logger::Line;
use crate::records::drops::fake::Kept as RecordsKept;
use crate::records::queue::queue_with_clock;
use crate::records::{fixtures, queue, Record};
use crate::settings::{Module, Modules};
use crate::supervisor::effects::fake::Journal;
use crate::supervisor::run_loop::Supervisor;
use crate::writer::signal::fake::{setup, Kept as StorageKept, START};
use crate::writer::sink::scripted::{Answer, ScriptedSink, Seen};
use crate::writer::sink::CountingSink;
use crate::writer::Storage;

const MS: Duration = Duration::from_millis(1);
const SECOND: Duration = Duration::from_secs(1);

/// The scripted sink, noting when each call came.
struct Timed {
    inner: ScriptedSink,
    calls: Arc<Mutex<Vec<Instant>>>,
}

impl Sink for Timed {
    async fn write(&mut self, batch: &[Stamped]) -> Result<(), SinkError> {
        self.calls.lock().unwrap().push(Instant::now());
        self.inner.write(batch).await
    }
}

/// One writer run over its own queue, with what a test reads.
struct Rig {
    sender: RecordSender,
    parts: WriterParts,
    seen: Seen,
    calls: Arc<Mutex<Vec<Instant>>>,
    storage_lines: StorageKept,
    records_lines: RecordsKept,
    run: JoinHandle<()>,
}

/// A drops clock reading `START` plus the paused clock's time since the
/// rig was built, on the test's own thread.
mod paused {
    use std::cell::Cell;

    use tokio::time::Instant;

    use crate::model::UnixMicros;
    use crate::writer::signal::fake::START;

    thread_local! {
        static ORIGIN: Cell<Option<Instant>> = const { Cell::new(None) };
    }

    pub fn start() {
        ORIGIN.with(|origin| origin.set(Some(Instant::now())));
    }

    pub fn now() -> UnixMicros {
        let origin = ORIGIN.with(Cell::get).expect("started");
        let elapsed = u64::try_from(origin.elapsed().as_micros()).unwrap_or(u64::MAX);
        UnixMicros(START.0 + elapsed)
    }
}

impl Rig {
    fn new(script: impl IntoIterator<Item = Answer>) -> Self {
        Self::with_kinds(script, Arc::new(|_| None))
    }

    /// A rig whose raw messages' venue kinds come from `kind_of`.
    fn with_kinds(script: impl IntoIterator<Item = Answer>, kind_of: KindOf) -> Self {
        let records_lines = RecordsKept::default();
        let (sender, receiver) = queue(usize::MAX, START, Arc::new(records_lines.clone()));
        Self::over(sender, receiver, records_lines, script, kind_of)
    }

    /// A rig over a queue bounded at `bound` bytes, its drops timed by the
    /// paused clock, so a run of drops ends as the test sleeps.
    fn bounded(bound: usize, script: impl IntoIterator<Item = Answer>) -> Self {
        let records_lines = RecordsKept::default();
        paused::start();
        let log = Arc::new(records_lines.clone());
        let (sender, receiver) = queue_with_clock(bound, START, paused::now, log);
        Self::over(sender, receiver, records_lines, script, Arc::new(|_| None))
    }

    fn over(
        sender: RecordSender,
        receiver: QueueReceiver,
        records_lines: RecordsKept,
        script: impl IntoIterator<Item = Answer>,
        kind_of: KindOf,
    ) -> Self {
        let storage_lines = StorageKept::default();
        let parts = WriterParts {
            queue: Arc::new(tokio::sync::Mutex::new(receiver)),
            records: sender.clone(),
            storage: StorageMarks::new(setup(Instant::now(), &storage_lines)),
            figures: WriterFigures::default(),
            in_hand: InHandSlot::default(),
            kind_of,
        };
        let inner = ScriptedSink::new(script);
        let seen = inner.seen();
        let calls = Arc::default();
        let sink = Timed {
            inner,
            calls: Arc::clone(&calls),
        };
        let running = parts.clone();
        let run = tokio::spawn(async move { running.run(sink).await });
        Self {
            sender,
            parts,
            seen,
            calls,
            storage_lines,
            records_lines,
            run,
        }
    }

    /// The batches the sink was handed, each as its records' `seq`.
    fn numbers(&self) -> Vec<Vec<u64>> {
        let batches = self.seen.batches();
        let numbers = |batch: &Vec<Stamped>| batch.iter().map(|stamped| stamped.seq).collect();
        batches.iter().map(numbers).collect()
    }

    fn send(&self, records: impl IntoIterator<Item = Record>) {
        for record in records {
            self.sender.send(record);
        }
    }

    /// The records in each batch the sink was handed.
    fn lengths(&self) -> Vec<usize> {
        self.seen.batches().iter().map(Vec::len).collect()
    }

    /// The time from each call to the next.
    fn intervals(&self) -> Vec<Duration> {
        let calls = self.calls.lock().unwrap();
        calls.windows(2).map(|pair| pair[1] - pair[0]).collect()
    }

    fn queued(&self) -> usize {
        self.sender.bytes().queued()
    }
}

/// A raw message whose carried size is exactly `size`.
fn raw_sized(size: usize) -> Record {
    let overhead = fixtures::raw_of(0).size();
    fixtures::raw_of(size - overhead)
}

fn smalls(n: usize) -> Vec<Record> {
    (0..n).map(|_| fixtures::status()).collect()
}

#[tokio::test(start_paused = true)]
async fn a_thousand_records_close_a_batch_at_once() {
    let rig = Rig::new([Answer::Accept, Answer::Accept]);
    rig.send(smalls(1_001));
    sleep(MS).await;
    assert_eq!(rig.lengths(), [1_000]);
    sleep(SECOND).await;
    assert_eq!(rig.lengths(), [1_000, 1]);
}

#[tokio::test(start_paused = true)]
async fn a_batch_closes_250_ms_after_its_first_record() {
    let rig = Rig::new([Answer::Accept]);
    rig.send(smalls(1));
    sleep(100 * MS).await;
    rig.send(smalls(1));
    sleep(149 * MS).await;
    assert!(rig.lengths().is_empty());
    sleep(2 * MS).await;
    assert_eq!(rig.lengths(), [2]);
}

#[tokio::test(start_paused = true)]
async fn four_megabytes_close_a_batch_and_the_record_past_them_opens_the_next() {
    let quarter = BATCH_BYTES / 4;
    let rig = Rig::new(vec![Answer::Accept; 4]);
    // Four quarters reach the limit exactly; a fifth opens the next.
    rig.send((0..5).map(|_| raw_sized(quarter)));
    sleep(MS).await;
    assert_eq!(rig.lengths(), [4]);
    sleep(SECOND).await;
    assert_eq!(rig.lengths(), [4, 1]);
    // Three quarters and a half: the half would go past, so the three go
    // at once and the half waits its 250 ms.
    rig.send((0..3).map(|_| raw_sized(quarter)));
    rig.send([raw_sized(BATCH_BYTES / 2)]);
    sleep(SECOND).await;
    assert_eq!(rig.lengths(), [4, 1, 3, 1]);
    assert_eq!(rig.intervals()[2], 250 * MS);
}

#[tokio::test(start_paused = true)]
async fn an_oversized_record_is_a_batch_of_one() {
    let rig = Rig::new([Answer::Accept, Answer::Accept, Answer::Accept]);
    rig.send([
        fixtures::status(),
        raw_sized(BATCH_BYTES + 1),
        fixtures::status(),
    ]);
    sleep(SECOND).await;
    assert_eq!(rig.lengths(), [1, 1, 1]);
    let oversized = &rig.seen.batches()[1][0];
    assert_eq!(oversized.seq, 2);
    // The oversized batch went at once, the last 250 ms after it.
    assert_eq!(rig.intervals(), [Duration::ZERO, 250 * MS]);
}

#[tokio::test(start_paused = true)]
async fn an_unavailable_store_gets_the_same_batch_on_a_doubling_wait_that_resets() {
    let mut script = vec![Answer::Unavailable; 7];
    script.extend([Answer::Accept, Answer::Unavailable, Answer::Accept]);
    let rig = Rig::new(script);
    rig.send(smalls(2));
    sleep(300 * MS).await;
    // Sent while the writer holds its batch: it waits its turn.
    rig.send(smalls(1));
    sleep(200 * SECOND).await;
    let intervals: Vec<u64> = rig.intervals().iter().map(Duration::as_secs).collect();
    // Seven waits, the accept, then the next batch 250 ms later and one
    // wait of 1 s again.
    assert_eq!(&intervals[..7], [1, 2, 4, 8, 16, 30, 30]);
    assert_eq!(rig.intervals()[7], 250 * MS);
    assert_eq!(intervals[8], 1);
    let batches = rig.seen.batches();
    assert_eq!(batches.len(), 10);
    assert!(batches[..8].iter().all(|batch| *batch == batches[0]));
    let numbers: Vec<u64> = batches[0].iter().map(|stamped| stamped.seq).collect();
    assert_eq!(numbers, [1, 2]);
    assert_eq!(batches[9][0].seq, 3);
    let lines = rig.storage_lines.lines();
    assert_eq!(lines.len(), 4, "{lines:?}");
    assert!(lines[0].starts_with("storage down error=\"scripted unavailable\""));
    assert!(lines[1].starts_with("storage up"));
    assert!(lines[2].starts_with("storage down"));
    assert!(lines[3].starts_with("storage up"));
}

#[tokio::test(start_paused = true)]
async fn a_hung_write_is_cancelled_at_10_seconds() {
    let hung = Answer::after(Duration::from_secs(60), Answer::Accept);
    let rig = Rig::new([hung, Answer::Accept]);
    rig.send(smalls(1));
    sleep(30 * SECOND).await;
    assert_eq!(rig.intervals(), [WRITE_TIMEOUT + FIRST_RETRY]);
    let lines = rig.storage_lines.lines();
    assert!(
        lines[0].starts_with("storage down error=\"the write timed out after 10 s\""),
        "{lines:?}"
    );
    // The cancelled call counts its 10 seconds.
    let p99 = rig.parts.figures.read().writes.p99_millis().unwrap();
    assert!((10_000..12_500).contains(&p99), "{p99}");
}

#[tokio::test(start_paused = true)]
async fn a_rejected_batch_is_dropped_whole_logged_once_and_marks_nothing() {
    let rig = Rig::new([Answer::Rejected, Answer::Rejected]);
    rig.send(smalls(1_001));
    sleep(SECOND).await;
    // No wait after a rejection: the next batch's own 250 ms only.
    assert_eq!(rig.intervals(), [250 * MS]);
    assert_eq!(rig.queued(), 0);
    let totals = rig.sender.figures().read();
    assert_eq!(
        (totals.dropped_total, totals.dropped_kept_total),
        (1_001, 1_001)
    );
    let lines = rig.records_lines.lines();
    assert_eq!(
        rig.records_lines.msgs(),
        ["records dropped", "batch rejected"]
    );
    assert_eq!(
        lines[1],
        Line::BatchRejected {
            records: 1_000,
            first_seq: 1,
            last_seq: 1_000,
            error: "scripted rejection".to_owned(),
        }
    );
    // Neither storage mark: still down since the start, no line.
    assert!(rig.storage_lines.lines().is_empty());
    let mut signal = rig.parts.storage.signal();
    assert_eq!(signal.latest(), Storage::Down { since: START });
    assert_eq!(rig.parts.in_hand.read(), None);
}

#[tokio::test(start_paused = true)]
async fn a_rejected_exchange_raw_message_counts_as_raw_by_the_manifest_kind() {
    let exchange: KindOf = Arc::new(|_| Some(VenueKind::Exchange));
    let rig = Rig::with_kinds([Answer::Rejected], exchange);
    rig.send([fixtures::raw(), fixtures::status()]);
    sleep(SECOND).await;
    let totals = rig.sender.figures().read();
    // Two dropped, of which only the status is kept for good.
    assert_eq!((totals.dropped_total, totals.dropped_kept_total), (2, 1));
    // A rejected batch adds no venue's bytes.
    assert!(rig.parts.figures.venue_bytes().is_empty());
}

#[test]
fn a_clear_lets_the_next_rejection_write_batch_rejected_again() {
    let lines = RecordsKept::default();
    let (sender, _receiver) = queue(usize::MAX, START, Arc::new(lines.clone()));
    let reject = |seq: u64| {
        let record = Stamped {
            seq,
            ..fixtures::stamped(fixtures::status())
        };
        sender.batch_rejected(&[record], &[10], |_| None, "refused");
    };
    reject(1);
    reject(2);
    let gap = sender.take_gap_at_stop();
    assert!(gap.is_some());
    sender.gap_stored();
    reject(4);
    assert_eq!(
        lines.msgs(),
        [
            "records dropped",
            "batch rejected",
            "records gap closed",
            "records dropped",
            "batch rejected",
        ]
    );
}

#[tokio::test(start_paused = true)]
async fn the_note_stays_through_a_retry_and_goes_at_the_accept() {
    let rig = Rig::new([Answer::Unavailable, Answer::Accept]);
    rig.send(smalls(3));
    sleep(500 * MS).await;
    let size = fixtures::status().size();
    let note = InHand {
        records: 3,
        bytes: u64::try_from(3 * size).unwrap(),
        first_seq: 1,
        last_seq: 3,
    };
    assert_eq!(rig.parts.in_hand.read(), Some(note));
    assert_eq!(rig.queued(), 3 * size);
    sleep(SECOND).await;
    assert_eq!(rig.parts.in_hand.read(), None);
    assert_eq!(rig.queued(), 0);
}

#[tokio::test(start_paused = true)]
async fn an_accepted_batch_adds_its_records_and_each_venues_bytes() {
    let rig = Rig::new([Answer::Accept]);
    rig.send([
        fixtures::node(),
        fixtures::raw(),
        fixtures::status(),
        fixtures::fee_rate(),
    ]);
    sleep(SECOND).await;
    let totals = rig.parts.figures.read();
    assert_eq!((totals.batches_total, totals.records_total), (1, 4));
    assert_eq!(totals.writes.count(), 1);
    // The node record has no venue; the other three are the fixture's.
    let bytes = fixtures::raw().size() + fixtures::status().size() + fixtures::fee_rate().size();
    let expected = BTreeMap::from([(fixtures::venue(), u64::try_from(bytes).unwrap())]);
    assert_eq!(rig.parts.figures.venue_bytes(), expected);
}

/// A supervisor with the writer registered for `modules`, and a record
/// sent once it runs.
async fn storage_after_a_record(modules: &[Module]) -> (bool, Storage) {
    let journal = Journal::new();
    let (mut supervisor, _handle) = Supervisor::with_random(journal.effects(), || 0);
    let (sender, receiver) = queue(usize::MAX, START, Arc::new(RecordsKept::default()));
    let parts = WriterParts {
        queue: Arc::new(tokio::sync::Mutex::new(receiver)),
        records: sender.clone(),
        storage: supervisor.storage_marks(),
        figures: WriterFigures::default(),
        in_hand: InHandSlot::default(),
        kind_of: Arc::new(|_| None),
    };
    let mut signal = parts.storage.signal();
    let registered = register_with(
        &mut supervisor,
        &Modules::of(modules),
        parts,
        CountingSink::new,
    )
    .unwrap();
    let running = tokio::spawn(supervisor.run());
    sender.send(fixtures::status());
    sleep(5 * SECOND).await;
    running.abort();
    (registered, signal.latest())
}

#[tokio::test(start_paused = true)]
async fn with_the_record_module_off_no_writer_runs_and_storage_stays_down() {
    let off = storage_after_a_record(&[Module::Ingest]).await;
    assert_eq!(off, (false, Storage::Down { since: START }));
    let on = storage_after_a_record(&[Module::Ingest, Module::Record]).await;
    assert_eq!(on, (true, Storage::Up));
}
