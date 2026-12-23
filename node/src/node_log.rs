//! The supervisor's effects as the node runs them: its heartbeat, its
//! `task …`, `health file failed` and `task stop overran` lines and the
//! panic hook's `fatal` line go to the node's logger. Its task-state
//! records are built and sent by `QueueTaskState`, which setup wires with
//! the task-state table; until then they are not sent. The writer, the one
//! task kind registered, owns no market and returns only at a stop, so
//! nothing excludes a market, its only `task …` line is `task panicked`,
//! and nothing yet asks the plan whose abort writes `task stop overran`.
//! Each arrives with the code that needs it. Setup also builds the state
//! store, over the loaded manifest's markets.

use std::sync::Arc;
use std::time::Duration;

use crate::health::WriteFailed;
use crate::load::venue::{venue_load, VenueLoad, VenueLoadReader};
use crate::logger::{Beat, FatalError, Line, Logger};
use crate::manifest::Manifest;
use crate::model::MarketId;
use crate::model::UnixMicros;
use crate::model::VenueId;
use crate::records::{self, QueueReceiver, Record, RecordSender, RecordsLog};
use crate::state::StateStore;
use crate::supervisor::effects::{
    Effects, FatalLine, TaskLine, TaskLog, TaskStateRecord, TaskStateSender,
};
use crate::supervisor::panic_hook;
use crate::supervisor::transition::LogLine;
use crate::supervisor::TaskId;
use crate::writer::{StorageLog, StorageSetup, WriterFigures};

/// The supervisor's and the panic hook's lines, on the node's logger.
///
/// The hook may call `fatal` for a panic inside the logger itself, on the
/// thread that is mid-write. The logger drops a line asked for from
/// inside a write, so that call neither waits on the lock the write holds
/// nor reports a panic the logger then catches as fatal.
///
/// The second field is the scrubber run on a returned error's text before
/// it reaches a line: `scrub`, or a test's own.
pub struct NodeLog(Arc<Logger>, fn(&str) -> String);

impl NodeLog {
    pub fn new(log: Arc<Logger>) -> Self {
        Self(log, scrub)
    }

    #[cfg(test)]
    fn with_scrub(log: Arc<Logger>, scrub: fn(&str) -> String) -> Self {
        Self(log, scrub)
    }
}

/// `text` as a field's value, left out when there is nothing in it.
fn kept(text: String) -> Option<String> {
    (!text.is_empty()).then_some(text)
}

/// Where a panic happened, `file:line:column`, as every line and record
/// shows it.
fn place(at: &panic_hook::PanicLocation) -> String {
    format!("{}:{}:{}", at.file, at.line, at.column)
}

fn millis(wait: Duration) -> u64 {
    u64::try_from(wait.as_millis()).unwrap_or(u64::MAX)
}

impl TaskLog for NodeLog {
    /// The loop's `task …` line. The raw error text is scrubbed here and
    /// cut by the logger; a panic's message arrives scrubbed and cut by
    /// the hook. Neither is ever formatted with `Debug`.
    fn write(&mut self, task_line: &TaskLine) {
        let task = task_line.id.to_string();
        let error = || task_line.error.as_deref().map(self.1).and_then(kept);
        let restart_in_ms = task_line.wait.map(millis);
        let line = match task_line.line {
            LogLine::Failed {
                error_kind,
                failures,
            } => Line::TaskFailed {
                task,
                error_kind,
                error: error(),
                failures,
                restart_in_ms,
            },
            LogLine::Panicked { failures } => {
                let note = task_line.panic.as_ref();
                Line::TaskPanicked {
                    task,
                    location: note.and_then(|note| note.location.as_ref()).map(place),
                    message: note.map(|note| note.message.clone()).and_then(kept),
                    failures,
                    restart_in_ms,
                }
            }
            LogLine::Restarted { failures } => Line::TaskRestarted { task, failures },
            LogLine::Parked {
                error_kind,
                failures,
            } => Line::TaskParked {
                task,
                error_kind,
                error: error(),
                failures,
            },
            LogLine::Finished => Line::TaskFinished { task },
        };
        self.0.log(&line);
    }

