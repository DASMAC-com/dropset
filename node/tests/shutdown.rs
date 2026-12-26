// cspell:word datname

//! The node logs `storage up` at its start, as its writer stores the
//! started tasks' first task states. Sent the terminate signal (a host's
//! stop) or the interrupt signal (Ctrl-C), it logs `stopping`, stores
//! `Node Stopped`, logs `shutting down` and exits with success, without
//! waiting for the next heartbeat; a stop sent during the start's manifest
//! load is acted on once the load ends. SIGHUP does not stop it but
//! reloads the manifest, writing the reload's lines. Given a bad
//! environment, it prints every error on standard error and exits with
//! status 2 before any log line. Every line it writes to standard output
//! is one JSON object, `ts`, `level` and `msg` first, its `msg` one in the
//! table of lines. A test that starts the node past setup runs on a
//! database of its own on the shared Postgres, save the one that starts it
//! with no database.

#![cfg(unix)]

mod common;

use std::io::{BufRead, BufReader, Read};
use std::process::Stdio;
use std::sync::mpsc::{self, Receiver};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::Value;

use common::{kill, log_line, node, node_in, node_on, tabled_msgs, Database, Reap, RunDir};

/// The longest any one expected line may take to arrive.
const PATIENCE: Duration = Duration::from_secs(10);

/// The longest `started` may take: the migration and the load come first.
const START_PATIENCE: Duration = Duration::from_secs(30);

/// A running node in a run directory and a database of its own, its
/// standard output read line by line on a thread so a test can wait for a
/// line with a limit.
struct Running {
    node: Reap,
    lines: Receiver<String>,
    msgs: Vec<String>,
    db: Database,
    run_dir: RunDir,
}

impl Running {
    fn start_on(db: Database, test: &str, extra: &[(&str, &str)]) -> Running {
        let run_dir = RunDir::new(test);
        let mut child = node_on(&db, run_dir.path(), extra)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .expect("spawn dropset-node");
        let stdout = BufReader::new(child.stdout.take().expect("piped stdout"));
        let (sender, lines) = mpsc::channel();
        thread::spawn(move || {
            for line in stdout.lines() {
                let Ok(line) = line else { return };
                // The retention job's lines come on its own clock, between
                // any two of these; its own tests read them.
                if line.contains("\"msg\":\"retention ") {
                    continue;
                }
                if sender.send(line).is_err() {
                    return;
                }
            }
        });
        Running {
            node: Reap(child),
            lines,
            msgs: tabled_msgs(),
            db,
            run_dir,
        }
    }

    fn id(&self) -> u32 {
        self.node.0.id()
    }

    /// The next line, or `None` once standard output has closed.
    fn next(&self, within: Duration) -> Option<String> {
        match self.lines.recv_timeout(within) {
            Ok(line) => Some(line),
            Err(mpsc::RecvTimeoutError::Disconnected) => None,
            Err(mpsc::RecvTimeoutError::Timeout) => panic!("no line within {within:?}"),
        }
    }

    /// The next log line, which must be JSON with a tabled `msg`.
    fn next_log(&self) -> Value {
        let line = self.next(PATIENCE).expect("a line before the end");
        log_line(&line, &self.msgs)
    }

    /// The `msg` of every log line still to come, until standard output
    /// closes, with the lines themselves.
    fn rest(&self) -> (Vec<String>, Vec<Value>) {
        let lines: Vec<Value> = std::iter::from_fn(|| self.next(PATIENCE))
            .map(|line| log_line(&line, &self.msgs))
            .collect();
        let msgs = lines
            .iter()
            .map(|line| line["msg"].as_str().unwrap_or_default().to_owned())
            .collect();
        (msgs, lines)
    }

    fn stderr(&mut self) -> String {
        let mut stderr = String::new();
        self.node
            .0
            .stderr
            .take()
            .expect("piped stderr")
            .read_to_string(&mut stderr)
            .expect("read stderr");
        stderr
    }
}

