//! The two things the loop does to the world outside it, each behind a
//! small trait so the loop waits on no other design: writing its lines
//! (the log) and sending its task-state records (the record queue).
//! Beside them, the state store itself: each run gets a handle on it, and
//! each ending calls its `task_ended`, the one path that excludes a
//! task's markets.
//!
//! The loop calls each one in line, on the one future `main` blocks on,
//! so none may block: a slow write stalls every restart and every stop.

use std::fmt;
use std::sync::Arc;
use std::time::Duration;

use super::panic_hook::{PanicLocation, PanicNote};
use super::transition::LogLine;
use super::{TaskId, TaskKind, TaskState};
use crate::health::WriteFailed;
use crate::logger::{Beat, Line};
use crate::model::UnixMicros;
use crate::records::{RecordFigures, TaskFailure};
use crate::state::StateStore;
use crate::writer::{StorageSetup, WriterFigures};

/// Writes the supervisor's `task …` lines, its heartbeat, the load lines
/// after it and its `health file failed` line, and the panic hook's
/// `fatal` line.
///
/// `task stop overran` has a method of its own: unlike the other `task …`
/// lines it is not the state table's.
pub trait TaskLog: Send {
    fn write(&mut self, line: &TaskLine);
    fn heartbeat(&mut self, beat: &Beat);
    /// A `heartbeat venue`, `falling behind` or `caught up` line.
    fn load_line(&mut self, line: &Line);
    fn health_file_failed(&mut self, failed: &WriteFailed);
    /// `task stop overran`: a task a plan stopped was aborted at `deadline`.
    fn stop_overran(&mut self, task: &TaskId, deadline: Duration);
    fn fatal(&mut self, line: &FatalLine);
}

/// Sends one task-state record per transition. Never blocks and never
/// fails: the loop calls it in line.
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
    /// Where the task panicked and its kept message, as the hook noted
    /// them. Only on a `task panicked` line, and only with the hook
    /// installed.
    pub panic: Option<PanicNote>,
}

/// The `fatal` line the panic hook writes for a panic outside every
/// supervised task, where nobody will follow up.
#[derive(Clone, Debug, PartialEq)]
pub struct FatalLine {
    pub location: Option<PanicLocation>,
    pub exit_code: u8,
}

/// A change of a task's state, which the sender scrubs and builds into a
/// `Record::TaskState`.
///
/// Its `Debug` leaves out the raw `error` text, saying only whether there
/// is one: nothing may print that field whole.
#[derive(Clone, PartialEq)]
pub struct TaskStateRecord {
    pub id: TaskId,
    pub kind: TaskKind,
    /// `None` when the task was just added.
    pub from: Option<TaskState>,
    pub to: TaskState,
    /// Set exactly when a running task went to backoff or parked.
    pub failure: Option<TaskFailure>,
    /// The error's raw text, when an error was returned; the sender
    /// scrubs it.
    pub error: Option<String>,
    /// Where the task panicked and its kept message, as the hook noted
    /// them. Only with a `Panicked` failure, and only with the hook
    /// installed.
    pub panic: Option<PanicNote>,
    pub failures: u32,
    /// One read of the wall clock at the change.
    pub at: UnixMicros,
}

impl fmt::Debug for TaskStateRecord {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("TaskStateRecord")
            .field("id", &self.id)
            .field("kind", &self.kind)
            .field("from", &self.from)
            .field("to", &self.to)
            .field("failure", &self.failure)
            .field("error", &self.error.as_ref().map(|_| "<raw>"))
            .field("panic", &self.panic)
            .field("failures", &self.failures)
            .field("at", &self.at)
            .finish()
    }
}

/// The two effects the loop is given, the state store, and what it makes
/// the storage signal from.
pub struct Effects {
    /// Built once, before any task starts: each run gets a handle on its
    /// own markets, and each ending calls `task_ended` with them, which
    /// publishes them excluded.
    pub state: Arc<StateStore>,
    pub log: Box<dyn TaskLog>,
    pub records: Box<dyn TaskStateSender>,
    pub storage: StorageSetup,
    /// The record queue's byte count and drop totals, read by the heartbeat
    /// with no lock.
    pub record_figures: RecordFigures,
    /// The writer's running totals, read by the heartbeat with no lock.
    pub writer_figures: WriterFigures,
}

#[cfg(test)]
pub(crate) mod fake {
    //! One journal recording both effects, the store's market status
    //! lines and the runs of fake tasks, in the order they happened.

    use tokio::sync::watch;
    use tokio::time::Instant;

    use super::*;
    use crate::model::{MarketId, Status};
    use crate::records::RecordsLog;
    use crate::writer::signal::fake::{setup, Kept};

    /// One thing the journal saw.
    #[derive(Clone, Debug, PartialEq)]
    pub enum Seen {
        /// A fake task's run was called.
        Ran(TaskId),
        /// A `market status` line the store wrote: a market's new status.
        Status(MarketId, Status),
        Line(TaskLine),
        Beat(Beat),
        Load(Line),
        HealthFileFailed(WriteFailed),
        StopOverran(TaskId, Duration),
        Fatal(FatalLine),
        Record(TaskStateRecord),
    }

    /// The shared journal; every clone writes to the same one.
    #[derive(Clone)]
    pub struct Journal {
        seen: watch::Sender<Vec<(Instant, Seen)>>,
        /// The storage signal's lines, kept apart from the rest.
        pub storage: Kept,
    }

    impl Journal {
        pub fn new() -> Self {
            Self {
                seen: watch::Sender::new(vec![]),
                storage: Kept::default(),
            }
        }

        /// The journal's effects, over a store with no market.
        pub fn effects(&self) -> Effects {
            self.effects_over(&[])
        }

        /// The journal's effects, over a store of `markets` whose status
        /// lines the journal sees.
        pub fn effects_over(&self, markets: &[MarketId]) -> Effects {
            Effects {
                state: crate::state::fake::logged(markets, Arc::new(self.clone())).0,
                log: Box::new(self.clone()),
                records: Box::new(self.clone()),
                storage: setup(Instant::now(), &self.storage),
                record_figures: RecordFigures::default(),
                writer_figures: WriterFigures::default(),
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

    /// The store's lines: only its `market status` lines are kept.
    impl RecordsLog for Journal {
        fn write(&self, line: &Line) {
            if let Line::MarketStatus { market, status, .. } = line {
                let market = MarketId::parse(market).unwrap();
                self.push(Seen::Status(market, *status));
            }
        }
    }

    impl TaskLog for Journal {
        fn write(&mut self, line: &TaskLine) {
            self.push(Seen::Line(line.clone()));
        }

        fn heartbeat(&mut self, beat: &Beat) {
            self.push(Seen::Beat(*beat));
        }

        fn load_line(&mut self, line: &Line) {
            self.push(Seen::Load(line.clone()));
        }

        fn health_file_failed(&mut self, failed: &WriteFailed) {
            self.push(Seen::HealthFileFailed(failed.clone()));
        }

        fn stop_overran(&mut self, task: &TaskId, deadline: Duration) {
            self.push(Seen::StopOverran(task.clone(), deadline));
        }

        fn fatal(&mut self, line: &FatalLine) {
            self.push(Seen::Fatal(line.clone()));
        }
    }

    impl TaskStateSender for Journal {
        fn send(&mut self, record: &TaskStateRecord) {
            self.push(Seen::Record(record.clone()));
        }
    }
}
