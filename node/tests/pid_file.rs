//! The pid file, as the running node keeps it: there with the node's id by
//! the time `started` is logged, overwritten whatever an earlier process
//! left, removed on a clean stop only while it still holds this node's id,
//! and never a reason to refuse to start; and `dropset-node reload`, which
//! signals the node only while it holds the file's lock. Each test has its
//! own run directory, and one that starts the node its own database on the
//! shared Postgres.

#![cfg(unix)]

mod common;

use std::fs;
use std::io::{BufRead, BufReader, Read};
use std::path::Path;
use std::process::{ChildStdout, Stdio};

use serde_json::Value;

use common::{kill, log_line, node_on, tabled_msgs, Database, Reap, RunDir};

/// Starts the node with `run_dir` as its run directory, on a database named
/// for `test`, and reads its first line, which must be `started`.
fn start(test: &str, run_dir: &Path) -> (Reap, BufReader<ChildStdout>) {
    let child = node_on(&Database::new(test), run_dir, &[])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn dropset-node");
    let mut node = Reap(child);
    let mut stdout = BufReader::new(node.0.stdout.take().expect("piped stdout"));
    let started = next_line(&mut stdout);
    assert_eq!(started["msg"], "started", "first line: {started}");
    (node, stdout)
}

/// The next line on standard output, checked as a log line.
fn next_line(stdout: &mut BufReader<ChildStdout>) -> Value {
    let mut line = String::new();
    stdout.read_line(&mut line).expect("read a line");
    log_line(line.trim_end(), &tabled_msgs())
}

/// Stops the node on the terminate signal, asserts a clean exit with
/// nothing on standard error, and returns the log lines after the
/// settings' block. The empty manifest's `manifest loaded`, at `warn`, is
/// left out, so a test's warnings are its own.
fn stop(mut node: Reap, mut stdout: BufReader<ChildStdout>) -> Vec<Value> {
    kill("-TERM", node.0.id());
    let mut rest = String::new();
    stdout.read_to_string(&mut rest).expect("read stdout");
    let exit = node.0.wait().expect("wait for dropset-node");
    assert!(exit.success(), "dropset-node exited with {exit}");
    let mut stderr = String::new();
    node.0
        .stderr
        .take()
        .expect("piped stderr")
        .read_to_string(&mut stderr)
        .expect("read stderr");
    assert_eq!(stderr, "", "nothing on standard error");
    let msgs = tabled_msgs();
    rest.lines()
        .map(|line| log_line(line, &msgs))
        .filter(|line| line["msg"] != "manifest loaded")
        .collect()
}

#[test]
#[ignore = "requires a Docker daemon: runs on the shared Postgres of `make test-postgres`"]
fn the_file_holds_the_id_at_start_and_is_gone_after_a_stop() {
    let run_dir = RunDir::new("lifecycle");
    let (node, stdout) = start("lifecycle", run_dir.path());
    assert_eq!(
        fs::read_to_string(run_dir.pid_file()).expect("the pid file is there"),
        format!("{}\n", node.0.id())
    );
    let lines = stop(node, stdout);
    let last = lines.last().expect("a line after the settings");
    assert_eq!(last["msg"], "shutting down");
    // The health file stays at exit, as its own test checks; nothing else.
    let left: Vec<_> = fs::read_dir(run_dir.path())
        .expect("read the run directory")
        .map(|entry| entry.expect("an entry").file_name())
        .filter(|name| name != "dropset-node.alive")
        .collect();
    assert!(left.is_empty(), "left behind: {left:?}");
}

#[test]
#[ignore = "requires a Docker daemon: runs on the shared Postgres of `make test-postgres`"]
fn a_file_left_by_another_process_is_overwritten_at_start() {
    let run_dir = RunDir::new("stale");
    fs::write(run_dir.pid_file(), "1\n").expect("seed a stale file");
    let (node, stdout) = start("stale", run_dir.path());
    assert_eq!(
        fs::read_to_string(run_dir.pid_file()).expect("read"),
        format!("{}\n", node.0.id())
    );
    stop(node, stdout);
}