/// Starts the node on an empty database and reads its start lines:
/// `started`, the settings' block, the manifest's lines, then beat 0.
fn started(test: &str, extra: &[(&str, &str)]) -> Running {
    started_with(test, extra).0
}

/// `started`, with the `manifest loaded` line it read.
fn started_with(test: &str, extra: &[(&str, &str)]) -> (Running, Value) {
    started_on(Database::new(test), test, extra)
}

/// `started_with` on `db`, a database already made.
fn started_on(db: Database, test: &str, extra: &[(&str, &str)]) -> (Running, Value) {
    let node = Running::start_on(db, test, extra);
    // The handlers are installed before the start line is written, so once
    // the line is read a signal is caught rather than killing the process.
    // Before it the node migrates its fresh database, beside every other
    // test's node on the one server, so it has longer than a later line.
    let line = node.next(START_PATIENCE).expect("the start line");
    let first = log_line(&line, &node.msgs);
    assert_eq!(first["msg"], "started", "first line: {line:?}");
    assert_eq!(first["pid"], node.id(), "the pid on {line:?}");
    // The setting's value, else its default.
    let workers = extra
        .iter()
        .find(|(name, _)| *name == "DROPSET_NODE_WORKER_THREADS")
        .map_or(4, |(_, value)| value.parse::<u64>().expect("a number"));
    assert_eq!(first["workers"], workers, "the worker threads");
    // The settings' block: one `setting` line each, in name order.
    let mut names = Vec::new();
    let mut line = loop {
        let line = node.next_log();
        if line["msg"] != "setting" {
            break line;
        }
        names.push(line["name"].as_str().expect("a name").to_owned());
    };
    assert!(
        !names.is_empty() && names.is_sorted(),
        "the setting lines: {names:?}"
    );
    // The load's lines, `setting unused` first, through `manifest loaded`.
    let load = [
        "setting unused",
        "manifest row left out",
        "market",
        "manifest loaded",
    ];
    // The started tasks' first task-state records are the store's first
    // batch, well inside a beat's second, so its `storage up` comes before
    // beat 0 or straight after it.
    let mut loaded = None;
    let mut stored = false;
    while line["msg"] != "heartbeat" {
        let msg = line["msg"].as_str().unwrap_or_default();
        if msg == "storage up" && !stored {
            stored = true;
        } else {
            assert!(load.contains(&msg), "after the settings: {line}");
        }
        if msg == "manifest loaded" {
            loaded = Some(line.clone());
        }
        line = node.next_log();
    }
    let loaded = loaded.expect("no `manifest loaded` before beat 0");
    let beat = line;
    assert_eq!(beat["msg"], "heartbeat", "after the start lines: {beat}");
    assert_eq!(beat["n"], 0, "beat 0");
    if !stored {
        let up = node.next_log();
        assert_eq!(up["msg"], "storage up", "after beat 0: {up}");
    }
    (node, loaded)
}

/// The count of `Node Stopped` records the node's writer stored.
fn stopped_records(db: &Database) -> i64 {
    db.count("SELECT count(*) FROM record_node WHERE event = 'stopped'")
}

fn assert_signal_shuts_down(signal: &str, name: &str, test: &str) {
    let mut node = started(test, &[]);
    let sent = Instant::now();
    kill(signal, node.id());

    let (msgs, lines) = node.rest();
    // The store is up since the tasks' first task states: `Node Stopped`
    // is stored with no line of its own.
    assert_eq!(msgs, ["stopping", "shutting down"], "after {signal}");
    assert_eq!(lines[0]["signal"], name, "the signal");
    assert_eq!(lines[1]["records_unwritten"], 0, "records unwritten");

    let exit = node.node.0.wait().expect("wait for dropset-node");
    assert_eq!(exit.code(), Some(0), "after {signal}");
    assert_eq!(node.stderr(), "", "nothing on standard error");
    // Prompt means well inside the 60 s default heartbeat interval.
    assert!(
        sent.elapsed() < PATIENCE,
        "shutdown after {signal} took {:?}",
        sent.elapsed()
    );
    assert_eq!(stopped_records(&node.db), 1, "Node Stopped stored");
    // A clean run drops nothing, so it stores no gap. The writer's `running`
    // is stored; its `stopped`, sent once the stop has closed the queue, is
    // let go with no drop.
    assert_eq!(node.db.count("SELECT count(*) FROM record_gap"), 0, "gaps");
    let writer = "SELECT count(*) FROM record_task_state WHERE task = 'writer'";
    assert_eq!(node.db.count(writer), 1, "the writer's task states");
}

