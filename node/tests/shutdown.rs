//! The node, sent the terminate signal (a host's stop) or the interrupt
//! signal (Ctrl-C), prints the shutdown line and exits with success, without
//! waiting for the next heartbeat. Given a bad environment, it prints every
//! error and exits with status 2 before its start line.

#![cfg(unix)]

use std::io::{BufRead, BufReader};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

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

/// Kills the node if an assertion fails first, so a failing run never
/// leaves the process behind. Once the node has exited, the kill is a no-op.
struct Reap(Child);

impl Drop for Reap {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn assert_signal_shuts_down(signal: &str) {
    let child = node(&VALID)
        .stdout(Stdio::piped())
        .spawn()
        .expect("spawn dropset-node");
    let mut node = Reap(child);
    let mut stdout = BufReader::new(node.0.stdout.take().expect("piped stdout"));

    // The handler is installed before the start line prints, so once the
    // line is read the signal is caught rather than killing the process.
    let mut line = String::new();
    stdout.read_line(&mut line).expect("read the start line");
    assert!(
        line.starts_with("dropset-node ") && line.trim_end().ends_with(" started"),
        "unexpected start line: {line:?}"
    );

    let sent = Instant::now();
    let status = Command::new("kill")
        .args([signal, &node.0.id().to_string()])
        .status()
        .expect("run kill");
    assert!(status.success(), "kill {signal} failed: {status}");

    // The setting lines follow the start line; the shutdown line comes
    // after them, whenever the signal lands.
    let mut settings = Vec::new();
    loop {
        line.clear();
        let read = stdout.read_line(&mut line).expect("read a line");
        assert!(read > 0, "stdout closed before the shutdown line");
        if line.trim_end() == "dropset-node shutting down" {
            break;
        }
        assert!(
            line.starts_with("dropset-node setting "),
            "unexpected line after {signal}: {line:?}"
        );
        settings.push(line.trim_end().to_owned());
    }
    // The node prints its setting lines in full before it waits on a
    // signal, so they are all there by the shutdown line.
    assert!(
        settings.contains(&"dropset-node setting DROPSET_NODE_DB_HOST localhost set".to_owned()),
        "no DB_HOST setting line after {signal}: {settings:?}"
    );

    let exit = node.0.wait().expect("wait for dropset-node");
    assert!(
        exit.success(),
        "dropset-node exited with {exit} after {signal}"
    );
    // Prompt means well inside the 60 s heartbeat interval.
    assert!(
        sent.elapsed() < Duration::from_secs(10),
        "shutdown after {signal} took {:?}",
        sent.elapsed()
    );
}

#[test]
fn terminate_prints_the_shutdown_line_and_exits_zero() {
    assert_signal_shuts_down("-TERM");
}

#[test]
fn interrupt_prints_the_shutdown_line_and_exits_zero() {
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
    assert!(out.stdout.is_empty(), "no start line: {:?}", out.stdout);
    assert_eq!(
        String::from_utf8(out.stderr).expect("utf-8 stderr"),
        "dropset-node: settings: DROPSET_NODE_DB_HOST is required and not set\n\
         dropset-node: settings: DROPSET_NODE_DB_NAME is required and not set\n\
         dropset-node: settings: DROPSET_NODE_QUEUE_MB: expected a whole number, got \"big\"\n"
    );
}

#[test]
fn the_heartbeat_follows_its_setting() {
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
        .find(|line| line.starts_with("dropset-node heartbeat"));
    assert_eq!(beat.as_deref(), Some("dropset-node heartbeat 1"));
    assert!(
        started.elapsed() < Duration::from_secs(10),
        "a 1 s heartbeat took {:?}",
        started.elapsed()
    );
}
