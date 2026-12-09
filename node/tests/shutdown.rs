//! The node, sent the terminate signal (a host's stop) or the interrupt
//! signal (Ctrl-C), logs `stopping`, then `shutting down`, and exits with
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

use common::{
    kill, log_line, node, node_in, tabled_msgs, Reap, RunDir, SETTING_PREFIX, SIBLING_BINARY,
};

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

    /// The next log line, past the settings' plain-text block.
    fn next_log(&self) -> Value {
        loop {
            let line = self.next(PATIENCE).expect("a line before the end");
            if !line.starts_with(SETTING_PREFIX) {
                return log_line(&line, &self.msgs);
            }
        }
    }

    /// The `msg` of every log line still to come, until standard output
    /// closes, with the lines themselves.
    fn rest(&self) -> (Vec<String>, Vec<Value>) {
        let lines: Vec<Value> = std::iter::from_fn(|| self.next(PATIENCE))
            .filter(|line| !line.starts_with(SETTING_PREFIX))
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
/// block, then beat 0.
fn started(test: &str, extra: &[(&str, &str)]) -> Running {
    let node = Running::start(test, extra);
    // The handlers are installed before the start line is written, so once
    // the line is read a signal is caught rather than killing the process.
    let line = node.next(PATIENCE).expect("the start line");
    let first = log_line(&line, &node.msgs);
    assert_eq!(
        first["msg"], "started",
        "first line: {line:?}: {SIBLING_BINARY}"
    );
    assert_eq!(
        first["pid"],
        node.id(),
        "the pid on {line:?}: {SIBLING_BINARY}"
    );
    // The setting's value, else its default.
    let workers = extra
        .iter()
        .find(|(name, _)| *name == "DROPSET_NODE_WORKER_THREADS")
        .map_or(4, |(_, value)| value.parse::<u64>().expect("a number"));
    assert_eq!(
        first["workers"], workers,
        "the worker threads: {SIBLING_BINARY}"
    );
    let beat = node.next_log();
    assert_eq!(
        beat["msg"], "heartbeat",
        "after the start lines: {beat}: {SIBLING_BINARY}"
    );
    assert_eq!(beat["n"], 0, "beat 0: {SIBLING_BINARY}");
    node
}

fn assert_signal_shuts_down(signal: &str, name: &str, test: &str) {
    let mut node = started(test, &[]);
    let sent = Instant::now();
    kill(signal, node.id());

    let (msgs, lines) = node.rest();
    assert_eq!(
        msgs,
        ["stopping", "shutting down"],
        "after {signal}: {SIBLING_BINARY}"
    );
    assert_eq!(lines[0]["signal"], name, "the signal: {SIBLING_BINARY}");
    assert_eq!(
        lines[1]["records_unwritten"], 0,
        "records unwritten: {SIBLING_BINARY}"
    );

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
fn terminate_logs_stopping_then_shutting_down_and_exits_zero() {
    assert_signal_shuts_down("-TERM", "SIGTERM", "terminate");
}

#[test]
fn interrupt_logs_stopping_then_shutting_down_and_exits_zero() {
    assert_signal_shuts_down("-INT", "SIGINT", "interrupt");
}

#[test]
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
    assert_eq!(msgs, ["stopping", "shutting down"], "{SIBLING_BINARY}");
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
    assert!(
        out.stdout.is_empty(),
        "no log line: {:?}: {SIBLING_BINARY}",
        out.stdout
    );
    assert_eq!(
        String::from_utf8(out.stderr).expect("utf-8 stderr"),
        "dropset-node: settings: DROPSET_NODE_DB_HOST is required and not set\n\
         dropset-node: settings: DROPSET_NODE_DB_NAME is required and not set\n\
         dropset-node: settings: DROPSET_NODE_QUEUE_MB: expected a whole number, got \"big\"\n",
        "standard error: {SIBLING_BINARY}"
    );
}

#[test]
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
    assert_eq!(beat["msg"], "heartbeat", "beat 1: {SIBLING_BINARY}");
    assert_eq!(beat["n"], 1, "the next beat's n: {SIBLING_BINARY}");
    let interval = beat["interval_ms"].as_u64().expect("interval_ms");
    assert!((900..5_000).contains(&interval), "interval_ms {interval}");
    assert_eq!(
        beat["tasks"],
        serde_json::json!({"running": 0, "backoff": 0, "parked": 0})
    );
    assert!(
        since.elapsed() < PATIENCE,
        "a 1 s heartbeat took {:?}",
        since.elapsed()
    );
}
