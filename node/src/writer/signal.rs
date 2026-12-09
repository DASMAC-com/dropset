//! The storage signal: whether a sink is taking the node's records. The
//! supervisor makes it once, at start, and it outlives every run of the
//! writer. Every task reads it through a [`StorageSignal`]; only the
//! writer, and the supervisor when the writer fails, move it, through
//! [`StorageMarks`]. The runtime publishes it, logs its changes and
//! reports it on the heartbeat, and nothing in the runtime stops or slows
//! on it.

use std::fmt;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use tokio::sync::watch;

use crate::logger::{Line, Logger};

/// Microseconds since the start of 1970, UTC. A stand-in until the core
/// numbers build lands its own, which replaces it.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct UnixMicros(pub u64);

impl UnixMicros {
    /// The gap from `earlier` to `self`, zero if `earlier` is the later.
    pub const fn since(self, earlier: UnixMicros) -> u64 {
        self.0.saturating_sub(earlier.0)
    }

    /// The wall clock now; a clock before 1970 reads as zero.
    pub fn now() -> UnixMicros {
        match SystemTime::now().duration_since(UNIX_EPOCH) {
            Ok(elapsed) => UnixMicros(u64::try_from(elapsed.as_micros()).unwrap_or(u64::MAX)),
            Err(_) => UnixMicros(0),
        }
    }
}

const MICROS_PER_SEC: u64 = 1_000_000;

/// `at` as the logger's time, which a line's `since` is written in.
fn wall(at: UnixMicros) -> SystemTime {
    UNIX_EPOCH + Duration::from_micros(at.0)
}

/// Whether storage is up.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Storage {
    /// The last write a sink answered was accepted.
    Up,
    /// Down since `since`: the run's start, if it has never been up, or
    /// else the first failed write of this outage.
    Down { since: UnixMicros },
}

impl Storage {
    /// Whole seconds down at `now`, or `None` when up: the heartbeat's
    /// `storage_down_secs`.
    pub fn down_secs(self, now: UnixMicros) -> Option<u64> {
        match self {
            Storage::Up => None,
            Storage::Down { since } => Some(now.since(since) / MICROS_PER_SEC),
        }
    }
}

/// How a task reads the signal. Cheap to clone; each clone sees changes
/// on its own.
#[derive(Clone, Debug)]
pub struct StorageSignal(watch::Receiver<Storage>);

impl StorageSignal {
    /// The state now.
    pub fn get(&self) -> Storage {
        *self.0.borrow()
    }

    /// Waits for the next change and returns the newest state: a slow
    /// reader sees only the latest. On a signal nothing can set any more
    /// it waits for good, so a reader's `select!` arm never spins.
    pub async fn changed(&mut self) -> Storage {
        if self.0.changed().await.is_err() {
            std::future::pending::<()>().await;
        }
        *self.0.borrow_and_update()
    }
}

/// Where the signal writes its `storage up` and `storage down` lines.
pub trait StorageLog: Send + Sync {
    fn write(&self, line: &Line);
}

impl StorageLog for Logger {
    fn write(&self, line: &Line) {
        self.log(line);
    }
}

/// Where the signal's times come from: the wall clock in the node, one
/// driven by the paused clock in a test.
pub type Clock = Arc<dyn Fn() -> UnixMicros + Send + Sync>;

/// What the supervisor makes the signal from.
#[derive(Clone)]
pub struct StorageSetup {
    /// The run's start, taken in setup just before `started`: the signal
    /// starts down since then. It stands in for the `at` of the run's
    /// `Node Started` record until records exist.
    pub started: UnixMicros,
    pub clock: Clock,
    pub log: Arc<dyn StorageLog>,
}

impl fmt::Debug for StorageSetup {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("StorageSetup")
            .field("started", &self.started)
            .finish_non_exhaustive()
    }
}

/// The signal's writing side, held by the supervisor and lent to the
/// writer. Cheap to clone; every clone moves the same signal.
#[derive(Clone)]
pub struct StorageMarks(Arc<Marks>);

struct Marks {
    /// Locked across each mark, so the lines come in the order the
    /// signal moved.
    state: Mutex<History>,
    sender: watch::Sender<Storage>,
    clock: Clock,
    log: Arc<dyn StorageLog>,
}

/// What a mark needs to know beyond the state now.
#[derive(Default)]
struct History {
    /// Up at least once this run.
    been_up: bool,
    /// The `storage down` line of a run never up has been written.
    never_up_logged: bool,
}

