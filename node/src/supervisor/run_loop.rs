//! The loop that runs tasks on the async runtime: it starts them, sees
//! them end, waits, restarts, parks and stops them. Every decision is the
//! state table's (`transition`); this module only feeds it events and
//! carries out the actions it returns, in their order.

use std::error::Error;
use std::fmt;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;

use tokio::sync::{mpsc, oneshot};
use tokio::task::{AbortHandle, JoinError, JoinSet};
use tokio::time::{sleep_until, Instant};

use super::backoff::{failures_after_run, wait, RestartTotal};
use super::effects::{Effects, TaskLine, TaskStateRecord};
use super::heartbeat::Heartbeat;
use super::panic_hook::NoteSlot;
use super::task::{with_current_task, Stop, TaskContext, TaskSpec};
use super::transition::{transition, Action, Event, Task};
use super::{TaskId, TaskKind, TaskState};
use crate::health::HealthFile;
use crate::manifest::Manifest;
use crate::messaging::{topic, Publisher, Topics};
use crate::model::{AdapterError, UnixMicros};
use crate::records::TaskFailure;
use crate::runtime::STAGE_TWO;
use crate::state::StateWriter;
use crate::writer::StorageMarks;

/// One step of changes to the running set, as a manifest reload asks it.
#[derive(Default)]
pub struct Plan {
    /// Tasks to stop and forget.
    pub stop: Vec<TaskId>,
    /// Tasks to add and start.
    pub start: Vec<TaskSpec>,
    /// Tasks whose specification is replaced: the old run stops, the new
    /// one starts once it has ended.
    pub replace: Vec<TaskSpec>,
}

/// What a plan did. An id the plan named but the loop could not act on
/// is in no list.
#[derive(Clone, Debug, Default, Eq, PartialEq)]
pub struct Applied {
    pub stopped: Vec<TaskId>,
    pub started: Vec<TaskId>,
    pub replaced: Vec<TaskId>,
    /// Parked tasks the plan did not name, started again from zero
    /// failures in a row.
    pub retried: Vec<TaskId>,
}

/// Why a task was refused. The caller turns either into a setup failure.
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum RegisterError {
    /// A second task with an id already present.
    Duplicate(TaskId),
    /// A spec whose kind is not the kind its id names, which would put
    /// the task in another kind's stop and stage.
    KindMismatch(TaskId, TaskKind),
}

impl fmt::Display for RegisterError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Duplicate(id) => write!(f, "task id {id} is registered twice"),
            Self::KindMismatch(id, kind) => {
                write!(f, "task id {id} is not of kind {}", kind.as_str())
            }
        }
    }
}

impl Error for RegisterError {}

/// Whether `id` is an id of `kind`: the bare kind, or `<kind>:<name>`.
fn is_of_kind(id: &TaskId, kind: TaskKind) -> bool {
    let kind = kind.as_str();
    let id = id.as_str();
    id == kind
        || id
            .strip_prefix(kind)
            .is_some_and(|rest| rest.starts_with(':'))
}

/// The task counts the heartbeat reads.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct Counts {
    pub running: u64,
    pub backoff: u64,
    pub parked: u64,
    /// Restarts made since start, across every task. Never reset.
    pub restarts: u64,
}

/// The loop's counts as plain counters, so a reader never waits on it.
#[derive(Debug, Default)]
struct Counters {
    running: AtomicU64,
    backoff: AtomicU64,
    parked: AtomicU64,
    restarts: AtomicU64,
}

impl Counters {
    fn of(&self, state: TaskState) -> Option<&AtomicU64> {
        match state {
            TaskState::Running => Some(&self.running),
            TaskState::Backoff => Some(&self.backoff),
            TaskState::Parked => Some(&self.parked),
            TaskState::Stopped => None,
        }
    }

