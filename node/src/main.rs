//! The Dropset node. It reads its settings from the environment once and
//! refuses to start, exit status 2, if any is wrong. Then it prints one
//! line per stage of its life and nothing else: a start line naming its
//! version and build, one line per setting, a heartbeat at the configured
//! interval, and a shutdown line on the terminate or interrupt signal,
//! after which it exits with success. See `docs/node.md`.

// The supervisor restarts a task that panicked only because the panic
// unwinds into the task's join; aborting would end the whole node. A test
// always unwinds, whatever the profile says, so only a compile error
// guards the built binary.
#[cfg(panic = "abort")]
compile_error!(
    "dropset-node must be built with panics unwinding: the supervisor \
     catches a panicking task and restarts it, which `panic = \"abort\"` \
     makes impossible"
);

mod secrets;
mod settings;
// Scaffolding: nothing calls the supervisor yet. The first deployable
// runtime build, which spawns its tasks from `main`, removes this.
#[cfg_attr(not(test), expect(dead_code, reason = "called by the runtime build"))]
mod supervisor;

use std::process::ExitCode;
use std::sync::mpsc::{self, RecvTimeoutError};
use std::thread;

use signal_hook::consts::{SIGINT, SIGTERM};
use signal_hook::iterator::Signals;

use settings::Settings;

/// The exit status for a bad environment; 1 stays "failed while running".
const BAD_SETTINGS: u8 = 2;

/// The line printed once a stop signal arrives, just before a clean exit.
const SHUTDOWN_LINE: &str = "dropset-node shutting down";

/// The git commit the binary was built from, baked in at compile time from
/// `DROPSET_NODE_BUILD` (the Dockerfile passes its `BUILD_COMMIT` argument
/// through). Absent or empty reads as `unknown`.
fn build() -> &'static str {
    build_from(option_env!("DROPSET_NODE_BUILD"))
}

/// The build field for a raw compile-time value, split out of `build` so
/// the `unknown` fallback is testable: `option_env!` is fixed per compile.
fn build_from(raw: Option<&str>) -> &str {
    match raw {
        Some(commit) if !commit.is_empty() => commit,
        _ => "unknown",
    }
}

fn start_line(version: &str, build: &str) -> String {
    format!("dropset-node {version} {build} started")
}

fn heartbeat_line(n: u64) -> String {
    format!("dropset-node heartbeat {n}")
}

fn main() -> ExitCode {
    // Before anything else runs: a bad environment is reported whole and
    // stops the node before the start line and before any connection.
    let settings = match Settings::from_env(settings::env::snapshot()) {
        Ok(settings) => settings,
        Err(errors) => {
            for error in errors {
                eprintln!("{}{error}", settings::LINE_PREFIX);
            }
            return ExitCode::from(BAD_SETTINGS);
        }
    };

    // Installed before the start line, so a signal sent once that line is
    // visible is always caught rather than killing the process outright.
    let mut signals = match Signals::new([SIGTERM, SIGINT]) {
        Ok(signals) => signals,
        Err(err) => {
            eprintln!("dropset-node: cannot install the signal handler: {err}");
            return ExitCode::FAILURE;
        }
    };
    let (stop_tx, stop_rx) = mpsc::channel();
    thread::spawn(move || {
        if signals.forever().next().is_some() {
            // The receiver outlives this thread, so the send cannot fail.
            let _ = stop_tx.send(());
        }
    });

    println!("{}", start_line(env!("CARGO_PKG_VERSION"), build()));
    for line in settings.log_lines() {
        println!("{line}");
    }

    // Waiting on the channel, not sleeping, is what makes shutdown prompt: a
    // signal ends the wait at once rather than at the next heartbeat.
    let mut beats: u64 = 0;
    loop {
        match stop_rx.recv_timeout(settings.heartbeat()) {
            Err(RecvTimeoutError::Timeout) => {
                beats += 1;
                println!("{}", heartbeat_line(beats));
            }
            Ok(()) => break,
            // The signal thread ended without a signal. That is not a clean
            // stop, so it must not print the shutdown line or exit 0, which
            // a host reads as one.
            Err(RecvTimeoutError::Disconnected) => {
                eprintln!("dropset-node: the signal thread ended unexpectedly");
                return ExitCode::FAILURE;
            }
        }
    }

    println!("{SHUTDOWN_LINE}");
    ExitCode::SUCCESS
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn start_line_names_version_and_build() {
        assert_eq!(
            start_line("0.1.0", "abc1234"),
            "dropset-node 0.1.0 abc1234 started"
        );
    }

    #[test]
    fn build_reads_unknown_when_absent_or_empty() {
        assert_eq!(build_from(Some("abc1234")), "abc1234");
        assert_eq!(build_from(Some("")), "unknown");
        assert_eq!(build_from(None), "unknown");
    }

    #[test]
    fn heartbeat_line_carries_its_count() {
        assert_eq!(heartbeat_line(1), "dropset-node heartbeat 1");
        assert_eq!(heartbeat_line(42), "dropset-node heartbeat 42");
    }

    #[test]
    fn shutdown_line_is_fixed() {
        assert_eq!(SHUTDOWN_LINE, "dropset-node shutting down");
    }
}
