//! The node's one list of lines. A line is added here, with a fixture in
//! `fixtures/` and a row in the table in `docs/node.md`; the tests hold the
//! three together. A line whose event does not exist yet is listed here
//! with its fixture, and first written by the build that creates its
//! event.

use super::{Level, Value};

/// Every line the node writes, with its fields.
#[derive(Clone, Debug)]
pub enum Line {
    /// Once, when setup is over: the first line of every run that gets
    /// that far.
    Started {
        version: &'static str,
        build: &'static str,
        pid: u32,
        /// The async runtime's worker threads, the setting's value.
        workers: u64,
    },
    /// At each heartbeat, from the supervisor's loop.
    Heartbeat(Beat),
    /// Once, when the first stop signal arrives, before the first stage.
    Stopping { signal: StopSignal },
    /// A stop stage passed its deadline and its tasks were aborted.
    ShutdownStageOverran {
        /// 1, 2 or 3.
        stage: u64,
        /// The ids of the tasks aborted.
        tasks: Vec<String>,
        deadline_ms: u64,
    },
    /// Just after `started`, when the pid file could not be written; the
    /// node runs on without it. `error` is the system's text for the
    /// failure, which names no secret.
    PidFileFailed { path: String, error: String },
    /// Just before `shutting down`, when the pid file could not be removed;
    /// the exit status is unchanged.
    PidFileRemovalFailed { path: String, error: String },
    /// The last line of a clean stop, before exit status 0.
    ShuttingDown {
        /// Records still queued at exit: always 0 until there is a queue.
        records_unwritten: u64,
    },
    /// The last line of a failed run, which then exits with the code the
    /// line names.
    Fatal {
        error: FatalError,
        /// `file:line:column`, only for a panic outside every task.
        location: Option<String>,
    },
    /// A second stop signal arrived during the stop, which goes on.
    #[cfg_attr(
        not(test),
        expect(dead_code, reason = "written once a stop can take time")
    )]
    StopAlreadyInProgress { stage: u64, remaining_ms: u64 },
    /// The health file could not be written.
    #[cfg_attr(not(test), expect(dead_code, reason = "written by the health file"))]
    HealthFileFailed { path: String, error: String },
}

/// One heartbeat's numbers. A count with no ending covers the time since
/// the previous beat; one ending `_total` covers the time since start.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Beat {
    /// The beat's number, from 0.
    pub n: u64,
    /// Whole seconds since `started`, rounded down.
    pub uptime_secs: u64,
    /// Milliseconds since the previous beat, or since `started` on beat 0.
    pub interval_ms: u64,
    pub running: u64,
    pub backoff: u64,
    pub parked: u64,
    pub restarts: u64,
    pub restarts_total: u64,
}

/// The two signals that stop the node.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StopSignal {
    Term,
    Int,
}

impl StopSignal {
    pub fn as_str(self) -> &'static str {
        match self {
            StopSignal::Term => "SIGTERM",
            StopSignal::Int => "SIGINT",
        }
    }
}

/// The failures that end the node with a `fatal` line. Each one's text is
/// the node's own wording, from the name of the step that failed, never an
/// error's description: no library or system text reaches the line.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FatalError {
    /// The stop and reload signal handlers could not be installed.
    SignalHandler,
    /// The async runtime could not be built.
    Runtime,
    /// The signal stream ended without a stop signal.
    SignalThreadEnded,
    /// The supervisor's loop returned while the node was running.
    SupervisorEnded,
    /// A panic outside every supervised task, which the panic hook writes.
    Panic,
}

/// The exit status of a failure of setup, before `started`.
pub const SETUP_EXIT_CODE: u8 = 2;

/// The exit status Rust gives a process whose `main` panicked.
pub const PANIC_EXIT_CODE: u8 = 101;

impl FatalError {
    pub fn text(self) -> &'static str {
        match self {
            FatalError::SignalHandler => "cannot install the signal handler",
            FatalError::Runtime => "cannot build the async runtime",
            FatalError::SignalThreadEnded => "the signal thread ended unexpectedly",
            FatalError::SupervisorEnded => "the supervisor loop ended unexpectedly",
            FatalError::Panic => "panicked outside any task",
        }
    }

    /// The exit status the node ends with; the line names it too: 2 for
    /// setup, 1 for the runtime's own machinery, 101 for a panic.
    pub fn exit_code(self) -> u8 {
        match self {
            FatalError::SignalHandler | FatalError::Runtime => SETUP_EXIT_CODE,
            FatalError::SignalThreadEnded | FatalError::SupervisorEnded => 1,
            FatalError::Panic => PANIC_EXIT_CODE,
        }
    }
}