    fn heartbeat(&mut self, beat: &Beat) {
        self.0.log(&Line::Heartbeat(*beat));
    }

    fn load_line(&mut self, line: &Line) {
        self.0.log(line);
    }

    fn health_file_failed(&mut self, failed: &WriteFailed) {
        self.0.log(&Line::HealthFileFailed {
            path: failed.path.clone(),
            error: failed.error.clone(),
        });
    }

    fn stop_overran(&mut self, task: &TaskId, deadline: Duration) {
        self.0.log(&Line::TaskStopOverran {
            task: task.to_string(),
            deadline_ms: millis(deadline),
        });
    }

    /// Always a panic outside every task: the code the hook names is
    /// `Exit::Panic`'s number, the one `FatalError::Panic` exits with.
    fn fatal(&mut self, line: &FatalLine) {
        let location = line.location.as_ref().map(place);
        self.0.log(&Line::Fatal {
            error: FatalError::Panic,
            location,
        });
    }
}

/// The task-state sender setup uses until the task-state table exists:
/// it sends nothing, as the sampler is not registered before its table.
struct Unwired;

impl TaskStateSender for Unwired {
    fn send(&mut self, _: &TaskStateRecord) {}
}

/// The loop's task-state records, onto the record queue. A returned
/// error's text goes through `scrub`, which neither panics nor locks,
/// before the record is built, so no raw text ever enters the queue.
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "setup wires it with the task-state table")
)]
pub struct QueueTaskState(RecordSender);

#[cfg_attr(
    not(test),
    expect(dead_code, reason = "setup wires it with the task-state table")
)]
impl QueueTaskState {
    pub fn new(records: RecordSender) -> Self {
        Self(records)
    }
}

impl TaskStateSender for QueueTaskState {
    /// One send, which never waits; a full queue drops the record and
    /// counts it as kept for good. Once the stop has closed the queue, the
    /// record is let go with no count (`RecordSender::send_while_open`).
    fn send(&mut self, record: &TaskStateRecord) {
        self.0.send_while_open(task_state(record, scrub));
    }
}

/// The record of one change: a returned error's text scrubbed and cut to
/// `MESSAGE_LIMIT` characters, or a panic's message as the hook kept it,
/// already both; either left out when nothing is kept.
fn task_state(record: &TaskStateRecord, scrub: fn(&str) -> String) -> Record {
    let note = record.panic.as_ref();
    let error = match (&record.error, note) {
        (Some(text), _) => Some(panic_hook::kept_message(text, &scrub)),
        (None, Some(note)) => Some(note.message.clone()),
        (None, None) => None,
    };
    Record::TaskState {
        task: record.id.clone(),
        kind: record.kind,
        previous: record.from,
        state: record.to,
        failure: record.failure,
        error: error.and_then(kept),
        location: note.and_then(|note| note.location.as_ref()).map(place),
        failures: record.failures,
        at: record.at,
    }
}

/// What setup builds around the run's one start time.
pub struct Setup {
    /// The supervisor's effects, its lines on the node's logger.
    pub effects: Effects,
    /// The record queue's first sender, stamping every record with the
    /// same run time the storage signal starts at.
    pub records: RecordSender,
    /// The queue's receiving end, for the writer.
    pub queue: QueueReceiver,
    /// The writer's totals, which the heartbeat reads too.
    pub writer_figures: WriterFigures,
    /// Each venue's reading side of the load counters the store records
    /// into, in the manifest's order, for the heartbeat.
    pub venues: Vec<(VenueId, VenueLoadReader)>,
}