    fn moved(&self, from: Option<TaskState>, to: TaskState) {
        if let Some(counter) = from.and_then(|from| self.of(from)) {
            counter.fetch_sub(1, Ordering::Relaxed);
        }
        if let Some(counter) = self.of(to) {
            counter.fetch_add(1, Ordering::Relaxed);
        }
    }

    fn read(&self) -> Counts {
        let read = |counter: &AtomicU64| counter.load(Ordering::Relaxed);
        Counts {
            running: read(&self.running),
            backoff: read(&self.backoff),
            parked: read(&self.parked),
            restarts: read(&self.restarts),
        }
    }
}

enum Command {
    BeginStop(oneshot::Sender<()>),
    Apply {
        plan: Plan,
        reply: oneshot::Sender<Option<Applied>>,
    },
    Stage {
        kinds: Vec<TaskKind>,
        deadline: Duration,
        reply: oneshot::Sender<Vec<TaskId>>,
    },
}

/// How the rest of the node talks to the running loop. Cheap to clone.
#[derive(Clone)]
pub struct Handle {
    commands: mpsc::UnboundedSender<Command>,
    counters: Arc<Counters>,
}

impl Handle {
    /// Puts the whole node into its stop, for good. Once this returns no
    /// beat is written and the health file is not rewritten, so a line
    /// written next follows the last beat; and nothing is restarted: a
    /// task waiting to restart or parked is stopped now, and a running one
    /// that ends, however it ends, is stopped, with no line. No running
    /// task is told to stop; the stages do that, kind by kind. No plan is
    /// carried out after it.
    pub async fn begin_stop(&self) {
        let (reply, begun) = oneshot::channel();
        // A closed loop writes no beat and restarts nothing.
        if self.commands.send(Command::BeginStop(reply)).is_ok() {
            let _ = begun.await;
        }
    }

    /// Carries out the whole plan in one step of the loop, so a stop of
    /// the node lands before it or after it, never inside it; then starts
    /// every parked task the plan does not name, from zero failures in a
    /// row. Answers once the loop has taken the plan, without waiting for
    /// any task to end. `None` means the node is stopping and nothing was
    /// done.
    ///
    /// A task the plan stops that is waiting to restart or parked stops at
    /// once; a running one is told, and aborted if it has not ended within
    /// the stop's second stage deadline. Once it has ended its markets are
    /// excluded and the loop forgets it, so its id can be started again. A
    /// start of an id already held, or of a spec whose kind is not its
    /// id's, is left out. A replacement starts when the old run has ended;
    /// one of an id not held is a start. A later plan's stop or replace of
    /// a task still ending drops or swaps its pending replacement.
    pub async fn apply(&self, plan: Plan) -> Option<Applied> {
        let (reply, applied) = oneshot::channel();
        self.commands.send(Command::Apply { plan, reply }).ok()?;
        applied.await.ok().flatten()
    }

    /// Tells every task of `kinds` to stop, waits for them up to
    /// `deadline`, aborts the rest and returns the ids it aborted. A task
    /// waiting or parked stops at once. An aborted task may still be
    /// ending when this returns: an abort lands at the task's next await.
    /// Once the loop has returned there is nothing to stop, and the list
    /// is empty.
    pub async fn stage(&self, kinds: &[TaskKind], deadline: Duration) -> Vec<TaskId> {
        let (reply, aborted) = oneshot::channel();
        let command = Command::Stage {
            kinds: kinds.to_vec(),
            deadline,
            reply,
        };
        if self.commands.send(command).is_err() {
            return vec![];
        }
        aborted.await.unwrap_or_default()
    }

    pub fn counts(&self) -> Counts {
        self.counters.read()
    }
}

/// The `storage down` line's `error` for a writer failure: the returned
/// error's text, or what ended the run.
fn writer_failure(event: &Event) -> String {
    match event {
        Event::Failed(error) => format!("the writer failed: {error}"),
        Event::Panicked => "the writer panicked".to_owned(),
        _ => "the writer returned".to_owned(),
    }
}