impl StorageMarks {
    /// The signal, down since `setup.started`.
    pub fn new(setup: StorageSetup) -> Self {
        let sender = watch::Sender::new(Storage::Down {
            since: setup.started,
        });
        Self(Arc::new(Marks {
            state: Mutex::new(History::default()),
            sender,
            clock: setup.clock,
            log: setup.log,
        }))
    }

    /// A new reader of the signal.
    pub fn signal(&self) -> StorageSignal {
        StorageSignal(self.0.sender.subscribe())
    }

    /// Whole seconds down now, on the signal's own clock, or `None` when
    /// up: what the heartbeat prints.
    pub fn down_secs(&self) -> Option<u64> {
        let storage = *self.0.sender.borrow();
        storage.down_secs((self.0.clock)())
    }

    /// A sink accepted a batch: up, and `storage up` if it was down.
    pub fn accepted(&self) {
        let marks = &self.0;
        let mut history = marks.state.lock().unwrap_or_else(PoisonError::into_inner);
        let Storage::Down { since } = *marks.sender.borrow() else {
            return;
        };
        let now = (marks.clock)();
        history.been_up = true;
        marks.sender.send_replace(Storage::Up);
        marks.log.write(&Line::StorageUp {
            down_secs: now.since(since) / MICROS_PER_SEC,
        });
    }

    /// A write failed as unavailable or timed out, or the writer task
    /// failed, with `error` its text. Up goes down, since now, with a
    /// `storage down` line. Down stays as it is, `since` unmoved; only the
    /// first failure of a run never up writes the line.
    pub fn failed(&self, error: &str) {
        let marks = &self.0;
        let mut history = marks.state.lock().unwrap_or_else(PoisonError::into_inner);
        let since = match *marks.sender.borrow() {
            Storage::Up => None,
            Storage::Down { since } => Some(since),
        };
        let since = match since {
            None => {
                let now = (marks.clock)();
                marks.sender.send_replace(Storage::Down { since: now });
                now
            }
            Some(since) if !history.been_up && !history.never_up_logged => {
                history.never_up_logged = true;
                since
            }
            Some(_) => return,
        };
        marks.log.write(&Line::StorageDown {
            error: error.to_owned(),
            since: wall(since),
        });
    }
}

impl fmt::Debug for StorageMarks {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_tuple("StorageMarks")
            .field(&*self.0.sender.borrow())
            .finish()
    }
}

#[cfg(test)]
pub(crate) mod fake {
    //! A clock on tokio's paused clock, and a log that keeps its lines.

    use tokio::time::Instant;

    use super::*;

    /// The paused clock's start, as a wall time: an arbitrary moment.
    pub const START: UnixMicros = UnixMicros(1_796_047_402_123_456);

    /// `secs` after `START`.
    pub fn at(secs: u64) -> UnixMicros {
        UnixMicros(START.0 + secs * MICROS_PER_SEC)
    }

    /// A clock reading `START` plus the paused clock's time since `origin`.
    pub fn clock(origin: Instant) -> Clock {
        Arc::new(move || {
            let elapsed = u64::try_from(origin.elapsed().as_micros()).unwrap_or(u64::MAX);
            UnixMicros(START.0 + elapsed)
        })
    }

    /// Keeps every line written; `lines` renders each as its `msg` and
    /// fields.
    #[derive(Clone, Default)]
    pub struct Kept(Arc<Mutex<Vec<Line>>>);

    impl Kept {
        pub fn lines(&self) -> Vec<String> {
            let lines = self.0.lock().unwrap();
            lines.iter().map(describe).collect()
        }
    }

    impl StorageLog for Kept {
        fn write(&self, line: &Line) {
            self.0.lock().unwrap().push(line.clone());
        }
    }

    /// A line as `<msg> <field>=<value> …`, the time as the logger
    /// writes it.
    fn describe(line: &Line) -> String {
        let rendered = crate::logger::render(line, UNIX_EPOCH);
        let value: serde_json::Value = serde_json::from_str(&rendered).unwrap();
        let fields: Vec<String> = line
            .fields()
            .iter()
            .map(|(name, _)| format!("{name}={}", value[name]))
            .collect();
        format!("{} {}", line.msg().as_str(), fields.join(" "))
    }

    /// The setup the tests make the signal from.
    pub fn setup(origin: Instant, log: &Kept) -> StorageSetup {
        StorageSetup {
            started: START,
            clock: clock(origin),
            log: Arc::new(log.clone()),
        }
    }
}

