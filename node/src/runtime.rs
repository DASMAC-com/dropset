//! The node once setup is over: the `started` line, the loaded manifest's
//! lines, the supervisor's loop with its heartbeat, the manifest reloads
//! and the stop. See `docs/node/writer.md`, "Signals, the stop and the exit
//! codes".

use std::cell::Cell;
use std::io;
use std::panic::{self, AssertUnwindSafe};
use std::process::ExitCode;
use std::sync::Arc;
use std::thread;
use std::time::Duration;

use signal_hook::consts::{SIGHUP, SIGINT, SIGTERM};
use signal_hook::iterator::Signals;
use tokio::sync::mpsc::error::TryRecvError;
use tokio::sync::mpsc::{self, UnboundedReceiver, UnboundedSender};
use tokio::time::Instant;

use crate::exit::Exit;
use crate::health::HealthFile;
use crate::load::beat::Load;
use crate::load::venue::VenueLoadReader;
use crate::logger::{FatalError, Line, Logger, StopSignal};
use crate::manifest::Manifest;
use crate::model::VenueId;
use crate::pid_file::{PidFile, WriteError};
use crate::settings::{Module, Modules, Settings};
use crate::solana::client::ChainWatch;
use crate::supervisor::heartbeat::{Heartbeat, ManifestMarks};
use crate::supervisor::run_loop::{Handle, Supervisor};
use crate::supervisor::{TaskId, TaskKind};
use crate::writer::run::WriterStop;
use reload::{Reloader, Reloading};

pub mod manifest;
pub mod reload;

/// What the signal thread sends the node.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Signal {
    Stop(StopSignal),
    /// SIGHUP: caught, so it can never kill the node; it reloads the
    /// manifest, and during the stop it is ignored.
    Reload,
    /// The signal thread panicked, outside every task, so the panic hook
    /// has written its `fatal` line. The stream ends just after this.
    ThreadPanicked,
}

/// Installs the handlers for exactly SIGTERM, SIGINT and SIGHUP, and
/// returns the stream they arrive on. The stream ends only if the thread
/// reading the signals does.
pub fn install_signals() -> io::Result<UnboundedReceiver<Signal>> {
    let mut signals = Signals::new([SIGTERM, SIGINT, SIGHUP])?;
    let (sender, received) = mpsc::unbounded_channel();
    thread::Builder::new()
        .name("dropset-node-signals".into())
        .spawn(move || forward(signals.forever(), &sender))?;
    Ok(received)
}

/// Sends each signal number in `numbers` on, until `numbers` ends or
/// nothing reads the stream. A panic while reading is sent on as
/// `ThreadPanicked`, so the node still runs its stop stages before it
/// exits with the panic's code, rather than ending at once.
fn forward(numbers: impl Iterator<Item = i32>, sender: &UnboundedSender<Signal>) {
    let forwarded = panic::catch_unwind(AssertUnwindSafe(|| {
        for number in numbers {
            let signal = match number {
                SIGTERM => Signal::Stop(StopSignal::Term),
                SIGINT => Signal::Stop(StopSignal::Int),
                _ => Signal::Reload,
            };
            if sender.send(signal).is_err() {
                return;
            }
        }
    }));
    if forwarded.is_err() {
        let _ = sender.send(Signal::ThreadPanicked);
    }
}

/// Logs the `fatal` line for `error` and returns the exit status it names.
pub fn fatal(log: &Logger, error: FatalError) -> ExitCode {
    log.log(&Line::Fatal {
        error,
        location: None,
    });
    error.exit().into()
}

/// What the running node needs from setup.
pub struct Node<'a> {
    pub log: &'a Logger,
    pub settings: &'a Settings,
    pub version: &'static str,
    pub build: &'static str,
    pub supervisor: Supervisor,
    pub handle: Handle,
    pub signals: UnboundedReceiver<Signal>,
    /// Written in setup; a failure is logged just after `started`.
    pub pid_file: Result<PidFile, WriteError>,
    /// The queue's sending side, closed in stage 3, and the count of what
    /// the writer did not store.
    pub writer: WriterStop,
    /// Loaded in setup and already handed on; its lines are printed just
    /// after the settings'.
    pub manifest: Arc<Manifest>,
    /// Each venue's reading side of the state store's load counters, in
    /// the manifest's order, for the heartbeat's venue lines.
    pub venues: Vec<(VenueId, VenueLoadReader)>,
    /// Each chain's stream, for the heartbeat's chain lines.
    pub chains: Vec<ChainWatch>,
    /// How a SIGHUP loads and hands on the manifest.
    pub reloader: Reloader,
    /// The ingest tasks setup built none for, whose lines follow the
    /// manifest's.
    pub not_built: Vec<TaskId>,
}

/// What the exit follows: what started the stop, or a panic of the
/// signal thread during it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Cause {
    /// SIGTERM or SIGINT: `stopping`, then `shutting down` and exit 0.
    Signal(StopSignal),
    /// The signal stream ended, so the node can no longer be told to
    /// stop: no `stopping`, and `fatal` as the last line, exit 1.
    StreamEnded,
    /// The signal thread panicked: no `stopping` when this starts the
    /// stop, and no line after the stages, the hook's `fatal` standing
    /// for the exit with 101.
    ThreadPanicked,
}

