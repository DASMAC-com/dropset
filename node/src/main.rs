//! The Dropset node. It reads its settings from the environment once and
//! refuses to start, exit status 2, if any is wrong. It writes its pid file,
//! then logs one JSON line per stage of its life and nothing else:
//! `started`, naming its version, build and pid, then one plain-text line
//! per setting, a `heartbeat` at the configured interval, and `shutting
//! down` on the terminate or interrupt signal, after which it exits with
//! success. It removes the pid file just before that last line. A failure
//! while running is one `fatal` line and the exit status it names. See
//! `docs/node.md`.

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

mod logger;
mod pid_file;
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

use logger::{FatalError, Line, Logger};
use pid_file::PidFile;
use settings::Settings;

/// The exit status for a bad environment; 1 stays "failed while running".
const BAD_SETTINGS: u8 = 2;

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

/// Logs the `fatal` line for `error` and returns the exit status it names.
fn fatal(log: &Logger, error: FatalError) -> ExitCode {
    log.log(&Line::Fatal { error });
    ExitCode::from(error.exit_code())
}

fn main() -> ExitCode {
    // Before anything else runs: a bad environment is reported whole, on
    // standard error, and stops the node before any log line and before any
    // connection. It is the one thing the node writes to standard error.
    let settings = match Settings::from_env(settings::env::snapshot()) {
        Ok(settings) => settings,
        Err(errors) => {
            for error in errors {
                eprintln!("{}{error}", settings::LINE_PREFIX);
            }
            return ExitCode::from(BAD_SETTINGS);
        }
    };
    let log = Logger::stdout();

    // Installed before the start line, so a signal sent once that line is
    // visible is always caught rather than killing the process outright.
    let Ok(mut signals) = Signals::new([SIGTERM, SIGINT]) else {
        return fatal(&log, FatalError::SignalHandler);
    };
    let (stop_tx, stop_rx) = mpsc::channel();
    thread::spawn(move || {
        if signals.forever().next().is_some() {
            // The receiver outlives this thread, so the send cannot fail.
            let _ = stop_tx.send(());
        }
    });

    // After the handlers, so a signal sent by whoever reads the file is
    // caught; before `started`, so the file is there once that line shows.
    // A failure is logged just after `started`, which stays the first line,
    // and the node runs on without the file.
    let pid_file = PidFile::write(settings.run_dir(), std::process::id());

    log.log(&Line::Started {
        version: env!("CARGO_PKG_VERSION"),
        build: build(),
        pid: std::process::id(),
    });
    let pid_file = match pid_file {
        Ok(file) => Some(file),
        Err(err) => {
            log.log(&Line::PidFileFailed {
                path: err.path.display().to_string(),
                error: err.error.to_string(),
            });
            None
        }
    };
    // Plain text until the event-lines design gives the `setting` line its
    // fields (docs/node.md, "What it prints").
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
                log.log(&Line::Heartbeat { n: beats });
            }
            Ok(()) => break,
            // The signal thread ended without a signal. That is not a clean
            // stop, so it must not log `shutting down` or exit 0, which a
            // host reads as one. The pid file stays, as on any fatal exit.
            Err(RecvTimeoutError::Disconnected) => {
                return fatal(&log, FatalError::SignalThreadEnded);
            }
        }
    }

    // Removed just before `shutting down`, so that line stays the last one
    // logged. A failed removal changes no exit code.
    if let Some(file) = pid_file {
        let path = file.path().display().to_string();
        if let Err(err) = file.remove() {
            log.log(&Line::PidFileRemovalFailed {
                path,
                error: err.to_string(),
            });
        }
    }

    log.log(&Line::ShuttingDown {
        records_unwritten: 0,
    });
    ExitCode::SUCCESS
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fatal_exits_with_the_code_its_line_names() {
        // The fixture holds `"exit_code":1` on both lines; this holds the
        // process to the same status.
        let quiet = || {
            Logger::new(
                Box::new(std::time::SystemTime::now),
                Box::new(std::io::sink()),
            )
        };
        for error in [FatalError::SignalHandler, FatalError::SignalThreadEnded] {
            assert_eq!(error.exit_code(), 1);
            assert_eq!(fatal(&quiet(), error), ExitCode::FAILURE);
        }
    }

    #[test]
    fn build_reads_unknown_when_absent_or_empty() {
        assert_eq!(build_from(Some("abc1234")), "abc1234");
        assert_eq!(build_from(Some("")), "unknown");
        assert_eq!(build_from(None), "unknown");
    }
}