/// The run's effects and its record queue, bounded at `queue_bytes`, with
/// the state store over `manifest`'s markets. Called in setup, once the
/// manifest is loaded and just before `started`. The clock is read once:
/// that moment is both the storage signal's start, down since then, and
/// the `run` on every record.
pub fn setup(log: &Arc<Logger>, queue_bytes: usize, manifest: &Manifest) -> Setup {
    let writer_figures = WriterFigures::default();
    let run = UnixMicros::now();
    let records_log: Arc<dyn RecordsLog> = Arc::clone(log) as _;
    let (records, queue) = records::queue(queue_bytes, run, Arc::clone(&records_log));
    let storage_log: Arc<dyn StorageLog> = Arc::clone(log) as _;
    // No task sends `Node Started` yet, so the markets' first status
    // records are the run's first; the build that sends it sends it here,
    // before the store, so it stays `seq` 1.
    let (markets, venues) = loads(manifest);
    let state = StateStore::new(markets, records.clone(), records_log);
    let effects = Effects {
        state: Arc::new(state),
        log: Box::new(NodeLog::new(Arc::clone(log))),
        // `QueueTaskState` is wired here with the task-state table's insert:
        // until then the sink would note every record as a drop.
        records: Box::new(Unwired),
        storage: StorageSetup {
            started: run,
            clock: Arc::new(UnixMicros::now),
            log: storage_log,
        },
        record_figures: records.figures(),
        writer_figures: writer_figures.clone(),
    };
    Setup {
        effects,
        records,
        queue,
        writer_figures,
        venues,
    }
}

/// Every market `manifest` turns on, each with its venue's load counters,
/// one set per venue shared by its markets; and each venue's reading side
/// of them, in the manifest's order.
type Loads = (Vec<(MarketId, VenueLoad)>, Vec<(VenueId, VenueLoadReader)>);

fn loads(manifest: &Manifest) -> Loads {
    let mut markets = vec![];
    let mut venues = vec![];
    for (id, venue) in &manifest.venues {
        let (load, reader) = venue_load();
        let ids = venue.markets.iter().map(|market| market.id.clone());
        markets.extend(ids.map(|market| (market, load.clone())));
        venues.push((id.clone(), reader));
    }
    (markets, venues)
}

/// The scrubber the panic hook runs on a task panic's message and the
/// `task …` lines run on an error's text. There is no log scrubber yet,
/// so none of either is kept, which no secret can leak through, and the
/// lines leave the field out; the scrubber's build replaces this. It
/// neither panics nor locks, as the panic path requires.
pub fn scrub(_: &str) -> String {
    String::new()
}

#[cfg(test)]
mod tests {
    use std::io::{self, Write};
    use std::panic;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::{mpsc, Mutex};
    use std::thread;
    use std::time::{Duration, SystemTime};

    use std::collections::BTreeMap;

    use super::*;
    use crate::exit::Exit;
    use crate::manifest::{MarketSpec, VenueSpec};
    use crate::model::{AssetId, Exchange, MarketState, Token};
    use crate::records::Record;
    use crate::supervisor::panic_hook::{self, child};

    /// A sink the test reads back, which panics on its first write when
    /// asked to: a panic while the logger holds its lock.
    #[derive(Clone, Default)]
    struct Sink {
        out: Arc<Mutex<Vec<u8>>>,
        panics: Arc<AtomicBool>,
    }

    impl Write for Sink {
        fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
            if self.panics.swap(false, Ordering::Relaxed) {
                panic!("the sink fails");
            }
            self.out.lock().unwrap().write(buf)
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }

    #[test]
    fn the_storage_signal_and_every_record_name_one_run_time() {
        let log = Arc::new(Logger::new(
            Box::new(SystemTime::now),
            Box::new(Sink::default()),
        ));
        let setup = setup(&log, 1 << 20, &Manifest::for_test());
        assert_eq!(setup.records.run(), setup.effects.storage.started);
    }

    #[test]
    fn the_heartbeat_reads_the_queues_own_figures() {
        let log = Arc::new(Logger::new(
            Box::new(SystemTime::now),
            Box::new(Sink::default()),
        ));
        let setup = setup(&log, 1 << 20, &Manifest::for_test());
        let record = records::fixtures::status();
        let size = record.size() as u64;
        setup.records.send(record);
        assert_eq!(setup.effects.record_figures.read().queue_bytes, size);
    }

