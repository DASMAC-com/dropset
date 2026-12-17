//! The node, sent the terminate signal (a host's stop) or the interrupt
//! signal (Ctrl-C), logs `stopping`, then `storage up` as its writer
//! stores `Node Stopped`, then `shutting down`, and exits with
//! success, without waiting for the next heartbeat. SIGHUP neither stops
//! it nor writes a line. Given a bad environment, it prints every error on
//! standard error and exits with status 2 before any log line. Every line
//! it writes to standard output, bar the settings' plain-text block after
//! `started`, is one JSON object, `ts`, `level` and `msg` first, its `msg`
//! one in the table of lines.

#![cfg(unix)]

mod common;

use std::io::{BufRead, BufReader, Read};
use std::process::Stdio;
use std::sync::mpsc::{self, Receiver};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::Value;

use common::{kill, log_line, node, node_in, tabled_msgs, Reap, RunDir};

/// The longest any one expected line may take to arrive.
const PATIENCE: Duration = Duration::from_secs(10);

/// A running node in a run directory of its own, its standard output read
/// line by line on a thread so a test can wait for a line with a limit.
struct Running {
    node: Reap,
    lines: Receiver<String>,
    msgs: Vec<String>,
    _run_dir: RunDir,
}

impl Running {
    fn start(test: &str, extra: &[(&str, &str)]) -> Running {
        let run_dir = RunDir::new(test);
        let mut child = node_in(run_dir.path(), extra)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .expect("spawn dropset-node");
        let stdout = BufReader::new(child.stdout.take().expect("piped stdout"));
        let (sender, lines) = mpsc::channel();
        thread::spawn(move || {
            for line in stdout.lines() {
                let Ok(line) = line else { return };
                if sender.send(line).is_err() {
                    return;
                }
            }
        });
        Running {
            node: Reap(child),
            lines,
            msgs: tabled_msgs(),
            _run_dir: run_dir,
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

/// Starts the node and reads its start lines: `started`, the settings'
/// block, the manifest's lines, then beat 0.
fn started(test: &str, extra: &[(&str, &str)]) -> Running {
    let node = Running::start(test, extra);
    // The handlers are installed before the start line is written, so once
    // the line is read a signal is caught rather than killing the process.
    let line = node.next(PATIENCE).expect("the start line");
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
    let mut loaded = false;
    while line["msg"] != "heartbeat" {
        let msg = line["msg"].as_str().unwrap_or_default();
        assert!(load.contains(&msg), "after the settings: {line}");
        loaded |= msg == "manifest loaded";
        line = node.next_log();
    }
    assert!(loaded, "no `manifest loaded` before beat 0");
    let beat = line;
    assert_eq!(beat["msg"], "heartbeat", "after the start lines: {beat}");
    assert_eq!(beat["n"], 0, "beat 0");
    node
}

fn assert_signal_shuts_down(signal: &str, name: &str, test: &str) {
    let mut node = started(test, &[]);
    let sent = Instant::now();
    kill(signal, node.id());

    let (msgs, lines) = node.rest();
    // The writer stores `Node Stopped`, the first record the store takes.
    assert_eq!(
        msgs,
        ["stopping", "storage up", "shutting down"],
        "after {signal}"
    );
    assert_eq!(lines[0]["signal"], name, "the signal");
    assert_eq!(lines[2]["records_unwritten"], 0, "records unwritten");

    let exit = node.node.0.wait().expect("wait for dropset-node");
    assert_eq!(exit.code(), Some(0), "after {signal}");
    assert_eq!(node.stderr(), "", "nothing on standard error");
    // Prompt means well inside the 60 s default heartbeat interval.
    assert!(
        sent.elapsed() < PATIENCE,
        "shutdown after {signal} took {:?}",
        sent.elapsed()
    );
}

#[test]
#[ignore = "needs a migrated database: the node opens its database before `started`"]
fn terminate_logs_stopping_then_shutting_down_and_exits_zero() {
    assert_signal_shuts_down("-TERM", "SIGTERM", "terminate");
}

#[test]
#[ignore = "needs a migrated database: the node opens its database before `started`"]
fn interrupt_logs_stopping_then_shutting_down_and_exits_zero() {
    assert_signal_shuts_down("-INT", "SIGINT", "interrupt");
}

#[test]
#[ignore = "needs a migrated database: the node opens its database before `started`"]
fn hang_up_neither_stops_the_node_nor_writes_a_line() {
    let mut node = started("hang-up", &[("DROPSET_NODE_HEARTBEAT_SECS", "1")]);
    kill("-HUP", node.id());
    // Two more beats, one second apart, and nothing between them.
    for n in [1, 2] {
        let line = node.next_log();
        assert_eq!(line["msg"], "heartbeat", "after SIGHUP: {line}");
        assert_eq!(line["n"], n);
    }
    let alive = node.node.0.try_wait().expect("poll dropset-node");
    assert!(alive.is_none(), "SIGHUP stopped it: {alive:?}");
    kill("-TERM", node.id());
    // A loaded host may write one more beat before the stop is handled.
    let (msgs, _) = node.rest();
    let msgs: Vec<String> = msgs.into_iter().skip_while(|m| m == "heartbeat").collect();
    assert_eq!(msgs, ["stopping", "storage up", "shutting down"]);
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
#[ignore = "needs a migrated database: the node opens its database before `started`"]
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
    // The writer, on with the default `record` module, is the one task.
    assert_eq!(
        beat["tasks"],
        serde_json::json!({"running": 1, "backoff": 0, "parked": 0})
    );
    assert!(
        since.elapsed() < PATIENCE,
        "a 1 s heartbeat took {:?}",
        since.elapsed()
    );
}
