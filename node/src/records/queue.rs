//! The record queue and its sender: every record kind goes down one
//! unbounded channel, and one count of the bytes in it is the bound
//! (`docs/node/records.md`, "The records").
//!
//! A send never waits. A record the count has no room for is dropped and
//! noted, and its sender is told nothing; so is each record of a batch
//! the writer lost. The gap record a run of drops ends in is taken here,
//! under the same lock (`drops`).

#[cfg(test)]
mod tests;

use std::fmt;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, PoisonError};

use tokio::sync::mpsc;

use super::drops::{DropState, DropTotals, Drops, RecordFigures, RecordsLog};
use super::{Record, Stamped};
use crate::logger::Line;
use crate::model::{UnixMicros, VenueId};

/// One entry on the queue: the stamped record and the size that was added
/// to the count for it, which is the size taken off once it is stored.
pub struct Queued {
    pub stamped: Stamped,
    pub size: usize,
}

/// Never prints the record: a raw message's bytes are the venue's whole
/// payload.
impl fmt::Debug for Queued {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Queued")
            .field("seq", &self.stamped.seq)
            .field("size", &self.size)
            .finish_non_exhaustive()
    }
}

/// The queue's receiving end, returned by the constructor; setup holds it
/// for the run.
pub type QueueReceiver = mpsc::UnboundedReceiver<Queued>;

/// The kind of venue a task reads, from the manifest. Only an exchange's
/// raw messages are held to the lower limit.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum VenueKind {
    Exchange,
    Chain,
}

/// How records came to be lost, for `RecordSender::lose`.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Lost {
    /// A failed run's batch in hand.
    Batch,
    /// A batch the sink rejected.
    Rejected,
    /// Records an accepted batch stored without.
    NotStored,
}

/// What a send does once the stop has closed the queue.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Closed {
    /// A drop like any other.
    Drop,
    /// Nothing at all.
    LetGo,
}

/// The count of the bytes on the queue. A batch's bytes come off once the
/// sink has accepted it, not when its records leave the queue; the count
/// is read with no lock.
#[derive(Clone, Debug, Default)]
pub struct QueueBytes(Arc<AtomicUsize>);

impl QueueBytes {
    /// The bytes on the queue now, read with no lock.
    pub fn queued(&self) -> usize {
        self.0.load(Ordering::Acquire)
    }

    /// Takes `bytes` off the count: the summed sizes of a batch the sink
    /// has accepted. Never below zero.
    pub fn take_off(&self, bytes: usize) {
        self.0.update(Ordering::AcqRel, Ordering::Acquire, |count| {
            count.saturating_sub(bytes)
        });
    }
}

/// What every clone of a sender shares.
struct Shared {
    /// The run's start: setup's one clock read.
    run: UnixMicros,
    /// The bound, in bytes as `Record::size` counts them.
    bound: usize,
    /// At most 90 percent of the bound: the limit for an exchange's raw
    /// messages.
    raw_limit: usize,
    bytes: QueueBytes,
    /// Every drop since start, read by the heartbeat with no lock.
    totals: Arc<DropTotals>,
    /// The drops' time.
    clock: fn() -> UnixMicros,
    /// Where the drop lines go, written once the lock is let go.
    log: Arc<dyn RecordsLog>,
    /// Held for the whole of a send, so `seq` order is queue order.
    state: Mutex<State>,
}

struct State {
    /// The last `seq` taken; 0 before the first send.
    seq: u64,
    drops: DropState,
    /// The channel's one sending side, every clone of the sender sharing
    /// it; `None` once the stop has closed it.
    queue: Option<mpsc::UnboundedSender<Queued>>,
}

/// The one way into the queue. Cheap to clone and `Send`; every clone
/// shares the count, the `seq`, the lock and the run time. Built for one
/// task, with that task's venue kind.
#[derive(Clone)]
pub struct RecordSender {
    shared: Arc<Shared>,
    /// Built for an exchange: its raw messages meet the lower limit.
    exchange: bool,
}

/// The queue, bounded at `bound` bytes, for the run started at `run`, its
/// drop lines written to `log`. The sender is not an exchange's;
/// `for_venue` makes one that is.
pub fn queue(
    bound: usize,
    run: UnixMicros,
    log: Arc<dyn RecordsLog>,
) -> (RecordSender, QueueReceiver) {
    queue_with_clock(bound, run, UnixMicros::now, log)
}

/// `queue`, with the clock the drops are timed by.
pub(crate) fn queue_with_clock(
    bound: usize,
    run: UnixMicros,
    clock: fn() -> UnixMicros,
    log: Arc<dyn RecordsLog>,
) -> (RecordSender, QueueReceiver) {
    let (queue, receiver) = mpsc::unbounded_channel();
    let shared = Shared {
        run,
        bound,
        raw_limit: bound.saturating_sub(bound.div_ceil(10)),
        bytes: QueueBytes(Arc::new(AtomicUsize::new(0))),
        totals: Arc::default(),
        clock,
        log,
        state: Mutex::new(State {
            seq: 0,
            drops: DropState::NONE,
            queue: Some(queue),
        }),
    };
    let sender = RecordSender {
        shared: Arc::new(shared),
        exchange: false,
    };
    (sender, receiver)
}

