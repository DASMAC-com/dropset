//! The Dropset node. It installs its panic hook and its signal handlers,
//! reads its settings from the environment once (refusing to start, exit
//! status 2, if any is wrong), builds the async runtime, migrates its
//! database (exit 2 on a failure), writes its pid file, loads its manifest
//! from the database (exit 2 on a failed load) and runs the supervisor's
//! loop, whose writer stores to that database. It logs one JSON line per
//! event:
//! `started`, a `heartbeat` from beat 0 at the configured interval, and on
//! the terminate or interrupt signal `stopping`, the stop stages and
//! `shutting down`, after which it exits with success; a stop signal that
//! comes before `started` abandons the start. It removes the pid file just
//! before that last line. A failure after the settings are read
//! is one `fatal` line and the exit status it names, a failed migration's
//! after its `migration refused`. The loop also
//! rewrites a health file every 10 seconds. See `docs/node/README.md`.
//!
//! The `db` commands never start the node and write no pid file; each prints
//! plain text and exits. `dropset-node db revert --to <version>` prints the
//! plan, every down file above that version, and changes nothing; with
//! `--apply` it runs them. `dropset-node db status` prints the database's
//! version beside the binary's and exits 0 when they match, 4 when not.
//! `dropset-node health` reads the health file without loading the
//! settings, prints one line and exits 0 or 1. `dropset-node reload` reads
//! only the run directory too, sends the reload signal to the node whose
//! pid file is there if that node is alive, prints one line and exits 0, or
//! 5 when the signal could not be sent. `dropset-node manifest …` hands
//! every word after `manifest` to the manifest commands (`manifest help`
//! lists them). `dropset-node probe <program>` reads only Solana's RPC list
//! and rate limit, prints whether each entry serves the program's history,
//! and exits 0 when one does; 1 when none does or the client cannot start;
//! 2 on a setting error; 3 on an address that is not a Solana one.
//! `dropset-node capture-fixture <pool> <directory>` reads the same two
//! settings, writes one Orca pool's test fixture and exits 0; 1 when the
//! capture failed; 2 on a setting error; 3 on wrong arguments or a directory
//! that exists. Every exit status is a variant of `exit::Exit`.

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

mod capture;
// Scaffolding: the manifest loader writes the cost board, but the fee and
// chain tasks that also write it and the quote that reads it are not built
// yet. The first of those builds removes this.
#[cfg_attr(
    not(test),
    expect(
        dead_code,
        reason = "written by the fee and chain tasks, read by the quote"
    )
)]
mod cost;
mod db;
mod exit;
// Scaffolding: the EVM chain client's values have no caller until the
// connection that feeds them is built, and its build removes this. An
// allow, not an expect: the model test uses some of them, so what is
// unused differs between the test build and the binary.
#[allow(dead_code, unused_imports, reason = "used by the EVM connection")]
mod evm;
mod health;
mod ingest;
// The load test, kept under `node/tests/` and compiled into the test build
// only: a binary crate's own tests are the one place that reaches its parts.
mod load;
#[cfg(test)]
#[path = "../tests/load/mod.rs"]
mod load_test;
mod logger;
mod manifest;
// Scaffolding: the writer, the one task kind registered, reads no topic
// through its context (its venue kinds come from a reader setup hands it)
// and sends or takes no command, so only the tests do. The first task kind
// that does removes this.
#[cfg_attr(not(test), expect(dead_code, reason = "used by the task kinds"))]
mod messaging;
// Scaffolding: only the storage signal uses a model type yet; the rest
// have no caller until the parser, the manifest and the book are built on
// them, and the first of those removes this.
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "used by the parser and the book")
)]
mod model;
mod node_log;
// Scaffolding: the fixture capture reads Orca's accounts, but the snapshot
// and its quote have no caller outside the tests until the adapter is
// built, and its build removes this.
#[cfg_attr(not(test), expect(dead_code, reason = "read by the Orca adapter"))]
mod orca;
mod pid_file;
// Scaffolding: the queue is built at setup and the writer takes from it;
// the sampler sends its samples and the stop its `Node Stopped`, but the
// kinds no task sends yet leave parts unread. Their tasks' builds remove
// this.
#[cfg_attr(not(test), expect(dead_code, reason = "sent by the task kinds"))]
mod records;
mod retention;
mod runtime;
mod secrets;
mod settings;
// Scaffolding: the probe and capture commands read through the client and
// the chain's task holds its stream, but the live account read and the
// handle's subscriptions have no caller until the Orca adapter and the
// indexer are built, and the first removes this.
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "read by the Orca adapter and the indexer")
)]
mod solana;
// Scaffolding: the supervisor hands each run its handle, but no adapter
// publishes and no task reads a market yet; the first adapter's build
// removes this.
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "published by the adapters, read by the tasks")
)]
mod state;
// Scaffolding: the writer is the one task kind registered, so much of the
// supervisor is called only from its tests. The next task kind's build
// removes this.
#[cfg_attr(not(test), expect(dead_code, reason = "called by the task kinds"))]
mod supervisor;
// Scaffolding: every ingest task is built through here, but no exchange's
// adapter is built yet, so the parts and the number parser are read only by
// the tests. The first venue adapter's build removes this.
#[cfg_attr(not(test), expect(dead_code, reason = "read by the venue adapters"))]
mod venues;
// Scaffolding: parts of the storage signal are read only by the tasks
// that watch it, none built yet.
#[cfg_attr(not(test), expect(dead_code, reason = "read by the task kinds"))]
mod writer;

