//! The node, sent the terminate signal (a host's stop) or the interrupt
//! signal (Ctrl-C), logs `shutting down` and exits with success, without
//! waiting for the next heartbeat. Given a bad environment, it prints every
//! error on standard error and exits with status 2 before any log line.
//! Every line it writes to standard output, bar the settings' plain-text
//! block after `started`, is one JSON object, `ts`, `level` and `msg`
//! first, its `msg` one in the table of lines.

#![cfg(unix)]

use std::io::{BufRead, BufReader, Read};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use serde_json::Value;

/// The node with only `vars` in its environment, so nothing inherited
/// from the shell running the tests can change what it reads.
fn node(vars: &[(&str, &str)]) -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_dropset-node"));
    command.env_clear().envs(vars.iter().copied());
    command
}

/// The least environment the node starts with.
const VALID: [(&str, &str); 3] = [
    ("DROPSET_NODE_DB_HOST", "localhost"),
    ("DROPSET_NODE_DB_NAME", "dropset"),
    ("DROPSET_NODE_DB_PASSWORD", "local-only"),
];

/// The settings' plain-text start lines, which the line check skips until
/// the event-lines design gives the `setting` line its fields.
const SETTING_PREFIX: &str = "dropset-node setting ";

/// Kills the node if an assertion fails first, so a failing run never
/// leaves the process behind. Once the node has exited, the kill is a no-op.
struct Reap(Child);

impl Drop for Reap {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

/// The `msg` values in the table of lines in `docs/node.md`, which a unit
/// test holds equal to the node's own list.
fn tabled_msgs() -> Vec<String> {
    include_str!("../../docs/node.md")
        .lines()
        .skip_while(|line| *line != "## What it prints")
        .skip(1)
        .take_while(|line| !line.starts_with("## "))
        .filter_map(|line| line.strip_prefix("| `"))
        .filter_map(|rest| rest.split_once('`'))
        .map(|(msg, _)| msg.to_owned())
        .collect()
}

/// `line` as a log line: one JSON object whose first three fields are
/// `ts`, `level` and `msg`, in that order, its `msg` in the table.
fn log_line(line: &str, msgs: &[String]) -> Value {
    let parsed: Value = serde_json::from_str(line)
        .unwrap_or_else(|err| panic!("not a JSON line ({err}): {line:?}"));
    let object = parsed
        .as_object()
        .unwrap_or_else(|| panic!("not an object: {line:?}"));
    let field = |name: &str| {
        object
            .get(name)
            .and_then(Value::as_str)
            .unwrap_or_else(|| panic!("no {name}: {line:?}"))
    };
    let (ts, level, msg) = (field("ts"), field("level"), field("msg"));
    let head = format!("{{\"ts\":\"{ts}\",\"level\":\"{level}\",\"msg\":\"{msg}\"");
    assert!(
        line.starts_with(&head),
        "ts, level, msg not first: {line:?}"
    );
    assert!(
        msgs.iter().any(|m| m == msg),
        "msg not in the table: {line:?}"
    );
    parsed
}

fn assert_signal_shuts_down(signal: &str) {
    let msgs = tabled_msgs();
    let child = node(&VALID)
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
    assert_eq!(started["msg"], "started", "first line: {line:?}");
    assert_eq!(started["pid"], node.0.id(), "the pid on {line:?}");

    let sent = Instant::now();
    let status = Command::new("kill")
        .args([signal, &node.0.id().to_string()])
        .status()
        .expect("run kill");
    assert!(status.success(), "kill {signal} failed: {status}");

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
        "no DB_HOST setting line after {signal}: {lines:?}"
    );
    let logged: Vec<Value> = lines[settings..]
        .iter()
        .map(|l| log_line(l, &msgs))
        .collect();
    let last = logged
        .last()
        .unwrap_or_else(|| panic!("no line after the settings: {lines:?}"));
    assert_eq!(last["msg"], "shutting down", "after {signal}: {lines:?}");
    assert_eq!(last["records_unwritten"], 0);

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
    assert_eq!(stderr, "", "nothing on standard error");
    // Prompt means well inside the 60 s default heartbeat interval.
    assert!(
        sent.elapsed() < Duration::from_secs(10),
        "shutdown after {signal} took {:?}",
        sent.elapsed()
    );
}

#[test]
fn terminate_logs_shutting_down_and_exits_zero() {
    assert_signal_shuts_down("-TERM");
}

#[test]
fn interrupt_logs_shutting_down_and_exits_zero() {
    assert_signal_shuts_down("-INT");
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
         dropset-node: settings: DROPSET_NODE_QUEUE_MB: expected a whole number, got \"big\"\n"
    );
}

#[test]
fn the_heartbeat_follows_its_setting() {
    let msgs = tabled_msgs();
    let mut vars = VALID.to_vec();
    vars.push(("DROPSET_NODE_HEARTBEAT_SECS", "1"));
    let child = node(&vars)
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
        .expect("a heartbeat line");
    assert_eq!(beat["n"], 1);
    assert!(
        started.elapsed() < Duration::from_secs(10),
        "a 1 s heartbeat took {:?}",
        started.elapsed()
    );
}
