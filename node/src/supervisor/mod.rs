//! The supervisor: the task types, the state table and the restart wait
//! as pure code, and the loop that runs tasks on the async runtime,
//! feeding events to the table and carrying out the actions that come
//! back. See `docs/node.md`.

pub mod backoff;
pub mod effects;
pub mod heartbeat;
pub mod panic_hook;
pub mod run_loop;
pub mod task;
pub mod transition;

use std::fmt;
use std::sync::Arc;

/// What a task does. Search, execute, quote and index are added by their
/// own designs; the heartbeat is the supervisor's own loop, not a task.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum TaskKind {
    Ingest,
    Refresher,
    Writer,
    Sampler,
}

impl TaskKind {
    /// The kind's text, the first part of every id of that kind.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Ingest => "ingest",
            Self::Refresher => "refresher",
            Self::Writer => "writer",
            Self::Sampler => "sampler",
        }
    }

    /// Whether the node runs more than one task of this kind, so each
    /// needs a name. The writer and the sampler are one task each.
    fn is_named(self) -> bool {
        matches!(self, Self::Ingest | Self::Refresher)
    }

    /// Whether a `Config` or `Auth` error parks a task of this kind. The
    /// writer retries its sink's errors itself and the sampler has none
    /// to return, so neither ever parks.
    fn can_park(self) -> bool {
        matches!(self, Self::Ingest | Self::Refresher)
    }
}

/// A task's id, `<kind>:<name>` in lower case (`ingest:kraken`), or the
/// bare kind for a kind with one task (`writer`). It names who is being
/// talked to, never how: a venue's websocket and its HTTPS calls live in
/// its one task. Cheap to clone into every log line.
#[derive(Clone, Debug, Eq, Hash, PartialEq)]
pub struct TaskId(Arc<str>);

/// Why a kind and a name do not make an id.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum TaskIdError {
    /// An ingest task or a refresher was given no name, or an empty one.
    NameMissing(TaskKind),
    /// The writer or the sampler was given a name; each is one task.
    NameNotAllowed(TaskKind),
}

impl TaskId {
    /// Builds the id from its kind and, for an ingest task or a refresher,
    /// its name, lower-cased: an ingest task's venue id from the manifest, or
    /// the chain's name for the one task an EVM chain's venues share.
    pub fn new(kind: TaskKind, name: Option<&str>) -> Result<Self, TaskIdError> {
        match (kind.is_named(), name) {
            (true, Some(name)) if !name.is_empty() => {
                let text = format!("{}:{}", kind.as_str(), name.to_ascii_lowercase());
                Ok(Self(text.into()))
            }
            (true, _) => Err(TaskIdError::NameMissing(kind)),
            (false, None) => Ok(Self(kind.as_str().into())),
            (false, Some(_)) => Err(TaskIdError::NameNotAllowed(kind)),
        }
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl fmt::Display for TaskId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

/// Whether a task is meant to run for good or to finish once. Returning
/// `Ok` is a failure for the first and success for the second.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Runs {
    Forever,
    Once,
}

/// Where a task is. A task told to stop that has not yet ended still
/// counts as `Running`; there is no `Starting` and no `Stopping`.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum TaskState {
    /// Its future is spawned and has not ended.
    Running,
    /// It failed and a restart is scheduled.
    Backoff,
    /// It failed with `Config` or `Auth`; nothing restarts it but a
    /// reload or a node restart.
    Parked,
    /// It ended after a stop, was stopped while waiting or parked, or a
    /// run-once task finished. Final for that task.
    Stopped,
}

/// The error a task's future returns.
///
/// A stand-in until the core types build lands `AdapterError`, which
/// replaces it with the same three variants. The supervisor reads one
/// thing from it: whether it is `Config` or `Auth`, which parks. No task
/// can declare anything fatal to the node; `Failed` means "this run
/// cannot go on; start me again".
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum TaskError {
    Config(String),
    Auth(String),
    Failed(String),
}

impl TaskError {
    pub fn kind(&self) -> ErrorKind {
        match self {
            Self::Config(_) => ErrorKind::Config,
            Self::Auth(_) => ErrorKind::Auth,
            Self::Failed(_) => ErrorKind::Failed,
        }
    }

    /// The error's text, which goes to the log through the scrubber.
    pub fn text(&self) -> &str {
        match self {
            Self::Config(text) | Self::Auth(text) | Self::Failed(text) => text,
        }
    }
}

/// The `error_kind` a failure line and a task-state record show.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ErrorKind {
    Config,
    Auth,
    Failed,
    /// A task meant to run for good returned `Ok` without being told to
    /// stop.
    Returned,
}

impl ErrorKind {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Config => "config",
            Self::Auth => "auth",
            Self::Failed => "failed",
            Self::Returned => "returned",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ids_read_kind_colon_name_in_lower_case() {
        let id = TaskId::new(TaskKind::Ingest, Some("Kraken")).unwrap();
        assert_eq!(id.as_str(), "ingest:kraken");
        let id = TaskId::new(TaskKind::Refresher, Some("fees")).unwrap();
        assert_eq!(id.to_string(), "refresher:fees");
    }

    #[test]
    fn the_writer_and_the_sampler_have_no_name_part() {
        assert_eq!(
            TaskId::new(TaskKind::Writer, None).unwrap().as_str(),
            "writer"
        );
        assert_eq!(
            TaskId::new(TaskKind::Sampler, None).unwrap().as_str(),
            "sampler"
        );
    }

    #[test]
    fn a_name_the_kind_does_not_take_is_refused() {
        use TaskIdError::*;
        assert_eq!(
            TaskId::new(TaskKind::Ingest, None),
            Err(NameMissing(TaskKind::Ingest))
        );
        assert_eq!(
            TaskId::new(TaskKind::Refresher, Some("")),
            Err(NameMissing(TaskKind::Refresher))
        );
        assert_eq!(
            TaskId::new(TaskKind::Writer, Some("x")),
            Err(NameNotAllowed(TaskKind::Writer))
        );
    }

    #[test]
    fn error_kinds_read_as_their_log_text() {
        let texts = [
            (TaskError::Config("c".into()), "config"),
            (TaskError::Auth("a".into()), "auth"),
            (TaskError::Failed("f".into()), "failed"),
        ];
        for (error, text) in texts {
            assert_eq!(error.kind().as_str(), text);
            assert_eq!(error.text().len(), 1);
        }
        assert_eq!(ErrorKind::Returned.as_str(), "returned");
    }
}
