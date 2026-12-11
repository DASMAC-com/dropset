//! The record queue and its sender: every record kind goes down one
//! unbounded channel, and one count of the bytes in it is the bound
//! (`docs/node.md`, "The records").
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
    queue: mpsc::UnboundedSender<Queued>,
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
fn queue_with_clock(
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
        queue,
        clock,
        log,
        state: Mutex::new(State {
            seq: 0,
            drops: DropState::NONE,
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

        let opened = {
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
            let at = (shared.clock)();
            self.note(&mut state, exchange_raw, size, seq, at)
                .then(|| state.drops.open().dropped_line())
        };
        if let Some(line) = opened {
            shared.log.write(&line);
        }
    }

    /// The supervisor's call for a batch the writer had in hand when it
    /// failed: its bytes come off the count, and each record is noted as
    /// a drop by its own kind, size and `seq`. `kind_of` gives a raw
    /// message's venue kind from the manifest, since no field on the
    /// record says; only an exchange's counts as `dropped_raw`. A gap
    /// record in the batch is passed over: it added nothing to the count,
    /// and while it is unstored its run stays open for the next take.
    pub fn batch_lost(&self, batch: &[Queued], kind_of: impl Fn(&VenueId) -> Option<VenueKind>) {
        let shared = &*self.shared;
        let batch: Vec<&Queued> = batch
            .iter()
            .filter(|queued| !matches!(queued.stamped.record, Record::Gap { .. }))
            .collect();
        let bytes = batch
            .iter()
            .fold(0usize, |sum, queued| sum.saturating_add(queued.size));
        shared.bytes.take_off(bytes);
        let opened = {
            let mut state = self.lock();
            let at = (shared.clock)();
            let mut opened = false;
            for queued in batch {
                let exchange_raw = match &queued.stamped.record {
                    Record::Raw { venue, .. } => kind_of(venue) == Some(VenueKind::Exchange),
                    _ => false,
                };
                let seq = queued.stamped.seq;
                opened |= self.note(&mut state, exchange_raw, queued.size, seq, at);
            }
            opened.then(|| state.drops.open().dropped_line())
        };
        if let Some(line) = opened {
            shared.log.write(&line);
        }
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