impl RecordSender {
    /// A sender sharing this one's queue, for a task reading a venue of
    /// `kind`; a task with no venue passes `None`.
    pub fn for_venue(&self, kind: Option<VenueKind>) -> RecordSender {
        RecordSender {
            shared: Arc::clone(&self.shared),
            exchange: kind == Some(VenueKind::Exchange),
        }
    }

    /// The run time every record is stamped with.
    pub fn run(&self) -> UnixMicros {
        self.shared.run
    }

    /// The queue's byte count.
    pub fn bytes(&self) -> QueueBytes {
        self.shared.bytes.clone()
    }

    /// The byte count and the drop totals, for the heartbeat.
    pub fn figures(&self) -> RecordFigures {
        RecordFigures {
            bytes: self.bytes(),
            totals: Arc::clone(&self.shared.totals),
        }
    }

    /// The open run of drops.
    pub fn drops(&self) -> Drops {
        self.lock().drops.open()
    }

    /// The time on the clock the drops are timed by, which `take_gap`
    /// measures the second against.
    pub fn now(&self) -> UnixMicros {
        (self.shared.clock)()
    }

    /// Closes the queue's sending side for every clone, at the stop: the
    /// writer takes what is queued, then sees the queue end. A record sent
    /// after this is a drop.
    pub fn close(&self) {
        self.lock().queue = None;
    }

    /// Stamps `record` and queues it, or drops it and notes the drop.
    /// Never waits: nothing under the lock can.
    pub fn send(&self, record: Record) {
        self.send_or(record, Closed::Drop);
    }

    /// `send`, except that once the stop has closed the queue the record is
    /// let go with no `seq`, no drop noted and no line: the task-state
    /// records of the writer's own stop, which nothing could store. A
    /// provisional rule, until the records design settles that case.
    pub fn send_while_open(&self, record: Record) {
        self.send_or(record, Closed::LetGo);
    }

    fn send_or(&self, record: Record, closed: Closed) {
        let size = record.size();
        let exchange_raw = self.exchange && matches!(record, Record::Raw { .. });
        let shared = &*self.shared;
        let limit = if exchange_raw {
            shared.raw_limit
        } else {
            shared.bound
        };

        let opened = {
            let mut state = self.lock();
            if closed == Closed::LetGo && state.queue.is_none() {
                return;
            }
            state.seq = state.seq.saturating_add(1);
            let seq = state.seq;
            let count = &shared.bytes.0;
            // Only a send adds, and every send holds the lock, so the count
            // can only have fallen since this read.
            let fits = count
                .load(Ordering::Acquire)
                .checked_add(size)
                .is_some_and(|after| after <= limit);
            if fits {
                // Added before the push, so the writer can never take off
                // bytes that were not yet counted.
                count.fetch_add(size, Ordering::AcqRel);
                let stamped = Stamped {
                    run: shared.run,
                    seq,
                    record,
                };
                let queued = Queued { stamped, size };
                // The receiving end is gone, or the stop closed the sending
                // side: a drop like any other.
                let sent = state
                    .queue
                    .as_ref()
                    .is_some_and(|queue| queue.send(queued).is_ok());
                if sent {
                    return;
                }
                shared.bytes.take_off(size);
            }
            let at = (shared.clock)();
            self.note(&mut state, exchange_raw, size, seq, at)
                .then(|| state.drops.open().dropped_line())
        };
        if let Some(line) = opened {
            shared.log.write(&line);
        }
    }

    /// The supervisor's call for a batch the writer had in hand when it
    /// failed, `records` with their carried `sizes`: its bytes come off
    /// the count, and each record is noted as a drop by its own kind, size
    /// and `seq`. `kind_of` gives a raw message's venue kind from the
    /// manifest, since no field on the record says; only an exchange's
    /// counts as `dropped_raw`. A gap record in the batch is passed over:
    /// it added nothing to the count, and until it is stored its run stays
    /// open for the next take.
    pub fn batch_lost(
        &self,
        records: &[Stamped],
        sizes: &[usize],
        kind_of: impl Fn(&VenueId) -> Option<VenueKind>,
    ) {
        let entries = records.iter().zip(sizes.iter().copied());
        let (opened, _) = self.lose(entries, &kind_of, Lost::Batch);
        if let Some(line) = opened {
            self.shared.log.write(&line);
        }
    }

