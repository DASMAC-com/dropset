//! The stop as the running node carries it out, over a real supervisor
//! loop and a logger read back, on a paused clock: the stages, their
//! deadlines, the signals during the stop and before `started`, and the
//! signal thread's panic.

use std::fs;
use std::io::{self, Write};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::SystemTime;

use serde_json::Value;

use super::*;
use crate::cost::CostBoard;
use crate::node_log;
use crate::records::{NodeEvent, Record};
use crate::runtime::manifest::Handoff;
use crate::supervisor::panic_hook::{self, child};
use crate::supervisor::task::{TaskContext, TaskSpec};
use crate::supervisor::{Runs, TaskId};
use crate::writer;
use crate::writer::run::{InHandSlot, WriterParts};
use crate::writer::sink::scripted::{Answer, ScriptedSink, Seen};

/// The least valid settings with `DROPSET_NODE_ENABLE` set to `enable`,
/// and a run directory of the test's own.
fn settings(enable: &str, run_dir: &str) -> Settings {
    let vars = [
        ("DROPSET_NODE_DB_HOST", "localhost"),
        ("DROPSET_NODE_DB_NAME", "dropset"),
        ("DROPSET_NODE_DB_PASSWORD", "local-only"),
        ("DROPSET_NODE_ENABLE", enable),
        ("DROPSET_NODE_RUN_DIR", run_dir),
    ];
    Settings::from_env(vars.map(|(name, value)| (name.into(), value.into()))).unwrap()
}

/// A fresh directory under the system's temporary one.
fn scratch(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!(
        "dropset-node-runtime-{name}-{}",
        std::process::id()
    ));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

/// Where the logger writes, read back as lines.
#[derive(Clone, Default)]
struct Capture(Arc<Mutex<Vec<u8>>>);

impl Write for Capture {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        self.0.lock().unwrap().write(buf)
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

impl Capture {
    fn lines(&self) -> Vec<Value> {
        let text = String::from_utf8(self.0.lock().unwrap().clone()).unwrap();
        text.lines()
            .map(|l| serde_json::from_str(l).unwrap())
            .collect()
    }

    /// Every line's `msg` but the heartbeat's and the settings' block.
    fn msgs(&self) -> Vec<String> {
        self.lines()
            .iter()
            .map(|line| line["msg"].as_str().unwrap().to_owned())
            .filter(|msg| msg != "heartbeat" && msg != "setting")
            .collect()
    }

    fn the(&self, msg: &str) -> Vec<Value> {
        self.lines()
            .into_iter()
            .filter(|line| line["msg"] == msg)
            .collect()
    }
}

/// What a fake task does when told to stop.
#[derive(Clone, Copy)]
enum OnStop {
    End,
    Ignore,
}

/// A task run forever, the writer or else an ingest task, that notes its
/// stop in `told`.
fn task(id: &TaskId, on_stop: OnStop, told: &Arc<Mutex<Vec<String>>>) -> TaskSpec {
    let told = Arc::clone(told);
    let kind = if *id == writer() {
        TaskKind::Writer
    } else {
        TaskKind::Ingest
    };
    TaskSpec::new(
        id.clone(),
        kind,
        vec![],
        Runs::Forever,
        move |context: TaskContext| {
            let told = Arc::clone(&told);
            async move {
                context.stop.wait().await;
                told.lock().unwrap().push(context.id.to_string());
                match on_stop {
                    OnStop::End => Ok(()),
                    OnStop::Ignore => loop {
                        tokio::time::sleep(Duration::from_secs(3_600)).await;
                    },
                }
            }
        },
    )
}

fn ingest() -> TaskId {
    TaskId::new(TaskKind::Ingest, Some("kraken")).unwrap()
}

fn writer() -> TaskId {
    TaskId::new(TaskKind::Writer, None).unwrap()
}

/// A node about to run: its tasks registered, its log captured, its
/// signals sent by the test.
struct Fake {
    capture: Capture,
    log: Arc<Logger>,
    settings: Settings,
    supervisor: Supervisor,
    handle: Handle,
    sender: UnboundedSender<Signal>,
    signals: UnboundedReceiver<Signal>,
    run_dir: PathBuf,
    writer: WriterStop,
    parts: WriterParts,
    venues: Vec<(VenueId, VenueLoadReader)>,
    /// Loads the empty manifest and builds no task, until a test sets its
    /// own.
    reloader: Reloader,
    /// The manifest the node starts running: the empty one, or a test's.
    manifest: Arc<crate::manifest::Manifest>,
}

impl Fake {
    fn new(test: &str, enable: &str, specs: Vec<TaskSpec>) -> Fake {
        let capture = Capture::default();
        let log = Arc::new(Logger::new(
            Box::new(SystemTime::now),
            Box::new(capture.clone()),
        ));
        let run_dir = scratch(test);
        let settings = settings(enable, run_dir.to_str().unwrap());
        let manifest = crate::manifest::Manifest::for_test();
        let setup = node_log::setup(&log, settings.queue_bytes(), &manifest);
        let state = Arc::clone(&setup.effects.state);
        let (mut supervisor, handle) = Supervisor::with_random(setup.effects, || 0);
        for spec in specs {
            supervisor.register(spec).unwrap();
        }
        let parts = WriterParts {
            queue: Arc::new(tokio::sync::Mutex::new(setup.queue)),
            records: setup.records,
            storage: supervisor.storage_marks(),
            figures: setup.writer_figures,
            in_hand: InHandSlot::default(),
            kind_of: Arc::new(|_| None),
        };
        let writer = WriterStop::new(
            parts.records.clone(),
            Arc::clone(&parts.queue),
            parts.in_hand.clone(),
        );
        let (sender, signals) = mpsc::unbounded_channel();
        let reloader = Reloader {
            load: Box::new(|| {
                Box::pin(async { Ok(Arc::new(crate::manifest::Manifest::for_test())) })
            }),
            build: Box::new(|_, _| None),
            handoff: Handoff {
                cost: Arc::new(CostBoard::new()),
                state,
                venues: crate::load::beat::VenueInbox::default(),
                topic: supervisor.manifest_topic(),
            },
        };
        Fake {
            capture,
            log,
            settings,
            supervisor,
            handle,
            sender,
            signals,
            run_dir,
            writer,
            parts,
            venues: setup.venues,
            reloader,
            manifest: Arc::new(manifest),
        }
    }