impl Cause {
    /// The cause `received` names, if any: `None`, the stream's end, is
    /// `StreamEnded`, and SIGHUP is no cause.
    fn of(received: Option<Signal>) -> Option<Cause> {
        match received {
            None => Some(Cause::StreamEnded),
            Some(Signal::Stop(signal)) => Some(Cause::Signal(signal)),
            Some(Signal::Reload) => None,
            Some(Signal::ThreadPanicked) => Some(Cause::ThreadPanicked),
        }
    }
}

/// Writes `started`, runs the loop and the reloads until a stop signal or
/// the end of the signal stream, then stops. A stop already waiting when
/// setup is over abandons the start: no `started`, and the loop never runs,
/// so there is nothing to stop. A SIGHUP that came during setup reloads
/// just after the start, since the start's load may have begun before a
/// change was committed. The loop runs on throughout the stop, since the
/// stages reach the tasks through it; it returning at any point is fatal.
pub async fn run(node: Node<'_>) -> ExitCode {
    let Node {
        log,
        settings,
        version,
        build,
        supervisor,
        handle,
        mut signals,
        pid_file,
        writer,
        manifest,
        venues,
        chains,
        reloader,
        not_built,
    } = node;
    let (waiting, hung_up) = waiting_cause(&mut signals);
    if let Some(cause) = waiting {
        let pid_file = logged_pid_file(log, pid_file);
        if let Cause::Signal(signal) = cause {
            log.log(&Line::Stopping { signal });
        }
        return last_acts(log, cause, pid_file, writer.unwritten().await);
    }
    let started_at = Instant::now();
    log.log(&Line::Started {
        version,
        build,
        pid: std::process::id(),
        workers: settings.worker_threads() as u64,
    });
    let pid_file = logged_pid_file(log, pid_file);
    for line in settings.log_lines() {
        log.log(&line);
    }
    manifest::print_loaded(log, settings, &manifest);
    reload::not_built_lines(log, &not_built);

    // Every venue the store holds, and the queue.
    let queue_bound = u64::try_from(settings.queue_bytes()).unwrap_or(u64::MAX);
    let load = Load::new(venues, queue_bound).with_inbox(reloader.handoff.venues.clone());
    let marks = Arc::new(ManifestMarks::new(manifest.revision));
    let heartbeat = Heartbeat::new(settings.heartbeat(), started_at)
        .with_load(load)
        .with_chains(chains)
        .with_manifest(Arc::clone(&marks));
    let supervised = supervisor
        .with_heartbeat(heartbeat)
        .with_health_file(HealthFile::new(settings.run_dir()))
        .run();
    tokio::pin!(supervised);
    let reloading = Reloading {
        log,
        settings,
        handle: &handle,
        reloader: &reloader,
        marks: &marks,
    };
    let cause = tokio::select! {
        () = &mut supervised => return fatal(log, FatalError::SupervisorEnded),
        cause = reloading.serve(manifest, &mut signals, hung_up) => cause,
    };
    let cause = tokio::select! {
        () = &mut supervised => return fatal(log, FatalError::SupervisorEnded),
        cause = stop(log, &handle, settings.modules(), &writer, cause, &mut signals) => cause,
    };
    // Counted once the writer has ended: stage 3 has waited for it, and an
    // aborted one is waited for here.
    let unwritten = writer.unwritten().await;
    last_acts(log, cause, pid_file, unwritten)
}

/// The pid file, its failure logged.
pub fn logged_pid_file(log: &Logger, pid_file: Result<PidFile, WriteError>) -> Option<PidFile> {
    match pid_file {
        Ok(file) => Some(file),
        Err(err) => {
            log.log(&Line::PidFileFailed {
                path: err.path.display().to_string(),
                error: err.error.to_string(),
            });
            None
        }
    }
}

/// A cause already waiting on the stream, without waiting for one, and
/// whether a SIGHUP was among what was read.
fn waiting_cause(signals: &mut UnboundedReceiver<Signal>) -> (Option<Cause>, bool) {
    let mut hung_up = false;
    loop {
        let received = match signals.try_recv() {
            Ok(signal) => Some(signal),
            Err(TryRecvError::Empty) => return (None, hung_up),
            Err(TryRecvError::Disconnected) => None,
        };
        match Cause::of(received) {
            Some(cause) => return (Some(cause), hung_up),
            None => hung_up = true,
        }
    }
}

