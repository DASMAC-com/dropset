//! The heartbeat: one line at a fixed interval, written by the
//! supervisor's own loop as one more arm of it, never by a task.
//!
//! The counting rule every field follows: each part of the node keeps
//! only a running total that is never reset, and the heartbeat remembers
//! what it last printed and prints the difference. A count with no ending
//! covers the time since the previous beat; one ending `_total` covers the
//! time since start. Gathering the numbers reads counters and nothing
//! else, so a beat never waits.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;

use tokio::time::Instant;

use super::run_loop::Counts;
use crate::load::beat::Load;
use crate::logger::{Beat, Line};
use crate::records::RecordTotals;
use crate::solana::client::ChainWatch;
use crate::writer::{WriterFigures, WriterTotals};

/// The running manifest's revision and the reload refusals standing, as
/// the reload writes them and each beat reads them, without a lock.
#[derive(Debug)]
pub struct ManifestMarks {
    /// What `refused` counts from.
    base: Instant,
    rev: AtomicU64,
    /// Milliseconds from `base` to the first refusal standing, plus one;
    /// 0 while none stands.
    refused: AtomicU64,
}

impl ManifestMarks {
    /// Marks for a node running revision `rev`, with no refusal.
    pub fn new(rev: u64) -> Self {
        Self {
            base: Instant::now(),
            rev: AtomicU64::new(rev),
            refused: AtomicU64::new(0),
        }
    }

    /// A reload loaded revision `rev`, ending any refusal standing.
    pub fn loaded(&self, rev: u64) {
        self.rev.store(rev, Ordering::Relaxed);
        self.refused.store(0, Ordering::Relaxed);
    }

    /// A reload was refused now; the first of a run of them is kept.
    pub fn refused(&self) {
        let millis = u64::try_from(self.base.elapsed().as_millis()).unwrap_or(u64::MAX - 1);
        let _ = self.refused.compare_exchange(
            0,
            millis.saturating_add(1),
            Ordering::Relaxed,
            Ordering::Relaxed,
        );
    }

    /// The revision, and the whole seconds at `now` since the first
    /// refusal standing.
    fn read(&self, now: Instant) -> (u64, Option<u64>) {
        let rev = self.rev.load(Ordering::Relaxed);
        let refused = match self.refused.load(Ordering::Relaxed) {
            0 => None,
            plus_one => {
                let since = self.base + Duration::from_millis(plus_one - 1);
                Some(now.saturating_duration_since(since).as_secs())
            }
        };
        (rev, refused)
    }
}

/// What the heartbeat remembers between beats.
#[derive(Debug)]
pub struct Heartbeat {
    every: Duration,
    started_at: Instant,
    /// When the previous beat was written, or `started` before beat 0.
    last_at: Instant,
    next_n: u64,
    /// The restart total the previous beat printed.
    restarts_printed: u64,
    /// The drop total the previous beat printed.
    dropped_printed: u64,
    /// The kept-for-good drop total the previous beat printed.
    dropped_kept_printed: u64,
    /// The writer's totals the previous beat printed from.
    writer_printed: WriterTotals,
    /// The venues' load and the two falling-behind conditions.
    load: Load,
    /// Each chain's stream, in name order.
    chains: Vec<ChainWatch>,
    /// The running manifest, as the reload marks it.
    manifest: Arc<ManifestMarks>,
}

impl Heartbeat {
    /// A heartbeat every `every`, its uptime counted from `started_at`,
    /// the moment of the `started` line.
    pub fn new(every: Duration, started_at: Instant) -> Self {
        Self {
            every,
            started_at,
            last_at: started_at,
            next_n: 0,
            restarts_printed: 0,
            dropped_printed: 0,
            dropped_kept_printed: 0,
            writer_printed: WriterTotals::default(),
            load: Load::default(),
            chains: Vec::new(),
            manifest: Arc::new(ManifestMarks::new(0)),
        }
    }

    /// Gives `load_lines` the venues and the queue of `load` to report on;
    /// without it they report nothing.
    pub fn with_load(mut self, load: Load) -> Self {
        self.load = load;
        self
    }

    /// Gives `load_lines` each chain's stream to report on, after the
    /// venues and the queue.
    pub fn with_chains(mut self, chains: Vec<ChainWatch>) -> Self {
        self.chains = chains;
        self
    }

    /// Reads the manifest's two fields from `marks`; without it the
    /// revision is 0 and no refusal stands.
    pub fn with_manifest(mut self, marks: Arc<ManifestMarks>) -> Self {
        self.manifest = marks;
        self
    }

    pub fn every(&self) -> Duration {
        self.every
    }

    /// The lines that follow `beat`'s own, `writer` holding each venue's
    /// byte total.
    pub fn load_lines(&mut self, beat: &Beat, writer: &WriterFigures) -> Vec<Line> {
        let mut lines = self.load.beat(beat.n, beat.queue_bytes, writer);
        lines.extend(self.chains.iter_mut().filter_map(|c| c.beat(beat.n)));
        lines
    }

