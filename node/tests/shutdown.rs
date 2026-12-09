//! The node, sent the terminate signal (a host's stop) or the interrupt
//! signal (Ctrl-C), logs `shutting down` and exits with success, without
//! waiting for the next heartbeat. Given a bad environment, it prints every
//! error on standard error and exits with status 2 before any log line.
//! Every line it writes to standard output, bar the settings' plain-text
//! block after `started`, is one JSON object, `ts`, `level` and `msg`
//! first, its `msg` one in the table of lines.

#![cfg(unix)]

mod common;

use std::io::{BufRead, BufReader, Read};
use std::process::Stdio;
use std::time::{Duration, Instant};

use serde_json::Value;

use common::{
    kill, log_line, node, node_in, tabled_msgs, Reap, RunDir, SETTING_PREFIX, SIBLING_BINARY,
};

fn assert_signal_shuts_down(signal: &str, test: &str) {
    let msgs = tabled_msgs();
    let run_dir = RunDir::new(test);
    let child = node_in(run_dir.path(), &[])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn dropset-node");
    let mut node = Reap(child);
    let mut stdout = BufReader::new(node.0.stdout.take().expect("piped stdout"));

    // The handler is installed before the start line is written, so once
    // the line is read the signal is caught rather than killing the process.
    let mut line = String::new();
    stdout.read_line(&mut line).expect("read the start line");
    let started = log_line(line.trim_end(), &msgs);
    assert_eq!(
        started["msg"], "started",
        "first line: {line:?}: {SIBLING_BINARY}"
    );
    assert_eq!(
        started["pid"],
        node.0.id(),
        "the pid on {line:?}: {SIBLING_BINARY}"
    );

    let sent = Instant::now();
    kill(signal, node.0.id());

    // The setting lines follow the start line, as one block; every other
    // line is a log line, and `shutting down` is the last.
    let mut lines = Vec::new();
    loop {
        line.clear();
        let read = stdout.read_line(&mut line).expect("read a line");
        if read == 0 {
            break;
        }
        lines.push(line.trim_end().to_owned());
    }
    let settings = lines
        .iter()
        .take_while(|line| line.starts_with(SETTING_PREFIX))
        .count();
    assert!(
        lines[..settings]
            .contains(&"dropset-node setting DROPSET_NODE_DB_HOST localhost set".to_owned()),
        "no DB_HOST setting line after {signal}: {lines:?}: {SIBLING_BINARY}"
    );
    let logged: Vec<Value> = lines[settings..]
        .iter()
        .map(|l| log_line(l, &msgs))
        .collect();
    let last = logged
        .last()
        .unwrap_or_else(|| panic!("no line after the settings: {lines:?}: {SIBLING_BINARY}"));
    assert_eq!(
        last["msg"], "shutting down",
        "after {signal}: {lines:?}: {SIBLING_BINARY}"
    );
    assert_eq!(
        last["records_unwritten"], 0,
        "records unwritten: {SIBLING_BINARY}"
    );

    let exit = node.0.wait().expect("wait for dropset-node");
    assert!(
        exit.success(),
        "dropset-node exited with {exit} after {signal}"
    );
    let mut stderr = String::new();
    node.0
        .stderr
        .take()
        .expect("piped stderr")
        .read_to_string(&mut stderr)
        .expect("read stderr");
    assert_eq!(stderr, "", "nothing on standard error: {SIBLING_BINARY}");
    // Prompt means well inside the 60 s default heartbeat interval.
    assert!(
        sent.elapsed() < Duration::from_secs(10),
        "shutdown after {signal} took {:?}",
        sent.elapsed()
    );
}

#[test]
fn terminate_logs_shutting_down_and_exits_zero() {
    assert_signal_shuts_down("-TERM", "terminate");
}

#[test]
fn interrupt_logs_shutting_down_and_exits_zero() {
    assert_signal_shuts_down("-INT", "interrupt");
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
    let msgs = tabled_msgs();
    let run_dir = RunDir::new("heartbeat");
    let child = node_in(run_dir.path(), &[("DROPSET_NODE_HEARTBEAT_SECS", "1")])
        .stdout(Stdio::piped())
        .spawn()
        .expect("spawn dropset-node");
    let mut node = Reap(child);
    let stdout = BufReader::new(node.0.stdout.take().expect("piped stdout"));
    let started = Instant::now();
    let beat = stdout
        .lines()
        .map(|line| line.expect("read a line"))
        // The start line, then the settings' block.
        .skip(1)
        .skip_while(|line| line.starts_with(SETTING_PREFIX))
        .map(|line| log_line(&line, &msgs))
        .find(|line| line["msg"] == "heartbeat")
        .unwrap_or_else(|| panic!("no heartbeat line: {SIBLING_BINARY}"));
    assert_eq!(beat["n"], 1, "the first heartbeat's n: {SIBLING_BINARY}");
    assert!(
        started.elapsed() < Duration::from_secs(10),
        "a 1 s heartbeat took {:?}",
        started.elapsed()
    );
}
