//! The supervisor's effects as the node runs them: its heartbeat, its
//! `health file failed` and `task stop overran` lines and the panic
//! hook's `fatal` line go to the node's logger. The writer, the one task
//! kind registered, owns no market and returns only at a stop, so nothing
//! excludes a market or writes a state-table `task …` line, and nothing
//! yet asks the plan whose abort writes `task stop overran`; its
//! task-state records are not sent, since the records design owns their
//! fields. Each arrives with the code that needs it.

use std::sync::Arc;
use std::time::Duration;

use crate::health::WriteFailed;
use crate::logger::{Beat, FatalError, Line, Logger};
use crate::model::MarketId;
use crate::model::UnixMicros;
use crate::records::{self, QueueReceiver, RecordSender, RecordsLog};
use crate::supervisor::effects::{
    Effects, FatalLine, MarketExcluder, TaskLine, TaskLog, TaskStateRecord, TaskStateSender,
};
use crate::supervisor::TaskId;
use crate::writer::{StorageLog, StorageSetup, WriterFigures};

/// The supervisor's and the panic hook's lines, on the node's logger.
///
/// The hook may call `fatal` for a panic inside the logger itself, on the
/// thread that is mid-write. The logger drops a line asked for from
/// inside a write, so that call neither waits on the lock the write holds
/// nor reports a panic the logger then catches as fatal.
pub struct NodeLog(Arc<Logger>);

impl NodeLog {
    pub fn new(log: Arc<Logger>) -> Self {
        Self(log)
    }
}

impl TaskLog for NodeLog {
    fn write(&mut self, _: &TaskLine) {
        // The writer, the one task in this build, returns only at a stop,
        // so the loop has no `task …` line to write; the lines join the
        // list with the next task kind.
    }

    fn heartbeat(&mut self, beat: &Beat) {
        self.0.log(&Line::Heartbeat(*beat));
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
            deadline_ms: u64::try_from(deadline.as_millis()).unwrap_or(u64::MAX),
        });
    }

    /// Always a panic outside every task: the code the hook names is
    /// `PANIC_EXIT_CODE`, the one `FatalError::Panic` exits with.
    fn fatal(&mut self, line: &FatalLine) {
        let location = line
            .location
            .as_ref()
            .map(|at| format!("{}:{}:{}", at.file, at.line, at.column));
        self.0.log(&Line::Fatal {
            error: FatalError::Panic,
            location,
        });
    }
}

/// The two effects no task can reach yet.
struct Unwired;

impl MarketExcluder for Unwired {
    fn exclude(&mut self, _: &TaskId, _: &[MarketId]) {}
}

impl TaskStateSender for Unwired {
    fn send(&mut self, _: &TaskStateRecord) {}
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
}

/// The run's effects and its record queue, bounded at `queue_bytes`.
/// Called in setup, just before `started`. The clock is read once: that
/// moment is both the storage signal's start, down since then, and the
/// `run` on every record.
pub fn setup(log: &Arc<Logger>, queue_bytes: usize) -> Setup {
    let writer_figures = WriterFigures::default();
    let run = UnixMicros::now();
    let records_log: Arc<dyn RecordsLog> = Arc::clone(log) as _;
    let (records, queue) = records::queue(queue_bytes, run, records_log);
    let storage_log: Arc<dyn StorageLog> = Arc::clone(log) as _;
    let effects = Effects {
        excluder: Box::new(Unwired),
        log: Box::new(NodeLog::new(Arc::clone(log))),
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
    }
}

/// The scrubber the panic hook runs on a task panic's message. There is
/// no log scrubber yet, so none of the message is kept, which no secret
/// can leak through; the scrubber's build replaces this.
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

    use super::*;
    use crate::logger::PANIC_EXIT_CODE;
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
        let setup = setup(&log, 1 << 20);
        assert_eq!(setup.records.run(), setup.effects.storage.started);
    }

    #[test]
    fn the_heartbeat_reads_the_queues_own_figures() {
        let log = Arc::new(Logger::new(
            Box::new(SystemTime::now),
            Box::new(Sink::default()),
        ));
        let setup = setup(&log, 1 << 20);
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
            exit_code: PANIC_EXIT_CODE,
        });
        let text = String::from_utf8(sink.out.lock().unwrap().clone()).unwrap();
        let line: serde_json::Value = serde_json::from_str(&text).unwrap();
        assert_eq!(line["msg"], "fatal");
        assert_eq!(line["location"], "node/src/main.rs:12:5");
        assert_eq!(line["exit_code"], PANIC_EXIT_CODE);
    }
}