#[cfg(test)]
mod tests {
    use tokio::time::{advance, Instant};

    use super::fake::{at, setup, Kept, START};
    use super::*;

    const SECOND: Duration = Duration::from_secs(1);

    /// `since` as a `storage down` line writes it.
    fn since(secs: u64) -> String {
        let text = crate::logger::render(
            &Line::StorageDown {
                error: String::new(),
                since: wall(at(secs)),
            },
            UNIX_EPOCH,
        );
        let value: serde_json::Value = serde_json::from_str(&text).unwrap();
        value["since"].to_string()
    }

    fn marks() -> (StorageMarks, Kept) {
        let kept = Kept::default();
        (StorageMarks::new(setup(Instant::now(), &kept)), kept)
    }

    #[tokio::test(start_paused = true)]
    async fn it_starts_down_since_the_run_started() {
        let (marks, kept) = marks();
        advance(5 * SECOND).await;
        let signal = marks.signal();
        assert_eq!(signal.get(), Storage::Down { since: START });
        assert_eq!(signal.get().down_secs(at(5)), Some(5));
        assert!(kept.lines().is_empty());
    }

    #[tokio::test(start_paused = true)]
    async fn an_accept_brings_it_up_and_logs_how_long_it_was_down() {
        let (marks, kept) = marks();
        advance(3 * SECOND).await;
        marks.accepted();
        assert_eq!(marks.signal().get(), Storage::Up);
        assert_eq!(Storage::Up.down_secs(at(9)), None);
        // A second accept while up changes nothing and writes nothing.
        marks.accepted();
        assert_eq!(kept.lines(), ["storage up down_secs=3"]);
    }

    #[tokio::test(start_paused = true)]
    async fn a_failure_before_any_accept_logs_down_once_and_keeps_the_start() {
        let (marks, kept) = marks();
        advance(2 * SECOND).await;
        marks.failed("refused");
        advance(SECOND).await;
        marks.failed("refused again");
        assert_eq!(marks.signal().get(), Storage::Down { since: START });
        let line = format!("storage down error=\"refused\" since={}", since(0));
        assert_eq!(kept.lines(), [line]);
    }

    #[tokio::test(start_paused = true)]
    async fn an_outage_goes_down_at_its_first_failure_and_logs_once() {
        let (marks, kept) = marks();
        marks.accepted();
        advance(10 * SECOND).await;
        marks.failed("timed out");
        advance(4 * SECOND).await;
        marks.failed("timed out");
        assert_eq!(marks.signal().get(), Storage::Down { since: at(10) });
        advance(SECOND).await;
        marks.accepted();
        assert_eq!(
            kept.lines(),
            [
                "storage up down_secs=0".to_owned(),
                format!("storage down error=\"timed out\" since={}", since(10)),
                "storage up down_secs=5".to_owned(),
            ]
        );
        // The next outage logs again: every time it goes down.
        advance(SECOND).await;
        marks.failed("unavailable");
        assert_eq!(marks.signal().get(), Storage::Down { since: at(16) });
        assert_eq!(kept.lines().len(), 4);
    }

    #[tokio::test(start_paused = true)]
    async fn a_reader_waits_for_a_change_and_sees_only_the_latest() {
        let (marks, _) = marks();
        let mut signal = marks.signal();
        let reader = tokio::spawn(async move { signal.changed().await });
        tokio::task::yield_now().await;
        assert!(!reader.is_finished());
        marks.accepted();
        assert_eq!(reader.await.unwrap(), Storage::Up);

        let mut slow = marks.signal();
        advance(SECOND).await;
        marks.failed("down");
        marks.accepted();
        assert_eq!(slow.changed().await, Storage::Up);
    }

    #[tokio::test(start_paused = true)]
    async fn the_heartbeat_reading_counts_from_since_and_is_none_when_up() {
        let (marks, _) = marks();
        advance(90 * SECOND).await;
        assert_eq!(marks.down_secs(), Some(90));
        marks.accepted();
        assert_eq!(marks.down_secs(), None);
    }

    #[tokio::test(start_paused = true)]
    async fn a_reader_of_a_dropped_signal_never_wakes() {
        let (marks, _) = marks();
        let mut signal = marks.signal();
        drop(marks);
        assert_eq!(signal.get(), Storage::Down { since: START });
        let waited = tokio::time::timeout(60 * SECOND, signal.changed()).await;
        assert!(waited.is_err(), "a closed signal must not wake its reader");
    }
}
