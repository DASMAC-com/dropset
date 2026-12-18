//! The restart wait, the rule that resets the failure count, and the
//! node's restart total. Each task counts its failures on its own, so one
//! venue failing never lengthens another's wait, and there is no limit on
//! the number of restarts.

use std::time::Duration;

use super::transition::{Action, LogLine, Outcome};

/// The first wait, and the floor no wait goes under: Kraken's connection
/// limit needs it.
const FIRST_WAIT_MS: u64 = 1_000;

/// The wait stops doubling here.
const LONGEST_WAIT_MS: u64 = 60_000;

/// At most a quarter of the wait is added at random, so venues that fail
/// together do not reconnect together: the draw is a share of 2^32, so a
/// quarter of it is the draw over 2^34. Nothing is ever subtracted.
const QUARTER_SHIFT: u32 = 34;

/// A run that lasts this long, from the moment it was started, sets the
/// failures in a row back to zero.
const RESET_AFTER: Duration = Duration::from_secs(120);

/// The wait before the restart that follows a task's `failures`-th
/// failure in a row: 1 second doubling to 60, plus `draw` (from the loop's
/// random source, read as a share of 2^32) times a quarter of that,
/// rounded to the millisecond. Integers only: the node has no floating
/// point (`docs/node/model.md`, "The model").
///
/// So the waits run 1, 2, 4, 8, 16, 32, 60, 60… seconds with nothing
/// added, and 1.25, 2.5, 5… 75 with all of it (`u32::MAX`). Zero failures
/// waits as one does.
pub fn wait(failures: u32, draw: u32) -> Duration {
    // Six doublings already pass the longest wait; capping them first
    // keeps the shift from wrapping.
    let doublings = failures.saturating_sub(1).min(6);
    let base_ms = (FIRST_WAIT_MS << doublings).min(LONGEST_WAIT_MS);
    // At most 60,000 × 2^32 plus a half, far inside 64 bits.
    let half = 1u64 << (QUARTER_SHIFT - 1);
    let added_ms = (base_ms * u64::from(draw) + half) >> QUARTER_SHIFT;
    Duration::from_millis(base_ms + added_ms)
}

/// The failures in a row a task carries into its next ending, given how
/// long the run that just ended lasted. The caller measures the run; this
/// reads no clock.
pub fn failures_after_run(failures: u32, ran_for: Duration) -> u32 {
    if ran_for >= RESET_AFTER {
        0
    } else {
        failures
    }
}

/// The node's count of restarts made, since start, across every task.
/// Never reset: the heartbeat subtracts two readings to get an interval's
/// count.
#[derive(Debug, Default)]
pub struct RestartTotal(u64);

impl RestartTotal {
    /// Counts the transition if it made a restart, which every transition
    /// carrying a `task restarted` line does.
    pub fn record(&mut self, outcome: &Outcome) {
        let restarted = outcome
            .actions
            .iter()
            .any(|action| matches!(action, Action::Log(LogLine::Restarted { .. })));
        if restarted {
            self.0 = self.0.saturating_add(1);
        }
    }

    pub fn get(&self) -> u64 {
        self.0
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::supervisor::transition::{transition, Event, Task};
    use crate::supervisor::{Runs, TaskKind, TaskState};

    fn waits(draw: u32) -> Vec<u128> {
        (1..=8).map(|n| wait(n, draw).as_millis()).collect()
    }

    #[test]
    fn the_whole_wait_sequence_with_nothing_added() {
        assert_eq!(
            waits(0),
            [1_000, 2_000, 4_000, 8_000, 16_000, 32_000, 60_000, 60_000]
        );
    }

    #[test]
    fn the_whole_wait_sequence_with_all_of_it_added() {
        assert_eq!(
            waits(u32::MAX),
            [1_250, 2_500, 5_000, 10_000, 20_000, 40_000, 75_000, 75_000]
        );
    }

    #[test]
    fn half_a_draw_adds_an_eighth() {
        assert_eq!(wait(1, 1 << 31).as_millis(), 1_125);
        assert_eq!(wait(7, 1 << 31).as_millis(), 67_500);
    }

    #[test]
    fn no_wait_is_under_a_second_or_over_seventy_five() {
        for draw in [0, 1, 1 << 31, u32::MAX - 1, u32::MAX] {
            for failures in [0, 1, 7, 64, u32::MAX] {
                let ms = wait(failures, draw).as_millis();
                assert!((1_000..=75_000).contains(&ms), "{failures} {draw} {ms}");
            }
        }
        assert_eq!(wait(0, 0), wait(1, 0));
    }

    #[test]
    fn a_run_of_two_minutes_resets_the_failure_count() {
        assert_eq!(failures_after_run(5, Duration::from_secs(119)), 5);
        assert_eq!(failures_after_run(5, Duration::from_secs(120)), 0);
        assert_eq!(failures_after_run(5, Duration::from_secs(3_600)), 0);
    }

    #[test]
    fn the_restart_total_counts_restarts_made_and_nothing_else() {
        let mut total = RestartTotal::default();
        let task = |state| Task {
            state: Some(state),
            kind: TaskKind::Ingest,
            runs: Runs::Forever,
            failures: 3,
            stop_asked: false,
            removed: false,
        };
        let failed = transition(&task(TaskState::Running), &Event::Panicked).unwrap();
        total.record(&failed);
        let first = Task {
            state: None,
            ..task(TaskState::Running)
        };
        total.record(&transition(&first, &Event::Started).unwrap());
        assert_eq!(total.get(), 0);
        for state in [TaskState::Backoff, TaskState::Parked] {
            let event = if state == TaskState::Backoff {
                Event::WaitRanOut
            } else {
                Event::Reload
            };
            total.record(&transition(&task(state), &event).unwrap());
        }
        assert_eq!(total.get(), 2);
    }
}
