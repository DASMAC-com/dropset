//! The node once setup is over: the `started` line, the supervisor's loop
//! with its heartbeat, and the stop. See `docs/node.md`, "Signals, the
//! stop and the exit codes".

use std::io;
use std::panic::{self, AssertUnwindSafe};
use std::process::{self, ExitCode};
use std::thread;
use std::time::Duration;

use signal_hook::consts::{SIGHUP, SIGINT, SIGTERM};
use signal_hook::iterator::Signals;
use tokio::sync::mpsc::{self, UnboundedReceiver};
use tokio::time::Instant;

use crate::health::HealthFile;
use crate::logger::{FatalError, Line, Logger, StopSignal, PANIC_EXIT_CODE};
use crate::pid_file::{PidFile, WriteError};
use crate::settings::{Module, Modules, Settings};
use crate::supervisor::heartbeat::Heartbeat;
use crate::supervisor::run_loop::{Handle, Supervisor};
use crate::supervisor::TaskKind;

/// A signal the node handles.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Signal {
    Stop(StopSignal),
    /// SIGHUP: caught, so it can never kill the node, and in this build
    /// it does nothing at all. The reload arrives with the manifest.
    Reload,
}

/// Installs the handlers for exactly SIGTERM, SIGINT and SIGHUP, and
/// returns the stream they arrive on. The stream ends only if the thread
/// reading the signals does.
pub fn install_signals() -> io::Result<UnboundedReceiver<Signal>> {
    let mut signals = Signals::new([SIGTERM, SIGINT, SIGHUP])?;
    let (sender, received) = mpsc::unbounded_channel();
    thread::Builder::new()
        .name("dropset-node-signals".into())
        .spawn(move || {
            let forward = panic::catch_unwind(AssertUnwindSafe(|| {
                for number in signals.forever() {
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
            // A panic here is outside every task, so the hook has already
            // written its `fatal` line, naming 101. The node ends with that
            // code at once, rather than running on and writing a second
            // `fatal` once it sees the stream end.
            if forward.is_err() {
                process::exit(i32::from(PANIC_EXIT_CODE));
            }
        })?;
    Ok(received)
}

/// Logs the `fatal` line for `error` and returns the exit status it names.
pub fn fatal(log: &Logger, error: FatalError) -> ExitCode {
    log.log(&Line::Fatal {
        error,
        location: None,
    });
    ExitCode::from(error.exit_code())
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
}

/// Writes `started`, runs the loop until a stop signal or the end of the
/// signal stream, then stops. The loop runs on throughout the stop, since
/// the stages reach the tasks through it; it returning at any point is
/// fatal.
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
    } = node;
    let started_at = Instant::now();
    log.log(&Line::Started {
        version,
        build,
        pid: std::process::id(),
        workers: settings.worker_threads() as u64,
    });
    let pid_file = match pid_file {
        Ok(file) => Some(file),
        Err(err) => {
            log.log(&Line::PidFileFailed {
                path: err.path.display().to_string(),
                error: err.error.to_string(),
            });
            None
        }
    };
    // Plain text until the event-lines design gives the `setting` line its
    // fields (docs/node.md, "What it prints").
    for line in settings.log_lines() {
        println!("{line}");
    }

    let heartbeat = Heartbeat::new(settings.heartbeat(), started_at);
    let supervised = supervisor
        .with_heartbeat(heartbeat)
        .with_health_file(HealthFile::new(settings.run_dir()))
        .run();
    tokio::pin!(supervised);
    let signal = tokio::select! {
        () = &mut supervised => return fatal(log, FatalError::SupervisorEnded),
        signal = next_stop(&mut signals) => signal,
    };
    tokio::select! {
        () = &mut supervised => return fatal(log, FatalError::SupervisorEnded),
        () = stop(log, &handle, settings.modules(), signal) => {}
    }
    if signal.is_none() {
        // The stream ended without a stop: the stages ran, but a host
        // reads exit 0 or `shutting down` as a clean stop. The pid file
        // stays, as on any fatal exit.
        return fatal(log, FatalError::SignalThreadEnded);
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
        records_unwritten: 0,
    });
    ExitCode::SUCCESS
}

/// The first stop signal, or `None` if the stream ends first.
async fn next_stop(signals: &mut UnboundedReceiver<Signal>) -> Option<StopSignal> {
    loop {
        match signals.recv().await? {
            Signal::Stop(signal) => return Some(signal),
            Signal::Reload => {}
        }
    }
}

/// The deadline of stage 1, execute and quote.
const STAGE_ONE: Duration = Duration::from_secs(15);
/// The deadline of stage 2, ingest, the refreshers and the sampler.
const STAGE_TWO: Duration = Duration::from_secs(2);
/// The whole stop, from the signal; stage 3, the writer, has what is left.
const STOP_LIMIT: Duration = Duration::from_secs(25);

/// The kinds each stage stops, in order. Execute and quote are not task
/// kinds yet, so stage 1 has none; with the `record` module off there is
/// no writer, and stage 3 has none.
fn stage_kinds(modules: &Modules) -> [Vec<TaskKind>; 3] {
    let writer = if modules.has(Module::Record) {
        vec![TaskKind::Writer]
    } else {
        vec![]
    };
    [
        vec![],
        vec![TaskKind::Ingest, TaskKind::Refresher, TaskKind::Sampler],
        writer,
    ]
}

/// Ends the heartbeat and the health file's timer, writes `stopping` for
/// a stop signal (the file stays, as at any exit), and runs the three
/// stages. A stage with no kinds takes no time and writes no line; in this
/// build no task is registered, so none does. Signals that arrive
/// meanwhile are not read: SIGHUP is ignored during the stop.
async fn stop(log: &Logger, handle: &Handle, modules: &Modules, signal: Option<StopSignal>) {
    let stop_started = Instant::now();
    // No beat, and no rewrite of the health file, may follow `stopping`.
    handle.end_heartbeat().await;
    if let Some(signal) = signal {
        log.log(&Line::Stopping { signal });
    }
    for (number, kinds) in (1..).zip(stage_kinds(modules)) {
        if kinds.is_empty() {
            continue;
        }
        let deadline = match number {
            1 => STAGE_ONE,
            2 => STAGE_TWO,
            _ => STOP_LIMIT.saturating_sub(stop_started.elapsed()),
        };
        let aborted = handle.stage(&kinds, deadline).await;
        if !aborted.is_empty() {
            log.log(&Line::ShutdownStageOverran {
                stage: number,
                tasks: aborted.iter().map(ToString::to_string).collect(),
                deadline_ms: u64::try_from(deadline.as_millis()).unwrap_or(u64::MAX),
            });
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The least valid settings with `DROPSET_NODE_ENABLE` set to `enable`.
    fn settings(enable: &str) -> Settings {
        let vars = [
            ("DROPSET_NODE_DB_HOST", "localhost"),
            ("DROPSET_NODE_DB_NAME", "dropset"),
            ("DROPSET_NODE_DB_PASSWORD", "local-only"),
            ("DROPSET_NODE_ENABLE", enable),
        ];
        Settings::from_env(vars.map(|(name, value)| (name.into(), value.into()))).unwrap()
    }

    #[test]
    fn stage_three_stops_the_writer_only_with_the_record_module() {
        let [one, two, three] = stage_kinds(settings("ingest,record").modules());
        assert!(one.is_empty());
        assert_eq!(
            two,
            [TaskKind::Ingest, TaskKind::Refresher, TaskKind::Sampler]
        );
        assert_eq!(three, [TaskKind::Writer]);
        let [_, _, three] = stage_kinds(settings("ingest").modules());
        assert!(three.is_empty());
    }

    #[test]
    fn the_stage_deadlines_fit_the_stop_limit() {
        assert!(STAGE_ONE + STAGE_TWO < STOP_LIMIT);
    }
}
