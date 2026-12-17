//! The health check as a host runs it: the running node's file, left in
//! place at exit, and `dropset-node health` answering from it with none
//! of the node's settings, and an unknown argument refused before any
//! node starts. Each test has its own run directory.

#![cfg(unix)]

mod common;

use std::fs;
use std::io::{BufRead, BufReader, Read};
use std::process::{Output, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::Value;

use common::{kill, log_line, node, node_in, tabled_msgs, Reap, RunDir};

/// `dropset-node <args>` with only `vars` in its environment.
fn run(args: &[&str], vars: &[(&str, &str)]) -> Output {
    node(vars).args(args).output().expect("run dropset-node")
}

fn text(bytes: &[u8]) -> String {
    String::from_utf8(bytes.to_vec()).expect("UTF-8")
}

#[test]
#[ignore = "needs a migrated database: the node loads its manifest before `started`"]
fn the_running_node_keeps_the_file_and_health_answers_from_it() {
    let run_dir = RunDir::new("health-running");
    let alive = run_dir.path().join("dropset-node.alive");
    let child = node_in(run_dir.path(), &[])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .expect("spawn dropset-node");
    let mut node = Reap(child);
    let mut stdout = BufReader::new(node.0.stdout.take().expect("piped stdout"));
    let msgs = tabled_msgs();
    let mut line = String::new();
    // Past `started` and the settings' block, to beat 0.
    loop {
        line.clear();
        stdout.read_line(&mut line).expect("read a line");
        if line.starts_with(common::SETTING_PREFIX) {
            continue;
        }
        let parsed: Value = log_line(line.trim_end(), &msgs);
        if parsed["msg"] == "heartbeat" {
            break;
        }
    }
    // The write follows beat 0's line; give the loop a moment to make it.
    let deadline = Instant::now() + Duration::from_secs(5);
    while !alive.exists() && Instant::now() < deadline {
        thread::sleep(Duration::from_millis(20));
    }
    let contents: Value = serde_json::from_str(&fs::read_to_string(&alive).expect("the file"))
        .expect("one JSON object");
    assert_eq!(contents["n"], 0);
    assert_eq!(contents["max_age_secs"], 30);

    let dir = run_dir.path().to_str().expect("a UTF-8 path");
    let answer = run(&["health"], &[("DROPSET_NODE_RUN_DIR", dir)]);
    let printed = text(&answer.stdout);
    assert_eq!(answer.status.code(), Some(0), "{printed}");
    assert!(printed.starts_with("healthy: beat 0, "), "{printed:?}");
    assert!(printed.ends_with("s ago\n"), "{printed:?}");

    kill("-TERM", node.0.id());
    let mut rest = String::new();
    stdout.read_to_string(&mut rest).expect("read stdout");
    assert!(node.0.wait().expect("wait").success());
    assert!(alive.exists(), "the file is left in place at exit");
}

#[test]
fn health_answers_with_the_nodes_required_settings_unset() {
    let run_dir = RunDir::new("health-bare");
    let dir = run_dir.path().to_str().expect("a UTF-8 path");
    // None of `VALID`, and a name the node would refuse.
    let vars = [("DROPSET_NODE_RUN_DIR", dir), ("DROPSET_NODE_NOPE", "x")];
    let missing = run(&["health"], &vars);
    assert_eq!(missing.status.code(), Some(1));
    assert_eq!(
        text(&missing.stdout),
        format!("unhealthy: missing: {dir}/dropset-node.alive\n")
    );
    assert_eq!(text(&missing.stderr), "");

    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs();
    let file = format!("{{\"ts\":{now},\"n\":9,\"max_age_secs\":30}}\n");
    fs::write(run_dir.path().join("dropset-node.alive"), file).unwrap();
    let healthy = run(&["health"], &vars);
    assert_eq!(healthy.status.code(), Some(0));
    assert!(text(&healthy.stdout).starts_with("healthy: beat 9, "));
    // It read the file and wrote nothing: no pid file, no log line.
    assert!(!run_dir.pid_file().exists());
}

#[test]
fn an_unknown_argument_exits_3_and_starts_no_node() {
    let run_dir = RunDir::new("health-unknown");
    let dir = run_dir.path().to_str().expect("a UTF-8 path");
    let mut vars = common::VALID.to_vec();
    vars.push(("DROPSET_NODE_RUN_DIR", dir));
    for args in [&["status"][..], &["health", "now"], &["--version"]] {
        let refused = run(args, &vars);
        // The usage exit, shared with `db revert`'s command line.
        assert_eq!(refused.status.code(), Some(3), "{args:?}");
        assert_eq!(text(&refused.stdout), "", "no node started: {args:?}");
        let stderr = text(&refused.stderr);
        assert_eq!(stderr.lines().count(), 1, "one line: {stderr:?}");
        assert!(stderr.contains("health"), "the usage names it: {stderr:?}");
        assert!(!run_dir.pid_file().exists(), "{args:?}");
    }
}