    /// A node whose writer is the real one, its sink answering every write
    /// from `script`; the batches it was handed are in what is returned.
    fn with_writer(test: &str, script: Vec<Answer>) -> (Fake, Seen) {
        let mut fake = Fake::new(test, "ingest,record", vec![]);
        let sink = ScriptedSink::new(script);
        let seen = sink.seen();
        let one = Mutex::new(Some(sink));
        let spec = writer::run::spec(fake.parts.clone(), move || {
            one.lock().unwrap().take().expect("one run of the writer")
        });
        fake.supervisor.register(spec).unwrap();
        (fake, seen)
    }

    async fn run(self) -> (ExitCode, Capture, PathBuf) {
        let Fake {
            capture,
            log,
            settings,
            supervisor,
            handle,
            sender,
            signals,
            run_dir,
            writer,
            parts: _,
            venues,
            reloader,
            manifest,
        } = self;
        // The test keeps no sender, so `sender` is the stream's only one.
        drop(sender);
        let pid_file = PidFile::write(settings.run_dir(), std::process::id());
        let exit = run(Node {
            log: &log,
            settings: &settings,
            version: "0.0.0",
            build: "test",
            supervisor,
            handle,
            signals,
            pid_file,
            writer,
            manifest,
            venues,
            chains: vec![],
            reloader,
            not_built: vec![],
        })
        .await;
        (exit, capture, run_dir)
    }
}

/// Sends `signal` after `after`, from a task of its own.
fn send_after(sender: &UnboundedSender<Signal>, after: Duration, signal: Signal) {
    let sender = sender.clone();
    tokio::spawn(async move {
        tokio::time::sleep(after).await;
        let _ = sender.send(signal);
    });
}

const SECOND: Duration = Duration::from_secs(1);
const TERM: Signal = Signal::Stop(StopSignal::Term);

#[test]
fn the_writer_and_the_retention_job_stop_only_with_the_record_module() {
    let [one, two, three] = stage_kinds(settings("ingest,record", "/tmp").modules());
    assert!(one.is_empty());
    assert_eq!(
        two,
        [
            TaskKind::Ingest,
            TaskKind::Refresher,
            TaskKind::Sampler,
            TaskKind::Retention
        ]
    );
    assert_eq!(three, [TaskKind::Writer]);
    let [_, two, three] = stage_kinds(settings("ingest", "/tmp").modules());
    assert_eq!(
        two,
        [TaskKind::Ingest, TaskKind::Refresher, TaskKind::Sampler]
    );
    assert!(three.is_empty());
}

#[tokio::test(start_paused = true)]
async fn stage_three_sends_node_stopped_once_and_the_closed_queue_ends_the_writer() {
    // The writer's own `running` task state is the first batch, `Node
    // Stopped` the second.
    let (fake, seen) = Fake::with_writer("node-stopped", vec![Answer::Accept; 2]);
    send_after(&fake.sender, SECOND, TERM);
    let (exit, capture, _) = fake.run().await;

    assert_eq!(exit, ExitCode::from(Exit::Done));
    // No overrun: the writer ended on its own, its stop handle unread.
    assert_eq!(
        capture.msgs(),
        [
            "started",
            "manifest loaded",
            "storage up",
            "stopping",
            "shutting down"
        ]
    );
    // The settings' block follows `started` straight away, in name order.
    let lines = capture.lines();
    let names: Vec<&str> = lines[1..]
        .iter()
        .take_while(|line| line["msg"] == "setting")
        .map(|line| line["name"].as_str().unwrap())
        .collect();
    assert!(!names.is_empty() && names.is_sorted(), "{names:?}");
    let stopped = seen
        .batches()
        .concat()
        .into_iter()
        .filter(|stamped| {
            matches!(
                stamped.record,
                Record::Node {
                    event: NodeEvent::Stopped,
                    ..
                }
            )
        })
        .count();
    assert_eq!(stopped, 1);
    assert_eq!(capture.the("shutting down")[0]["records_unwritten"], 0);
}

#[tokio::test(start_paused = true)]
async fn a_writer_aborted_at_the_stop_leaves_its_count_on_the_last_line() {
    let (fake, seen) = Fake::with_writer("store-down", vec![Answer::Unavailable; 40]);
    // A full batch held through every retry, and 500 queued behind it.
    for _ in 0..1_500 {
        fake.parts.records.send(crate::records::fixtures::status());
    }
    send_after(&fake.sender, SECOND, TERM);
    let (exit, capture, _) = fake.run().await;

    assert_eq!(exit, ExitCode::from(Exit::Done));
    assert_eq!(
        capture.msgs(),
        [
            "started",
            "manifest loaded",
            "storage down",
            "stopping",
            "shutdown stage overran",
            "shutting down",
        ]
    );
    // Retried each second, the same batch of 1,000 held throughout.
    let batches = seen.batches();
    assert!(batches.len() >= 20);
    assert!(batches.iter().all(|batch| batch.len() == 1_000));
    // The batch in hand, the 500 behind it, the writer's own `running`
    // task state and `Node Stopped`.
    assert_eq!(capture.the("shutting down")[0]["records_unwritten"], 1_502);
}

#[test]
fn the_stage_deadlines_fit_the_stop_limit() {
    assert!(STAGE_ONE + STAGE_TWO < STOP_LIMIT);
}

/// Stage 1 has no task kind yet, so a task that ignores its stop can only
/// be in stages 2 and 3.
#[tokio::test(start_paused = true)]
async fn a_task_ignoring_its_stop_in_each_stage_is_aborted_inside_25_seconds() {
    let told = Arc::default();
    let specs = vec![
        task(&ingest(), OnStop::Ignore, &told),
        task(&writer(), OnStop::Ignore, &told),
    ];
    let fake = Fake::new("each-stage", "ingest,record", specs);
    send_after(&fake.sender, SECOND, TERM);
    let (exit, capture, run_dir) = fake.run().await;

    assert_eq!(exit, ExitCode::from(Exit::Done));
    assert_eq!(
        capture.msgs(),
        [
            "started",
            "manifest loaded",
            "stopping",
            "shutdown stage overran",
            "shutdown stage overran",
            "shutting down",
        ]
    );
    let overran = capture.the("shutdown stage overran");
    assert_eq!(overran[0]["stage"], 2);
    assert_eq!(overran[0]["tasks"], serde_json::json!(["ingest:kraken"]));
    assert_eq!(overran[0]["deadline_ms"], 2_000);
    assert_eq!(overran[1]["stage"], 3);
    assert_eq!(overran[1]["tasks"], serde_json::json!(["writer"]));
    assert_eq!(*told.lock().unwrap(), ["ingest:kraken", "writer"]);
    assert!(
        !run_dir.join("dropset-node.pid").exists(),
        "the pid file is removed"
    );
}

#[tokio::test(start_paused = true)]
async fn stage_three_has_what_is_left_of_the_25_seconds_not_a_flat_8() {
    let told = Arc::default();
    let specs = vec![
        task(&ingest(), OnStop::Ignore, &told),
        task(&writer(), OnStop::Ignore, &told),
    ];
    let fake = Fake::new("stage-three", "ingest,record", specs);
    send_after(&fake.sender, SECOND, TERM);
    let stopped = Instant::now() + SECOND;
    let (exit, capture, _) = fake.run().await;

    assert_eq!(exit, ExitCode::from(Exit::Done));
    // Stage 2 used its 2 seconds, so the writer had the other 23.
    assert_eq!(
        capture.the("shutdown stage overran")[1]["deadline_ms"],
        23_000
    );
    assert_eq!(Instant::now() - stopped, STOP_LIMIT, "the whole stop");
}

/// The run with a stubborn ingest task, so the stop takes stage 2's two
/// seconds, and `during` sent one second into it.
async fn stop_with(test: &str, during: &[Signal]) -> (ExitCode, Capture) {
    let told = Arc::default();
    let fake = Fake::new(test, "ingest", vec![task(&ingest(), OnStop::Ignore, &told)]);
    send_after(&fake.sender, SECOND, TERM);
    for &signal in during {
        send_after(&fake.sender, 2 * SECOND, signal);
    }
    let (exit, capture, _) = fake.run().await;
    (exit, capture)
}

#[tokio::test(start_paused = true)]
async fn a_second_stop_signal_changes_nothing_but_the_one_line() {
    let (plain_exit, plain) = stop_with("second-plain", &[]).await;
    let signals = [Signal::Stop(StopSignal::Int), TERM];
    let (exit, capture) = stop_with("second", &signals).await;

    assert_eq!(exit, plain_exit);
    let mut expected = plain.msgs();
    let after_stopping = expected.iter().position(|msg| msg == "stopping").unwrap() + 1;
    expected.insert(after_stopping, "stop already in progress".to_owned());
    assert_eq!(capture.msgs(), expected, "one line for both repeats");
    let repeat = &capture.the("stop already in progress")[0];
    assert_eq!(repeat["level"], "info");
    assert_eq!(repeat["stage"], 2);
    assert_eq!(repeat["remaining_ms"], 24_000);
    let stopping = &capture.the("stopping")[0];
    assert_eq!(stopping["signal"], "SIGTERM", "the first signal's name");
}

#[tokio::test(start_paused = true)]
async fn hang_up_during_the_stop_is_ignored() {
    let (plain_exit, plain) = stop_with("hang-up-plain", &[]).await;
    let (exit, capture) = stop_with("hang-up", &[Signal::Reload]).await;
    assert_eq!(exit, plain_exit);
    assert_eq!(capture.msgs(), plain.msgs());
}

/// The hook's line is not written here: no hook is installed outside a
/// child process, and the exit's path does not need it.
#[tokio::test(start_paused = true)]
async fn a_panic_of_the_signal_thread_during_a_stop_exits_101_after_it() {
    let told = Arc::default();
    let fake = Fake::new(
        "panic-during",
        "ingest",
        vec![task(&ingest(), OnStop::Ignore, &told)],
    );
    send_after(&fake.sender, SECOND, TERM);
    send_after(&fake.sender, 2 * SECOND, Signal::ThreadPanicked);
    let (exit, capture, run_dir) = fake.run().await;

    assert_eq!(exit, ExitCode::from(Exit::Panic));
    assert_eq!(
        capture.msgs(),
        [
            "started",
            "manifest loaded",
            "stopping",
            "shutdown stage overran"
        ],
        "the stage runs out, then no `shutting down`"
    );
    assert!(run_dir.join("dropset-node.pid").exists(), "the file stays");
}

#[tokio::test(start_paused = true)]
async fn a_hang_up_waiting_before_started_reloads_just_after_the_start() {
    let told = Arc::default();
    let fake = Fake::new(
        "hang-up-first",
        "ingest",
        vec![task(&ingest(), OnStop::End, &told)],
    );
    fake.sender.send(Signal::Reload).unwrap();
    fake.sender.send(Signal::Reload).unwrap();
    send_after(&fake.sender, SECOND, TERM);
    let (exit, capture, _) = fake.run().await;

    assert_eq!(exit, ExitCode::from(Exit::Done));
    assert_eq!(
        capture.msgs(),
        [
            "started",
            "manifest loaded",
            "manifest loaded",
            "manifest reloaded",
            "stopping",
            "shutting down"
        ],
        "one reload for both, and the start goes on"
    );
    // The empty manifest's one line, at warn.
    assert_eq!(capture.the("manifest loaded")[0]["level"], "warn");
    assert_eq!(capture.the("manifest loaded")[0]["markets"], 0);
    assert_eq!(
        *told.lock().unwrap(),
        ["ingest:kraken"],
        "it ran, then stopped"
    );
}

#[tokio::test(start_paused = true)]
async fn a_stop_before_started_prints_both_lines_and_exits_zero() {
    let told = Arc::default();
    let fake = Fake::new(
        "before-started",
        "ingest",
        vec![task(&ingest(), OnStop::End, &told)],
    );
    fake.sender.send(Signal::Stop(StopSignal::Int)).unwrap();
    let (exit, capture, run_dir) = fake.run().await;

    assert_eq!(exit, ExitCode::from(Exit::Done));
    let lines: Vec<Value> = capture.lines();
    let msgs: Vec<&str> = lines.iter().map(|l| l["msg"].as_str().unwrap()).collect();
    assert_eq!(msgs, ["stopping", "shutting down"], "no start, no beat");
    assert_eq!(lines[0]["signal"], "SIGINT");
    assert!(told.lock().unwrap().is_empty(), "nothing was started");
    assert!(!run_dir.join("dropset-node.pid").exists());
}

#[tokio::test(start_paused = true)]
async fn the_streams_end_runs_the_stages_then_exits_one() {
    let told = Arc::default();
    let specs = vec![task(&writer(), OnStop::End, &told)];
    let fake = Fake::new("stream-end", "record", specs);
    // The last sender, dropped once the node is running.
    let last = fake.sender.clone();
    tokio::spawn(async move {
        tokio::time::sleep(SECOND).await;
        drop(last);
    });
    let (exit, capture, run_dir) = fake.run().await;

    assert_eq!(exit, ExitCode::from(Exit::Failed));
    assert_eq!(capture.msgs(), ["started", "manifest loaded", "fatal"]);
    assert_eq!(capture.the("fatal")[0]["exit_code"], 1);
    assert_eq!(*told.lock().unwrap(), ["writer"], "stage 3 ran");
    assert!(run_dir.join("dropset-node.pid").exists(), "the file stays");
}

#[test]
fn a_panic_on_the_signal_thread_still_runs_the_stages() {
    child::run(&child::name(module_path!(), "signal_thread_panic_child"));
}

#[test]
#[ignore = "run in its own process by the test above"]
fn signal_thread_panic_child() {
    if !child::is_child() {
        return;
    }
    let told = Arc::default();
    let fake = Fake::new(
        "thread-panic",
        "record",
        vec![task(&writer(), OnStop::End, &told)],
    );
    panic_hook::install(
        Box::new(node_log::NodeLog::new(Arc::clone(&fake.log))),
        node_log::scrub,
    );
    // The thread reads its first signal once the node has started, so the
    // panic comes while the node is running, not before `started`.
    let sender = fake.sender.clone();
    let (go, started) = std::sync::mpsc::channel::<()>();
    let thread = thread::spawn(move || {
        let numbers = std::iter::from_fn(move || {
            started.recv().unwrap();
            panic!("the signal thread fails")
        });
        forward(numbers, &sender);
    });
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_time()
        .build()
        .unwrap();
    let (exit, capture, run_dir) = runtime.block_on(async move {
        let node = fake.run();
        tokio::pin!(node);
        // Past beat 0, the loop is running and the writer started.
        tokio::select! {
            _ = &mut node => unreachable!("the node ended before the panic"),
            () = tokio::time::sleep(Duration::from_millis(100)) => {}
        }
        go.send(()).unwrap();
        node.await
    });
    thread.join().unwrap();
    // Rust's own hook again, so a failed assertion below says why.
    drop(panic::take_hook());

    assert_eq!(exit, ExitCode::from(Exit::Panic));
    assert_eq!(*told.lock().unwrap(), ["writer"], "stage 3 ran");
    assert_eq!(
        capture.msgs(),
        ["started", "manifest loaded", "fatal"],
        "one fatal line, last"
    );
    assert_eq!(capture.the("fatal")[0]["exit_code"], Exit::Panic.code());
    assert!(run_dir.join("dropset-node.pid").exists(), "the file stays");
}

mod reload;
