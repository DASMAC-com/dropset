//! The drops: the run of drops now open, the gap record that closes it,
//! and the totals the heartbeat reads (`docs/node/records.md`, "The records").
//!
//! A run is every drop noted since the last gap was stored. It has ended
//! once a second passes with no new drop; the writer then takes its gap
//! record, and clears the run once the sink has accepted that record. A
//! gap never accepted clears nothing, so a long outage is one gap.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, UNIX_EPOCH};

use super::queue::QueueBytes;
use super::Record;
use crate::logger::{Line, Logger};
use crate::model::UnixMicros;

/// How long a run of drops goes with no new drop before it has ended: one
/// second, in microseconds.
pub const RUN_ENDS_AFTER_MICROS: u64 = 1_000_000;

/// The drops noted, in the fields of a `Gap` record. Empty while both
/// counts are zero; `seq` starts at 1, so no drop has seq 0.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Drops {
    /// Exchange raw messages dropped.
    pub dropped_raw: u64,
    /// Every other record dropped, a chain's raw events among them.
    pub dropped_kept: u64,
    pub dropped_bytes: u64,
    /// The lowest `seq` dropped: a lost batch's records can be older than
    /// a drop already noted.
    pub first_seq: u64,
    /// The highest `seq` dropped.
    pub last_seq: u64,
    /// The earliest drop's time.
    pub from: UnixMicros,
    /// The time of the drop noted last, so a wall clock stepped back is
    /// followed, never waited out.
    pub to: UnixMicros,
}

impl Drops {
    pub const NONE: Drops = Drops {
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

    /// Notes one dropped record: counted by kind, its bytes added, and its
    /// `seq` and `at` widening the run's.
    fn note(&mut self, exchange_raw: bool, size: usize, seq: u64, at: UnixMicros) {
        if self.is_empty() {
            (self.first_seq, self.last_seq) = (seq, seq);
            (self.from, self.to) = (at, at);
        } else {
            self.first_seq = self.first_seq.min(seq);
            self.last_seq = self.last_seq.max(seq);
            self.from = self.from.min(at);
            self.to = at;
        }
        if exchange_raw {
            self.dropped_raw = self.dropped_raw.saturating_add(1);
        } else {
            self.dropped_kept = self.dropped_kept.saturating_add(1);
        }
        let size = u64::try_from(size).unwrap_or(u64::MAX);
        self.dropped_bytes = self.dropped_bytes.saturating_add(size);
    }

    /// The `Gap` record carrying these figures.
    pub fn record(&self) -> Record {
        Record::Gap {
            dropped_raw: self.dropped_raw,
            dropped_kept: self.dropped_kept,
            dropped_bytes: self.dropped_bytes,
            first_seq: self.first_seq,
            last_seq: self.last_seq,
            from: self.from,
            to: self.to,
        }
    }

    /// The `records dropped` line, written once as a run opens.
    pub fn dropped_line(&self) -> Line {
        Line::RecordsDropped {
            dropped_raw: self.dropped_raw,
            dropped_kept: self.dropped_kept,
            first_seq: self.first_seq,
        }
    }

    /// The `records gap closed` line, written as a stored gap is cleared.
    pub fn gap_closed_line(&self) -> Line {
        let wall = |at: UnixMicros| UNIX_EPOCH + Duration::from_micros(at.0);
        Line::RecordsGapClosed {
            dropped_raw: self.dropped_raw,
            dropped_kept: self.dropped_kept,
            dropped_bytes: self.dropped_bytes,
            first_seq: self.first_seq,
            last_seq: self.last_seq,
            from: wall(self.from),
            to: wall(self.to),
        }
    }
}

/// The open run, and what a clear has to know. Held under the sender's
/// lock.
#[derive(Debug)]
pub(super) struct DropState {
    /// Every drop noted since the last clear: what the next gap covers.
    open: Drops,
    /// The drops noted since the last take, which a clear leaves open.
    since_take: Drops,
    /// What the last take carried, until a clear closes it.
    taken: Option<Drops>,
    /// A `batch rejected` line has been written since the last clear.
    rejected_logged: bool,
}

/// What a clear closed, and the run it left open, if any drop came after
/// the take.
pub(super) struct Cleared {
    pub closed: Drops,
    pub open: Option<Drops>,
}

impl DropState {
    pub const NONE: DropState = DropState {
        open: Drops::NONE,
        since_take: Drops::NONE,
        taken: None,
        rejected_logged: false,
    };

