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

/// At most this share of the wait is added at random, so venues that
/// fail together do not reconnect together. Nothing is ever subtracted.
const MOST_ADDED: f64 = 0.25;

/// A run that lasts this long, from the moment it was started, sets the
/// failures in a row back to zero.
const RESET_AFTER: Duration = Duration::from_secs(120);

/// The wait before the restart that follows a task's `failures`-th
/// failure in a row: 1 second doubling to 60, plus `fraction` (0 to 1,
/// from the loop's random source) times a quarter of that.
///
/// So the waits run 1, 2, 4, 8, 16, 32, 60, 60… seconds with nothing
/// added, and 1.25, 2.5, 5… 75 with all of it. A fraction outside 0 to 1
/// is clamped to it, and zero failures waits as one does.
pub fn wait(failures: u32, fraction: f64) -> Duration {
    // Six doublings already pass the longest wait; capping them first
    // keeps the shift from wrapping.
    let doublings = failures.saturating_sub(1).min(6);
    let base_ms = (FIRST_WAIT_MS << doublings).min(LONGEST_WAIT_MS);
    // `clamp` keeps a NaN, which `max` then turns to 0.
    let fraction = fraction.clamp(0.0, 1.0).max(0.0);
    let added_ms = (base_ms as f64 * MOST_ADDED * fraction).round() as u64;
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

    fn waits(fraction: f64) -> Vec<f64> {
        (1..=8).map(|n| wait(n, fraction).as_secs_f64()).collect()
    }

    #[test]
    fn the_whole_wait_sequence_with_nothing_added() {
        assert_eq!(waits(0.0), [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0]);
    }

    #[test]
    fn the_whole_wait_sequence_with_all_of_it_added() {
        assert_eq!(waits(1.0), [1.25, 2.5, 5.0, 10.0, 20.0, 40.0, 75.0, 75.0]);
    }

    #[test]
    fn no_wait_is_under_a_second_or_over_seventy_five() {
        for fraction in [-1.0, f64::NAN, 0.0, 0.5, 2.0] {
            for failures in [0, 1, 7, 64, u32::MAX] {
                let ms = wait(failures, fraction).as_millis();
                assert!((1_000..=75_000).contains(&ms), "{failures} {fraction} {ms}");
            }
        }
        assert_eq!(wait(0, 0.0), wait(1, 0.0));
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