/// One registered task and what the loop holds for it.
struct Slot {
    spec: TaskSpec,
    task: Task,
    stop: Stop,
    started_at: Instant,
    restart_at: Option<Instant>,
    abort: Option<AbortHandle>,
    /// Where the panic hook notes a panic of the current run.
    panic: NoteSlot,
    /// The spec that takes this one's place once a plan's stop of it has
    /// ended it.
    replacement: Option<TaskSpec>,
    /// When a running task a plan stopped is aborted, if not yet ended.
    overrun_at: Option<Instant>,
    /// The current run's state handle, ended once the run has.
    state: Option<StateWriter>,
}

/// A stage call still waiting for its tasks to end.
struct PendingStage {
    tasks: Vec<usize>,
    deadline: Instant,
    reply: oneshot::Sender<Vec<TaskId>>,
}

/// The supervisor: owns every task. `run` is the future `main` blocks
/// on; it is never spawned, so a panic in it reaches `main`.
pub struct Supervisor {
    slots: Vec<Slot>,
    running: JoinSet<Result<(), AdapterError>>,
    effects: Effects,
    random: Box<dyn FnMut() -> u32 + Send>,
    node_stop: Stop,
    kind_stops: Vec<(TaskKind, Stop)>,
    commands: mpsc::UnboundedReceiver<Command>,
    commands_closed: bool,
    /// Whether the node's stop has begun, after which no plan is taken.
    stopping: bool,
    stages: Vec<PendingStage>,
    restart_total: RestartTotal,
    counters: Arc<Counters>,
    /// The heartbeat and when its next beat is due, until it is ended.
    heartbeat: Option<(Heartbeat, Instant)>,
    /// The number of the last beat logged, which the health file names.
    last_beat: u64,
    /// The health file and when its next write is due, until the
    /// heartbeat is ended.
    health: Option<(HealthFile, Instant)>,
    /// Made once, here, so it outlives every run of the writer.
    storage: StorageMarks,
    /// The manifest topic, made here with the empty manifest so the topic
    /// outlives every load; only the loader publishes on it.
    manifest: Publisher<Arc<Manifest>>,
    /// Built once, before any task starts; every run gets a clone.
    topics: Topics,
}

impl Supervisor {
    pub fn new(effects: Effects) -> (Self, Handle) {
        Self::with_random(effects, rand::random::<u32>)
    }

    /// As `new`, with the source of each wait's random draw given: a share
    /// of 2^32 (`backoff::wait`).
    pub fn with_random(
        effects: Effects,
        random: impl FnMut() -> u32 + Send + 'static,
    ) -> (Self, Handle) {
        let (sender, commands) = mpsc::unbounded_channel();
        let counters = Arc::<Counters>::default();
        let handle = Handle {
            commands: sender,
            counters: Arc::clone(&counters),
        };
        let storage = StorageMarks::new(effects.storage.clone());
        let manifest = topic(Arc::new(Manifest::empty()));
        let topics = Topics::new(
            storage.signal(),
            manifest.reader(),
            Arc::clone(&effects.state),
        );
        let supervisor = Self {
            slots: vec![],
            running: JoinSet::new(),
            effects,
            random: Box::new(random),
            node_stop: Stop::default(),
            kind_stops: vec![],
            commands,
            commands_closed: false,
            stopping: false,
            stages: vec![],
            restart_total: RestartTotal::default(),
            counters,
            heartbeat: None,
            last_beat: 0,
            health: None,
            storage,
            manifest,
            topics,
        };
        (supervisor, handle)
    }

    /// The storage signal's writing side, to lend to the writer when its
    /// task is built.
    pub fn storage_marks(&self) -> StorageMarks {
        self.storage.clone()
    }

    /// The manifest topic's writing side, for the loader, its one owner.
    pub fn manifest_topic(&self) -> Publisher<Arc<Manifest>> {
        self.manifest.clone()
    }

