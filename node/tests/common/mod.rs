//! What the node's process tests share: the binary with a clean
//! environment, the least valid one, a reaper, a run directory and a
//! database of each test's own, so tests running side by side never share a
//! pid file or a record, and the check that a line is a log line in the
//! table.

#![allow(dead_code, reason = "each test binary uses only part of this")]

use std::fs;
use std::future::Future;
use std::path::{Path, PathBuf};
use std::process::{Child, Command};

use serde_json::Value;
use sqlx::{Connection, PgConnection};

/// The port of the shared Postgres on this host, set by `make test-postgres`.
/// A test that starts the node past setup needs it, so it carries the Docker
/// gate every Postgres-backed test does, and only that target runs it.
pub const DB_PORT_VAR: &str = "DROPSET_NODE_TEST_DB_PORT";

/// An empty database of one test's own on the shared Postgres, which the
/// node migrates at its start. Dropped and made again on each run.
pub struct Database {
    name: String,
    port: String,
}

impl Database {
    pub fn new(test: &str) -> Database {
        let port = std::env::var(DB_PORT_VAR).unwrap_or_else(|_| {
            panic!("{DB_PORT_VAR} is not set: run this through `make test-postgres`")
        });
        // The test binary's name first, so two binaries never share one.
        let name = format!("{}_{}", env!("CARGO_CRATE_NAME"), test.replace('-', "_"));
        let database = Database { name, port };
        block_on(async {
            let mut conn = database.connect_to("node").await;
            for sql in [
                format!("DROP DATABASE IF EXISTS \"{}\" WITH (FORCE)", database.name),
                format!("CREATE DATABASE \"{}\"", database.name),
            ] {
                sqlx::raw_sql(&sql).execute(&mut conn).await.expect(&sql);
            }
        });
        database
    }

    /// The node's settings that point it here; `VALID` gives the password.
    pub fn vars(&self) -> [(&'static str, &str); 3] {
        [
            ("DROPSET_NODE_DB_HOST", "127.0.0.1"),
            ("DROPSET_NODE_DB_PORT", &self.port),
            ("DROPSET_NODE_DB_NAME", &self.name),
        ]
    }

    /// A connection to this test's database, as the node's own user.
    pub async fn connect(&self) -> PgConnection {
        self.connect_to(&self.name).await
    }

    async fn connect_to(&self, name: &str) -> PgConnection {
        let url = format!("postgres://node:local-only@127.0.0.1:{}/{name}", self.port);
        PgConnection::connect(&url)
            .await
            .unwrap_or_else(|err| panic!("connect to {name} on port {}: {err}", self.port))
    }

    /// The one whole number `sql` selects.
    pub fn count(&self, sql: &str) -> i64 {
        block_on(async {
            let mut conn = self.connect().await;
            sqlx::query_scalar(sql)
                .fetch_one(&mut conn)
                .await
                .expect(sql)
        })
    }
}

/// Runs `future` to its end on a runtime of its own.
pub fn block_on<F: Future>(future: F) -> F::Output {
    tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .expect("a runtime")
        .block_on(future)
}

/// The binary under test, in this checkout's own target directory: the
/// shared cargo pool shares only the build directory, so no other checkout
/// overwrites it.
pub const NODE: &str = env!("CARGO_BIN_EXE_dropset-node");

/// The `msg` values in the table of lines in `docs/node/running.md`, which a unit
/// test holds equal to the node's own list.
pub fn tabled_msgs() -> Vec<String> {
    include_str!("../../../docs/node/running.md")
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
pub fn log_line(line: &str, msgs: &[String]) -> Value {
    let parsed: Value = serde_json::from_str(line)
        .unwrap_or_else(|err| panic!("not a JSON line ({err}): {line:?} from {NODE}"));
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

/// The least environment the node starts with.
pub const VALID: [(&str, &str); 3] = [
    ("DROPSET_NODE_DB_HOST", "localhost"),
    ("DROPSET_NODE_DB_NAME", "dropset"),
    ("DROPSET_NODE_DB_PASSWORD", "local-only"),
];

/// The node with only `vars` in its environment, so nothing inherited
/// from the shell running the tests can change what it reads.
pub fn node(vars: &[(&str, &str)]) -> Command {
    let mut command = Command::new(NODE);
    command.env_clear().envs(vars.iter().copied());
    command
}

/// The node with the valid environment, `extra`, and `run_dir` as its
/// run directory.
pub fn node_in(run_dir: &Path, extra: &[(&str, &str)]) -> Command {
    let mut command = node(&VALID);
    command.envs(extra.iter().copied());
    command.env("DROPSET_NODE_RUN_DIR", run_dir);
    command
}

/// `node_in`, pointed at `database`; `extra` comes last, so it may override.
pub fn node_on(database: &Database, run_dir: &Path, extra: &[(&str, &str)]) -> Command {
    let mut command = node_in(run_dir, &database.vars());
    command.envs(extra.iter().copied());
    command
}

/// Kills the node if an assertion fails first, so a failing run never
/// leaves the process behind. Once the node has exited, the kill is a no-op.
pub struct Reap(pub Child);

impl Drop for Reap {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

/// A fresh, empty directory named for the test, removed when dropped.
pub struct RunDir(PathBuf);

impl RunDir {
    pub fn new(test: &str) -> RunDir {
        let dir =
            std::env::temp_dir().join(format!("dropset-node-test-{}-{test}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).expect("create the run directory");
        RunDir(dir)
    }

    pub fn path(&self) -> &Path {
        &self.0
    }

    pub fn pid_file(&self) -> PathBuf {
        self.0.join("dropset-node.pid")
    }
}

impl Drop for RunDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

/// Sends `signal` (`-TERM`, `-INT`) to the process `id`.
pub fn kill(signal: &str, id: u32) {
    let status = Command::new("kill")
        .args([signal, &id.to_string()])
        .status()
        .expect("run kill");
    assert!(status.success(), "kill {signal} failed: {status}");
}
