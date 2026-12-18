//! The writer's loop: it takes records off the queue into batches, hands
//! each to its sink, sends a batch again until the store takes it, and
//! discards one the store refuses. After a run of drops it hands the sink
//! the run's gap record, and at the stop it stores what is queued, then
//! ends. See `docs/node/writer.md`, "The writer".

#[cfg(test)]
mod tests;

use std::slice;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use tokio::time::{sleep, sleep_until, timeout, Instant};

use super::figures::WriterFigures;
use super::signal::StorageMarks;
use super::sink::postgres::PostgresSink;
use super::sink::{Sink, SinkError};
use crate::db::Opener;
use crate::model::{AdapterError, UnixMicros, VenueId};
use crate::records::queue::{Queued, VenueKind};
use crate::records::{NodeEvent, QueueReceiver, Record, RecordSender, Stamped};
use crate::settings::{Module, Modules};
use crate::supervisor::run_loop::{RegisterError, Supervisor};
use crate::supervisor::task::TaskSpec;
use crate::supervisor::{Runs, TaskId, TaskKind};

/// A batch closes at this many records.
pub const BATCH_RECORDS: usize = 1_000;

/// A batch closes once its carried sizes sum to this, 4 MB. A record that
/// would take it past closes it first; a larger one is a batch of one.
pub const BATCH_BYTES: usize = 4 * 1_048_576;

/// A batch closes this long after its first record was taken off the
/// queue.
pub const BATCH_WAIT: Duration = Duration::from_millis(250);

/// The wait before the first new try of a batch the store could not take.
pub const FIRST_RETRY: Duration = Duration::from_secs(1);

/// The wait doubles to this, then stays.
pub const LAST_RETRY: Duration = Duration::from_secs(30);

/// The wait between tries once the queue is closed, at the stop.
pub const STOP_RETRY: Duration = Duration::from_secs(1);

/// A `write` with no answer by then is cancelled and counts as
/// `Unavailable`.
pub const WRITE_TIMEOUT: Duration = Duration::from_secs(10);

/// How often the writer looks at the drop state while it has nothing to
/// write.
pub const GAP_LOOK: Duration = Duration::from_secs(1);

/// After a rejected gap record, how long before the writer makes another.
pub const GAP_AFTER_REJECTION: Duration = Duration::from_secs(30);

/// How long the count at exit waits for an aborted writer to let go of the
/// queue.
pub const UNWRITTEN_WAIT: Duration = Duration::from_secs(1);

/// The `storage down` text of a cancelled `write`.
const TIMED_OUT: &str = "the write timed out after 10 s";

/// A raw message's venue kind, from the manifest: only an exchange's
/// counts as `dropped_raw` when its batch is rejected.
pub type KindOf = Arc<dyn Fn(&VenueId) -> Option<VenueKind> + Send + Sync>;

/// The queue's receiving end, which the supervisor lends to each run of
/// the writer in turn.
pub type LentQueue = Arc<tokio::sync::Mutex<QueueReceiver>>;

/// What every run of the writer is given; cheap to clone.
#[derive(Clone)]
pub struct WriterParts {
    pub queue: LentQueue,
    pub records: RecordSender,
    pub storage: StorageMarks,
    pub figures: WriterFigures,
    pub in_hand: InHandSlot,
    pub kind_of: KindOf,
}

/// The tests' summary of the batch the writer holds, read from the batch
/// itself, which is set before each call to the sink, kept through every
/// retry and cleared once the batch is accepted or rejected. A gap record
/// has none.
#[cfg(test)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct InHand {
    pub records: u64,
    pub bytes: u64,
    pub first_seq: u64,
    pub last_seq: u64,
}

/// Where the writer keeps the batch it holds, whose note is read from it,
/// a record carried to the next batch, and the count of the records it
/// has taken off the queue: all outlive a failed run, for the supervisor
/// to read and the next run to go on from.
#[derive(Clone, Debug, Default)]
pub struct InHandSlot(Arc<Mutex<Held>>);

#[derive(Debug, Default)]
struct Held {
    batch: Option<Arc<Batch>>,
    /// Taken off the queue, and when, to open the next batch: a failed run
    /// leaves it here for the next.
    carry: Option<(Queued, Instant)>,
    /// Taken off the queue and not yet answered: the batch in hand, the
    /// one being built, and a record carried to the next.
    taken: u64,
}