    /// Writes a heartbeat once `run` begins, as its first act, and then
    /// every interval of `heartbeat` until a handle ends it.
    pub fn with_heartbeat(mut self, heartbeat: Heartbeat) -> Self {
        self.heartbeat = Some((heartbeat, Instant::now()));
        self
    }

    /// Writes the health file once `run` begins, just after beat 0, and
    /// then every interval of `file` until a handle ends the heartbeat.
    /// Its own timer: the heartbeat's interval does not move it.
    pub fn with_health_file(mut self, file: HealthFile) -> Self {
        self.health = Some((file, Instant::now()));
        self
    }

    /// Adds a task, started when `run` begins.
    pub fn register(&mut self, spec: TaskSpec) -> Result<(), RegisterError> {
        self.add(spec).map(|_| ())
    }

    /// Adds a task not yet started, with no failures and a stop handle of
    /// its own, and returns its index.
    fn add(&mut self, spec: TaskSpec) -> Result<usize, RegisterError> {
        if !is_of_kind(&spec.id, spec.kind) {
            return Err(RegisterError::KindMismatch(spec.id, spec.kind));
        }
        if self.index_of(&spec.id).is_some() {
            return Err(RegisterError::Duplicate(spec.id));
        }
        let task = Task {
            state: None,
            kind: spec.kind,
            runs: spec.runs,
            failures: 0,
            stop_asked: false,
            removed: false,
        };
        let stop = self.kind_stop(spec.kind).child();
        self.slots.push(Slot {
            spec,
            task,
            stop,
            started_at: Instant::now(),
            restart_at: None,
            abort: None,
            panic: NoteSlot::default(),
            replacement: None,
            overrun_at: None,
            state: None,
        });
        Ok(self.slots.len() - 1)
    }

    fn index_of(&self, id: &TaskId) -> Option<usize> {
        self.slots.iter().position(|slot| slot.spec.id == *id)
    }

    fn kind_stop(&mut self, kind: TaskKind) -> &Stop {
        let index = match self.kind_stops.iter().position(|(k, _)| *k == kind) {
            Some(index) => index,
            None => {
                self.kind_stops.push((kind, self.node_stop.child()));
                self.kind_stops.len() - 1
            }
        };
        &self.kind_stops[index].1
    }

    /// Starts every registered task, then carries out events until every
    /// handle is dropped and no task is running or waiting to restart.
    pub async fn run(mut self) {
        if self.heartbeat.is_some() {
            self.beat();
        }
        if self.health.is_some() {
            self.write_health();
        }
        for index in 0..self.slots.len() {
            self.apply(index, Event::Started);
        }
        loop {
            if self.commands_closed && self.is_idle() {
                return;
            }
            let restart_at = self.slots.iter().filter_map(|slot| slot.restart_at).min();
            let stages = self.stages.iter().map(|stage| stage.deadline);
            let overruns = self.slots.iter().filter_map(|slot| slot.overrun_at);
            let deadline = stages.chain(overruns).min();
            // One arm for both timers, so a beat and a write due together
            // come in that order.
            let beat_at = self.heartbeat.as_ref().map(|(_, at)| *at);
            let health_at = self.health.as_ref().map(|(_, at)| *at);
            let timer_at = beat_at.into_iter().chain(health_at).min();
            tokio::select! {
                () = sleep_until(timer_at.unwrap_or_else(Instant::now)),
                    if timer_at.is_some() => self.timers_due(),
                Some(joined) = self.running.join_next_with_id() => self.ended(joined),
                command = self.commands.recv(), if !self.commands_closed => match command {
                    Some(command) => self.command(command),
                    None => self.commands_closed = true,
                },
                () = sleep_until(restart_at.unwrap_or_else(Instant::now)),
                    if restart_at.is_some() => self.restarts_due(),
                () = sleep_until(deadline.unwrap_or_else(Instant::now)),
                    if deadline.is_some() => self.deadlines_due(),
                else => return,
            }
        }
    }

