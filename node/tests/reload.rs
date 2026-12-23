//! The manifest reload as the built binary does it: a running node told by
//! `dropset-node reload` to read the manifest again, and a start refused
//! for a manifest whose tasks would share an id. The reload's every case is
//! the unit tests' in `src/runtime/tests/reload.rs`; this holds the binary,
//! its database and its signal to them. Each test has its own run directory
//! and its own database on the shared Postgres, which the node migrates at
//! its first start.

#![cfg(unix)]

mod common;

use std::io::{BufRead, BufReader, Read};
use std::path::Path;
use std::process::{ChildStdout, Stdio};

use serde_json::Value;

use common::{block_on, kill, log_line, node_on, tabled_msgs, Database, Reap, RunDir};

/// A beat a second, so the fields a reload moves show soon after it.
const FAST_BEAT: (&str, &str) = ("DROPSET_NODE_HEARTBEAT_SECS", "1");

/// How many lines a wait reads before it gives up: at a beat a second,
/// well past anything a reload takes.
const MAX_LINES: usize = 400;

/// The node on `database`, its output piped.
fn spawn(database: &Database, run_dir: &Path, extra: &[(&str, &str)]) -> Reap {
    let child = node_on(database, run_dir, extra)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn dropset-node");
    Reap(child)
}

/// The log lines on standard output, read one at a time.
struct Lines {
    stdout: BufReader<ChildStdout>,
    msgs: Vec<String>,
}

impl Lines {
    fn of(node: &mut Reap) -> Lines {
        let stdout = node.0.stdout.take().expect("piped stdout");
        Lines {
            stdout: BufReader::new(stdout),
            msgs: tabled_msgs(),
        }
    }

    /// The next line, `None` once the node has closed its output.
    fn next(&mut self) -> Option<Value> {
        let mut line = String::new();
        let read = self.stdout.read_line(&mut line).expect("read a line");
        (read > 0).then(|| log_line(line.trim_end(), &self.msgs))
    }

    /// The first line from here that `wanted` holds of.
    fn until(&mut self, what: &str, wanted: impl Fn(&Value) -> bool) -> Value {
        for _ in 0..MAX_LINES {
            match self.next() {
                Some(line) if wanted(&line) => return line,
                Some(_) => {}
                None => panic!("the node ended before {what}"),
            }
        }
        panic!("no {what} in {MAX_LINES} lines")
    }

    /// The first line from here whose `msg` is `msg`.
    fn msg(&mut self, msg: &str) -> Value {
        self.until(msg, |line| line["msg"] == msg)
    }
}

/// Runs `sql`, one or more statements, on `database`.
fn run_sql(database: &Database, sql: &str) {
    block_on(async {
        let mut conn = database.connect().await;
        sqlx::raw_sql(sql).execute(&mut conn).await.expect(sql);
    });
}

/// One change record, so the revision moves; the new revision.
fn changed(database: &Database) -> i64 {
    run_sql(
        database,
        "INSERT INTO manifest_change (batch, command, tbl, row_key, after, build) \
         VALUES (gen_random_uuid(), 'test', 'manifest_venue', 'kraken', '{}', 'test')",
    );
    database.count("SELECT max(id) FROM manifest_change")
}

/// Starts the node, which migrates `database`, and stops it once
/// `started` shows, so a test can write manifest rows before its start.
fn migrate(database: &Database, run_dir: &Path) {
    let mut node = spawn(database, run_dir, &[]);
    let mut lines = Lines::of(&mut node);
    lines.msg("started");
    kill("-TERM", node.0.id());
    let exit = node.0.wait().expect("wait for dropset-node");
    assert!(exit.success(), "the migrating start exited with {exit}");
}

/// One Kraken market, which no adapter builds yet.
const KRAKEN: &str = "\
INSERT INTO manifest_asset (symbol) VALUES ('BTC'), ('USD');
INSERT INTO manifest_venue (name, exchange) VALUES ('kraken', 'kraken');
INSERT INTO manifest_market (id, venue, base, quote, base_decimals, quote_decimals)
VALUES ('kraken:BTC-USD', 'kraken', 'BTC', 'USD', 8, 2);";

