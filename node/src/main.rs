//! The Dropset node. It installs its panic hook and its signal handlers,
//! reads its settings from the environment once (refusing to start, exit
//! status 2, if any is wrong), builds the async runtime, writes its pid
//! file and runs the supervisor's loop. It logs one JSON line per event:
//! `started`, a `heartbeat` from beat 0 at the configured interval, and on
//! the terminate or interrupt signal `stopping`, the stop stages and
//! `shutting down`, after which it exits with success. It removes the pid
//! file just before that last line. A failure after the settings are read
//! is one `fatal` line and the exit status it names. The loop also
//! rewrites a health file every 10 seconds. See `docs/node.md`.
//!
//! `dropset-node db revert --to <version>` instead runs the down files above
//! that version, prints what it did in plain text and exits; it never starts
//! the node, and writes no pid file. `dropset-node health` reads the health
//! file without loading the settings, prints one line and exits 0 or 1.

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

mod db;
mod health;
// Scaffolding: the state store records into the counters and the
// heartbeat reads them; neither is built yet, so only tests reach this.
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "recorded by the store, read by the heartbeat")
)]
mod load;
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

use std::io::Write;
use std::process::ExitCode;
use std::sync::Arc;
use std::time::SystemTime;

use logger::{FatalError, Logger, SETUP_EXIT_CODE};
use pid_file::PidFile;
use runtime::{fatal, Node};
use settings::Settings;
use supervisor::panic_hook;
use supervisor::run_loop::Supervisor;

/// The exit status for a command line the node does not know.
const BAD_USAGE: u8 = 3;

const USAGE: &str = "usage: dropset-node [health | db revert --to <version>]";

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

/// What the command line asks for.
#[derive(Debug, PartialEq, Eq)]
enum Command {
    Run,
    Revert {
        to: i64,
    },
    /// Exactly `health`: answer the health check.
    Health,
}

fn command(args: &[String]) -> Option<Command> {
    match args {
        [] => Some(Command::Run),
        [only] if only == "health" => Some(Command::Health),
        [db, revert, flag, to] if db == "db" && revert == "revert" && flag == "--to" => {
            // ASCII digits only, as for every whole number the node reads.
            if to.is_empty() || !to.bytes().all(|b| b.is_ascii_digit()) {
                return None;
            }
            to.parse().ok().map(|to| Command::Revert { to })
        }
        _ => None,
    }
}

/// `db revert --to <version>`: loads only the database settings, reverts,
/// prints each down file it ran and exits. An operator's one-shot command,
/// so it prints plain text rather than the running node's JSON lines.
fn revert(to: i64) -> ExitCode {
    let db = match settings::db_from_env(settings::env::snapshot()) {
        Ok(db) => db,
        Err(errors) => {
            for error in errors {
                eprintln!("{}{error}", settings::LINE_PREFIX);
            }
            return ExitCode::from(SETUP_EXIT_CODE);
        }
    };
    let runtime = match tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
    {
        Ok(runtime) => runtime,
        Err(err) => {
            eprintln!("dropset-node: cannot start the async runtime: {err}");
            return ExitCode::FAILURE;
        }
    };
    match runtime.block_on(db::revert(&db, to)) {
        Ok(done) => {
            for line in revert_lines(&done, to) {
                println!("{line}");
            }
            ExitCode::SUCCESS
        }
        Err(err) => {
            eprintln!("dropset-node: db: {err}");
            ExitCode::FAILURE
        }
    }
}

/// `health`: reads `DROPSET_NODE_RUN_DIR` and the health file, and nothing
/// else; loads no settings, installs nothing and starts no runtime.
fn health() -> ExitCode {
    let verdict = health::answer(settings::env::snapshot(), SystemTime::now());
    // Not `println!`, which panics on a closed standard output and would
    // exit 101: the check only ever exits 0 or 1.
    let _ = writeln!(std::io::stdout(), "{verdict}");
    ExitCode::from(verdict.exit_code())
}

fn revert_lines(done: &[db::Reverted], to: i64) -> Vec<String> {
    if done.is_empty() {
        return vec![format!(
            "dropset-node db revert: nothing above {to} to revert"
        )];
    }
    done.iter()
        .map(|r| {
            format!(
                "dropset-node db revert: reverted {} ({})",
                r.version, r.description
            )
        })
        .collect()
}

fn main() -> ExitCode {
    // Lossy, so an argument that is not UTF-8 is refused as unknown.
    let args: Vec<String> = std::env::args_os()
        .skip(1)
        .map(|arg| arg.to_string_lossy().into_owned())
        .collect();
    match command(&args) {
        Some(Command::Run) => run(),
        Some(Command::Revert { to }) => revert(to),
        Some(Command::Health) => health(),
        None => {
            eprintln!("dropset-node: {USAGE}");
            ExitCode::from(BAD_USAGE)
        }
    }
}

/// The running node. Setup is everything before `started`; its failures,
/// a panic aside, exit 2.
fn run() -> ExitCode {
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
    // one thing the running node writes to standard error.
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
    fn health_is_exactly_the_one_word() {
        assert_eq!(command(&args("health")), Some(Command::Health));
        for bad in ["Health", "health now", "health db", "--help"] {
            assert_eq!(command(&args(bad)), None, "{bad}");
        }
        assert_eq!(command(&[String::new()]), None);
    }

    #[test]
    fn build_reads_unknown_when_absent_or_empty() {
        assert_eq!(build_from(Some("abc1234")), "abc1234");
        assert_eq!(build_from(Some("")), "unknown");
        assert_eq!(build_from(None), "unknown");
    }

    fn args(text: &str) -> Vec<String> {
        text.split_whitespace().map(str::to_owned).collect()
    }

    #[test]
    fn the_command_line_runs_the_node_or_reverts() {
        assert_eq!(command(&args("")), Some(Command::Run));
        assert_eq!(
            command(&args("db revert --to 6")),
            Some(Command::Revert { to: 6 })
        );
        assert_eq!(
            command(&args("db revert --to 0")),
            Some(Command::Revert { to: 0 })
        );
        for bad in [
            "db",
            "db revert",
            "db revert --to",
            "db revert --to -1",
            "db revert --to +1",
            "db revert --to six",
            "db revert --to 99999999999999999999",
            "db revert --to 6 extra",
            "db migrate",
            "start",
        ] {
            assert_eq!(command(&args(bad)), None, "{bad}");
        }
    }

    #[test]
    fn the_revert_prints_each_file_or_that_there_was_none() {
        let done = [db::Reverted {
            version: 1,
            description: "manifest".to_owned(),
        }];
        assert_eq!(
            revert_lines(&done, 0),
            ["dropset-node db revert: reverted 1 (manifest)"]
        );
        assert_eq!(
            revert_lines(&[], 1),
            ["dropset-node db revert: nothing above 1 to revert"]
        );
    }
}