#[test]
#[ignore = "requires a Docker daemon: runs on the shared Postgres of `make test-postgres`"]
fn a_file_another_node_took_over_is_left_in_place_at_stop() {
    let run_dir = RunDir::new("taken-over");
    let (node, stdout) = start("taken-over", run_dir.path());
    // A second node started in the same directory writes its own id.
    fs::write(run_dir.pid_file(), "999999\n").expect("overwrite");
    let lines = stop(node, stdout);
    assert_eq!(
        fs::read_to_string(run_dir.pid_file()).expect("still there"),
        "999999\n"
    );
    // Leaving another node's file is not a failure, so nothing warns.
    assert!(
        lines.iter().all(|line| line["level"] != "warn"),
        "a warning: {lines:?}"
    );
}

/// Runs `dropset-node reload` with `run_dir` as the run directory and
/// nothing else in its environment: its exit status, standard output and
/// standard error.
fn reload(run_dir: &str) -> (Option<i32>, String, String) {
    let output = common::node(&[("DROPSET_NODE_RUN_DIR", run_dir)])
        .arg("reload")
        .output()
        .expect("run dropset-node reload");
    (
        output.status.code(),
        String::from_utf8(output.stdout).expect("UTF-8 stdout"),
        String::from_utf8(output.stderr).expect("UTF-8 stderr"),
    )
}

fn text(path: &Path) -> &str {
    path.to_str().expect("a UTF-8 test path")
}

#[test]
#[ignore = "requires a Docker daemon: runs on the shared Postgres of `make test-postgres`"]
fn reload_signals_the_running_node_which_runs_on() {
    let run_dir = RunDir::new("reload-sent");
    let (node, stdout) = start("reload-sent", run_dir.path());
    let (exit, out, err) = reload(text(run_dir.path()));
    assert_eq!(
        out,
        format!(
            "dropset-node reload: signalled the node, pid {}\n",
            node.0.id()
        )
    );
    assert_eq!((exit, err.as_str()), (Some(0), ""));
    // The signal does nothing yet: the node stops cleanly, its pid file
    // removed as after any stop.
    let lines = stop(node, stdout);
    assert_eq!(
        lines.last().map(|line| line["msg"].clone()),
        Some("shutting down".into())
    );
    assert!(!run_dir.pid_file().exists());
}

#[test]
fn reload_with_no_live_node_signals_nobody() {
    let no_node = "dropset-node reload: no running node; the manifest is read at the next start\n";
    let run_dir = RunDir::new("reload-no-node");
    assert_eq!(
        reload(text(run_dir.path())),
        (Some(0), no_node.to_owned(), String::new()),
        "no file"
    );
    // Process 1 is always alive, so a signal would be refused (exit 5): an
    // unlocked file must not be signalled at all.
    for seed in ["1\n", "not a process id\n"] {
        fs::write(run_dir.pid_file(), seed).expect("seed the file");
        assert_eq!(
            reload(text(run_dir.path())),
            (Some(0), no_node.to_owned(), String::new()),
            "{seed:?}"
        );
    }
}

#[test]
fn reload_with_a_bad_run_directory_exits_2() {
    let (exit, out, err) = reload(" ");
    assert_eq!((exit, out.as_str()), (Some(2), ""));
    assert!(
        err.contains("DROPSET_NODE_RUN_DIR is set but empty"),
        "{err}"
    );
}

#[test]
#[ignore = "requires a Docker daemon: runs on the shared Postgres of `make test-postgres`"]
fn an_unwritable_run_directory_warns_and_the_node_runs_on() {
    let run_dir = RunDir::new("unwritable");
    let missing = run_dir.path().join("absent");
    let (node, mut stdout) = start("unwritable", &missing);

    let warning = next_line(&mut stdout);
    assert_eq!(
        warning["msg"], "pid file failed",
        "after started: {warning}"
    );
    assert_eq!(warning["level"], "warn");
    assert_eq!(
        warning["path"],
        missing.join("dropset-node.pid").display().to_string()
    );
    assert!(
        warning["error"].as_str().is_some_and(|e| !e.is_empty()),
        "no error text: {warning}"
    );

    // Nothing was written, so a clean stop has nothing to remove or warn
    // of. The health file fails in the same directory, which is its own
    // warning, once.
    let lines = stop(node, stdout);
    assert_eq!(
        lines.last().map(|line| line["msg"].clone()),
        Some("shutting down".into())
    );
    let warnings: Vec<&Value> = lines
        .iter()
        .filter(|line| line["level"] == "warn")
        .collect();
    assert!(
        warnings
            .iter()
            .all(|line| line["msg"] == "health file failed"),
        "a second pid file warning: {lines:?}"
    );
    assert_eq!(warnings.len(), 1, "the health file's, once: {lines:?}");
}