/// After the stages: the exit the cause names. Only a stop on a signal
/// removes the pid file (the last act before the last line) and writes
/// `shutting down`, with the `unwritten` records; on any other exit the
/// file stays.
fn last_acts(log: &Logger, cause: Cause, pid_file: Option<PidFile>, unwritten: u64) -> ExitCode {
    match cause {
        Cause::Signal(_) => {}
        // A host reads exit 0 or `shutting down` as a clean stop.
        Cause::StreamEnded => return fatal(log, FatalError::SignalThreadEnded),
        // The hook's `fatal` line is already written, naming this code.
        Cause::ThreadPanicked => return Exit::Panic.into(),
    }
    // Removed just before `shutting down`, so that line stays the last one
    // logged. A failed removal changes no exit code.
    if let Some(file) = pid_file {
        let path = file.path().display().to_string();
        if let Err(err) = file.remove() {
            log.log(&Line::PidFileRemovalFailed {
                path,
                error: err.to_string(),
            });
        }
    }
    log.log(&Line::ShuttingDown {
        records_unwritten: unwritten,
    });
    Exit::Done.into()
}

/// The deadline of stage 1, execute and quote.
const STAGE_ONE: Duration = Duration::from_secs(15);
/// The deadline of stage 2, ingest, the refreshers and the sampler; also
/// what a task a plan stops has before it is aborted.
pub(crate) const STAGE_TWO: Duration = Duration::from_secs(2);
/// The whole stop, from the signal; stage 3, the writer, has what is left.
const STOP_LIMIT: Duration = Duration::from_secs(25);

/// The kinds each stage stops, in order. Execute and quote are not task
/// kinds yet, so stage 1 has none; with the `record` module off there is
/// no writer and no retention job, and stage 3 has none.
fn stage_kinds(modules: &Modules) -> [Vec<TaskKind>; 3] {
    let record = modules.has(Module::Record);
    let mut two = vec![TaskKind::Ingest, TaskKind::Refresher, TaskKind::Sampler];
    if record {
        two.push(TaskKind::Retention);
    }
    let writer = if record {
        vec![TaskKind::Writer]
    } else {
        vec![]
    };
    [vec![], two, writer]
}

/// The stop, its clock started now, as `cause` is received: puts the loop
/// into its stop (no beat, no health file write and no restart after
/// this), writes `stopping` for a stop signal, and runs the three stages.
/// Meanwhile the stream is still read: every further stop signal is
/// ignored, the first such repeat logged as `stop already in progress`;
/// SIGHUP is ignored with no line; a panic of the signal thread, even one
/// waiting as the last stage ends, changes only the exit. Returns the
/// cause the exit follows.
async fn stop(
    log: &Logger,
    handle: &Handle,
    modules: &Modules,
    writer: &WriterStop,
    mut cause: Cause,
    signals: &mut UnboundedReceiver<Signal>,
) -> Cause {
    let clock = Instant::now();
    let stage = Cell::new(1);
    handle.begin_stop().await;
    if let Cause::Signal(signal) = cause {
        log.log(&Line::Stopping { signal });
    }
    let stages = stages(log, handle, modules, writer, clock, &stage);
    tokio::pin!(stages);
    // An ended stream has nothing more to send.
    let mut listening = cause != Cause::StreamEnded;
    let mut repeat_logged = false;
    loop {
        tokio::select! {
            () = &mut stages => {
                // The branches are picked at random, so a panic already
                // waiting may have lost to the stages' end: the hook has
                // named 101, and the exit must follow it.
                while let Ok(received) = signals.try_recv() {
                    if received == Signal::ThreadPanicked {
                        cause = Cause::ThreadPanicked;
                    }
                }
                return cause;
            }
            received = signals.recv(), if listening => match received {
                Some(Signal::Stop(_)) if !repeat_logged => {
                    repeat_logged = true;
                    log.log(&Line::StopAlreadyInProgress {
                        stage: stage.get(),
                        remaining_ms: millis(STOP_LIMIT.saturating_sub(clock.elapsed())),
                    });
                }
                Some(Signal::Stop(_) | Signal::Reload) => {}
                Some(Signal::ThreadPanicked) => cause = Cause::ThreadPanicked,
                None => listening = false,
            },
        }
    }
}

/// Runs the three stages in order, each number set in `current` as it
/// starts. A stage with no kinds takes no time and writes no line.
async fn stages(
    log: &Logger,
    handle: &Handle,
    modules: &Modules,
    writer: &WriterStop,
    clock: Instant,
    current: &Cell<u64>,
) {
    for (number, kinds) in (1..).zip(stage_kinds(modules)) {
        current.set(number);
        if kinds.is_empty() {
            continue;
        }
        let deadline = match number {
            1 => STAGE_ONE,
            2 => STAGE_TWO,
            // Before the writer is waited for: `Node Stopped` is sent and
            // the queue's sending side closed, which is the writer's stop.
            _ => {
                writer.close();
                STOP_LIMIT.saturating_sub(clock.elapsed())
            }
        };
        let aborted = handle.stage(&kinds, deadline).await;
        if !aborted.is_empty() {
            log.log(&Line::ShutdownStageOverran {
                stage: number,
                tasks: aborted.iter().map(ToString::to_string).collect(),
                deadline_ms: millis(deadline),
            });
        }
    }
}

/// A duration in whole milliseconds, as the stop's lines carry it; one
/// too long for 64 bits reads as the largest.
pub(crate) fn millis(duration: Duration) -> u64 {
    u64::try_from(duration.as_millis()).unwrap_or(u64::MAX)
}

#[cfg(test)]
mod tests;
