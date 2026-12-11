//! The record queue and its sender: every record kind goes down one
//! unbounded channel, and one count of the bytes in it is the bound
//! (`docs/node.md`, "The records").
//!
//! A send never waits. A record the count has no room for is dropped and
//! noted, and its sender is told nothing.

#[cfg(test)]
mod tests;

use std::fmt;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, PoisonError};

use tokio::sync::mpsc;

use super::{Record, Stamped};
use crate::model::UnixMicros;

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

/// The drops noted, in the fields of a `Gap` record. Empty while both
/// counts are zero; `seq` starts at 1, so no drop has seq 0.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Drops {
    /// Exchange raw messages dropped.
    pub dropped_raw: u64,
    /// Every other record dropped, a chain's raw events among them.
    pub dropped_kept: u64,
    pub dropped_bytes: u64,
    pub first_seq: u64,
    pub last_seq: u64,
    pub from: UnixMicros,
    pub to: UnixMicros,
}

impl Drops {
    const NONE: Drops = Drops {
        dropped_raw: 0,
        dropped_kept: 0,
        dropped_bytes: 0,
        first_seq: 0,
        last_seq: 0,
        from: UnixMicros(0),
        to: UnixMicros(0),
    };

    /// No drop noted yet.
    pub fn is_empty(&self) -> bool {
        self.dropped_raw == 0 && self.dropped_kept == 0
    }

    /// Notes one dropped record: counted by kind, its bytes added, and
    /// `seq` and `at` the last, and the first if there was none.
    fn note(&mut self, exchange_raw: bool, size: usize, seq: u64, at: UnixMicros) {
        if self.is_empty() {
            self.first_seq = seq;
            self.from = at;
        }
        if exchange_raw {
            self.dropped_raw = self.dropped_raw.saturating_add(1);
        } else {
            self.dropped_kept = self.dropped_kept.saturating_add(1);
        }
        let size = u64::try_from(size).unwrap_or(u64::MAX);
        self.dropped_bytes = self.dropped_bytes.saturating_add(size);
        self.last_seq = seq;
        self.to = at;
    }
}

/// The count of the bytes on the queue. A batch's bytes come off once the
/// sink has accepted it, not when its records leave the queue; the count
/// is read with no lock.
#[derive(Clone, Debug)]
pub struct QueueBytes(Arc<AtomicUsize>);

impl QueueBytes {
    /// The bytes on the queue now, read with no lock.
    pub fn queued(&self) -> usize {
        self.0.load(Ordering::Acquire)
    }

    /// Takes `bytes` off the count: the summed sizes of a batch the sink
    /// has accepted. Never below zero.
    pub fn take_off(&self, bytes: usize) {
        // The closure always returns `Some`, so this never fails.
        let _ = self
            .0
            .fetch_update(Ordering::AcqRel, Ordering::Acquire, |count| {
                Some(count.saturating_sub(bytes))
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
    queue: mpsc::UnboundedSender<Queued>,
    /// The drops' time.
    clock: fn() -> UnixMicros,
    /// Held for the whole of a send, so `seq` order is queue order.
    state: Mutex<State>,
}

struct State {
    /// The last `seq` taken; 0 before the first send.
    seq: u64,
    drops: Drops,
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

/// The queue, bounded at `bound` bytes, for the run started at `run`. The
/// sender is not an exchange's; `for_venue` makes one that is.
pub fn queue(bound: usize, run: UnixMicros) -> (RecordSender, QueueReceiver) {
    queue_with_clock(bound, run, UnixMicros::now)
}

/// `queue`, with the clock the drops are timed by.
fn queue_with_clock(
    bound: usize,
    run: UnixMicros,
    clock: fn() -> UnixMicros,
) -> (RecordSender, QueueReceiver) {
    let (queue, receiver) = mpsc::unbounded_channel();
    let shared = Shared {
        run,
        bound,
        raw_limit: bound.saturating_sub(bound.div_ceil(10)),
        bytes: QueueBytes(Arc::new(AtomicUsize::new(0))),
        queue,
        clock,
        state: Mutex::new(State {
            seq: 0,
            drops: Drops::NONE,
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

    /// The drops noted so far.
    pub fn drops(&self) -> Drops {
        self.lock().drops
    }

    /// Stamps `record` and queues it, or drops it and notes the drop.
    /// Never waits: nothing under the lock can.
    pub fn send(&self, record: Record) {
        let size = record.size();
        let exchange_raw = self.exchange && matches!(record, Record::Raw { .. });
        let shared = &*self.shared;
        let limit = if exchange_raw {
            shared.raw_limit
        } else {
            shared.bound
        };

        let mut state = self.lock();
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
            match shared.queue.send(Queued { stamped, size }) {
                Ok(()) => return,
                // The receiving end is gone: a drop like any other.
                Err(_) => shared.bytes.take_off(size),
            }
        }
        state.drops.note(exchange_raw, size, seq, (shared.clock)());
    }

    /// The state, through a poisoned lock too: nothing under it panics.
    fn lock(&self) -> std::sync::MutexGuard<'_, State> {
        self.shared
            .state
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
    }
}
