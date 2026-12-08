//! The three things the loop does to the world outside it, each behind
//! a small trait so the loop waits on no other design: excluding a
//! task's markets (the state store), writing its lines (the log) and
//! sending its task-state records (the record queue).
//!
//! The loop calls each one in line, on the one future `main` blocks on,
//! so none may block: a slow write stalls every restart and every stop.

use std::time::{Duration, SystemTime};

use super::task::MarketId;
use super::transition::LogLine;
use super::{ErrorKind, TaskId, TaskKind, TaskState};

/// Publishes a failed task's markets as excluded.
pub trait MarketExcluder: Send {
    /// Publishes each of `markets` as excluded because its task is down.
    /// A market already excluded is left as it is: the adapter's reason
    /// is more exact, and the time it was excluded must not move.
    fn exclude(&mut self, task: &TaskId, markets: &[MarketId]);
}

/// Writes the supervisor's `task …` lines.
pub trait TaskLog: Send {
    fn write(&mut self, line: &TaskLine);
}

/// Sends one task-state record per transition.
pub trait TaskStateSender: Send {
    fn send(&mut self, record: &TaskStateRecord);
}

/// One `task …` line: `task failed`, `task panicked`, `task restarted`,
/// `task parked` or `task finished`, named by `line`'s variant.
#[derive(Clone, Debug, PartialEq)]
pub struct TaskLine {
    pub id: TaskId,
    pub line: LogLine,
    /// The error's raw text; the log writer scrubs it. Only on a line for
    /// a returned error.
    pub error: Option<String>,
    /// The wait before the restart, on a failure line that schedules one.
    pub wait: Option<Duration>,
}

/// A change of a task's state, the market status record's twin for
/// tasks. The records design owns its final fields.
#[derive(Clone, Debug, PartialEq)]
pub struct TaskStateRecord {
    pub id: TaskId,
    pub kind: TaskKind,
    /// `None` when the task was just added.
    pub from: Option<TaskState>,
    pub to: TaskState,
    pub error_kind: Option<ErrorKind>,
    /// The error's raw text, when an error was returned.
    pub error: Option<String>,
    pub failures: u32,
    pub at: SystemTime,
}

/// The three effects the loop is given.
pub struct Effects {
    pub excluder: Box<dyn MarketExcluder>,
    pub log: Box<dyn TaskLog>,
    pub records: Box<dyn TaskStateSender>,
}

#[cfg(test)]
pub(crate) mod fake {
    //! One journal recording all three effects, and the runs of fake
    //! tasks, in the order they happened.

    use tokio::sync::watch;
    use tokio::time::Instant;

    use super::*;

    /// One thing the journal saw.
    #[derive(Clone, Debug, PartialEq)]
    pub enum Seen {
        /// A fake task's run was called.
        Ran(TaskId),
        /// The markets the loop asked to exclude.
        Excluded(TaskId, Vec<MarketId>),
        Line(TaskLine),
        Record(TaskStateRecord),
    }

    /// The shared journal; every clone writes to the same one.
    #[derive(Clone)]
    pub struct Journal {
        seen: watch::Sender<Vec<(Instant, Seen)>>,
    }

    impl Journal {
        pub fn new() -> Self {
            Self {
                seen: watch::Sender::new(vec![]),
            }
        }

        pub fn effects(&self) -> Effects {
            Effects {
                excluder: Box::new(self.clone()),
                log: Box::new(self.clone()),
                records: Box::new(self.clone()),
            }
        }

        pub fn push(&self, seen: Seen) {
            self.seen
                .send_modify(|all| all.push((Instant::now(), seen)));
        }

        pub fn all(&self) -> Vec<(Instant, Seen)> {
            self.seen.borrow().clone()
        }

        /// Waits until `count` entries match `matches`.
        pub async fn until(&self, count: usize, matches: impl Fn(&Seen) -> bool) {
            let mut seen = self.seen.subscribe();
            seen.wait_for(|all| all.iter().filter(|(_, s)| matches(s)).count() >= count)
                .await
                .unwrap();
        }
    }

    impl MarketExcluder for Journal {
        fn exclude(&mut self, task: &TaskId, markets: &[MarketId]) {
            self.push(Seen::Excluded(task.clone(), markets.to_vec()));
        }
    }

    impl TaskLog for Journal {
        fn write(&mut self, line: &TaskLine) {
            self.push(Seen::Line(line.clone()));
        }
    }

    impl TaskStateSender for Journal {
        fn send(&mut self, record: &TaskStateRecord) {
            self.push(Seen::Record(record.clone()));
        }
    }
}