use std::io::Write;
use std::process::ExitCode;
use std::sync::Arc;
use std::time::SystemTime;

use cost::CostBoard;
use exit::Exit;
use load::beat::VenueInbox;
use logger::{FatalError, Line, Logger};
use pid_file::PidFile;
use runtime::manifest::Handoff;
use runtime::{fatal, Node};
use settings::Settings;
use solana::client::{ChainWatch, SolanaClient};
use supervisor::panic_hook;
use supervisor::run_loop::Supervisor;

const USAGE: &str = "usage: dropset-node [health | reload | db revert --to <version> [--apply] \
     | db status | manifest <command> | probe <program> \
     | capture-fixture <pool> <directory> [--holder <token account>]...]";

const PROBE: &str = "dropset-node probe";

const RELOAD: &str = "dropset-node reload";

const REVERT: &str = "dropset-node db revert";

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
        apply: bool,
    },
    Status,
    /// Exactly `health`: answer the health check.
    Health,
    /// Exactly `reload`: signal the running node to reload its manifest.
    Reload,
    /// `manifest`, and every word after it, which its module parses.
    Manifest(Vec<String>),
    /// `probe <program>`: whether each Solana RPC entry serves the
    /// program's history.
    Probe(String),
    /// `capture-fixture`, and every word after it, which its module parses.
    CaptureFixture(Vec<String>),
}

fn command(args: &[String]) -> Option<Command> {
    let words: Vec<&str> = args.iter().map(String::as_str).collect();
    let (to, apply) = match words.as_slice() {
        [] => return Some(Command::Run),
        ["manifest", ..] => return Some(Command::Manifest(args.iter().skip(1).cloned().collect())),
        ["capture-fixture", ..] => {
            return Some(Command::CaptureFixture(
                args.iter().skip(1).cloned().collect(),
            ))
        }
        ["health"] => return Some(Command::Health),
        ["reload"] => return Some(Command::Reload),
        ["probe", program] => return Some(Command::Probe((*program).to_owned())),
        ["db", "status"] => return Some(Command::Status),
        ["db", "revert", "--to", to] => (*to, false),
        ["db", "revert", "--to", to, "--apply"] => (*to, true),
        _ => return None,
    };
    // ASCII digits only, as for every whole number the node reads.
    if to.is_empty() || !to.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    to.parse().ok().map(|to| Command::Revert { to, apply })
}