#[test]
#[ignore = "requires a Docker daemon: runs on the shared Postgres of `make test-postgres`"]
fn terminate_logs_stopping_then_shutting_down_and_exits_zero() {
    assert_signal_shuts_down("-TERM", "SIGTERM", "terminate");
}

#[test]
#[ignore = "requires a Docker daemon: runs on the shared Postgres of `make test-postgres`"]
fn interrupt_logs_stopping_then_shutting_down_and_exits_zero() {
    assert_signal_shuts_down("-INT", "SIGINT", "interrupt");
}

/// On an empty migrated database the load finds no market: `manifest
/// loaded` at `warn` with every count 0, and the node runs on to its beats
/// and a clean stop.
#[test]
#[ignore = "requires a Docker daemon: runs on the shared Postgres of `make test-postgres`"]
fn an_empty_database_loads_no_market_at_warn_and_the_node_runs() {
    let (mut node, loaded) = started_with("empty-database", &[]);
    assert_eq!(loaded["level"], "warn", "{loaded}");
    for field in ["chains", "venues", "markets"] {
        assert_eq!(loaded[field], 0, "{field}: {loaded}");
    }
    kill("-TERM", node.id());
    let (msgs, _) = node.rest();
    assert_eq!(msgs, ["stopping", "shutting down"]);
    assert_eq!(node.node.0.wait().expect("wait").code(), Some(0));
    assert_eq!(node.stderr(), "", "nothing on standard error");
}

/// Every table the manifest's load reads, held so the load waits.
const MANIFEST_TABLES: &str = "manifest_asset, manifest_chain, manifest_change, manifest_fee, \
     manifest_market, manifest_retention, manifest_token, manifest_venue";

/// The node's connections waiting on a lock in the watcher's database.
const LOAD_WAITING: &str = "SELECT count(*) FROM pg_stat_activity \
     WHERE datname = current_database() AND application_name = 'dropset-node' \
     AND wait_event_type = 'Lock'";

