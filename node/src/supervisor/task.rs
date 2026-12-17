//! What the supervisor is given for each task, what a task's `run`
//! receives, and the stop handle every task watches.

use std::fmt;
use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;

use tokio_util::sync::CancellationToken;

use super::panic_hook::NoteSlot;
use super::{Runs, TaskId, TaskKind};
use crate::messaging::Topics;
use crate::model::AdapterError;
use crate::model::MarketId;
use crate::state::StateWriter;

/// The future one run of a task returns.
pub type TaskFuture = Pin<Box<dyn Future<Output = Result<(), AdapterError>> + Send>>;

/// Builds one run of a task. Called once per start, inside the spawned
/// task, so a panic in it is a panic of the task.
pub type RunFn = Arc<dyn Fn(TaskContext) -> TaskFuture + Send + Sync>;

/// Called by the supervisor once a failed run has ended. Never called
/// after a stop.
pub type FailureFn = Arc<dyn Fn() + Send + Sync>;

/// What the supervisor is given for each task.
#[derive(Clone)]
pub struct TaskSpec {
    pub id: TaskId,
    pub kind: TaskKind,
    /// The markets it owns, excluded when it fails. Empty for the writer
    /// and the sampler.
    pub markets: Vec<MarketId>,
    pub runs: Runs,
    pub run: RunFn,
    /// Called on each failure, after the markets are excluded and before
    /// the line is logged; never after a stop.
    pub on_failure: Option<FailureFn>,
}

impl TaskSpec {
    /// Wraps a plain function returning any sendable future as `run`.
    pub fn new<F, Fut>(
        id: TaskId,
        kind: TaskKind,
        markets: Vec<MarketId>,
        runs: Runs,
        run: F,
    ) -> Self
    where
        F: Fn(TaskContext) -> Fut + Send + Sync + 'static,
        Fut: Future<Output = Result<(), AdapterError>> + Send + 'static,
    {
        let run: RunFn = Arc::new(move |context| Box::pin(run(context)));
        Self {
            id,
            kind,
            markets,
            runs,
            run,
            on_failure: None,
        }
    }

    /// The spec, with `on_failure` called on each of its failures.
    pub fn on_failure(mut self, on_failure: impl Fn() + Send + Sync + 'static) -> Self {
        self.on_failure = Some(Arc::new(on_failure));
        self
    }
}

impl fmt::Debug for TaskSpec {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("TaskSpec")
            .field("id", &self.id)
            .field("kind", &self.kind)
            .field("markets", &self.markets)
            .field("runs", &self.runs)
            .finish_non_exhaustive()
    }
}

/// What one run of a task receives. Fresh for every start: nothing in a
/// failed run survives into the next. Fields beyond these come with the
/// code that needs them.
#[derive(Clone, Debug)]
pub struct TaskContext {
    pub id: TaskId,
    pub stop: Stop,
    /// Every topic's reader. A task may read or watch storage, through
    /// `topics.storage()`, but never holds up its own work on it.
    pub topics: Topics,
    /// This run's handle on the state store, over the markets the task
    /// owns: none for the writer and the sampler. Ended with the run.
    pub state: StateWriter,
}

/// Tells a task when to end. Cheap to clone. Each task's handle is a
/// child of its kind's, which is a child of the node's, so the
/// supervisor can stop one task, one kind or everything.
#[derive(Clone, Debug, Default)]
pub struct Stop(CancellationToken);

impl Stop {
    /// Resolves once the task should end, and at once if it already
    /// should. Safe to use in a `select!`.
    pub async fn wait(&self) {
        self.0.cancelled().await;
    }

    pub fn is_set(&self) -> bool {
        self.0.is_cancelled()
    }

    /// A handle stopped with this one, which can also be stopped alone.
    pub(super) fn child(&self) -> Self {
        Self(self.0.child_token())
    }

    pub(super) fn set(&self) {
        self.0.cancel();
    }
}

/// The task-local value the loop sets around every run.
struct CurrentTask {
    id: TaskId,
    /// Where the panic hook notes a panic of this run.
    panic: NoteSlot,
}

tokio::task_local! {
    static CURRENT_TASK: CurrentTask;
}

/// The id of the task this code runs in, or `None` outside a supervised
/// task. The log lines will read it.
pub fn current_task() -> Option<TaskId> {
    CURRENT_TASK.try_with(|current| current.id.clone()).ok()
}

/// The current run's panic note slot, or `None` outside a supervised
/// task: what the panic hook reads to know where it is.
pub(super) fn current_note_slot() -> Option<NoteSlot> {
    CURRENT_TASK.try_with(|current| current.panic.clone()).ok()
}

/// Runs `future` with `id` as the current task and `panic` as its run's
/// panic note slot.
pub(super) async fn with_current_task<F: Future>(
    id: TaskId,
    panic: NoteSlot,
    future: F,
) -> F::Output {
    CURRENT_TASK.scope(CurrentTask { id, panic }, future).await
}

/// A context for a test task, built outside the supervisor's loop, and
/// the way to fire its stop.
#[cfg(test)]
pub mod fake {
    use tokio::time::Instant;

    use super::*;
    use crate::writer::signal::fake::{setup, Kept};
    use crate::writer::StorageMarks;

    /// A fresh context: an ingest task's id, an unset stop, topics over a
    /// storage signal no writer drives and the empty manifest, and a
    /// handle owning no market.
    pub fn context() -> TaskContext {
        let marks = StorageMarks::new(setup(Instant::now(), &Kept::default()));
        let manifest =
            crate::messaging::topic(std::sync::Arc::new(crate::manifest::Manifest::for_test()));
        let (store, _, _) = crate::state::fake::store(&[]);
        TaskContext {
            id: TaskId::new(TaskKind::Ingest, Some("test")).unwrap(),
            stop: Stop::default(),
            topics: Topics::new(
                marks.signal(),
                manifest.reader(),
                std::sync::Arc::clone(&store),
            ),
            state: store.writer(&[]),
        }
    }

    /// Fires `stop`, as the supervisor would.
    pub fn set(stop: &Stop) {
        stop.set();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn a_stop_already_set_resolves_at_once() {
        let stop = Stop::default();
        assert!(!stop.is_set());
        stop.set();
        assert!(stop.is_set());
        stop.wait().await;
    }

    #[tokio::test]
    async fn stopping_a_parent_stops_its_children_and_not_the_reverse() {
        let node = Stop::default();
        let kind = node.child();
        let task = kind.child();
        task.set();
        assert!(!kind.is_set());
        kind.set();
        assert!(!node.is_set());
        let other = node.child().child();
        node.set();
        other.wait().await;
    }

    #[tokio::test]
    async fn the_current_task_is_set_only_inside_its_scope() {
        assert_eq!(current_task(), None);
        let id = TaskId::new(TaskKind::Writer, None).unwrap();
        let current = async { current_task() };
        let seen = with_current_task(id.clone(), NoteSlot::default(), current).await;
        assert_eq!(seen, Some(id));
    }

    #[test]
    fn a_spec_prints_without_its_run() {
        let id = TaskId::new(TaskKind::Sampler, None).unwrap();
        let spec = TaskSpec::new(id, TaskKind::Sampler, vec![], Runs::Forever, |_| async {
            Ok(())
        });
        let text = format!("{spec:?}");
        assert!(text.contains("sampler") && text.contains(".."), "{text}");
    }
}
