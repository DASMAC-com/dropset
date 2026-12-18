//! The supervisor: the task types, the state table and the restart wait
//! as pure code, and the loop that runs tasks on the async runtime,
//! feeding events to the table and carrying out the actions that come
//! back. See `docs/node/supervisor.md`.

pub mod backoff;
pub mod effects;
pub mod heartbeat;
pub mod panic_hook;
pub mod run_loop;
pub mod task;
pub mod transition;

use std::fmt;
use std::sync::Arc;

use crate::model::{AdapterError, ChainName, VenueId};

/// What a task does. Search, execute, quote and index are added by their
/// own designs; the heartbeat is the supervisor's own loop, not a task.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum TaskKind {
    Ingest,
    Refresher,
    Writer,
    Sampler,
    Retention,
}

impl TaskKind {
    /// The kind's text, the first part of every id of that kind.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Ingest => "ingest",
            Self::Refresher => "refresher",
            Self::Writer => "writer",
            Self::Sampler => "sampler",
            Self::Retention => "retention",
        }
    }

    /// Whether the node runs more than one task of this kind, so each
    /// needs a name. The writer, the sampler and the retention job are one
    /// task each.
    fn is_named(self) -> bool {
        matches!(self, Self::Ingest | Self::Refresher)
    }

    /// Whether a `Config` or `Auth` error parks a task of this kind. The
    /// writer retries its sink's errors itself, the sampler has none to
    /// return and the retention job's are all `Failed`, so none ever parks.
    fn can_park(self) -> bool {
        matches!(self, Self::Ingest | Self::Refresher)
    }
}

/// A task's id, `<kind>:<name>` (`ingest:kraken`), or the bare kind for a
/// kind with one task (`writer`). It names who is being talked to, never
/// how: a venue's websocket and its HTTPS calls live in its one task.
/// Cheap to clone into every log line. Ordered by its text, the id order a
/// manifest diff lists tasks in.
#[derive(Clone, Debug, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub struct TaskId(Arc<str>);

/// Why a kind and a name do not make an id.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[expect(
    clippy::enum_variant_names,
    reason = "each variant is a way the name is wrong"
)]
pub enum TaskIdError {
    /// An ingest task or a refresher was given no name, or an empty one.
    NameMissing(TaskKind),
    /// The writer or the sampler was given a name; each is one task.
    NameNotAllowed(TaskKind),
    /// The name is not 1 to 40 characters of a lower-case letter, then
    /// lower-case letters and digits with single hyphens between runs.
    NameMalformed(TaskKind),
}

/// The longest name a task id takes.
const NAME_MAX: usize = 40;

/// Whether `name` is a lower-case letter, then lower-case letters and
/// digits with single hyphens between runs, at most `NAME_MAX` long: the
/// shape of every venue id and chain name. So an id's one colon is the
/// one after its kind, which the loop's kind check reads.
fn is_task_name(name: &str) -> bool {
    name.len() <= NAME_MAX
        && name.starts_with(|c: char| c.is_ascii_lowercase())
        && name.split('-').all(|run| {
            !run.is_empty()
                && run
                    .chars()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit())
        })
}

impl TaskId {
    /// Builds the id from its kind and, for an ingest task or a refresher,
    /// its name: an ingest task's venue id from the manifest, or the
    /// chain's name for the one task an EVM chain's venues share. Nothing
    /// is lower-cased: a name outside the shape is refused, and a venue
    /// id's or chain name's text never is.
    pub fn new(kind: TaskKind, name: Option<&str>) -> Result<Self, TaskIdError> {
        match (kind.is_named(), name) {
            (true, Some(name)) if is_task_name(name) => {
                let text = format!("{}:{}", kind.as_str(), name);
                Ok(Self(text.into()))
            }
            (true, None | Some("")) => Err(TaskIdError::NameMissing(kind)),
            (true, Some(_)) => Err(TaskIdError::NameMalformed(kind)),
            (false, None) => Ok(Self(kind.as_str().into())),
            (false, Some(_)) => Err(TaskIdError::NameNotAllowed(kind)),
        }
    }