/// A stop sent while the start's load waits on the manifest's tables is
/// acted on once the load ends well: no `started`, `stopping` and
/// `shutting down`, exit 0. The tables are held until the node's load is
/// seen waiting on them and the signal is sent.
#[test]
#[ignore = "requires a Docker daemon: runs on the shared Postgres of `make test-postgres`"]
fn a_stop_sent_during_the_manifest_load_is_acted_on_after_it() {
    let db = Database::new("stop-in-load");
    // Migrated ahead, so the node's own migration finds nothing to do and
    // never waits on the held tables.
    let (mut warm, _) = started_on(db, "stop-in-load-warm", &[]);
    kill("-TERM", warm.id());
    let (msgs, _) = warm.rest();
    assert_eq!(msgs, ["stopping", "shutting down"], "warm");
    assert_eq!(warm.node.0.wait().expect("wait").code(), Some(0));

    // One runtime for the whole hold, not `common::block_on`'s one per call:
    // a connection stays on the runtime that opened it.
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .expect("a runtime");
    let mut holder = runtime.block_on(warm.db.connect());
    // A second connection, outside the hold's transaction, whose view of
    // `pg_stat_activity` is taken afresh at each statement.
    let mut watcher = runtime.block_on(warm.db.connect());
    let hold = format!("BEGIN; LOCK TABLE {MANIFEST_TABLES} IN ACCESS EXCLUSIVE MODE");
    runtime
        .block_on(sqlx::raw_sql(&hold).execute(&mut holder))
        .expect("hold the tables");

    let mut node = Running::start_on(warm.db, "stop-in-load", &[]);
    // Once the load is seen waiting, the hold lasts only the signal and the
    // pause below, well inside the load's own 10 s statement limit.
    let deadline = Instant::now() + START_PATIENCE;
    loop {
        assert!(Instant::now() < deadline, "the load never waited");
        let waiting: i64 = runtime
            .block_on(sqlx::query_scalar(LOAD_WAITING).fetch_one(&mut watcher))
            .expect(LOAD_WAITING);
        if waiting > 0 {
            break;
        }
        thread::sleep(Duration::from_millis(20));
    }
    kill("-TERM", node.id());
    // Long enough for the signal to reach the stream before the load ends.
    thread::sleep(Duration::from_millis(200));
    runtime
        .block_on(sqlx::raw_sql("COMMIT").execute(&mut holder))
        .expect("release the tables");

    let (msgs, lines) = node.rest();
    assert_eq!(msgs, ["stopping", "shutting down"], "{lines:?}");
    assert_eq!(lines[0]["signal"], "SIGTERM");
    assert_eq!(node.node.0.wait().expect("wait").code(), Some(0));
    assert_eq!(node.stderr(), "", "nothing on standard error");
    assert!(!node.run_dir.pid_file().exists(), "removed at the stop");
}

/// SIGHUP reloads the unchanged manifest: the load's lines, then `manifest
/// reloaded` with nothing moved, beats around them in any order, and the
/// node runs on. Each step waits for its line, never for a time, and the
/// stop is sent only once the reload has written its last line.
#[test]
#[ignore = "requires a Docker daemon: runs on the shared Postgres of `make test-postgres`"]
fn hang_up_reloads_the_manifest_and_the_node_runs_on() {
    let mut node = started("hang-up", &[("DROPSET_NODE_HEARTBEAT_SECS", "1")]);
    kill("-HUP", node.id());
    let load = [
        "setting unused",
        "manifest row left out",
        "market",
        "manifest loaded",
    ];
    let mut beat = 0;
    let mut loaded = false;
    let reloaded = loop {
        let line = node.next_log();
        let msg = line["msg"].as_str().unwrap_or_default();
        match msg {
            // The 1 s beats keep `next_log` from timing out, so a reload
            // that never ends is bounded by beats: PATIENCE of them.
            "heartbeat" => {
                beat = line["n"].as_u64().expect("a beat number");
                assert!(beat <= PATIENCE.as_secs(), "no reload by beat {beat}");
            }
            "manifest reloaded" => break line,
            _ => assert!(load.contains(&msg), "after SIGHUP: {line}"),
        }
        loaded |= msg == "manifest loaded";
    };
    assert!(loaded, "no `manifest loaded` before {reloaded}");
    assert_eq!(reloaded["rev"], reloaded["from_rev"], "{reloaded}");
    for list in ["started", "stopped", "restarted", "retried"] {
        assert_eq!(reloaded[list], serde_json::json!([]), "{list}: {reloaded}");
    }
    // The beats go on past the reload, numbered on from the last one seen.
    let line = node.next_log();
    assert_eq!(line["msg"], "heartbeat", "after the reload: {line}");
    assert_eq!(line["n"], beat + 1, "{line} after beat {beat}");
    let alive = node.node.0.try_wait().expect("poll dropset-node");
    assert!(alive.is_none(), "SIGHUP stopped it: {alive:?}");
    kill("-TERM", node.id());
    // A loaded host may write one more beat before the stop is handled.
    let (msgs, _) = node.rest();
    let msgs: Vec<String> = msgs.into_iter().skip_while(|m| m == "heartbeat").collect();
    assert_eq!(msgs, ["stopping", "shutting down"]);
    let exit = node.node.0.wait().expect("wait for dropset-node");
    assert_eq!(exit.code(), Some(0));
    assert_eq!(node.stderr(), "", "nothing on standard error");
}

