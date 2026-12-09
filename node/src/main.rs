//! The Dropset node. It installs its panic hook and its signal handlers,
//! reads its settings from the environment once (refusing to start, exit
//! status 2, if any is wrong), builds the async runtime, writes its pid
//! file and runs the supervisor's loop. It logs one JSON line per event:
//! `started`, a `heartbeat` from beat 0 at the configured interval, and on
//! the terminate or interrupt signal `stopping`, the stop stages and
//! `shutting down`, after which it exits with success. It removes the pid
//! file just before that last line. A failure after the settings are read
//! is one `fatal` line and the exit status it names. See `docs/node.md`.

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
// Scaffolding: only the storage signal uses a model type yet; the rest
// have no caller until the parser, the manifest and the book are built on
// them, and the first of those removes this.
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "used by the parser and the book")
)]
mod model;
mod node_log;
mod pid_file;
mod runtime;
mod secrets;
mod settings;
// Scaffolding: no task kind is registered yet, so much of the supervisor
// is called only from its tests. The first task kind's build removes this.
#[cfg_attr(not(test), expect(dead_code, reason = "called by the task kinds"))]
mod supervisor;
// Scaffolding: only the writer's loop, not built yet, marks an accepted
// batch, so that mark and the `storage up` line are reached only from
// tests; the supervisor's writer-failure mark is live.
#[cfg_attr(not(test), expect(dead_code, reason = "set by the writer's loop"))]
mod writer;

use std::process::ExitCode;
use std::sync::Arc;

use logger::{FatalError, Logger, SETUP_EXIT_CODE};
use pid_file::PidFile;
use runtime::{fatal, Node};
use settings::Settings;
use supervisor::panic_hook;
use supervisor::run_loop::Supervisor;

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

/// Setup is everything before `started`; its failures, a panic aside,
/// exit 2.
fn main() -> ExitCode {
    let log = Arc::new(Logger::stdout());
    // First of all, so a panic anywhere from here on is a `fatal` line
    // rather than Rust's own message on standard error.
    panic_hook::install(
        Box::new(node_log::NodeLog::new(Arc::clone(&log))),
        node_log::scrub,
    );
    // Before the settings are read, so a signal sent at any moment from
    // here on is caught rather than killing the process outright.
    let Ok(signals) = runtime::install_signals() else {
        return fatal(&log, FatalError::SignalHandler);
    };

    // A bad environment is reported whole, on standard error, and stops
    // the node before any log line and before any connection. It is the
    // one thing the node writes to standard error.
    let settings = match Settings::from_env(settings::env::snapshot()) {
        Ok(settings) => settings,
        Err(errors) => {
            for error in errors {
                eprintln!("{}{error}", settings::LINE_PREFIX);
            }
            return ExitCode::from(SETUP_EXIT_CODE);
        }
    };

    let Ok(tokio) = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(settings.worker_threads())
        .thread_name("dropset-node-worker")
        .enable_time()
        .build()
    else {
        return fatal(&log, FatalError::Runtime);
    };
    let (supervisor, handle) = Supervisor::new(node_log::effects(&log));

    // After the handlers, so a signal sent by whoever reads the file is
    // caught; before `started`, so the file is there once that line shows.
    // A failure is logged just after `started`, which stays the first line,
    // and the node runs on without the file.
    let pid_file = PidFile::write(settings.run_dir(), std::process::id());

    // The loop is never spawned: it runs on this thread, so a panic in it
    // reaches `main`, and the hook's `fatal` line ends the node with 101.
    tokio.block_on(runtime::run(Node {
        log: &log,
        settings: &settings,
        version: env!("CARGO_PKG_VERSION"),
        build: build(),
        supervisor,
        handle,
        signals,
        pid_file,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fatal_exits_with_the_code_its_line_names() {
        let quiet = || {
            Logger::new(
                Box::new(std::time::SystemTime::now),
                Box::new(std::io::sink()),
            )
        };
        let errors = [
            (FatalError::SignalHandler, 2),
            (FatalError::Runtime, 2),
            (FatalError::SignalThreadEnded, 1),
            (FatalError::SupervisorEnded, 1),
            (FatalError::Panic, 101),
        ];
        for (error, code) in errors {
            assert_eq!(error.exit_code(), code);
            assert_eq!(fatal(&quiet(), error), ExitCode::from(code));
        }
    }

    #[test]
    fn build_reads_unknown_when_absent_or_empty() {
        assert_eq!(build_from(Some("abc1234")), "abc1234");
        assert_eq!(build_from(Some("")), "unknown");
        assert_eq!(build_from(None), "unknown");
    }
}