/// A `db` command: loads only the database settings, builds a one-thread
/// runtime and runs `body` on it. An operator's one-shot command, so it
/// prints plain text rather than the running node's JSON lines.
fn db_command<F>(body: impl FnOnce(db::Opener) -> F) -> ExitCode
where
    F: std::future::Future<Output = ExitCode>,
{
    let db = match settings::db_from_env(settings::env::snapshot()) {
        Ok(db) => db,
        Err(errors) => {
            for error in errors {
                eprintln!("{}{error}", settings::LINE_PREFIX);
            }
            return Exit::Setting.into();
        }
    };
    match tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
    {
        Ok(runtime) => runtime.block_on(async { body(db::Opener::load(db).await).await }),
        Err(err) => {
            eprintln!("dropset-node: cannot start the async runtime: {err}");
            Exit::Failed.into()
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
    verdict.exit().into()
}

/// `reload`: reads `DROPSET_NODE_RUN_DIR` and nothing else, as `health`
/// does, signals the running node if there is one, and never waits for the
/// reload.
fn reload() -> ExitCode {
    let run_dir = match settings::run_dir_from_env(settings::env::snapshot()) {
        Ok(run_dir) => run_dir,
        Err(errors) => {
            for error in errors {
                eprintln!("{}{error}", settings::LINE_PREFIX);
            }
            return Exit::Setting.into();
        }
    };
    let (line, exit) = reload_answer(&pid_file::signal_node(&run_dir));
    // Not `println!`, which panics on a closed stream and would exit 101.
    let _ = match exit {
        Exit::Done => writeln!(std::io::stdout(), "{line}"),
        _ => writeln!(std::io::stderr(), "{line}"),
    };
    exit.into()
}

/// The line `reload` prints and its exit status: `Done` goes to standard
/// output, anything else to standard error.
fn reload_answer(signalled: &pid_file::Signalled) -> (String, Exit) {
    match signalled {
        pid_file::Signalled::Sent { pid } => (
            format!("{RELOAD}: signalled the node, pid {pid}"),
            Exit::Done,
        ),
        pid_file::Signalled::NoNode => (
            format!("{RELOAD}: no running node; the manifest is read at the next start"),
            Exit::Done,
        ),
        pid_file::Signalled::Refused {
            pid: Some(pid),
            error,
        } => (
            format!("{RELOAD}: could not signal the node, pid {pid}: {error}"),
            Exit::Signal,
        ),
        // The file could not be read, so there is no pid to name.
        pid_file::Signalled::Refused { pid: None, error } => (
            format!("{RELOAD}: could not signal the node: {error}"),
            Exit::Signal,
        ),
    }
}

fn db_failed(err: &db::DbError) -> ExitCode {
    eprintln!("dropset-node: db: {err}");
    Exit::Failed.into()
}

/// `db revert --to <version>`: the plan, changing nothing; with `--apply`,
/// the revert itself.
fn revert(to: i64, apply: bool) -> ExitCode {
    db_command(|opener| async move {
        let lines = if apply {
            db::revert(&opener, to)
                .await
                .map(|done| apply_lines(&done, to))
        } else {
            db::plan(&opener, to)
                .await
                .map(|plan| plan_lines(&plan, to))
        };
        match lines {
            Ok(lines) => {
                for line in lines {
                    println!("{line}");
                }
                Exit::Done.into()
            }
            Err(err) => db_failed(&err),
        }
    })
}

/// The plan: each down file newest first, a warning for each marked one,
/// its full text, then the line saying nothing changed.
fn plan_lines(plan: &[db::PlanStep], to: i64) -> Vec<String> {
    let mut lines = Vec::new();
    if plan.is_empty() {
        lines.push(format!("{REVERT}: nothing above {to} to revert"));
        lines.push(format!("{REVERT}: nothing was changed"));
        return lines;
    }
    for step in plan {
        lines.push(format!(
            "{REVERT}: would revert {} ({})",
            step.version, step.description
        ));
        if step.rows_not_restored {
            lines.push(format!(
                "{REVERT}: warning: reverting {} does not restore the rows its \
                 up file removed",
                step.version
            ));
        }
        lines.extend(step.sql.lines().map(str::to_owned));
    }
    lines.push(format!(
        "{REVERT}: nothing was changed; add --apply to run this plan"
    ));
    lines
}

fn apply_lines(done: &db::RevertDone, to: i64) -> Vec<String> {
    let mut lines: Vec<String> = done
        .reverted
        .iter()
        .map(|r| format!("{REVERT}: reverted {} ({})", r.version, r.description))
        .collect();
    if lines.is_empty() {
        lines.push(format!("{REVERT}: nothing above {to} to revert"));
    }
    lines.push(format!("{REVERT}: the database rests at {}", done.rests_at));
    lines
}

/// `db status`: one line, the two versions and the verdict; exit 0 on a
/// match, `Exit::Version` otherwise.
fn status() -> ExitCode {
    db_command(|opener| async move {
        match db::status(&opener).await {
            Ok(status) => {
                println!("{}", status_line(status));
                status_exit(status.verdict())
            }
            Err(err) => db_failed(&err),
        }
    })
}

fn status_line(status: db::Status) -> String {
    format!(
        "dropset-node db status: database {}, binary {}, {}",
        status.database,
        status.binary,
        status.verdict().word()
    )
}

fn status_exit(verdict: db::Verdict) -> ExitCode {
    match verdict {
        db::Verdict::Match => Exit::Done.into(),
        db::Verdict::DatabaseBehind | db::Verdict::DatabaseAhead => Exit::Version.into(),
    }
}

/// What a command over Solana's RPC list does with the client, once it is up.
type SolanaBody<'a> = &'a dyn Fn(&solana::SolanaRpc<'_>, &tokio::runtime::Runtime) -> ExitCode;

/// A command over Solana's RPC list: loads only that list and its rate
/// limit, builds a one-thread runtime and the client, and hands `body` both.
fn solana_command(name: &str, body: SolanaBody<'_>) -> ExitCode {
    let (endpoints, rps) = match settings::solana_rpc_from_env(settings::env::snapshot()) {
        Ok(found) => found,
        Err(errors) => {
            for error in errors {
                eprintln!("{}{error}", settings::LINE_PREFIX);
            }
            return Exit::Setting.into();
        }
    };
    let runtime = match tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
    {
        Ok(runtime) => runtime,
        Err(err) => {
            eprintln!("dropset-node: cannot start the async runtime: {err}");
            return Exit::Failed.into();
        }
    };
    let log = Box::new(|line: &str| eprintln!("{line}"));
    let rpc = match solana::SolanaRpc::new("solana", &endpoints, rps, log) {
        Ok(rpc) => rpc,
        Err(error) => {
            eprintln!("{name}: {error}");
            return Exit::Failed.into();
        }
    };
    body(&rpc, &runtime)
}

/// `probe <program>`: asks each entry of Solana's RPC list for the
/// program's oldest signature and its block, and prints one line per entry;
/// exit 0 when at least one entry serves both.
fn probe(program: &str) -> ExitCode {
    let Some(program) = manifest::Address::parse_solana(program) else {
        eprintln!("{PROBE}: not a Solana address: {program}");
        return Exit::Usage.into();
    };
    solana_command(PROBE, &|rpc, runtime| {
        let verdicts = runtime.block_on(solana::probe(rpc, program));
        let (lines, exit) = probe_lines(&verdicts);
        for line in lines {
            println!("{line}");
        }
        exit.into()
    })
}

/// One line per entry, by host, and the exit: `Done` when any entry serves
/// the history, `Failed` when none does.
fn probe_lines(verdicts: &[solana::Verdict<'_>]) -> (Vec<String>, Exit) {
    let lines = verdicts
        .iter()
        .map(|verdict| match &verdict.served {
            Ok(oldest) => format!(
                "{PROBE}: {} serves history: oldest {} at slot {}",
                verdict.entry.http, oldest.signature, oldest.slot
            ),
            Err(reason) => format!(
                "{PROBE}: {} refused for history: {reason}",
                verdict.entry.http
            ),
        })
        .collect();
    let exit = if verdicts.iter().any(|verdict| verdict.served.is_ok()) {
        Exit::Done
    } else {
        Exit::Failed
    };
    (lines, exit)
}

fn main() -> ExitCode {
    // Lossy, so an argument that is not UTF-8 is refused as unknown.
    let args: Vec<String> = std::env::args_os()
        .skip(1)
        .map(|arg| arg.to_string_lossy().into_owned())
        .collect();
    match command(&args) {
        Some(Command::Run) => run(),
        Some(Command::Revert { to, apply }) => revert(to, apply),
        Some(Command::Status) => status(),
        Some(Command::Health) => health(),
        Some(Command::Reload) => reload(),
        Some(Command::Manifest(words)) => manifest::command::run(&words),
        Some(Command::Probe(program)) => probe(&program),
        Some(Command::CaptureFixture(words)) => capture::run(&words, solana_command),
        None => {
            eprintln!("dropset-node: {USAGE}");
            Exit::Usage.into()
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
            return Exit::Setting.into();
        }
    };

    // Time and the socket driver: the migration, the manifest's load and the
    // writer's sink connect to the database.
    let Ok(tokio) = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(settings.worker_threads())
        .thread_name("dropset-node-worker")
        .enable_all()
        .build()
    else {
        return fatal(&log, FatalError::Runtime);
    };

    // The one opener, then the migration, with no retry, before the pid
    // file, the manifest's load and the writer that stores through it. A
    // failure stops the start. A stop signal sent meanwhile waits on the
    // stream until the migration returns, and the run acts on it first.
    // With `DROPSET_NODE_DB_MODE` `none` there is no opener: nothing is
    // migrated, the manifest is the empty one, and the `record` module,
    // which the settings already leave out, registers nothing.
    let migrated = tokio.block_on(async {
        match settings.db() {
            Some(db) => {
                let opener = db::Opener::load(db.clone()).await;
                db::migrate(&opener).await.map(|()| Some(Arc::new(opener)))
            }
            None => Ok(None),
        }
    });
    let opener = match migrated {
        Ok(opener) => opener,
        Err(error) => {
            log.log(&Line::MigrationRefused {
                error: error.to_string(),
            });
            tokio.shutdown_background();
            return fatal(&log, FatalError::NotMigrated);
        }
    };

    // After the handlers, so a signal sent by whoever reads the file is
    // caught; before `started`, so the file is there once that line shows.
    // A failure is logged just after `started`, which stays the first line,
    // and the node runs on without the file.
    let pid_file = PidFile::write(settings.run_dir(), std::process::id());

    // The manifest, through the migrated database's opener, with no retry.
    // A stop signal sent meanwhile waits on the stream, and the run acts on
    // it first. Before the rest of setup, whose state store is built over
    // its markets.
    // With no database the manifest is the empty one.
    let loaded = match &opener {
        Some(opener) => tokio.block_on(manifest::load(opener, &settings.rpc_chains())),
        None => Ok(Arc::new(manifest::Manifest::empty())),
    };
    let manifest = match loaded {
        Ok(manifest) => manifest,
        Err(error) => {
            runtime::logged_pid_file(&log, pid_file);
            let exit = runtime::manifest::refused(&log, &error);
            tokio.shutdown_background();
            return exit;
        }
    };

    // The sender is held for the run; stage 3 of the stop closes it, which
    // is the writer's stop.
    let node_log::Setup {
        effects,
        records,
        queue,
        writer_figures,
        venues: venue_loads,
    } = node_log::setup(&log, settings.queue_bytes(), &manifest);

    // One client per Geyser list, shared by its chain's task, that task's
    // users and the heartbeat.
    let solana: ingest::SolanaClients = settings
        .geyser()
        .iter()
        .map(|(chain, list)| {
            let log = Arc::clone(&log) as Arc<dyn records::RecordsLog>;
            let client =
                SolanaClient::new(chain, list.clone(), solana::client::Timing::default(), log);
            (chain.to_owned(), client)
        })
        .collect();
    let chains = solana.values().cloned().map(ChainWatch::new).collect();

    // The ingest tasks, after setup so each holds the record queue's sender,
    // and before any task starts. They are built through the reload's own
    // function, so two tasks with one id refuse the start as they refuse a
    // reload, and with the ingest module off none is built, as the writer
    // and retention registrations check theirs.
    let ingest_records = records.clone();
    let build_ingest: runtime::reload::BuildFn =
        Box::new(move |id, input| ingest::ingest_spec(id, input, &ingest_records, &solana));
    let built = runtime::reload::build_tasks(&build_ingest, &manifest, settings.modules());
    let (ingest_tasks, not_built) = match built {
        Ok(tasks) => tasks,
        Err(id) => {
            let error = manifest::LoadError::Refused {
                rev: manifest.revision,
                errors: vec![runtime::reload::clash(&id)],
            };
            runtime::logged_pid_file(&log, pid_file);
            let exit = runtime::manifest::refused(&log, &error);
            tokio.shutdown_background();
            return exit;
        }
    };
    let state = Arc::clone(&effects.state);
    let (mut supervisor, handle) = Supervisor::new(effects);
    let handoff = Handoff {
        cost: Arc::new(CostBoard::new()),
        state,
        venues: VenueInbox::default(),
        topic: supervisor.manifest_topic(),
    };
    let parts = writer::WriterParts {
        queue: Arc::new(tokio::sync::Mutex::new(queue)),
        records,
        storage: supervisor.storage_marks(),
        figures: writer_figures,
        in_hand: writer::InHandSlot::default(),
        kind_of: runtime::manifest::kind_of(handoff.topic.reader()),
    };
    let writer_stop = writer::run::WriterStop::new(
        parts.records.clone(),
        Arc::clone(&parts.queue),
        parts.in_hand.clone(),
    );
    // The sampler only beside the Postgres sink, so no sample is sent where
    // no table can store it; its own check adds the ingest module.
    if let Some(opener) = &opener {
        let sampler_parts = state::sampler::SamplerParts {
            store: Arc::clone(&handoff.state),
            records: parts.records.clone(),
            every: settings.sample(),
            clock: Arc::new(model::UnixMicros::now),
        };
        if let Err(error) =
            state::sampler::register(&mut supervisor, settings.modules(), sampler_parts)
        {
            unreachable!("a new supervisor takes its one sampler: {error}");
        }
        let sink_opener = Arc::clone(opener);
        if let Err(error) =
            writer::run::register(&mut supervisor, settings.modules(), parts, sink_opener)
        {
            unreachable!("a new supervisor takes its one writer: {error}");
        }
        let retention_parts = retention::RetentionParts {
            opener: Arc::clone(opener),
            log: Arc::clone(&log) as Arc<dyn records::RecordsLog>,
            clock: Arc::new(model::UnixMicros::now),
        };
        if let Err(error) =
            retention::register(&mut supervisor, settings.modules(), retention_parts)
        {
            unreachable!("a new supervisor takes its one retention job: {error}");
        }
    }
    for spec in ingest_tasks.into_values() {
        if let Err(error) = supervisor.register(spec) {
            unreachable!("each ingest id is built once: {error}");
        }
    }
    handoff.hand_on(&manifest);
    let rpc_chains = settings.rpc_chains();
    // With no database a reload reads the empty manifest again, so it
    // changes nothing.
    let reloader = runtime::reload::Reloader {
        load: Box::new(move || {
            let opener = opener.clone();
            let rpc_chains = rpc_chains.clone();
            Box::pin(async move {
                match opener {
                    Some(opener) => manifest::load(&opener, &rpc_chains).await,
                    None => Ok(Arc::new(manifest::Manifest::empty())),
                }
            })
        }),
        build: build_ingest,
        handoff,
    };

    // The loop is never spawned: it runs on this thread, so a panic in it
    // reaches `main`, and the hook's `fatal` line ends the node with 101.
    let exit = tokio.block_on(runtime::run(Node {
        log: &log,
        settings: &settings,
        version: env!("CARGO_PKG_VERSION"),
        build: build(),
        supervisor,
        handle,
        signals,
        pid_file,
        writer: writer_stop,
        manifest,
        venues: venue_loads,
        chains,
        reloader,
        not_built,
    }));
    // Without waiting for what is still running: an aborted task that
    // never reaches an await would hold a plain drop open past the stop's
    // 25 seconds. The exit ends it.
    tokio.shutdown_background();
    exit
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
            (FatalError::ManifestNotLoaded, 2),
            (FatalError::NotMigrated, 2),
            (FatalError::Panic, 101),
        ];
        for (error, code) in errors {
            assert_eq!(error.exit().code(), code);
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
    fn probe_takes_one_program_and_prints_a_line_per_entry() {
        assert_eq!(
            command(&args("probe P")),
            Some(Command::Probe("P".to_owned()))
        );
        for bad in ["probe", "probe a b", "Probe P"] {
            assert_eq!(command(&args(bad)), None, "{bad}");
        }
        let endpoints = secrets::parse_rpc(
            "DROPSET_NODE_RPC_SOLANA",
            "https://a.example/KEY|wss://a.example/KEY,https://b.example/KEY|wss://b.example/KEY",
        )
        .expect("valid");
        let entries: Vec<_> = endpoints.iter().collect();
        let oldest = solana::Position {
            slot: 9,
            signature: solana::Signature([1; 64]),
        };
        let verdicts = [
            solana::Verdict {
                entry: entries[0],
                served: Ok(oldest),
            },
            solana::Verdict {
                entry: entries[1],
                served: Err("block 9: not served".to_owned()),
            },
        ];
        let (lines, exit) = probe_lines(&verdicts);
        assert_eq!(
            lines,
            [
                format!(
                    "dropset-node probe: a.example serves history: oldest {} at slot 9",
                    oldest.signature
                ),
                "dropset-node probe: b.example refused for history: block 9: not served".to_owned(),
            ]
        );
        assert_eq!(exit, Exit::Done);
        let (_, exit) = probe_lines(&verdicts[1..]);
        assert_eq!(exit, Exit::Failed);
    }

    #[test]
    fn reload_is_exactly_the_one_word_and_names_each_outcome() {
        assert_eq!(command(&args("reload")), Some(Command::Reload));
        for bad in ["Reload", "reload now", "db reload"] {
            assert_eq!(command(&args(bad)), None, "{bad}");
        }
        let cases = [
            (
                pid_file::Signalled::Sent { pid: 7 },
                "dropset-node reload: signalled the node, pid 7",
                0,
            ),
            (
                pid_file::Signalled::NoNode,
                "dropset-node reload: no running node; the manifest is read at \
                 the next start",
                0,
            ),
            (
                pid_file::Signalled::Refused {
                    pid: Some(7),
                    error: "Operation not permitted (os error 1)".to_owned(),
                },
                "dropset-node reload: could not signal the node, pid 7: \
                 Operation not permitted (os error 1)",
                5,
            ),
            (
                pid_file::Signalled::Refused {
                    pid: None,
                    error: "Permission denied (os error 13)".to_owned(),
                },
                "dropset-node reload: could not signal the node: Permission \
                 denied (os error 13)",
                5,
            ),
        ];
        for (signalled, line, exit) in cases {
            let (said, ends) = reload_answer(&signalled);
            assert_eq!((said, ends.code()), (line.to_owned(), exit));
        }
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
    fn the_command_line_runs_the_node_plans_reverts_or_reports() {
        assert_eq!(command(&args("")), Some(Command::Run));
        assert_eq!(
            command(&args("db revert --to 6")),
            Some(Command::Revert {
                to: 6,
                apply: false
            })
        );
        assert_eq!(
            command(&args("db revert --to 0 --apply")),
            Some(Command::Revert { to: 0, apply: true })
        );
        assert_eq!(command(&args("db status")), Some(Command::Status));
        for bad in [
            "db",
            "db revert",
            "db revert --to",
            "db revert --apply",
            "db revert --apply --to 6",
            "db revert --to -1",
            "db revert --to +1",
            "db revert --to six",
            "db revert --to 99999999999999999999",
            "db revert --to 6 extra",
            "db revert --to 6 --apply --apply",
            "db status extra",
            "db migrate",
            "start",
        ] {
            assert_eq!(command(&args(bad)), None, "{bad}");
        }
    }

    #[test]
    fn the_plan_prints_each_file_newest_first_and_changes_nothing() {
        let plan = [
            db::PlanStep {
                version: 2,
                description: "fills".to_owned(),
                sql: "-- revert: rows not restored\nDROP TABLE fills;\n".to_owned(),
                rows_not_restored: true,
            },
            db::PlanStep {
                version: 1,
                description: "manifest".to_owned(),
                sql: "DROP TABLE manifest_venue;\n".to_owned(),
                rows_not_restored: false,
            },
        ];
        assert_eq!(
            plan_lines(&plan, 0),
            [
                "dropset-node db revert: would revert 2 (fills)",
                "dropset-node db revert: warning: reverting 2 does not restore \
                 the rows its up file removed",
                "-- revert: rows not restored",
                "DROP TABLE fills;",
                "dropset-node db revert: would revert 1 (manifest)",
                "DROP TABLE manifest_venue;",
                "dropset-node db revert: nothing was changed; add --apply to run \
                 this plan",
            ]
        );
        assert_eq!(
            plan_lines(&[], 1),
            [
                "dropset-node db revert: nothing above 1 to revert",
                "dropset-node db revert: nothing was changed",
            ]
        );
    }

    #[test]
    fn the_apply_prints_each_file_and_where_the_database_rests() {
        let done = db::RevertDone {
            reverted: vec![db::Reverted {
                version: 1,
                description: "manifest".to_owned(),
            }],
            rests_at: 0,
        };
        assert_eq!(
            apply_lines(&done, 0),
            [
                "dropset-node db revert: reverted 1 (manifest)",
                "dropset-node db revert: the database rests at 0",
            ]
        );
        let none = db::RevertDone {
            reverted: Vec::new(),
            rests_at: 1,
        };
        assert_eq!(
            apply_lines(&none, 1),
            [
                "dropset-node db revert: nothing above 1 to revert",
                "dropset-node db revert: the database rests at 1",
            ]
        );
    }

    #[test]
    fn the_status_names_each_verdict_and_its_exit() {
        let cases = [
            (1, 1, "match", ExitCode::SUCCESS),
            (0, 1, "database-behind", ExitCode::from(4)),
            (2, 1, "database-ahead", ExitCode::from(4)),
        ];
        for (database, binary, word, exit) in cases {
            let status = db::Status { database, binary };
            assert_eq!(
                status_line(status),
                format!("dropset-node db status: database {database}, binary {binary}, {word}")
            );
            assert_eq!(status_exit(status.verdict()), exit, "{word}");
        }
    }
}