    /// True for the first rejected batch since the last clear, which
    /// alone writes `batch rejected`; false for every later one.
    pub fn first_rejection(&mut self) -> bool {
        !std::mem::replace(&mut self.rejected_logged, true)
    }

    /// The open run.
    pub fn open(&self) -> Drops {
        self.open
    }

    /// Notes one drop; true when it opens a run.
    pub fn note(&mut self, exchange_raw: bool, size: usize, seq: u64, at: UnixMicros) -> bool {
        let opens = self.open.is_empty();
        self.open.note(exchange_raw, size, seq, at);
        self.since_take.note(exchange_raw, size, seq, at);
        opens
    }

    /// The open run's figures for a gap, once it has ended by `now`, or
    /// at once with no `now`. Remembers what it carried; clears nothing.
    pub fn take(&mut self, now: Option<UnixMicros>) -> Option<Drops> {
        if self.open.is_empty() {
            return None;
        }
        if now.is_some_and(|now| now.since(self.open.to) < RUN_ENDS_AFTER_MICROS) {
            return None;
        }
        self.taken = Some(self.open);
        self.since_take = Drops::NONE;
        Some(self.open)
    }

    /// Closes the gap last taken, once the sink has accepted it: the run
    /// keeps only what was noted after the take. Nothing to close without
    /// a take. The one place a stored gap changes the drops.
    pub fn clear(&mut self) -> Option<Cleared> {
        let closed = self.taken.take()?;
        self.open = self.since_take;
        self.rejected_logged = false;
        let open = (!self.open.is_empty()).then_some(self.open);
        Some(Cleared { closed, open })
    }
}

/// The totals of every drop since start, never reset.
#[derive(Debug, Default)]
pub(super) struct DropTotals {
    dropped: AtomicU64,
    dropped_kept: AtomicU64,
}

impl DropTotals {
    /// Counts one drop: the whole total first, released by the kept one,
    /// so a reader that sees a kept drop sees it in the whole total too.
    pub fn add(&self, exchange_raw: bool) {
        self.dropped.fetch_add(1, Ordering::Relaxed);
        if !exchange_raw {
            self.dropped_kept.fetch_add(1, Ordering::Release);
        }
    }
}

/// What the heartbeat reads off the queue: its byte count and the drop
/// totals, all without the sender's lock.
#[derive(Clone, Debug, Default)]
pub struct RecordFigures {
    pub(super) bytes: QueueBytes,
    pub(super) totals: Arc<DropTotals>,
}

/// One reading of the figures.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct RecordTotals {
    /// The bytes on the queue now: everything not yet stored.
    pub queue_bytes: u64,
    /// Records dropped since start, of every kind and from both sources.
    pub dropped_total: u64,
    /// Of those, the kept-for-good kinds: every record but an exchange's
    /// raw message.
    pub dropped_kept_total: u64,
}

impl RecordFigures {
    /// The kept total is read first, so it is never above the whole one.
    pub fn read(&self) -> RecordTotals {
        let dropped_kept_total = self.totals.dropped_kept.load(Ordering::Acquire);
        RecordTotals {
            queue_bytes: u64::try_from(self.bytes.queued()).unwrap_or(u64::MAX),
            dropped_total: self.totals.dropped.load(Ordering::Relaxed),
            dropped_kept_total,
        }
    }
}

/// Where the sender writes its `records dropped` and `records gap closed`
/// lines, never under its lock.
pub trait RecordsLog: Send + Sync {
    fn write(&self, line: &Line);
}

impl RecordsLog for Logger {
    fn write(&self, line: &Line) {
        self.log(line);
    }
}

#[cfg(test)]
pub(crate) mod fake {
    use std::sync::Mutex;

    use super::*;

    /// The lines written, kept for a test to read.
    #[derive(Clone, Default)]
    pub struct Kept(Arc<Mutex<Vec<Line>>>);

    impl Kept {
        /// The `msg` of each line, in order.
        pub fn msgs(&self) -> Vec<&'static str> {
            let lines = self.0.lock().unwrap();
            lines.iter().map(|line| line.msg().as_str()).collect()
        }

        pub fn lines(&self) -> Vec<Line> {
            self.0.lock().unwrap().clone()
        }
    }

    impl RecordsLog for Kept {
        fn write(&self, line: &Line) {
            self.0.lock().unwrap().push(line.clone());
        }
    }
}