    fn is_idle(&self) -> bool {
        self.slots.iter().all(|slot| {
            !matches!(
                slot.task.state,
                Some(TaskState::Running | TaskState::Backoff)
            )
        })
    }

    /// Writes the next beat, and makes the one after due a full interval
    /// from now: a late beat is never followed by a short one, and a beat
    /// missed is never made up.
    fn beat(&mut self) {
        let counts = self.counters.read();
        let storage_down_secs = self.storage.down_secs();
        let records = self.effects.record_figures.read();
        let writer = self.effects.writer_figures.read();
        let Some((heartbeat, due)) = &mut self.heartbeat else {
            return;
        };
        let beat = heartbeat.beat(Instant::now(), counts, storage_down_secs, records, writer);
        self.effects.log.heartbeat(&beat);
        for line in heartbeat.load_lines(&beat, &self.effects.writer_figures) {
            self.effects.log.load_line(&line);
        }
        self.last_beat = beat.n;
        *due = Instant::now() + heartbeat.every();
    }

    /// The beat, then the write, each only if due.
    fn timers_due(&mut self) {
        let now = Instant::now();
        if self.heartbeat.as_ref().is_some_and(|(_, at)| *at <= now) {
            self.beat();
        }
        if self.health.as_ref().is_some_and(|(_, at)| *at <= now) {
            self.write_health();
        }
    }

    /// Rewrites the health file, and makes the next write due a full
    /// interval from now, as the beat does: no catch-up. A failure is
    /// logged as the file reports it, and never stops the node.
    fn write_health(&mut self) {
        let Some((file, due)) = &mut self.health else {
            return;
        };
        if let Some(failed) = file.write(self.last_beat) {
            self.effects.log.health_file_failed(&failed);
        }
        *due = Instant::now() + file.every();
    }

    fn command(&mut self, command: Command) {
        match command {
            Command::BeginStop(reply) => {
                self.stopping = true;
                self.heartbeat = None;
                self.health = None;
                for index in 0..self.slots.len() {
                    self.mark_stopping(index);
                }
                let _ = reply.send(());
            }
            Command::Apply { plan, reply } => {
                let applied = (!self.stopping).then(|| self.apply_plan(plan));
                let _ = reply.send(applied);
            }
            Command::Stage {
                kinds,
                deadline,
                reply,
            } => self.stage(&kinds, deadline, reply),
        }
    }

    fn stage(
        &mut self,
        kinds: &[TaskKind],
        deadline: Duration,
        reply: oneshot::Sender<Vec<TaskId>>,
    ) {
        for (kind, stop) in &self.kind_stops {
            if kinds.contains(kind) {
                stop.set();
            }
        }
        let tasks: Vec<usize> = (0..self.slots.len())
            .filter(|&index| kinds.contains(&self.slots[index].spec.kind))
            .collect();
        for &index in &tasks {
            self.stop(index);
        }
        self.stages.push(PendingStage {
            tasks,
            // A deadline too far to add is one that never comes.
            deadline: Instant::now()
                .checked_add(deadline)
                .unwrap_or_else(|| Instant::now() + Duration::from_secs(86_400 * 365)),
            reply,
        });
        self.settle_stages();
    }