    #[test]
    fn a_panic_inside_a_logger_write_neither_hangs_nor_is_fatal() {
        child::run(&child::name(module_path!(), "reentry_child"));
    }

    #[test]
    #[ignore = "run in its own process by the test above"]
    fn reentry_child() {
        if !child::is_child() {
            return;
        }
        for under_lock in [true, false] {
            let sink = Sink::default();
            sink.panics.store(under_lock, Ordering::Relaxed);
            // Not under the lock: the clock, read before the lock is taken,
            // panics on its first stamp.
            let clock_panics = AtomicBool::new(!under_lock);
            let clock = move || {
                assert!(
                    !clock_panics.swap(false, Ordering::Relaxed),
                    "the clock fails"
                );
                SystemTime::now()
            };
            let log = Arc::new(Logger::new(Box::new(clock), Box::new(sink.clone())));
            panic_hook::install(Box::new(NodeLog::new(Arc::clone(&log))), scrub);
            // Outside every task, where the hook writes `fatal` itself.
            let (done, finished) = mpsc::channel();
            let writer = Arc::clone(&log);
            thread::spawn(move || {
                for n in [1, 2] {
                    writer.log(&Line::Heartbeat(Beat {
                        n,
                        ..Beat::default()
                    }));
                }
                let _ = done.send(());
            });
            let finished = finished.recv_timeout(Duration::from_secs(10));
            // Rust's own hook again, so a failed assertion below says why.
            drop(panic::take_hook());

            assert!(finished.is_ok(), "under the lock {under_lock}: it hung");
            let text = String::from_utf8(sink.out.lock().unwrap().clone()).unwrap();
            assert!(!text.contains("fatal"), "a fatal line: {text:?}");
            // The panicking line is lost, the next one written, and the
            // writing thread ran on to the end.
            assert!(text.contains(r#""n":2"#), "no next line: {text:?}");
            assert!(!text.contains(r#""n":1"#), "the lost line: {text:?}");
        }
    }

    #[test]
    fn the_hooks_fatal_line_names_where_it_panicked() {
        let sink = Sink::default();
        let log = Arc::new(Logger::new(
            Box::new(SystemTime::now),
            Box::new(sink.clone()),
        ));
        NodeLog::new(log).fatal(&FatalLine {
            location: Some(panic_hook::PanicLocation {
                file: "node/src/main.rs".into(),
                line: 12,
                column: 5,
            }),
            exit_code: Exit::Panic.code(),
        });
        let text = String::from_utf8(sink.out.lock().unwrap().clone()).unwrap();
        let line: serde_json::Value = serde_json::from_str(&text).unwrap();
        assert_eq!(line["msg"], "fatal");
        assert_eq!(line["location"], "node/src/main.rs:12:5");
        assert_eq!(line["exit_code"], Exit::Panic.code());
    }

    /// A `task …` line for `ingest:kraken`.
    fn task_line(line: LogLine) -> TaskLine {
        TaskLine {
            id: TaskId::new(crate::supervisor::TaskKind::Ingest, Some("kraken")).unwrap(),
            line,
            error: None,
            wait: None,
            panic: None,
        }
    }

    /// Venue input that would break or forge a line if written raw.
    const HOSTILE: &str = "bad\n{\"msg\":\"forged\"}\u{1}\u{1b}[0m";

    fn written(sink: &Sink) -> Vec<serde_json::Value> {
        let text = String::from_utf8(sink.out.lock().unwrap().clone()).unwrap();
        text.lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect()
    }

    #[test]
    fn hostile_text_stays_inside_one_line() {
        let sink = Sink::default();
        let log = Arc::new(Logger::new(
            Box::new(SystemTime::now),
            Box::new(sink.clone()),
        ));
        let mut node_log = NodeLog::with_scrub(log, str::to_owned);
        node_log.write(&TaskLine {
            error: Some(HOSTILE.into()),
            wait: Some(Duration::from_millis(1_500)),
            ..task_line(LogLine::Failed {
                error_kind: crate::supervisor::ErrorKind::Failed,
                failures: 2,
            })
        });
        node_log.write(&TaskLine {
            panic: Some(panic_hook::PanicNote {
                location: Some(panic_hook::PanicLocation {
                    file: "node/src/ingest.rs".into(),
                    line: 7,
                    column: 9,
                }),
                message: HOSTILE.into(),
            }),
            ..task_line(LogLine::Panicked { failures: 1 })
        });
        let lines = written(&sink);
        assert_eq!(lines.len(), 2, "{lines:?}");
        assert_eq!(lines[0]["msg"], "task failed");
        assert_eq!(lines[0]["task"], "ingest:kraken");
        assert_eq!(lines[0]["error"], HOSTILE);
        assert_eq!(lines[0]["restart_in_ms"], 1_500);
        assert_eq!(lines[1]["msg"], "task panicked");
        assert_eq!(lines[1]["message"], HOSTILE);
        assert_eq!(lines[1]["location"], "node/src/ingest.rs:7:9");
        // Stopping: no wait, so no restart.
        assert!(lines[1].get("restart_in_ms").is_none());
    }

    #[test]
    fn the_scrub_seam_keeps_none_of_an_error_yet() {
        let sink = Sink::default();
        let log = Arc::new(Logger::new(
            Box::new(SystemTime::now),
            Box::new(sink.clone()),
        ));
        let mut node_log = NodeLog::new(log);
        node_log.write(&TaskLine {
            error: Some("secret=hunter2".into()),
            ..task_line(LogLine::Parked {
                error_kind: crate::supervisor::ErrorKind::Auth,
                failures: 1,
            })
        });
        node_log.write(&task_line(LogLine::Restarted { failures: 3 }));
        node_log.write(&task_line(LogLine::Finished));
        // The hook's message went through the same empty scrub.
        node_log.write(&TaskLine {
            panic: Some(panic_hook::PanicNote {
                location: None,
                message: String::new(),
            }),
            ..task_line(LogLine::Panicked { failures: 1 })
        });
        let lines = written(&sink);
        let msgs: Vec<&str> = lines.iter().map(|l| l["msg"].as_str().unwrap()).collect();
        assert_eq!(
            msgs,
            [
                "task parked",
                "task restarted",
                "task finished",
                "task panicked"
            ]
        );
        assert_eq!(lines[0]["error_kind"], "auth");
        assert!(lines[0].get("error").is_none(), "{:?}", lines[0]);
        assert_eq!(lines[1]["failures"], 3);
        assert!(lines[3].get("message").is_none(), "{:?}", lines[3]);
        assert!(lines[3].get("location").is_none(), "{:?}", lines[3]);
    }

    /// A sink that, on its first write, writes a `task …` line through the
    /// same logger: a write made while this thread holds the logger's lock.
    /// `returned` is set once that nested write has come back, so a panic
    /// in it, which the logger would catch, still fails the test.
    struct Reenters {
        sink: Sink,
        log: Arc<std::sync::OnceLock<Arc<Logger>>>,
        pending: bool,
        returned: Arc<AtomicBool>,
    }

    impl Write for Reenters {
        fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
            if let Some(log) = self.log.get() {
                if std::mem::take(&mut self.pending) {
                    NodeLog::new(Arc::clone(log)).write(&task_line(LogLine::Finished));
                    self.returned.store(true, Ordering::Relaxed);
                }
            }
            self.sink.write(buf)
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }

    #[test]
    fn a_task_line_written_under_the_lock_neither_hangs_nor_panics() {
        let sink = Sink::default();
        let returned = Arc::new(AtomicBool::new(false));
        let cell = Arc::new(std::sync::OnceLock::new());
        let reenters = Reenters {
            sink: sink.clone(),
            log: Arc::clone(&cell),
            pending: true,
            returned: Arc::clone(&returned),
        };
        let log = Arc::new(Logger::new(Box::new(SystemTime::now), Box::new(reenters)));
        let _ = cell.set(Arc::clone(&log));
        let (done, finished) = mpsc::channel();
        thread::spawn(move || {
            log.log(&Line::Heartbeat(Beat::default()));
            let _ = done.send(());
        });
        assert!(
            finished.recv_timeout(Duration::from_secs(10)).is_ok(),
            "it hung"
        );
        assert!(
            returned.load(Ordering::Relaxed),
            "the nested write panicked"
        );
        let lines = written(&sink);
        // The nested line is dropped; the outer one is written whole.
        let msgs: Vec<&str> = lines.iter().map(|l| l["msg"].as_str().unwrap()).collect();
        assert_eq!(msgs, ["heartbeat"]);
    }

    /// A venue of `exchange` turning on `markets`, on no chain.
    fn venue(exchange: Exchange, markets: &[&str]) -> VenueSpec {
        let token = |asset: &str| Token {
            asset: AssetId::parse(asset).unwrap(),
            decimals: 6,
        };
        VenueSpec {
            id: VenueId::parse(exchange.as_str()).unwrap(),
            exchange,
            chain: None,
            contracts: BTreeMap::new(),
            depth: None,
            reconcile_secs: None,
            markets: markets
                .iter()
                .map(|id| MarketSpec {
                    id: MarketId::parse(id).unwrap(),
                    base: token("BTC"),
                    quote: token("USD"),
                    pool: None,
                })
                .collect(),
        }
    }

    #[test]
    fn setup_builds_the_store_over_every_market_the_manifest_turns_on() {
        let mut manifest = Manifest::for_test();
        for spec in [
            venue(Exchange::Kraken, &["kraken:BTC-USD", "kraken:ETH-USD"]),
            venue(Exchange::Coinbase, &["coinbase:BTC-USD"]),
        ] {
            manifest.venues.insert(spec.id.clone(), spec);
        }
        let log = Arc::new(Logger::new(Box::new(SystemTime::now), Box::new(io::sink())));
        let mut setup = setup(&log, 1_000_000, &manifest);

        let store = &setup.effects.state;
        let on = ["coinbase:BTC-USD", "kraken:BTC-USD", "kraken:ETH-USD"];
        for id in on {
            let state = store.get(&MarketId::parse(id).unwrap());
            assert!(matches!(state, Some(MarketState::Syncing { .. })), "{id}");
        }
        assert!(store
            .get(&MarketId::parse("kraken:SOL-USD").unwrap())
            .is_none());
        let mut first = vec![];
        while let Ok(queued) = setup.queue.try_recv() {
            if let Record::Status { market, .. } = queued.stamped.record {
                first.push(market.as_str().to_owned());
            }
        }
        assert_eq!(first, on, "one first status record each, in id order");
        let venues: Vec<&str> = setup.venues.iter().map(|(id, _)| id.as_str()).collect();
        assert_eq!(
            venues,
            ["coinbase", "kraken"],
            "one reader each, for the beat"
        );
    }

    use crate::records::TaskFailure;
    use crate::supervisor::{TaskKind, TaskState};

    /// `ingest:kraken` going from running to `to`.
    fn change(to: TaskState, failure: Option<TaskFailure>) -> TaskStateRecord {
        TaskStateRecord {
            id: TaskId::new(TaskKind::Ingest, Some("kraken")).unwrap(),
            kind: TaskKind::Ingest,
            from: Some(TaskState::Running),
            to,
            failure,
            error: None,
            panic: None,
            failures: 1,
            at: UnixMicros(7_000),
        }
    }

    fn note(message: &str) -> panic_hook::PanicNote {
        panic_hook::PanicNote {
            location: Some(panic_hook::PanicLocation {
                file: "node/src/ingest.rs".into(),
                line: 7,
                column: 9,
            }),
            message: message.into(),
        }
    }

    /// The record's error and location.
    fn texts(record: &Record) -> (Option<String>, Option<String>) {
        let Record::TaskState {
            error, location, ..
        } = record
        else {
            panic!("not a task-state record: {record:?}");
        };
        (error.clone(), location.clone())
    }

    #[test]
    fn the_sender_puts_each_change_on_the_record_queue_and_setup_none_yet() {
        let log = Arc::new(Logger::new(Box::new(SystemTime::now), Box::new(io::sink())));
        let mut setup = setup(&log, 1 << 20, &Manifest::for_test());
        let failed = TaskStateRecord {
            error: Some("socket closed".into()),
            ..change(TaskState::Backoff, Some(TaskFailure::Failed))
        };
        // Setup's own sender sends nothing until the table exists.
        setup.effects.records.send(&failed);
        assert!(setup.queue.try_recv().is_err(), "nothing from setup's");
        QueueTaskState::new(setup.records.clone()).send(&failed);
        let queued = setup.queue.try_recv().unwrap();
        assert_eq!(
            queued.stamped.record,
            Record::TaskState {
                task: TaskId::new(TaskKind::Ingest, Some("kraken")).unwrap(),
                kind: TaskKind::Ingest,
                previous: Some(TaskState::Running),
                state: TaskState::Backoff,
                failure: Some(TaskFailure::Failed),
                // The stub scrubber keeps nothing, so no text at all.
                error: None,
                location: None,
                failures: 1,
                at: UnixMicros(7_000),
            }
        );
        assert!(setup.queue.try_recv().is_err(), "one send");
    }

    #[test]
    fn a_returned_error_is_scrubbed_then_cut_on_a_character() {
        let failed = |text: String| TaskStateRecord {
            error: Some(text),
            ..change(TaskState::Backoff, Some(TaskFailure::Failed))
        };
        let scrub = |text: &str| text.replace("secret", "[gone]");
        let long = format!("{}secret", "é".repeat(panic_hook::MESSAGE_LIMIT - 2));
        let (error, location) = texts(&task_state(&failed(long), scrub));
        let kept = format!("{}[g", "é".repeat(panic_hook::MESSAGE_LIMIT - 2));
        assert_eq!(error, Some(kept));
        assert_eq!(location, None);
        let (error, _) = texts(&task_state(&failed("secret".into()), |_| String::new()));
        assert_eq!(error, None, "never Some(\"\")");
    }

    #[test]
    fn a_panic_says_its_word_and_where_but_no_text_while_the_scrubber_is_a_stub() {
        let panicked = TaskStateRecord {
            panic: Some(note("")),
            ..change(TaskState::Backoff, Some(TaskFailure::Panicked))
        };
        let record = task_state(&panicked, scrub);
        let Record::TaskState { failure, .. } = &record else {
            unreachable!()
        };
        assert_eq!(failure.map(TaskFailure::as_str), Some("panicked"));
        let location = Some("node/src/ingest.rs:7:9".to_owned());
        assert_eq!(texts(&record), (None, location.clone()));
        // A message the hook kept is the record's text, as it stands.
        let kept = TaskStateRecord {
            panic: Some(note("index out of bounds")),
            ..panicked
        };
        let text = Some("index out of bounds".to_owned());
        assert_eq!(texts(&task_state(&kept, scrub)), (text, location));
    }

    #[test]
    fn an_ending_after_a_stop_carries_no_failure_and_no_text() {
        let record = task_state(&change(TaskState::Stopped, None), str::to_owned);
        let Record::TaskState { failure, state, .. } = &record else {
            unreachable!()
        };
        assert_eq!((*failure, *state), (None, TaskState::Stopped));
        assert_eq!(texts(&record), (None, None));
    }

    #[test]
    fn the_hand_offs_debug_print_never_shows_the_raw_text() {
        let failed = TaskStateRecord {
            error: Some("secret=hunter2".into()),
            ..change(TaskState::Parked, Some(TaskFailure::Auth))
        };
        let printed = format!("{failed:?}");
        assert!(!printed.contains("hunter2"), "{printed}");
        assert!(printed.contains("Auth"), "{printed}");
    }
}
