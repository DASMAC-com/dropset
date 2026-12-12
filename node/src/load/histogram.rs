//! A histogram of durations in microseconds, recorded with no lock and
//! taken by one reader that zeroes it as it reads.
//!
//! The buckets run from 1 microsecond to 60 seconds, four to each doubling.
//! A value under the first edge lands in the first bucket and one over 60
//! seconds in the last, so nothing recorded is lost.

use std::sync::atomic::{AtomicU64, Ordering};

/// The number of buckets: edges at 2^(i/4) microseconds for `i` up to 103,
/// the last at 2^25.75, about 56 seconds, then one closing at 60 seconds.
const BUCKETS: usize = 105;

/// The top of the last bucket, 60 seconds; every longer value lands there.
const LAST_EDGE_MICROS: u64 = 60_000_000;

/// 2^(k/4) for `k` from 0 to 3, in billionths, rounded down.
const QUARTER_OCTAVES: [u64; 4] = [1_000_000_000, 1_189_207_115, 1_414_213_562, 1_681_792_830];

/// The scale of `QUARTER_OCTAVES`.
const BILLION: u64 = 1_000_000_000;

/// Microseconds in a millisecond.
const MICROS_PER_MS: u64 = 1_000;

/// The top of each bucket in microseconds, rounded up to a whole
/// microsecond. A value belongs to the first bucket whose top is at or
/// above it. Below 8 microseconds rounding makes neighboring edges equal;
/// the later of two equal buckets then stays empty.
const EDGES: [u64; BUCKETS] = edges();

const fn edges() -> [u64; BUCKETS] {
    let mut edges = [0; BUCKETS];
    let mut i = 0;
    while i < BUCKETS - 1 {
        let scaled = (1 << (i / 4)) * QUARTER_OCTAVES[i % 4];
        edges[i] = scaled.div_ceil(BILLION);
        i += 1;
    }
    edges[BUCKETS - 1] = LAST_EDGE_MICROS;
    edges
}

/// The bucket a value of `micros` lands in.
fn bucket(micros: u64) -> usize {
    EDGES
        .partition_point(|&edge| edge < micros)
        .min(BUCKETS - 1)
}

/// Durations counted per bucket, each count one atomic number.
#[derive(Debug)]
pub struct Histogram {
    buckets: [AtomicU64; BUCKETS],
}

impl Default for Histogram {
    fn default() -> Self {
        Histogram {
            buckets: [const { AtomicU64::new(0) }; BUCKETS],
        }
    }
}

impl Histogram {
    /// Counts one value of `micros`; takes no lock.
    pub fn record(&self, micros: u64) {
        if let Some(count) = self.buckets.get(bucket(micros)) {
            count.fetch_add(1, Ordering::Relaxed);
        }
    }

    /// Reads each bucket and sets it to zero, one after another. A value
    /// recorded meanwhile lands in this take or the next, never both and
    /// never neither, since each bucket's read and reset is one swap.
    pub fn take(&self) -> Taken {
        Taken {
            counts: std::array::from_fn(|i| {
                self.buckets
                    .get(i)
                    .map_or(0, |count| count.swap(0, Ordering::Relaxed))
            }),
        }
    }

    /// Reads each bucket and leaves it as it is: a running total, for a
    /// reader that keeps its last reading and takes the difference
    /// (`Taken::since`).
    pub fn read(&self) -> Taken {
        Taken {
            counts: std::array::from_fn(|i| {
                self.buckets
                    .get(i)
                    .map_or(0, |count| count.load(Ordering::Relaxed))
            }),
        }
    }
}

/// What one take read: a count per bucket, no longer shared.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Taken {
    counts: [u64; BUCKETS],
}

impl Default for Taken {
    fn default() -> Self {
        Taken {
            counts: [0; BUCKETS],
        }
    }
}

impl Taken {
    /// The values counted since `earlier`, a reading of the same running
    /// histogram: the difference bucket by bucket, never below zero.
    pub fn since(&self, earlier: &Taken) -> Taken {
        Taken {
            counts: std::array::from_fn(|i| {
                let now = self.counts.get(i).copied().unwrap_or(0);
                let then = earlier.counts.get(i).copied().unwrap_or(0);
                now.saturating_sub(then)
            }),
        }
    }

    /// How many values the take holds.
    pub fn count(&self) -> u64 {
        self.counts.iter().fold(0, |sum, &n| sum.saturating_add(n))
    }

    /// The 99th percentile in microseconds: the top of the first bucket at
    /// or under which 99 in 100 of the values fall, so at most about a
    /// fifth above the true value up to 60 seconds; a value over 60 seconds
    /// reads as 60 seconds. `None` when the take holds no value.
    pub fn p99_micros(&self) -> Option<u64> {
        let total = self.count();
        if total == 0 {
            return None;
        }
        let need = (u128::from(total) * 99).div_ceil(100);
        let mut seen: u128 = 0;
        self.counts.iter().zip(EDGES).find_map(|(&n, edge)| {
            seen += u128::from(n);
            (seen >= need).then_some(edge)
        })
    }

