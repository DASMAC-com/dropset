//! The writer's loop: it takes records off the queue into batches, hands
//! each to its sink, sends a batch again until the store takes it, and
//! discards one the store refuses. See `docs/node.md`, "The writer".
//!
//! The gap record's write and the stop are not built yet: a run ends at a
//! stop it sees while it holds no batch.

#[cfg(test)]
mod tests;

use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use tokio::time::{sleep, sleep_until, timeout, Instant};

use super::figures::WriterFigures;
use super::signal::StorageMarks;
use super::sink::{CountingSink, Sink, SinkError};
use crate::model::VenueId;
use crate::records::queue::{Queued, VenueKind};
use crate::records::{QueueReceiver, RecordSender, Stamped};
use crate::settings::{Module, Modules};
use crate::supervisor::run_loop::{RegisterError, Supervisor};
use crate::supervisor::task::{Stop, TaskSpec};
use crate::supervisor::{Runs, TaskError, TaskId, TaskKind};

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

/// A `write` with no answer by then is cancelled and counts as
/// `Unavailable`.
pub const WRITE_TIMEOUT: Duration = Duration::from_secs(10);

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

/// The note of the batch the writer holds: written before each call to
/// the sink, kept through every retry, cleared once the batch is accepted
/// or rejected.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct InHand {
    pub records: u64,
    pub bytes: u64,
    pub first_seq: u64,
    pub last_seq: u64,
}

/// Where the writer keeps its note, for the supervisor to read.
#[derive(Clone, Debug, Default)]
pub struct InHandSlot(Arc<Mutex<Option<InHand>>>);

impl InHandSlot {
    /// The note now, `None` while the writer holds no batch.
    #[cfg_attr(not(test), expect(dead_code, reason = "read at the stop"))]
    pub fn read(&self) -> Option<InHand> {
        *self.lock()
    }

    fn set(&self, note: Option<InHand>) {
        *self.lock() = note;
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Option<InHand>> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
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

/// Registers the writer, running with a counting sink, when the `record`
/// module is on; true if it did. With it off there is no writer, and the
/// storage signal stays down for the whole run.
pub fn register(
    supervisor: &mut Supervisor,
    modules: &Modules,
    parts: WriterParts,
) -> Result<bool, RegisterError> {
    if !modules.has(Module::Record) {
        return Ok(false);
    }
    supervisor.register(spec(parts, CountingSink::new))?;
    Ok(true)
}

/// The writer's task, with a sink from `make_sink` for each run.
pub fn spec<S: Sink>(
    parts: WriterParts,
    make_sink: impl Fn() -> S + Send + Sync + 'static,
) -> TaskSpec {
    let id = TaskId::new(TaskKind::Writer, None).unwrap_or_else(|_| unreachable!("no name"));
    TaskSpec::new(
        id,
        TaskKind::Writer,
        vec![],
        Runs::Forever,
        move |context| {
            let parts = parts.clone();
            let sink = make_sink();
            async move {
                parts.run(sink, context.stop).await;
                Ok::<(), TaskError>(())
            }
        },
    )
}

impl WriterParts {
    /// One run: borrows the queue for its length and writes batch after
    /// batch until a stop finds it holding none, or the queue closes.
    pub async fn run<S: Sink>(&self, mut sink: S, stop: Stop) {
        let mut queue = self.queue.lock().await;
        // A record taken off the queue that did not fit the batch before
        // it, and when it was taken: it opens the next.
        let mut carry: Option<(Queued, Instant)> = None;
        while let Some(batch) = next_batch(&mut queue, &mut carry, &stop).await {
            self.deliver(&mut sink, batch).await;
        }
    }

    /// Sends `batch` until the sink accepts or rejects it.
    async fn deliver<S: Sink>(&self, sink: &mut S, batch: Batch) {
        self.in_hand.set(Some(batch.note()));
        let mut wait = FIRST_RETRY;
        loop {
            let called = Instant::now();
            let answer = timeout(WRITE_TIMEOUT, sink.write(&batch.records)).await;
            self.figures.write_timed(called.elapsed());
            match answer {
                Ok(Ok(())) => {
                    self.records.bytes().take_off(batch.bytes);
                    self.figures.accepted(&batch.records, &batch.sizes);
                    self.in_hand.set(None);
                    self.storage.accepted();
                    return;
                }
                // Neither storage mark: a refused batch says nothing about
                // whether the store can be reached.
                Ok(Err(SinkError::Rejected(text))) => {
                    let kind_of = |venue: &VenueId| (self.kind_of)(venue);
                    self.records
                        .batch_rejected(&batch.records, &batch.sizes, kind_of, &text);
                    self.in_hand.set(None);
                    return;
                }
                Ok(Err(SinkError::Unavailable(text))) => self.storage.failed(&text),
                Err(_) => self.storage.failed(TIMED_OUT),
            }
            sleep(wait).await;
            wait = wait.saturating_mul(2).min(LAST_RETRY);
        }
    }
}

/// The next batch, once one of its limits closes it; `None` at a stop
/// seen with nothing taken, or once the queue has closed and is empty.
async fn next_batch(
    queue: &mut QueueReceiver,
    carry: &mut Option<(Queued, Instant)>,
    stop: &Stop,
) -> Option<Batch> {
    let (first, taken_at) = match carry.take() {
        Some(carried) => carried,
        None => tokio::select! {
            biased;
            () = stop.wait() => return None,
            queued = queue.recv() => (queued?, Instant::now()),
        },
    };
    let mut batch = Batch::default();
    batch.push(first);
    let closes_at = taken_at + BATCH_WAIT;
    while !batch.full() {
        let queued = tokio::select! {
            biased;
            () = sleep_until(closes_at) => break,
            queued = queue.recv() => match queued {
                Some(queued) => queued,
                None => break,
            },
        };
        if batch.bytes.saturating_add(queued.size) > BATCH_BYTES {
            // Its 250 ms runs from now, while this batch is delivered: after
            // a slow delivery the carried record goes at once, alone.
            *carry = Some((queued, Instant::now()));
            break;
        }
        batch.push(queued);
    }
    Some(batch)
}