    /// Carries out a plan, all in this one turn of the loop. Its stops,
    /// starts and replacements write no line of their own.
    fn apply_plan(&mut self, plan: Plan) -> Applied {
        let mut applied = Applied::default();
        let specs = plan.start.iter().chain(&plan.replace);
        let named: Vec<TaskId> = plan
            .stop
            .iter()
            .cloned()
            .chain(specs.map(|spec| spec.id.clone()))
            .collect();
        for id in plan.stop {
            if let Some(index) = self.index_of(&id) {
                self.remove(index, None);
                applied.stopped.push(id);
            }
        }
        for spec in plan.start {
            let id = spec.id.clone();
            if let Ok(index) = self.add(spec) {
                self.apply(index, Event::Started);
                applied.started.push(id);
            }
        }
        for spec in plan.replace {
            let id = spec.id.clone();
            if !is_of_kind(&spec.id, spec.kind) {
                continue;
            }
            match self.index_of(&id) {
                Some(index) => {
                    self.remove(index, Some(spec));
                    applied.replaced.push(id);
                }
                None => {
                    if let Ok(index) = self.add(spec) {
                        self.apply(index, Event::Started);
                        applied.started.push(id);
                    }
                }
            }
        }
        for index in 0..self.slots.len() {
            let slot = &self.slots[index];
            if slot.task.state == Some(TaskState::Parked) && !named.contains(&slot.spec.id) {
                applied.retried.push(slot.spec.id.clone());
                self.apply(index, Event::Reload);
            }
        }
        applied
    }

    /// A plan's stop of one task, with what takes its place once it has
    /// ended. A running task is told, and its abort set for the stop's
    /// second stage deadline; any other is ended now.
    fn remove(&mut self, index: usize, replacement: Option<TaskSpec>) {
        let slot = &mut self.slots[index];
        slot.replacement = replacement;
        match slot.task.state {
            // A second plan's stop of a task still ending changes only what
            // replaces it.
            Some(TaskState::Running) if slot.task.removed => {}
            Some(TaskState::Running) => {
                slot.task.stop_asked = true;
                slot.task.removed = true;
                slot.stop.set();
                slot.overrun_at = Some(Instant::now() + STAGE_TWO);
                self.apply(index, Event::Removed);
            }
            Some(TaskState::Backoff | TaskState::Parked) => {
                slot.task.stop_asked = true;
                slot.task.removed = true;
                // No run is there to be told, but what the last one shared
                // its stop with is.
                slot.stop.set();
                self.apply(index, Event::Removed);
                self.removed_ended(index);
            }
            Some(TaskState::Stopped) | None => self.removed_ended(index),
        }
    }

    /// A task a plan stopped has ended: the loop forgets it, and starts
    /// its replacement unless the node's stop has begun.
    fn removed_ended(&mut self, index: usize) {
        let slot = self.forget(index);
        let Some(spec) = slot.replacement else {
            return;
        };
        if self.stopping {
            return;
        }
        // The old id is gone, so the add can only fail on a kind the
        // plan already checked.
        if let Ok(index) = self.add(spec) {
            self.apply(index, Event::Started);
        }
    }

    /// Drops a task that has ended from the loop, and from every stage
    /// waiting on it, keeping the stages' other indices right.
    fn forget(&mut self, index: usize) -> Slot {
        for stage in &mut self.stages {
            stage.tasks.retain(|&task| task != index);
            for task in &mut stage.tasks {
                if *task > index {
                    *task -= 1;
                }
            }
        }
        self.slots.remove(index)
    }

    fn deadlines_due(&mut self) {
        self.stage_deadlines();
        self.overruns_due();
    }

    /// Aborts every task a plan stopped that is still running at its
    /// deadline, with one line each.
    fn overruns_due(&mut self) {
        let now = Instant::now();
        for slot in &mut self.slots {
            if !slot.overrun_at.is_some_and(|at| at <= now) {
                continue;
            }
            slot.overrun_at = None;
            // A run that ended in the same poll as its deadline waits in
            // the join arm, and was not aborted.
            if let Some(abort) = slot.abort.as_ref().filter(|abort| !abort.is_finished()) {
                abort.abort();
                self.effects.log.stop_overran(&slot.spec.id, STAGE_TWO);
            }
        }
    }