    /// The sink's call for records of a batch it stored without them, a
    /// kind with no table yet: each is noted as a drop by its own kind,
    /// size and `seq`, like a lost batch's, but its bytes stay on the count,
    /// since the writer takes the whole accepted batch's off.
    pub fn not_stored<'a>(
        &self,
        records: impl Iterator<Item = &'a Stamped>,
        kind_of: impl Fn(&VenueId) -> Option<VenueKind>,
    ) {
        let entries = records.map(|stamped| (stamped, stamped.record.size()));
        let (opened, _) = self.lose(entries, &kind_of, Lost::NotStored);
        if let Some(line) = opened {
            self.shared.log.write(&line);
        }
    }

    /// The writer's call for a batch the sink rejected, `records` with
    /// their carried `sizes`: the same accounting as `batch_lost`, done at
    /// once. The first rejection since the drop state was last cleared
    /// also writes `batch rejected`, after any `records dropped` the
    /// batch opened; a later one writes nothing of its own.
    pub fn batch_rejected(
        &self,
        records: &[Stamped],
        sizes: &[usize],
        kind_of: impl Fn(&VenueId) -> Option<VenueKind>,
        error: &str,
    ) {
        let entries = records.iter().zip(sizes.iter().copied());
        let (opened, first) = self.lose(entries, &kind_of, Lost::Rejected);
        if let Some(line) = opened {
            self.shared.log.write(&line);
        }
        if first {
            let seq = |stamped: Option<&Stamped>| stamped.map_or(0, |stamped| stamped.seq);
            self.shared.log.write(&Line::BatchRejected {
                records: u64::try_from(records.len()).unwrap_or(u64::MAX),
                first_seq: seq(records.first()),
                last_seq: seq(records.last()),
                error: error.to_owned(),
            });
        }
    }

    /// Takes lost records' bytes off the count, unless they were not
    /// stored from an accepted batch, and notes each as a drop, a gap
    /// record passed over. Returns the `records dropped` line when they
    /// opened a run and, for a rejected batch, whether it is the first
    /// since the last clear.
    fn lose<'a>(
        &self,
        entries: impl Iterator<Item = (&'a Stamped, usize)>,
        kind_of: &dyn Fn(&VenueId) -> Option<VenueKind>,
        lost: Lost,
    ) -> (Option<Line>, bool) {
        let shared = &*self.shared;
        let batch: Vec<(&Stamped, usize)> = entries
            .filter(|(stamped, _)| !matches!(stamped.record, Record::Gap { .. }))
            .collect();
        if lost != Lost::NotStored {
            let bytes = batch
                .iter()
                .fold(0usize, |sum, (_, size)| sum.saturating_add(*size));
            shared.bytes.take_off(bytes);
        }
        let mut state = self.lock();
        let at = (shared.clock)();
        let mut opened = false;
        for (stamped, size) in batch {
            let exchange_raw = match &stamped.record {
                Record::Raw { venue, .. } => kind_of(venue) == Some(VenueKind::Exchange),
                _ => false,
            };
            opened |= self.note(&mut state, exchange_raw, size, stamped.seq, at);
        }
        let first = lost == Lost::Rejected && state.drops.first_rejection();
        (opened.then(|| state.drops.open().dropped_line()), first)
    }

    /// The stamped gap record closing the open run of drops, once the run
    /// has ended by `now`: a second with no new drop. It takes the next
    /// `seq`, carries the run's `run`, adds nothing to the byte count, and
    /// clears nothing; taken again before a clear, it covers every drop
    /// since the run opened.
    pub fn take_gap(&self, now: UnixMicros) -> Option<Stamped> {
        self.take(Some(now))
    }

    /// `take_gap` without waiting out the second: the writer's last act at
    /// the stop.
    pub fn take_gap_at_stop(&self) -> Option<Stamped> {
        self.take(None)
    }

    fn take(&self, now: Option<UnixMicros>) -> Option<Stamped> {
        let mut state = self.lock();
        let gap = state.drops.take(now)?;
        state.seq = state.seq.saturating_add(1);
        Some(Stamped {
            run: self.shared.run,
            seq: state.seq,
            record: gap.record(),
        })
    }

    /// Called once the sink has accepted the gap record last taken: clears
    /// what it carried and writes `records gap closed`. A drop noted since
    /// the take opens the next run, with its own `records dropped`.
    pub fn gap_stored(&self) {
        let Some(cleared) = self.lock().drops.clear() else {
            return;
        };
        let log = &self.shared.log;
        log.write(&cleared.closed.gap_closed_line());
        if let Some(open) = cleared.open {
            log.write(&open.dropped_line());
        }
    }

    /// Notes one drop under the lock, in the run and the totals; true when
    /// it opens a run.
    fn note(
        &self,
        state: &mut State,
        exchange_raw: bool,
        size: usize,
        seq: u64,
        at: UnixMicros,
    ) -> bool {
        self.shared.totals.add(exchange_raw);
        state.drops.note(exchange_raw, size, seq, at)
    }

    /// The state, through a poisoned lock too: nothing under it panics.
    fn lock(&self) -> std::sync::MutexGuard<'_, State> {
        self.shared
            .state
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
    }
}