impl InHandSlot {
    /// The note now, `None` while the writer holds no batch.
    #[cfg(test)]
    pub fn read(&self) -> Option<InHand> {
        self.lock().batch.as_ref().map(|batch| batch.note())
    }

    /// The records the writer took off the queue and has not had answered,
    /// counted as each is taken, so an abort at any await leaves it exact.
    pub fn held(&self) -> u64 {
        self.lock().taken
    }

    /// Notes `batch` as in hand, before the sink is called.
    fn hold(&self, batch: Arc<Batch>) {
        self.lock().batch = Some(batch);
    }

    /// Clears the note once the sink has answered, the batch's records no
    /// longer held.
    fn release(&self) {
        drop(self.take_batch());
    }

    /// The batch in hand, taken out with its records no longer held: a
    /// failed run's, which the supervisor counts as lost.
    fn take_batch(&self) -> Option<Arc<Batch>> {
        let mut held = self.lock();
        let batch = held.batch.take()?;
        let records = u64::try_from(batch.records.len()).unwrap_or(u64::MAX);
        held.taken = held.taken.saturating_sub(records);
        Some(batch)
    }

    fn park_carry(&self, carry: (Queued, Instant)) {
        self.lock().carry = Some(carry);
    }

    fn take_carry(&self) -> Option<(Queued, Instant)> {
        self.lock().carry.take()
    }