    /// The ingest task of one venue. A venue id always has a task name's
    /// shape, so this cannot fail.
    pub fn ingest_venue(venue: &VenueId) -> Self {
        Self::ingest(venue.as_str())
    }

    /// The one ingest task an EVM chain's venues share. A chain name always
    /// has a task name's shape, so this cannot fail.
    pub fn ingest_chain(chain: &ChainName) -> Self {
        Self::ingest(chain.as_str())
    }

    fn ingest(name: &str) -> Self {
        Self(format!("{}:{name}", TaskKind::Ingest.as_str()).into())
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
    /// The kind of the error a task's future returned. The supervisor
    /// reads one thing from it: whether it is `Config` or `Auth`, which
    /// parks. No task can declare anything fatal to the node; `Failed`
    /// means "this run cannot go on; start me again".
    pub fn of(error: &AdapterError) -> Self {
        match error {
            AdapterError::Config(_) => Self::Config,
            AdapterError::Auth(_) => Self::Auth,
            AdapterError::Failed(_) => Self::Failed,
        }
    }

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
    fn ids_read_kind_colon_name() {
        let id = TaskId::new(TaskKind::Ingest, Some("kraken")).unwrap();
        assert_eq!(id.as_str(), "ingest:kraken");
        let id = TaskId::new(TaskKind::Ingest, Some("uniswap-v3-base")).unwrap();
        assert_eq!(id.as_str(), "ingest:uniswap-v3-base");
        let id = TaskId::new(TaskKind::Refresher, Some("base")).unwrap();
        assert_eq!(id.to_string(), "refresher:base");
    }

    #[test]
    fn a_name_outside_the_shape_is_refused() {
        let malformed = Err(TaskIdError::NameMalformed(TaskKind::Ingest));
        let longest = format!("a{}", "1".repeat(NAME_MAX - 1));
        let too_long = format!("{longest}1");
        let refused = [
            "ingest:kraken",
            "kra ken",
            "Kraken",
            "1kraken",
            "uniswap--v3",
            "kraken-",
            "-kraken",
            too_long.as_str(),
        ];
        for name in refused {
            assert_eq!(
                TaskId::new(TaskKind::Ingest, Some(name)),
                malformed,
                "{name}"
            );
        }
        assert!(TaskId::new(TaskKind::Ingest, Some(&longest)).is_ok());
        assert!(TaskId::new(TaskKind::Ingest, Some("a")).is_ok());
    }

    #[test]
    fn a_venue_id_or_chain_name_is_never_refused() {
        let longest_chain = format!("a{}", "b".repeat(19));
        let venues = ["kraken", "aerodrome-base", "uniswap-v4-base"];
        for venue in venues {
            let venue = VenueId::parse(venue).unwrap();
            assert!(TaskId::new(TaskKind::Ingest, Some(venue.as_str())).is_ok());
        }
        let longest_venue = format!("uniswap-v3-{longest_chain}");
        let venue = VenueId::parse(&longest_venue).unwrap();
        assert!(TaskId::new(TaskKind::Ingest, Some(venue.as_str())).is_ok());
        let chain = ChainName::parse(&longest_chain).unwrap();
        assert!(TaskId::new(TaskKind::Refresher, Some(chain.as_str())).is_ok());
        assert_eq!(
            TaskId::ingest_venue(&venue),
            TaskId::new(TaskKind::Ingest, Some(venue.as_str())).unwrap()
        );
        assert_eq!(
            TaskId::ingest_chain(&chain),
            TaskId::new(TaskKind::Ingest, Some(chain.as_str())).unwrap()
        );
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
            (AdapterError::Config("c".into()), "config"),
            (AdapterError::Auth("a".into()), "auth"),
            (AdapterError::Failed("f".into()), "failed"),
        ];
        for (error, text) in texts {
            assert_eq!(ErrorKind::of(&error).as_str(), text);
            assert_eq!(error.to_string().len(), 1);
        }
        assert_eq!(ErrorKind::Returned.as_str(), "returned");
    }
}