/// Declares `Msg` and its full list from one table, so no `msg` can exist
/// outside the list the tests walk.
macro_rules! msgs {
    ($($variant:ident => $name:literal,)*) => {
        /// A line's `msg`, the name it is known by: unique across the node,
        /// and never renamed or reused.
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        pub enum Msg {
            $($variant,)*
        }

        impl Msg {
            /// Every `msg`, in the order `docs/node.md` tables them.
            #[cfg(test)]
            pub const ALL: &[Msg] = &[$(Msg::$variant,)*];

            pub fn as_str(self) -> &'static str {
                match self {
                    $(Msg::$variant => $name,)*
                }
            }
        }
    };
}

msgs! {
    Started => "started",
    Heartbeat => "heartbeat",
    Stopping => "stopping",
    ShutdownStageOverran => "shutdown stage overran",
    PidFileFailed => "pid file failed",
    PidFileRemovalFailed => "pid file removal failed",
    ShuttingDown => "shutting down",
    Fatal => "fatal",
    StopAlreadyInProgress => "stop already in progress",
    HealthFileFailed => "health file failed",
}

impl Line {
    pub fn msg(&self) -> Msg {
        match self {
            Line::Started { .. } => Msg::Started,
            Line::Heartbeat(_) => Msg::Heartbeat,
            Line::Stopping { .. } => Msg::Stopping,
            Line::ShutdownStageOverran { .. } => Msg::ShutdownStageOverran,
            Line::PidFileFailed { .. } => Msg::PidFileFailed,
            Line::PidFileRemovalFailed { .. } => Msg::PidFileRemovalFailed,
            Line::ShuttingDown { .. } => Msg::ShuttingDown,
            Line::Fatal { .. } => Msg::Fatal,
            Line::StopAlreadyInProgress { .. } => Msg::StopAlreadyInProgress,
            Line::HealthFileFailed { .. } => Msg::HealthFileFailed,
        }
    }

    pub fn level(&self) -> Level {
        match self {
            Line::Started { .. }
            | Line::Heartbeat(_)
            | Line::Stopping { .. }
            | Line::ShuttingDown { .. }
            | Line::StopAlreadyInProgress { .. } => Level::Info,
            Line::ShutdownStageOverran { .. }
            | Line::PidFileFailed { .. }
            | Line::PidFileRemovalFailed { .. }
            | Line::HealthFileFailed { .. } => Level::Warn,
            Line::Fatal { .. } => Level::Error,
        }
    }

    /// The line's own fields after `ts`, `level` and `msg`, in their fixed
    /// order. A field added later goes last.
    pub fn fields(&self) -> Vec<(&'static str, Value)> {
        let number = Value::Number;
        let text = |text: &str| Value::Text(text.to_owned());
        match self {
            Line::Started {
                version,
                build,
                pid,
                workers,
            } => vec![
                ("version", text(version)),
                ("build", text(build)),
                ("pid", number(u64::from(*pid))),
                ("workers", number(*workers)),
            ],
            Line::Heartbeat(beat) => vec![
                ("n", number(beat.n)),
                ("uptime_secs", number(beat.uptime_secs)),
                ("interval_ms", number(beat.interval_ms)),
                (
                    "tasks",
                    Value::Counts(vec![
                        ("running", beat.running),
                        ("backoff", beat.backoff),
                        ("parked", beat.parked),
                    ]),
                ),
                ("restarts", number(beat.restarts)),
                ("restarts_total", number(beat.restarts_total)),
            ],
            Line::Stopping { signal } => vec![("signal", text(signal.as_str()))],
            Line::ShutdownStageOverran {
                stage,
                tasks,
                deadline_ms,
            } => vec![
                ("stage", number(*stage)),
                ("tasks", Value::List(tasks.clone())),
                ("deadline_ms", number(*deadline_ms)),
            ],
            Line::ShuttingDown { records_unwritten } => {
                vec![("records_unwritten", number(*records_unwritten))]
            }
            Line::Fatal { error, location } => {
                let mut fields = vec![("error", text(error.text()))];
                if let Some(location) = location {
                    fields.push(("location", text(location)));
                }
                fields.push(("exit_code", number(u64::from(error.exit_code()))));
                fields
            }
            Line::StopAlreadyInProgress {
                stage,
                remaining_ms,
            } => vec![
                ("stage", number(*stage)),
                ("remaining_ms", number(*remaining_ms)),
            ],
            Line::PidFileFailed { path, error }
            | Line::PidFileRemovalFailed { path, error }
            | Line::HealthFileFailed { path, error } => {
                vec![("path", text(path)), ("error", text(error))]
            }
        }
    }
}