    /// Asks one task to stop. A running task keeps running until it ends;
    /// a waiting or parked one stops now, its pending restart dropped.
    fn stop(&mut self, index: usize) {
        if self.mark_stopping(index) {
            self.slots[index].stop.set();
        }
    }

    /// Marks one task stopping as far as the loop is concerned, without
    /// telling it: a waiting or parked task stops now, its pending restart
    /// dropped, and a running one's ending will be `Stopped`. Returns
    /// whether the task was still live, and so has a stop to be told.
    fn mark_stopping(&mut self, index: usize) -> bool {
        let slot = &mut self.slots[index];
        if matches!(slot.task.state, None | Some(TaskState::Stopped)) {
            return false;
        }
        // The ending carries no flag, so the table reads it from here:
        // every ending after a stop is `Stopped`.
        slot.task.stop_asked = true;
        self.apply(index, Event::StopAsked);
        true
    }

    fn is_running(&self, index: usize) -> bool {
        self.slots[index].task.state == Some(TaskState::Running)
    }

    /// Answers every stage whose tasks have all ended.
    fn settle_stages(&mut self) {
        let mut index = 0;
        while index < self.stages.len() {
            if self.stages[index]
                .tasks
                .iter()
                .any(|&task| self.is_running(task))
            {
                index += 1;
            } else {
                let _ = self.stages.swap_remove(index).reply.send(vec![]);
            }
        }
    }

    /// Aborts what is still running in every stage past its deadline.
    fn stage_deadlines(&mut self) {
        let now = Instant::now();
        let mut index = 0;
        while index < self.stages.len() {
            if self.stages[index].deadline > now {
                index += 1;
                continue;
            }
            let stage = self.stages.swap_remove(index);
            let mut aborted = vec![];
            for task in stage.tasks {
                if !self.is_running(task) {
                    continue;
                }
                let slot = &self.slots[task];
                if let Some(abort) = &slot.abort {
                    abort.abort();
                }
                aborted.push(slot.spec.id.clone());
            }
            let _ = stage.reply.send(aborted);
        }
    }

    fn restarts_due(&mut self) {
        let now = Instant::now();
        for index in 0..self.slots.len() {
            if self.slots[index].restart_at.is_some_and(|at| at <= now) {
                self.apply(index, Event::WaitRanOut);
            }
        }
    }

    fn ended(&mut self, joined: Result<(tokio::task::Id, Result<(), AdapterError>), JoinError>) {
        let (tokio_id, event) = match joined {
            Ok((id, Ok(()))) => (id, Event::ReturnedOk),
            Ok((id, Err(error))) => (id, Event::Failed(error)),
            Err(error) if error.is_panic() => (error.id(), Event::Panicked),
            // Only a stopped task is aborted, so this ending is `Stopped`.
            Err(error) => (
                error.id(),
                Event::Failed(AdapterError::Failed("aborted".into())),
            ),
        };
        let Some(index) = self.slots.iter().position(|slot| {
            slot.abort
                .as_ref()
                .is_some_and(|abort| abort.id() == tokio_id)
        }) else {
            return;
        };
        let slot = &mut self.slots[index];
        slot.abort = None;
        slot.task.failures = failures_after_run(slot.task.failures, slot.started_at.elapsed());
        // The run has been joined, so its future is gone; a clone it left
        // running is ended first, so none publishes after the exclusion.
        // Before the table's actions: a failure's line follows it.
        if let Some(state) = slot.state.take() {
            state.end();
        }
        self.effects.state.task_ended(&slot.spec.markets);
        self.apply(index, event);
        if self.slots[index].task.removed {
            self.removed_ended(index);
        }
        self.settle_stages();
    }

