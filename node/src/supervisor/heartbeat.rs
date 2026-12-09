//! The heartbeat: one line at a fixed interval, written by the
//! supervisor's own loop as one more arm of it, never by a task.
//!
//! The counting rule every field follows: each part of the node keeps
//! only a running total that is never reset, and the heartbeat remembers
//! what it last printed and prints the difference. A count with no ending
//! covers the time since the previous beat; one ending `_total` covers the
//! time since start. Gathering the numbers reads counters and nothing
//! else, so a beat never waits.

use std::time::Duration;

use tokio::time::Instant;

use super::run_loop::Counts;
use crate::logger::Beat;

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
        }
    }

    pub fn every(&self) -> Duration {
        self.every
    }

    /// The next beat, written at `now` with the loop's `counts` and the
    /// whole seconds storage has been down, `None` while it is up. The
    /// number rises by exactly one per beat, however late it is.
    pub fn beat(&mut self, now: Instant, counts: Counts, storage_down_secs: Option<u64>) -> Beat {
        let millis = now.saturating_duration_since(self.last_at).as_millis();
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
        };
        self.next_n += 1;
        self.last_at = now;
        self.restarts_printed = counts.restarts;
        beat
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn beat_zero_counts_from_started() {
        let started = Instant::now();
        let mut heart = Heartbeat::new(Duration::from_secs(60), started);
        let at = started + Duration::from_millis(2);
        let beat = heart.beat(at, Counts::default(), Some(0));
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
                heart.beat(at, counts(total), None)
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
}