#[test]
fn a_bad_environment_prints_every_error_and_exits_two() {
    let out = node(&[
        ("DROPSET_NODE_QUEUE_MB", "big"),
        ("DROPSET_NODE_DB_PASSWORD", "local-only"),
    ])
    .output()
    .expect("run dropset-node");
    assert_eq!(out.status.code(), Some(2), "exit status");
    assert!(out.stdout.is_empty(), "no log line: {:?}", out.stdout);
    assert_eq!(
        String::from_utf8(out.stderr).expect("utf-8 stderr"),
        "dropset-node: settings: DROPSET_NODE_DB_HOST is required and not set\n\
         dropset-node: settings: DROPSET_NODE_DB_NAME is required and not set\n\
         dropset-node: settings: DROPSET_NODE_QUEUE_MB: expected a whole number, got \"big\"\n",
        "standard error"
    );
}

/// With `DROPSET_NODE_DB_MODE` `none` and no database variable, as the service
/// stack's `none` mode runs it, the node starts with no database: no migration, the
/// empty manifest, no `record` module whatever `DROPSET_NODE_ENABLE` says, so its
/// stop has no writer to report. SIGHUP reads the empty manifest again:
/// `manifest loaded` at `warn` with every count 0, then `manifest reloaded` with
/// nothing moved; the node running on past a reload is left to
/// `hang_up_reloads_the_manifest_and_the_node_runs_on`.
#[test]
fn mode_none_starts_with_no_database_and_stops_cleanly() {
    let run_dir = RunDir::new("no-database");
    let mut child = node(&[
        ("DROPSET_NODE_DB_MODE", "none"),
        ("DROPSET_NODE_ENABLE", "ingest,record"),
        ("DROPSET_NODE_HEARTBEAT_SECS", "1"),
    ])
    .env("DROPSET_NODE_RUN_DIR", run_dir.path())
    .stdout(Stdio::piped())
    .stderr(Stdio::piped())
    .spawn()
    .expect("spawn dropset-node");
    let mut stdout = BufReader::new(child.stdout.take().expect("piped stdout")).lines();
    let mut stderr = child.stderr.take().expect("piped stderr");
    let node = Reap(child);
    let msgs = tabled_msgs();
    let mut next = || {
        let line = stdout.next().expect("a line").expect("utf-8 stdout");
        log_line(&line, &msgs)
    };
    assert_eq!(next()["msg"], "started");
    let mut line = next();
    while line["msg"] == "setting" {
        let name = line["name"].as_str().expect("a name");
        assert!(
            name == "DROPSET_NODE_DB_MODE" || !name.starts_with("DROPSET_NODE_DB_"),
            "a database setting logged: {line}"
        );
        line = next();
    }
    assert_eq!(line["msg"], "manifest loaded", "{line}");
    assert_eq!(line["markets"], 0, "{line}");
    let beat = next();
    assert_eq!((&beat["msg"], &beat["n"]), (&"heartbeat".into(), &0.into()));
    assert!(run_dir.pid_file().exists(), "the pid file is written");

    // The reload waits for its lines, bounded by the beat count while the
    // 1 s beats run.
    kill("-HUP", node.0.id());
    let mut loaded = None;
    let reloaded = loop {
        let line = next();
        match line["msg"].as_str().unwrap_or_default() {
            "heartbeat" => {
                let beat = line["n"].as_u64().expect("a beat number");
                assert!(beat <= PATIENCE.as_secs(), "no reload by beat {beat}");
            }
            "manifest loaded" => loaded = Some(line),
            "manifest reloaded" => break line,
            _ => panic!("after SIGHUP: {line}"),
        }
    };
    let loaded = loaded.unwrap_or_else(|| panic!("no `manifest loaded` before {reloaded}"));
    assert_eq!(loaded["level"], "warn", "{loaded}");
    for field in ["chains", "venues", "markets"] {
        assert_eq!(loaded[field], 0, "{field}: {loaded}");
    }
    assert_eq!(
        (&reloaded["rev"], &reloaded["from_rev"]),
        (&0.into(), &0.into()),
        "{reloaded}"
    );
    for list in ["started", "stopped", "restarted", "retried"] {
        assert_eq!(reloaded[list], serde_json::json!([]), "{list}: {reloaded}");
    }

    kill("-TERM", node.0.id());
    // A loaded host may write one more beat before the stop is handled.
    let rest: Vec<String> = std::iter::from_fn(|| stdout.next())
        .map(|line| {
            let line = log_line(&line.expect("utf-8 stdout"), &msgs);
            line["msg"].as_str().unwrap_or_default().to_owned()
        })
        .skip_while(|m| m == "heartbeat")
        .collect();
    assert_eq!(rest, ["stopping", "shutting down"]);
    let mut node = node;
    assert_eq!(node.0.wait().expect("wait").code(), Some(0));
    let mut errors = String::new();
    stderr.read_to_string(&mut errors).expect("read stderr");
    assert_eq!(errors, "", "nothing on standard error");
}

