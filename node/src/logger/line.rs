//! The node's one list of lines. A line is added here, with a fixture in
//! `fixtures/` and a row in the table in `docs/node.md`, in the PR whose
//! code first writes it; the tests hold the three together.

use super::{Level, Value};

/// Every line the node writes, with its fields.
#[derive(Clone, Debug)]
pub enum Line {
    /// Once, after the settings have validated and the signal handlers are
    /// in: the first line of every run that gets that far.
    Started {
        version: &'static str,
        build: &'static str,
        pid: u32,
    },
    /// At each heartbeat period; `n` counts the beats from 1.
    Heartbeat { n: u64 },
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
    Fatal { error: FatalError },
}

/// The failures that end the node with a `fatal` line. Each one's text is
/// the node's own wording, from the name of the step that failed, never an
/// error's description: no library or system text reaches the line.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FatalError {
    /// The terminate and interrupt handlers could not be installed.
    SignalHandler,
    /// The signal thread ended without a signal, which is not a clean stop.
    SignalThreadEnded,
}

impl FatalError {
    pub fn text(self) -> &'static str {
        match self {
            FatalError::SignalHandler => "cannot install the signal handler",
            FatalError::SignalThreadEnded => "the signal thread ended unexpectedly",
        }
    }

    /// The exit status the node ends with; the line names it too.
    pub fn exit_code(self) -> u8 {
        match self {
            FatalError::SignalHandler | FatalError::SignalThreadEnded => 1,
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
    PidFileFailed => "pid file failed",
    PidFileRemovalFailed => "pid file removal failed",
    ShuttingDown => "shutting down",
    Fatal => "fatal",
}

impl Line {
    pub fn msg(&self) -> Msg {
        match self {
            Line::Started { .. } => Msg::Started,
            Line::Heartbeat { .. } => Msg::Heartbeat,
            Line::PidFileFailed { .. } => Msg::PidFileFailed,
            Line::PidFileRemovalFailed { .. } => Msg::PidFileRemovalFailed,
            Line::ShuttingDown { .. } => Msg::ShuttingDown,
            Line::Fatal { .. } => Msg::Fatal,
        }
    }

    pub fn level(&self) -> Level {
        match self {
            Line::Started { .. } | Line::Heartbeat { .. } | Line::ShuttingDown { .. } => {
                Level::Info
            }
            Line::PidFileFailed { .. } | Line::PidFileRemovalFailed { .. } => Level::Warn,
            Line::Fatal { .. } => Level::Error,
        }
    }

    /// The line's own fields after `ts`, `level` and `msg`, in their fixed
    /// order. A field added later goes last.
    pub fn fields(&self) -> Vec<(&'static str, Value)> {
        match self {
            Line::Started {
                version,
                build,
                pid,
            } => vec![
                ("version", Value::Text((*version).to_owned())),
                ("build", Value::Text((*build).to_owned())),
                ("pid", Value::Number(u64::from(*pid))),
            ],
            Line::Heartbeat { n } => vec![("n", Value::Number(*n))],
            Line::PidFileFailed { path, error } | Line::PidFileRemovalFailed { path, error } => {
                vec![
                    ("path", Value::Text(path.clone())),
                    ("error", Value::Text(error.clone())),
                ]
            }
            Line::ShuttingDown { records_unwritten } => {
                vec![("records_unwritten", Value::Number(*records_unwritten))]
            }
            Line::Fatal { error } => vec![
                ("error", Value::Text(error.text().to_owned())),
                ("exit_code", Value::Number(u64::from(error.exit_code()))),
            ],
        }
    }
}