    /// Feeds one event to the state table and carries out its actions.
    fn apply(&mut self, index: usize, event: Event) {
        let from = self.slots[index].task.state;
        let outcome = match transition(&self.slots[index].task, &event) {
            Ok(outcome) => outcome,
            Err(unreachable) => {
                // The loop sends no event a task's state cannot take.
                debug_assert!(false, "{unreachable:?}");
                return;
            }
        };
        let restart_wait = outcome.actions.iter().find_map(|action| match action {
            Action::ScheduleRestart { failures } => Some(wait(*failures, (self.random)())),
            _ => None,
        });
        let error = match &event {
            Event::Failed(error) => Some(error.to_string()),
            _ => None,
        };
        // After a stop the table writes no line, and the note is dropped.
        let panic = match &event {
            Event::Panicked => self.slots[index].panic.take(),
            _ => None,
        };
        for action in &outcome.actions {
            let slot = &self.slots[index];
            match *action {
                Action::ExcludeMarkets => {
                    // A failure only: the store excluded the markets as the
                    // run ended, so a failed writer's storage goes down and
                    // the spec's failure call runs.
                    if slot.spec.kind == TaskKind::Writer {
                        self.storage.failed(&writer_failure(&event));
                    }
                    // The run has ended, so nothing of it still writes what
                    // this reads.
                    if let Some(on_failure) = slot.spec.on_failure.as_ref() {
                        on_failure();
                    }
                }
                Action::Log(line) => self.effects.log.write(&TaskLine {
                    id: slot.spec.id.clone(),
                    line,
                    error: error.clone(),
                    wait: restart_wait,
                    panic: panic.clone(),
                }),
                Action::ScheduleRestart { .. } => {
                    let at = Instant::now() + restart_wait.unwrap_or_default();
                    self.slots[index].restart_at = Some(at);
                }
                Action::SendTaskState {
                    from,
                    to,
                    error_kind,
                    failures,
                } => {
                    // A stop's ending goes to `Stopped` with no error kind,
                    // so it carries no failure, text or note, however the
                    // run ended. A panic is the one failure with no kind.
                    let failure = match (error_kind, &event) {
                        (Some(kind), _) => Some(TaskFailure::from(kind)),
                        (None, Event::Panicked) if to != TaskState::Stopped => {
                            Some(TaskFailure::Panicked)
                        }
                        _ => None,
                    };
                    let panicked = failure == Some(TaskFailure::Panicked);
                    self.effects.records.send(&TaskStateRecord {
                        id: slot.spec.id.clone(),
                        kind: slot.spec.kind,
                        from,
                        to,
                        failure,
                        error: error_kind.and(error.clone()),
                        panic: panic.clone().filter(|_| panicked),
                        failures,
                        at: UnixMicros::now(),
                    });
                }
                Action::Start => self.start(index),
            }
        }
        self.counters.moved(from, outcome.state);
        self.restart_total.record(&outcome);
        let restarts = self.restart_total.get();
        self.counters.restarts.store(restarts, Ordering::Relaxed);
        let slot = &mut self.slots[index];
        slot.task.state = Some(outcome.state);
        slot.task.failures = outcome.failures;
        if outcome.state != TaskState::Backoff {
            slot.restart_at = None;
        }
    }

    /// Calls the task's `run` inside a new spawned task, with its id and a
    /// fresh panic note slot as the current task, so a panic in `run` is
    /// a panic of the task and the hook notes it for this run alone.
    fn start(&mut self, index: usize) {
        let slot = &mut self.slots[index];
        let state = self.effects.state.writer(&slot.spec.markets);
        slot.state = Some(state.clone());
        let context = TaskContext {
            id: slot.spec.id.clone(),
            stop: slot.stop.clone(),
            topics: self.topics.clone(),
            state,
        };
        let run = Arc::clone(&slot.spec.run);
        slot.panic = NoteSlot::default();
        let id = slot.spec.id.clone();
        let panic = slot.panic.clone();
        let future = with_current_task(id, panic, async move { run(context).await });
        slot.abort = Some(self.running.spawn(future));
        slot.started_at = Instant::now();
    }
}

#[cfg(test)]
mod tests;