/// Nothing listens on port 1, so the migration is refused at the connect,
/// before the pid file and the manifest's load: no `started`, the refusal
/// and `fatal`, exit 2.
#[test]
fn a_database_that_is_down_stops_the_start_with_exit_two() {
    let run_dir = RunDir::new("database-down");
    let out = node_in(
        run_dir.path(),
        &[
            ("DROPSET_NODE_DB_HOST", "127.0.0.1"),
            ("DROPSET_NODE_DB_PORT", "1"),
        ],
    )
    .output()
    .expect("run dropset-node");
    assert_eq!(out.status.code(), Some(2), "exit status");
    let msgs = tabled_msgs();
    let lines: Vec<Value> = String::from_utf8(out.stdout)
        .expect("utf-8 stdout")
        .lines()
        .map(|line| log_line(line, &msgs))
        .collect();
    let names: Vec<&str> = lines.iter().filter_map(|l| l["msg"].as_str()).collect();
    assert_eq!(names, ["migration refused", "fatal"]);
    let error = lines[0]["error"].as_str().expect("the error");
    assert!(
        error.starts_with("cannot connect to node@127.0.0.1:1"),
        "{error}"
    );
    assert_eq!(lines[1]["error"], "the database could not be migrated");
    assert_eq!(lines[1]["exit_code"], 2);
    assert!(out.stderr.is_empty(), "nothing on standard error");
    assert!(!run_dir.pid_file().exists(), "no file before the migration");
}

#[test]
#[ignore = "requires a Docker daemon: runs on the shared Postgres of `make test-postgres`"]
fn the_heartbeat_follows_its_setting() {
    let node = started(
        "heartbeat",
        &[
            ("DROPSET_NODE_HEARTBEAT_SECS", "1"),
            ("DROPSET_NODE_WORKER_THREADS", "3"),
        ],
    );
    let since = Instant::now();
    let beat = node.next_log();
    assert_eq!(beat["msg"], "heartbeat", "beat 1");
    assert_eq!(beat["n"], 1, "the next beat's n");
    let interval = beat["interval_ms"].as_u64().expect("interval_ms");
    assert!((900..5_000).contains(&interval), "interval_ms {interval}");
    // The writer, the retention job and the sampler, on with the default
    // `ingest` and `record` modules and the database, are the three tasks.
    assert_eq!(
        beat["tasks"],
        serde_json::json!({"running": 3, "backoff": 0, "parked": 0})
    );
    assert!(
        since.elapsed() < PATIENCE,
        "a 1 s heartbeat took {:?}",
        since.elapsed()
    );
}