    /// The next beat, written at `now` with the loop's `counts`, the whole
    /// seconds storage has been down (`None` while it is up), the queue's
    /// `records` figures and the `writer`'s totals. The number rises by
    /// exactly one per beat, however late it is.
    pub fn beat(
        &mut self,
        now: Instant,
        counts: Counts,
        storage_down_secs: Option<u64>,
        records: RecordTotals,
        writer: WriterTotals,
    ) -> Beat {
        let printed = &self.writer_printed;
        let millis = now.saturating_duration_since(self.last_at).as_millis();
        let (manifest_rev, manifest_refused_secs) = self.manifest.read(now);
        let beat = Beat {
            n: self.next_n,
            uptime_secs: now.saturating_duration_since(self.started_at).as_secs(),
            interval_ms: u64::try_from(millis).unwrap_or(u64::MAX),
            running: counts.running,
            backoff: counts.backoff,
            parked: counts.parked,
            restarts: counts.restarts.saturating_sub(self.restarts_printed),
            restarts_total: counts.restarts,
            storage_down_secs,
            queue_bytes: records.queue_bytes,
            records_dropped: records.dropped_total.saturating_sub(self.dropped_printed),
            records_dropped_total: records.dropped_total,
            records_dropped_kept: records
                .dropped_kept_total
                .saturating_sub(self.dropped_kept_printed),
            records_dropped_kept_total: records.dropped_kept_total,
            batches: writer.batches_total.saturating_sub(printed.batches_total),
            records_written: writer.records_total.saturating_sub(printed.records_total),
            write_ms_p99: writer.writes.since(&printed.writes).p99_millis(),
            manifest_rev,
            manifest_refused_secs,
        };
        self.next_n += 1;
        self.last_at = now;
        self.restarts_printed = counts.restarts;
        self.dropped_printed = records.dropped_total;
        self.dropped_kept_printed = records.dropped_kept_total;
        self.writer_printed = writer;
        beat
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::records::fixtures;

    /// No write yet.
    fn none() -> WriterTotals {
        WriterTotals::default()
    }

    #[test]
    fn writer_counts_are_the_difference_and_the_p99_is_left_out_with_no_write() {
        let started = Instant::now();
        let mut heart = Heartbeat::new(Duration::from_secs(1), started);
        let figures = WriterFigures::default();
        let batch = [
            fixtures::stamped(fixtures::node()),
            fixtures::stamped(fixtures::raw()),
        ];
        let mut beat = |i: u64| {
            let at = started + Duration::from_secs(i);
            heart.beat(
                at,
                Counts::default(),
                None,
                RecordTotals::default(),
                figures.read(),
            )
        };
        let zero = beat(0);
        figures.write_timed(Duration::from_millis(40));
        figures.write_timed(Duration::from_millis(3));
        figures.accepted(&batch, &[10, 10]);
        let one = beat(1);
        let two = beat(2);
        let seen: Vec<(u64, u64, Option<u64>)> = [zero, one, two]
            .iter()
            .map(|b| (b.batches, b.records_written, b.write_ms_p99))
            .collect();
        // The p99 is the top of the bucket 40 ms lands in, 2^15.5
        // microseconds, rounded up to whole milliseconds.
        assert_eq!(seen, [(0, 0, None), (1, 2, Some(47)), (0, 0, None)]);
    }

    #[test]
    fn beat_zero_counts_from_started() {
        let started = Instant::now();
        let mut heart = Heartbeat::new(Duration::from_secs(60), started);
        let at = started + Duration::from_millis(2);
        let beat = heart.beat(
            at,
            Counts::default(),
            Some(0),
            RecordTotals::default(),
            none(),
        );
        assert_eq!(
            beat,
            Beat {
                interval_ms: 2,
                storage_down_secs: Some(0),
                ..Beat::default()
            }
        );
    }

    #[test]
    fn restarts_are_the_difference_from_the_last_printed_total() {
        let started = Instant::now();
        let mut heart = Heartbeat::new(Duration::from_secs(1), started);
        let counts = |restarts| Counts {
            running: 2,
            backoff: 1,
            parked: 0,
            restarts,
        };
        let totals = [0, 3, 3, 7];
        let beats: Vec<Beat> = totals
            .iter()
            .enumerate()
            .map(|(i, &total)| {
                let at = started + Duration::from_millis(1_500 * i as u64);
                heart.beat(at, counts(total), None, RecordTotals::default(), none())
            })
            .collect();
        let restarts: Vec<(u64, u64)> = beats
            .iter()
            .map(|b| (b.restarts, b.restarts_total))
            .collect();
        assert_eq!(restarts, [(0, 0), (3, 3), (0, 3), (4, 7)]);
        let numbers: Vec<u64> = beats.iter().map(|b| b.n).collect();
        assert_eq!(numbers, [0, 1, 2, 3]);
        // 4.5 s since start rounds down; each gap is its own.
        assert_eq!((beats[3].uptime_secs, beats[3].interval_ms), (4, 1_500));
        assert_eq!((beats[3].running, beats[3].backoff), (2, 1));
    }

    #[test]
    fn drop_counts_are_the_difference_between_two_beats() {
        let started = Instant::now();
        let mut heart = Heartbeat::new(Duration::from_secs(1), started);
        // (dropped, kept) totals, never falling, as the sender keeps them.
        let totals = [(0, 0), (5, 2), (5, 2), (9, 3)];
        let beats: Vec<Beat> = totals
            .iter()
            .enumerate()
            .map(|(i, &(dropped_total, dropped_kept_total))| {
                let records = RecordTotals {
                    queue_bytes: 100 * i as u64,
                    dropped_total,
                    dropped_kept_total,
                };
                let at = started + Duration::from_secs(i as u64);
                heart.beat(at, Counts::default(), None, records, none())
            })
            .collect();
        let seen: Vec<(u64, u64, u64, u64)> = beats
            .iter()
            .map(|b| {
                (
                    b.records_dropped,
                    b.records_dropped_total,
                    b.records_dropped_kept,
                    b.records_dropped_kept_total,
                )
            })
            .collect();
        assert_eq!(
            seen,
            [(0, 0, 0, 0), (5, 5, 2, 2), (0, 5, 0, 2), (4, 9, 1, 3)]
        );
        // The byte count is a reading now, never a difference.
        assert_eq!(beats[3].queue_bytes, 300);
    }
}