#[test]
#[ignore = "requires a Docker daemon: runs on the shared Postgres of `make test-postgres`"]
fn a_reload_moves_the_running_manifest_and_a_refused_one_leaves_it() {
    let database = Database::new("reload-binary");
    let run_dir = RunDir::new("reload-binary");
    let mut node = spawn(&database, run_dir.path(), &[FAST_BEAT]);
    let mut lines = Lines::of(&mut node);
    lines.msg("started");
    let beat = lines.msg("heartbeat");
    assert_eq!(beat["manifest_rev"], 0, "the empty manifest");

    // A venue added since the start, then the reload command.
    run_sql(&database, KRAKEN);
    let rev = changed(&database);
    let reload = || {
        let output = common::node(&[("DROPSET_NODE_RUN_DIR", text(run_dir.path()))])
            .arg("reload")
            .output()
            .expect("run dropset-node reload");
        assert_eq!(output.status.code(), Some(0), "{output:?}");
    };
    reload();
    let reloaded = lines.msg("manifest reloaded");
    assert_eq!(reloaded["rev"], rev);
    assert_eq!(reloaded["from_rev"], 0);
    // The new venue reaches the heartbeat, its market in the store.
    let venue = lines.until("kraken's venue line", |line| {
        line["msg"] == "heartbeat venue" && line["venue"] == "kraken"
    });
    assert_eq!(venue["syncing"], 1, "{venue}");
    let beat = lines.msg("heartbeat");
    assert_eq!(beat["manifest_rev"], rev);
    assert!(beat.get("manifest_refused_secs").is_none(), "{beat}");

    // A depth Kraken does not offer: validation refuses the next revision.
    run_sql(
        &database,
        "UPDATE manifest_venue SET depth = 7 WHERE name = 'kraken'",
    );
    let refused_rev = changed(&database);
    reload();
    let refused = lines.msg("manifest reload refused");
    assert_eq!(refused["running_rev"], rev);
    assert_eq!(refused["rev"], refused_rev);
    let errors = refused["errors"].as_array().expect("errors");
    assert!(
        errors
            .iter()
            .any(|e| e.as_str().is_some_and(|e| e.contains("V15"))),
        "{refused}"
    );
    let beat = lines.msg("heartbeat");
    assert_eq!(beat["manifest_rev"], rev, "the running manifest stays");
    assert!(beat.get("manifest_refused_secs").is_some(), "{beat}");
    let venue = lines.msg("heartbeat venue");
    assert_eq!(venue["venue"], "kraken", "still watched");

    kill("-TERM", node.0.id());
    lines.msg("shutting down");
    let exit = node.0.wait().expect("wait for dropset-node");
    assert!(exit.success(), "dropset-node exited with {exit}");
}

/// An EVM chain named `kraken`, whose task would take the Kraken venue's
/// id, with one Aerodrome pool on it.
const KRAKEN_CHAIN: &str = r#"
INSERT INTO manifest_asset (symbol) VALUES ('ETH'), ('USDC');
INSERT INTO manifest_chain (name, kind, chain_id, undo_depth, gas_asset)
VALUES ('kraken', 'evm', 8453, 0, 'ETH');
INSERT INTO manifest_token (asset, chain, address, decimals) VALUES
('ETH', 'kraken', '0x1111111111111111111111111111111111111111', 18),
('USDC', 'kraken', '0x2222222222222222222222222222222222222222', 6);
INSERT INTO manifest_venue (name, exchange, chain, contracts)
VALUES ('aerodrome-kraken', 'aerodrome', 'kraken', '{
  "factory": "0x3333333333333333333333333333333333333333",
  "quoter": "0x4444444444444444444444444444444444444444"
}');
INSERT INTO manifest_market (id, venue, base, quote, address) VALUES (
  'aerodrome-kraken:0x5555555555555555555555555555555555555555',
  'aerodrome-kraken', 'ETH', 'USDC',
  '0x5555555555555555555555555555555555555555'
);"#;

#[test]
#[ignore = "requires a Docker daemon: runs on the shared Postgres of `make test-postgres`"]
fn a_start_refuses_a_manifest_whose_two_tasks_share_an_id() {
    let database = Database::new("start-clash");
    let run_dir = RunDir::new("start-clash");
    migrate(&database, run_dir.path());
    run_sql(&database, KRAKEN);
    run_sql(&database, KRAKEN_CHAIN);

    let rpc = (
        "DROPSET_NODE_RPC_KRAKEN",
        "https://a.example|wss://a.example",
    );
    // A fast beat, so a start that wrongly runs on fails within the cap.
    let mut node = spawn(&database, run_dir.path(), &[rpc, FAST_BEAT]);
    let mut lines = Lines::of(&mut node);
    let refused = lines.msg("manifest refused");
    assert_eq!(refused["level"], "error");
    assert_eq!(
        refused["errors"],
        serde_json::json!(["two tasks would be named ingest:kraken"])
    );
    let fatal = lines.next().expect("a line after the refusal");
    assert_eq!(fatal["msg"], "fatal", "{fatal}");
    assert!(lines.next().is_none(), "nothing after fatal");
    let exit = node.0.wait().expect("wait for dropset-node");
    assert_eq!(exit.code(), Some(2));
    let mut stderr = String::new();
    node.0
        .stderr
        .take()
        .expect("piped stderr")
        .read_to_string(&mut stderr)
        .expect("read stderr");
    assert_eq!(stderr, "", "nothing on standard error");
}

fn text(path: &Path) -> &str {
    path.to_str().expect("a UTF-8 test path")
}