    fn took(&self) {
        let mut held = self.lock();
        held.taken = held.taken.saturating_add(1);
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Held> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

/// What stage 3 of the stop needs of the writer: the queue's sending side
/// to close, and the count of what was not stored once the writer ended.
#[derive(Clone)]
pub struct WriterStop {
    records: RecordSender,
    queue: LentQueue,
    in_hand: InHandSlot,
}

impl WriterStop {
    pub fn new(records: RecordSender, queue: LentQueue, in_hand: InHandSlot) -> Self {
        WriterStop {
            records,
            queue,
            in_hand,
        }
    }

    /// Sends the `Node Stopped` record and closes the queue's sending side,
    /// so the writer stores what is queued and ends.
    pub fn close(&self) {
        let at = UnixMicros::now();
        self.records.send(Record::node(NodeEvent::Stopped, at));
        self.records.close();
    }

    /// Once the writer has ended: the entries still on the queue plus what
    /// it held. A batch in hand at an abort counts, though the store may
    /// have taken it. An aborted writer may still be ending when its stage
    /// returns, so this waits for its hold on the queue, up to
    /// `UNWRITTEN_WAIT`; past that, which only a writer that never reaches
    /// an await leaves, the held records are counted alone.
    pub async fn unwritten(&self) -> u64 {
        let queued = timeout(UNWRITTEN_WAIT, self.queue.lock())
            .await
            .map_or(0, |queue| queue.len());
        let queued = u64::try_from(queued).unwrap_or(u64::MAX);
        queued.saturating_add(self.in_hand.held())
    }
}

/// One batch: the records, the size each carried, and their sum.
#[derive(Debug, Default)]
struct Batch {
    records: Vec<Stamped>,
    sizes: Vec<usize>,
    bytes: usize,
}

impl Batch {
    fn push(&mut self, queued: Queued) {
        self.bytes = self.bytes.saturating_add(queued.size);
        self.sizes.push(queued.size);
        self.records.push(queued.stamped);
    }

    /// True once the batch is at its record or byte limit, and so closed.
    fn full(&self) -> bool {
        self.records.len() >= BATCH_RECORDS || self.bytes >= BATCH_BYTES
    }

    #[cfg(test)]
    fn note(&self) -> InHand {
        let seq = |stamped: Option<&Stamped>| stamped.map_or(0, |stamped| stamped.seq);
        InHand {
            records: u64::try_from(self.records.len()).unwrap_or(u64::MAX),
            bytes: u64::try_from(self.bytes).unwrap_or(u64::MAX),
            first_seq: seq(self.records.first()),
            last_seq: seq(self.records.last()),
        }
    }
}

/// What the queue gave the writer.
enum Next {
    Batch(Batch),
    /// Nothing for a second.
    Quiet,
    /// The queue is closed and empty: the stop.
    Closed,
}

/// The sink's last answer to a write it was given again until it gave one.
enum Answered {
    Accepted,
    Rejected(String),
}

/// Registers the writer, storing to PostgreSQL through `opener`, when the
/// `record` module is on; true if it did. With it off there is no writer,
/// and the storage signal stays down for the whole run. Each run's sink
/// takes the same venue-kind lookup the parts carry.
pub fn register(
    supervisor: &mut Supervisor,
    modules: &Modules,
    parts: WriterParts,
    opener: Arc<Opener>,
) -> Result<bool, RegisterError> {
    let kind_of = Arc::clone(&parts.kind_of);
    let records = parts.records.clone();
    register_with(supervisor, modules, parts, move || {
        PostgresSink::new(Arc::clone(&opener), Arc::clone(&kind_of), records.clone())
    })
}

/// `register`, with a sink from `make_sink` for each run.
pub fn register_with<S: Sink>(
    supervisor: &mut Supervisor,
    modules: &Modules,
    parts: WriterParts,
    make_sink: impl Fn() -> S + Send + Sync + 'static,
) -> Result<bool, RegisterError> {
    if !modules.has(Module::Record) {
        return Ok(false);
    }
    supervisor.register(spec(parts, make_sink))?;
    Ok(true)
}

/// The writer's task, with a sink from `make_sink` for each run. Its stop
/// handle is not read: the writer's stop is the closed queue, and the
/// stage's deadline is the supervisor's to apply. On a failure the
/// supervisor counts the batch in hand as lost.
pub fn spec<S: Sink>(
    parts: WriterParts,
    make_sink: impl Fn() -> S + Send + Sync + 'static,
) -> TaskSpec {
    let id = TaskId::new(TaskKind::Writer, None).unwrap_or_else(|_| unreachable!("no name"));
    let failed = parts.clone();
    TaskSpec::new(
        id,
        TaskKind::Writer,
        vec![],
        Runs::Forever,
        move |_context| {
            let parts = parts.clone();
            let sink = make_sink();
            async move {
                parts.run(sink).await;
                Ok::<(), AdapterError>(())
            }
        },
    )
    .on_failure(move || failed.lose_in_hand())
}

impl WriterParts {
    /// One run: borrows the queue for its length and writes batch after
    /// batch, and the gap record after each run of drops, until the queue
    /// is closed and empty. Its last act is a gap for any drops still
    /// outstanding, the second not waited out. A record a failed run
    /// carried opens this run's first batch.
    pub async fn run<S: Sink>(&self, mut sink: S) {
        let mut queue = self.queue.lock().await;
        // No new gap before this, after one was rejected.
        let mut no_gap_before: Option<Instant> = None;
        loop {
            match next_batch(&mut queue, &self.in_hand).await {
                Next::Batch(batch) => self.deliver(&mut sink, &queue, batch).await,
                Next::Quiet => {}
                Next::Closed => break,
            }
            if no_gap_before.is_none_or(|at| Instant::now() >= at) {
                let gap = self.records.take_gap(self.records.now());
                no_gap_before = self.write_gap(&mut sink, &queue, gap).await;
            }
        }
        let gap = self.records.take_gap_at_stop();
        self.write_gap(&mut sink, &queue, gap).await;
    }

    /// Sends `batch` until the sink accepts or rejects it.
    async fn deliver<S: Sink>(&self, sink: &mut S, queue: &QueueReceiver, batch: Batch) {
        let batch = Arc::new(batch);
        self.in_hand.hold(Arc::clone(&batch));
        match self.write(sink, queue, &batch.records).await {
            Answered::Accepted => {
                // The note goes and the bytes come off with nothing between
                // that can fail, so a failure never counts them twice.
                self.in_hand.release();
                self.records.bytes().take_off(batch.bytes);
                self.figures.accepted(&batch.records, &batch.sizes);
                self.storage.accepted();
            }
            // Neither storage mark: a refused batch says nothing about
            // whether the store can be reached. Released first:
            // `batch_rejected` takes the bytes off before anything in it can
            // fail, so a failure after never counts the batch again.
            Answered::Rejected(text) => {
                self.in_hand.release();
                let kind_of = |venue: &VenueId| (self.kind_of)(venue);
                self.records
                    .batch_rejected(&batch.records, &batch.sizes, kind_of, &text);
            }
        }
    }

    /// The supervisor's act on a failed run: the batch in hand, if any,
    /// joins the drop state and its bytes come off the queue's count. One
    /// the sink stored but never answered, failing first, is counted lost
    /// too.
    fn lose_in_hand(&self) {
        let Some(batch) = self.in_hand.take_batch() else {
            return;
        };
        let kind_of = |venue: &VenueId| (self.kind_of)(venue);
        self.records
            .batch_lost(&batch.records, &batch.sizes, kind_of);
    }

    /// Sends `gap`, if any, alone and apart from the batch path: no note,
    /// nothing off the byte count, the same record on every try. Accepted,
    /// it clears what it carried; rejected, the drops stay whole and the
    /// time before which no new gap is made is returned.
    async fn write_gap<S: Sink>(
        &self,
        sink: &mut S,
        queue: &QueueReceiver,
        gap: Option<Stamped>,
    ) -> Option<Instant> {
        let gap = gap?;
        match self.write(sink, queue, slice::from_ref(&gap)).await {
            Answered::Accepted => {
                self.records.gap_stored();
                self.storage.accepted();
                None
            }
            Answered::Rejected(text) => {
                // Notes no drop: the gap is passed over, its rule for
                // `batch rejected` kept.
                let kind_of = |venue: &VenueId| (self.kind_of)(venue);
                self.records
                    .batch_rejected(slice::from_ref(&gap), &[0], kind_of, &text);
                Some(Instant::now() + GAP_AFTER_REJECTION)
            }
        }
    }

    /// Hands `records` to the sink until it accepts or rejects them, each
    /// `Unavailable` or timed-out call marked a failed write.
    async fn write<S: Sink>(
        &self,
        sink: &mut S,
        queue: &QueueReceiver,
        records: &[Stamped],
    ) -> Answered {
        let mut wait = FIRST_RETRY;
        loop {
            let called = Instant::now();
            let answer = timeout(WRITE_TIMEOUT, sink.write(records)).await;
            self.figures.write_timed(called.elapsed());
            match answer {
                Ok(Ok(())) => return Answered::Accepted,
                Ok(Err(SinkError::Rejected(text))) => return Answered::Rejected(text),
                Ok(Err(SinkError::Unavailable(text))) => self.storage.failed(&text),
                Err(_) => self.storage.failed(TIMED_OUT),
            }
            wait_to_retry(queue, wait).await;
            wait = wait.saturating_mul(2).min(LAST_RETRY);
        }
    }
}

/// Waits `wait` in steps of `STOP_RETRY`, ending at the first step that
/// finds the queue closed: at the stop, the wait is 1 second flat.
async fn wait_to_retry(queue: &QueueReceiver, wait: Duration) {
    let mut left = wait;
    while !left.is_zero() {
        let step = left.min(STOP_RETRY);
        sleep(step).await;
        left = left.saturating_sub(step);
        if queue.is_closed() {
            return;
        }
    }
}

/// The next batch, once one of its limits closes it or the queue has
/// nothing more to give at the stop; `Quiet` after a second with nothing
/// taken, `Closed` once the queue is closed and empty. Each record taken
/// off the queue is counted in `slot` as it is taken. A record that did not
/// fit, and when it was taken, is kept in `slot` to open the next batch, so
/// a run that fails anywhere after leaves it to the next run.
async fn next_batch(queue: &mut QueueReceiver, slot: &InHandSlot) -> Next {
    let (first, taken_at) = match slot.take_carry() {
        Some(carried) => carried,
        None => match timeout(GAP_LOOK, queue.recv()).await {
            Ok(Some(queued)) => {
                slot.took();
                (queued, Instant::now())
            }
            Ok(None) => return Next::Closed,
            Err(_) => return Next::Quiet,
        },
    };
    let mut batch = Batch::default();
    batch.push(first);
    let closes_at = taken_at + BATCH_WAIT;
    while !batch.full() {
        let queued = tokio::select! {
            biased;
            () = sleep_until(closes_at) => break,
            // A closed queue gives `None` at once when empty, so at the
            // stop the batch never waits out its 250 ms.
            queued = queue.recv() => match queued {
                Some(queued) => queued,
                None => break,
            },
        };
        slot.took();
        if batch.bytes.saturating_add(queued.size) > BATCH_BYTES {
            // Its 250 ms runs from now, while this batch is delivered: after
            // a slow delivery the carried record goes at once, alone.
            slot.park_carry((queued, Instant::now()));
            break;
        }
        batch.push(queued);
    }
    Next::Batch(batch)
}