    /// The 99th percentile in whole milliseconds, rounded up, so a lag
    /// under 1 millisecond is 1. `None` when the take holds no value.
    pub fn p99_millis(&self) -> Option<u64> {
        self.p99_micros()
            .map(|micros| micros.div_ceil(MICROS_PER_MS))
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::AtomicBool;
    use std::sync::Arc;
    use std::thread;

    use super::*;

    #[test]
    fn edges_rise_from_one_microsecond_to_sixty_seconds() {
        assert_eq!(EDGES.first(), Some(&1));
        assert_eq!(EDGES.last(), Some(&LAST_EDGE_MICROS));
        assert!(EDGES.windows(2).all(|pair| pair[0] <= pair[1]));
        // The edge before the last is under 60 seconds, so the last bucket
        // is a real one and not a duplicate.
        assert!(EDGES[BUCKETS - 2] < LAST_EDGE_MICROS);
        // Each doubling holds four buckets.
        assert_eq!(EDGES[40], 1 << 10);
        assert_eq!(EDGES[44], 1 << 11);
    }

    #[test]
    fn a_value_lands_in_the_bucket_it_tops() {
        assert_eq!(bucket(0), 0);
        assert_eq!(bucket(1), 0);
        assert_eq!(bucket(1024), 40);
        assert_eq!(bucket(1025), 41);
        assert_eq!(bucket(LAST_EDGE_MICROS), BUCKETS - 1);
        assert_eq!(bucket(LAST_EDGE_MICROS + 1), BUCKETS - 1);
        assert_eq!(bucket(u64::MAX), BUCKETS - 1);
    }

    #[test]
    fn under_and_over_land_in_the_first_and_last_buckets() {
        let histogram = Histogram::default();
        histogram.record(0);
        assert_eq!(histogram.take().p99_micros(), Some(1));
        histogram.record(3_600_000_000);
        assert_eq!(histogram.take().p99_micros(), Some(LAST_EDGE_MICROS));
    }

    #[test]
    fn an_empty_histogram_has_no_percentile() {
        let taken = Histogram::default().take();
        assert_eq!(taken.count(), 0);
        assert_eq!(taken.p99_micros(), None);
        assert_eq!(taken.p99_millis(), None);
    }

    #[test]
    fn the_percentile_is_at_most_a_fifth_above_the_true_value() {
        for value in [10, 99, 1_000, 12_345, 777_777, 59_000_000] {
            let histogram = Histogram::default();
            histogram.record(value);
            let p99 = histogram.take().p99_micros().unwrap();
            assert!(p99 >= value, "{p99} under {value}");
            assert!(
                p99 * 100 <= value * 119 + 100,
                "{p99} too far above {value}"
            );
        }
    }

    #[test]
    fn the_percentile_ignores_the_slowest_hundredth() {
        let histogram = Histogram::default();
        for _ in 0..99 {
            histogram.record(1_000);
        }
        histogram.record(50_000_000);
        assert_eq!(histogram.take().p99_micros(), Some(EDGES[bucket(1_000)]));

        // One more slow value puts the 99th past the fast ones.
        for _ in 0..98 {
            histogram.record(1_000);
        }
        histogram.record(50_000_000);
        histogram.record(50_000_000);
        assert_eq!(
            histogram.take().p99_micros(),
            Some(EDGES[bucket(50_000_000)])
        );
    }

    #[test]
    fn milliseconds_round_up() {
        let histogram = Histogram::default();
        histogram.record(3);
        assert_eq!(histogram.take().p99_millis(), Some(1));
        histogram.record(1_000);
        assert_eq!(histogram.take().p99_millis(), Some(2));
        histogram.record(LAST_EDGE_MICROS);
        assert_eq!(histogram.take().p99_millis(), Some(60_000));
    }

    #[test]
    fn a_take_zeroes() {
        let histogram = Histogram::default();
        histogram.record(5);
        histogram.record(5_000);
        assert_eq!(histogram.take().count(), 2);
        assert_eq!(histogram.take().count(), 0);
    }

    #[test]
    fn a_read_keeps_the_total_and_since_takes_the_difference() {
        let histogram = Histogram::default();
        histogram.record(5);
        let first = histogram.read();
        // 2^21 microseconds, exactly an edge.
        histogram.record(2_097_152);
        let second = histogram.read();
        assert_eq!((first.count(), second.count()), (1, 2));
        let between = second.since(&first);
        assert_eq!(between.count(), 1);
        assert_eq!(between.p99_millis(), Some(2_098));
        assert_eq!(second.since(&second).p99_millis(), None);
        assert_eq!(first.since(&Taken::default()), first);
    }

    #[test]
    fn values_recorded_during_takes_are_each_counted_once() {
        const THREADS: u64 = 4;
        const PER_THREAD: u64 = 50_000;
        let histogram = Arc::new(Histogram::default());
        let done = Arc::new(AtomicBool::new(false));
        let taker = {
            let histogram = Arc::clone(&histogram);
            let done = Arc::clone(&done);
            thread::spawn(move || {
                let mut total = 0;
                while !done.load(Ordering::Acquire) {
                    total += histogram.take().count();
                }
                total + histogram.take().count()
            })
        };
        let recorders: Vec<_> = (0..THREADS)
            .map(|t| {
                let histogram = Arc::clone(&histogram);
                thread::spawn(move || {
                    for i in 0..PER_THREAD {
                        histogram.record((t * PER_THREAD + i) * 1_000);
                    }
                })
            })
            .collect();
        for recorder in recorders {
            recorder.join().unwrap();
        }
        done.store(true, Ordering::Release);
        assert_eq!(taker.join().unwrap(), THREADS * PER_THREAD);
    }
}
