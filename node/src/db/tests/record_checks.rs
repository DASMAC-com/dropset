// cspell:word attcompression
// cspell:word convalidated
// cspell:word tablename

//! Migration 2's record tables and migration 3's raw tables against
//! PostgreSQL 18: every named check refuses its bad row and takes its widest
//! good one, a key written twice with `ON CONFLICT DO NOTHING` stores once,
//! and the whole tree reverts to empty (`docs/node/records.md`, "The
//! database"). The exchange raw rows go into one day the test makes.
//! Migration 4's task-state table takes its good and widest rows and stores a
//! key once; its rows are written and read back, with no refusal case.
//! Migration 5's sample table is held to the same cases, its rows going into
//! one day the test makes, and so are the pool samples migration 6 admits.

use sqlx::{Connection, PgConnection};

use super::container::{exec, refused, start};
use crate::db::{self, RevertDone, Reverted};

/// A good row as `(column, SQL expression)` pairs.
type Row = &'static [(&'static str, &'static str)];

/// A task-state row read back: its sequence, state, failure word, error
/// text, location and failure count.
type TaskStateRead = (
    i64,
    String,
    Option<String>,
    Option<String>,
    Option<String>,
    i64,
);

const NODE: Row = &[
    ("run", "1"),
    ("seq", "1"),
    ("event", "'start'"),
    ("at", "now()"),
    ("version", "'0.1.0'"),
    ("build", "'0123abcd'"),
];

const GAP: Row = &[
    ("run", "1"),
    ("seq", "2"),
    ("dropped_raw", "3"),
    ("dropped_kept", "2"),
    ("dropped_bytes", "512"),
    ("first_seq", "5"),
    ("last_seq", "9"),
    ("dropped_from", "now() - interval '1 second'"),
    ("dropped_to", "now()"),
];

const STATUS: Row = &[
    ("run", "1"),
    ("seq", "3"),
    ("market", "'kraken:ETH-USDC'"),
    ("status", "'halted'"),
    ("reason", "'venue_paused'"),
    ("previous", "'open'"),
    ("previous_reason", "'first_seen'"),
    ("at", "now()"),
];

const PRINT: Row = &[
    ("run", "1"),
    ("seq", "4"),
    ("market", "'kraken:ETH-USDC'"),
    ("version_generation", "1"),
    ("version_count", "2"),
    ("version_mark", "'m'"),
    ("venue_time", "now()"),
    ("received", "now()"),
    ("side", "'buy'"),
    ("amount_base", "'1500000000000000000'"),
    ("amount_quote", "'0'"),
    ("base_decimals", "18"),
    ("quote_decimals", "6"),
    ("trade_id", "'t-1'"),
];

/// The day the raw rows are received on, and its partition.
const DAY: &str = "2026-12-17";
const DAY_TABLE: &str = "CREATE TABLE record_raw_exchange_20261217 PARTITION OF \
     record_raw_exchange FOR VALUES FROM ('2026-12-17 00:00:00+00') TO ('2026-12-18 00:00:00+00')";

const RAW_EXCHANGE: Row = &[
    ("run", "1"),
    ("seq", "5"),
    ("venue", "'kraken'"),
    ("market", "'kraken:ETH-USDC'"),
    ("received", "'2026-12-17T12:00:00Z'"),
    ("bytes", "'\\x7b7d'::bytea"),
];

const RAW_CHAIN: Row = &[
    ("run", "1"),
    ("seq", "6"),
    ("venue", "'aerodrome-base'"),
    ("market", "NULL"),
    ("received", "now()"),
    ("bytes", "'\\x00'::bytea"),
];

/// A task's first `running`, with no state before it.
const TASK_STATE: Row = &[
    ("run", "1"),
    ("seq", "7"),
    ("task", "'ingest:kraken'"),
    ("kind", "'ingest'"),
    ("previous", "NULL"),
    ("state", "'running'"),
    ("failure", "NULL"),
    ("error", "NULL"),
    ("location", "NULL"),
    ("failures", "0"),
    ("at", "'2026-12-17T12:00:00Z'"),
];

/// The sample table's day for `SAMPLE`.
const SAMPLE_DAY_TABLE: &str = "CREATE TABLE record_sample_20261217 PARTITION OF \
     record_sample FOR VALUES FROM ('2026-12-17 00:00:00+00') TO ('2026-12-18 00:00:00+00')";

/// A book sample, its price past `BIGINT` as a string of digits.
const SAMPLE: Row = &[
    ("run", "1"),
    ("seq", "12"),
    ("market", "'kraken:ETH-USDC'"),
    ("version_generation", "0"),
    ("version_count", "6"),
    ("version_mark", "'sequence:41'"),
    ("at", "'2026-12-17T12:00:00Z'"),
    ("venue_time", "NULL"),
    ("received", "'2026-12-17T11:59:59Z'"),
    ("base_decimals", "18"),
    ("quote_decimals", "6"),
    ("shape", "'book'"),
    ("kind", "NULL"),
    (
        "body",
        "'{\"format\": 1, \"price_decimals\": 2, \
         \"bids\": [[\"18446744073709551615\", \"5\"]], \"asks\": []}'",
    ),
];

/// A Whirlpool body, each `$change` applied to the good one in SQL: `|| '{…}'`
/// replaces a key, `- '…'` removes one.
macro_rules! whirlpool {
    ($($change:literal)?) => {
        concat!(
            "'{\"format\": 1, \"pool\": {}, \"arrays\": [], \"oracle\": null, \
             \"transfer_fee_a\": null, \"transfer_fee_b\": {}, \"epoch\": \"700\", \
             \"base_is_a\": true, \"chain_time\": 1700000000, \
             \"chain_time_read\": 1500000}'::jsonb",
            $(" ", $change)?
        )
    };
}

/// A refusal of a Whirlpool sample by `$check`, over `SAMPLE`.
macro_rules! whirlpool_case {
    ($change:literal, $check:literal) => {
        (
            "record_sample",
            SAMPLE,
            &[
                ("shape", "'pool'"),
                ("kind", "'whirlpool'"),
                ("body", whirlpool!($change)),
            ],
            $check,
        )
    };
}

/// The other changes a task's state goes through, each over `TASK_STATE`:
/// a failure into backoff with its word and error text, a park, a panic with
/// its location, and a stop with none of the three.
const TASK_STATES: [Row; 4] = [
    &[
        ("seq", "8"),
        ("previous", "'running'"),
        ("state", "'backoff'"),
        ("failure", "'failed'"),
        ("error", "'connection refused'"),
        ("failures", "1"),
        ("at", "'2026-12-17T12:00:01Z'"),
    ],
    &[
        ("seq", "9"),
        ("previous", "'running'"),
        ("state", "'parked'"),
        ("failure", "'auth'"),
        ("failures", "2"),
        ("at", "'2026-12-17T12:00:02Z'"),
    ],
    &[
        ("seq", "10"),
        ("previous", "'running'"),
        ("state", "'backoff'"),
        ("failure", "'panicked'"),
        ("error", "'index out of bounds'"),
        ("location", "'node/src/ingest/kraken.rs:120:9'"),
        ("failures", "3"),
        ("at", "'2026-12-17T12:00:03Z'"),
    ],
    &[
        ("seq", "11"),
        ("previous", "'running'"),
        ("state", "'stopped'"),
        ("failures", "3"),
        ("at", "'2026-12-17T12:00:04Z'"),
    ],
];

/// `row` into `table`, each `(column, expression)` in `over` replacing its
/// column's value.
fn insert(table: &str, row: Row, over: &[(&str, &str)]) -> String {
    let columns: Vec<&str> = row.iter().map(|&(c, _)| c).collect();
    let values: Vec<&str> = row
        .iter()
        .map(|&(c, v)| over.iter().find(|&&(o, _)| o == c).map_or(v, |&(_, o)| o))
        .collect();
    format!(
        "INSERT INTO {table} ({}) VALUES ({})",
        columns.join(", "),
        values.join(", ")
    )
}

/// Each case: a table, its good row, the columns made bad, and the check
/// that refuses them.
const CASES: &[(&str, Row, Row, &str)] = &[
    ("record_node", NODE, &[("event", "'Start'")], "event_shape"),
    (
        "record_node",
        NODE,
        &[("event", "repeat('a', 21)")],
        "event_shape",
    ),
    ("record_node", NODE, &[("version", "''")], "version_length"),
    ("record_node", NODE, &[("build", "''")], "build_length"),
    (
        "record_gap",
        GAP,
        &[("dropped_raw", "-1")],
        "dropped_raw_not_negative",
    ),
    (
        "record_gap",
        GAP,
        &[("dropped_kept", "-1")],
        "dropped_kept_not_negative",
    ),
    (
        "record_gap",
        GAP,
        &[("dropped_bytes", "-1")],
        "dropped_bytes_not_negative",
    ),
    (
        "record_gap",
        GAP,
        &[("last_seq", "4")],
        "last_seq_not_below_first",
    ),
    (
        "record_status",
        STATUS,
        &[("market", "''")],
        "market_length",
    ),
    (
        "record_status",
        STATUS,
        &[("market", "repeat('m', 201)")],
        "market_length",
    ),
    (
        "record_status",
        STATUS,
        &[("status", "'Halted'")],
        "status_shape",
    ),
    (
        "record_status",
        STATUS,
        &[("status", "repeat('s', 41)")],
        "status_shape",
    ),
    (
        "record_status",
        STATUS,
        &[("reason", "'paused!'")],
        "reason_shape",
    ),
    (
        "record_status",
        STATUS,
        &[("previous", "'_open'")],
        "previous_shape",
    ),
    (
        "record_status",
        STATUS,
        &[("previous_reason", "'first seen'")],
        "previous_reason_shape",
    ),
    ("record_print", PRINT, &[("market", "''")], "market_length"),
    (
        "record_print",
        PRINT,
        &[("version_mark", "NULL")],
        "version_comes_whole",
    ),
    (
        "record_print",
        PRINT,
        &[("version_generation", "-1")],
        "version_generation_not_negative",
    ),
    (
        "record_print",
        PRINT,
        &[("version_count", "-1")],
        "version_count_not_negative",
    ),
    (
        "record_print",
        PRINT,
        &[("version_mark", "''")],
        "version_mark_length",
    ),
    ("record_print", PRINT, &[("side", "'Buy'")], "side_shape"),
    (
        "record_print",
        PRINT,
        &[("amount_base", "'01'")],
        "amount_base_shape",
    ),
    (
        "record_print",
        PRINT,
        &[("amount_base", "repeat('9', 40)")],
        "amount_base_shape",
    ),
    (
        "record_print",
        PRINT,
        &[("amount_base", "''")],
        "amount_base_shape",
    ),
    (
        "record_print",
        PRINT,
        &[("amount_quote", "'1.5'")],
        "amount_quote_shape",
    ),
    (
        "record_print",
        PRINT,
        &[("amount_quote", "'-1'")],
        "amount_quote_shape",
    ),
    (
        "record_print",
        PRINT,
        &[("base_decimals", "37")],
        "base_decimals_range",
    ),
    (
        "record_print",
        PRINT,
        &[("quote_decimals", "-1")],
        "quote_decimals_range",
    ),
    (
        "record_print",
        PRINT,
        &[("trade_id", "''")],
        "trade_id_length",
    ),
    (
        "record_node",
        NODE,
        &[("version", "repeat('v', 201)")],
        "version_length",
    ),
    (
        "record_node",
        NODE,
        &[("build", "repeat('b', 201)")],
        "build_length",
    ),
    (
        "record_print",
        PRINT,
        &[("market", "repeat('m', 201)")],
        "market_length",
    ),
    (
        "record_print",
        PRINT,
        &[("version_mark", "repeat('m', 201)")],
        "version_mark_length",
    ),
    (
        "record_print",
        PRINT,
        &[("trade_id", "repeat('t', 201)")],
        "trade_id_length",
    ),
    (
        "record_raw_exchange",
        RAW_EXCHANGE,
        &[("venue", "''")],
        "venue_length",
    ),
    (
        "record_raw_exchange",
        RAW_EXCHANGE,
        &[("venue", "repeat('v', 101)")],
        "venue_length",
    ),
    (
        "record_raw_exchange",
        RAW_EXCHANGE,
        &[("market", "''")],
        "market_length",
    ),
    (
        "record_raw_exchange",
        RAW_EXCHANGE,
        &[("market", "repeat('m', 201)")],
        "market_length",
    ),
    (
        "record_raw_chain",
        RAW_CHAIN,
        &[("venue", "''")],
        "venue_length",
    ),
    (
        "record_raw_chain",
        RAW_CHAIN,
        &[("venue", "repeat('v', 101)")],
        "venue_length",
    ),
    (
        "record_raw_chain",
        RAW_CHAIN,
        &[("market", "''")],
        "market_length",
    ),
    (
        "record_raw_chain",
        RAW_CHAIN,
        &[("market", "repeat('m', 201)")],
        "market_length",
    ),
    // PostgreSQL tests checks by name, so each case names the first it
    // breaks. A shape `shape_known` refuses needs a known kind, or
    // `kind_known` or `kind_with_shape` refuses it first.
    (
        "record_sample",
        SAMPLE,
        &[("market", "''")],
        "market_length",
    ),
    (
        "record_sample",
        SAMPLE,
        &[("version_generation", "-1")],
        "version_generation_not_negative",
    ),
    (
        "record_sample",
        SAMPLE,
        &[("version_count", "-1")],
        "version_count_not_negative",
    ),
    (
        "record_sample",
        SAMPLE,
        &[("version_mark", "''")],
        "version_mark_length",
    ),
    (
        "record_sample",
        SAMPLE,
        &[("base_decimals", "37")],
        "base_decimals_range",
    ),
    (
        "record_sample",
        SAMPLE,
        &[("quote_decimals", "-1")],
        "quote_decimals_range",
    ),
    (
        "record_sample",
        SAMPLE,
        &[("kind", "'constant_product'")],
        "kind_known",
    ),
    (
        "record_sample",
        SAMPLE,
        &[("shape", "'pool'")],
        "kind_with_shape",
    ),
    (
        "record_sample",
        SAMPLE,
        &[("kind", "'whirlpool'")],
        "kind_with_shape",
    ),
    (
        "record_sample",
        SAMPLE,
        &[
            ("shape", "'curve'"),
            ("kind", "'whirlpool'"),
            ("body", whirlpool!()),
        ],
        "shape_known",
    ),
    whirlpool_case!("- 'format'", "pool_body"),
    whirlpool_case!("|| '{\"format\": 0}'", "pool_body"),
    whirlpool_case!("|| '{\"format\": 1.5}'", "pool_body"),
    whirlpool_case!("|| '{\"format\": \"1\"}'", "pool_body"),
    whirlpool_case!("- 'pool'", "whirlpool_body"),
    whirlpool_case!("- 'oracle'", "whirlpool_body"),
    whirlpool_case!("|| '{\"oracle\": []}'", "whirlpool_body"),
    whirlpool_case!("|| '{\"transfer_fee_a\": 1}'", "whirlpool_body"),
    whirlpool_case!("- 'transfer_fee_b'", "whirlpool_body"),
    whirlpool_case!("|| '{\"epoch\": 700}'", "whirlpool_body"),
    whirlpool_case!("|| '{\"base_is_a\": \"true\"}'", "whirlpool_body"),
    whirlpool_case!("|| '{\"chain_time\": \"1\"}'", "whirlpool_body"),
    whirlpool_case!("- 'chain_time_read'", "whirlpool_body"),
    whirlpool_case!("|| '{\"arrays\": {}}'", "whirlpool_body"),
    whirlpool_case!(
        "|| jsonb_build_object('arrays', (SELECT jsonb_agg('{\"state\": \"absent\"}'::jsonb) \
         FROM generate_series(1, 7)))",
        "whirlpool_body"
    ),
    whirlpool_case!(
        "|| '{\"arrays\": [{\"state\": \"absent\"}, {\"state\": \"gone\"}]}'",
        "whirlpool_body"
    ),
    whirlpool_case!("|| '{\"arrays\": [{\"start\": \"0\"}]}'", "whirlpool_body"),
    whirlpool_case!("|| '{\"arrays\": [\"absent\"]}'", "whirlpool_body"),
    whirlpool_case!(
        "|| '{\"arrays\": [{\"state\": \"present\"}]}'",
        "whirlpool_body"
    ),
    whirlpool_case!(
        "|| jsonb_build_object('arrays', jsonb_build_array(jsonb_build_object('state', \
         'present', 'ticks', (SELECT jsonb_agg(n) FROM generate_series(1, 89) n))))",
        "whirlpool_body"
    ),
    ("record_sample", SAMPLE, &[("body", "'[]'")], "book_body"),
    (
        "record_sample",
        SAMPLE,
        &[(
            "body",
            "'{\"price_decimals\": 2, \"bids\": [], \"asks\": []}'",
        )],
        "book_body",
    ),
    (
        "record_sample",
        SAMPLE,
        &[(
            "body",
            "'{\"format\": 1, \"price_decimals\": \"2\", \"bids\": [], \"asks\": []}'",
        )],
        "book_body",
    ),
    (
        "record_sample",
        SAMPLE,
        &[(
            "body",
            "'{\"format\": 1, \"price_decimals\": 2, \"bids\": {}, \"asks\": []}'",
        )],
        "book_body",
    ),
    (
        "record_sample",
        SAMPLE,
        &[(
            "body",
            "'{\"format\": 1, \"price_decimals\": 2, \"bids\": []}'",
        )],
        "book_body",
    ),
];

/// The widest value each length or shape check takes, per table.
const WIDEST: [(&str, Row, Row); 8] = [
    // Six arrays of 88 ticks, and a later format.
    (
        "record_sample",
        SAMPLE,
        &[
            ("seq", "13"),
            ("shape", "'pool'"),
            ("kind", "'whirlpool'"),
            (
                "body",
                whirlpool!(
                    "|| '{\"format\": 2}' || jsonb_build_object('arrays', (SELECT \
                     jsonb_agg(jsonb_build_object('state', 'present', 'ticks', (SELECT \
                     jsonb_agg(n) FROM generate_series(1, 88) n))) FROM generate_series(1, 6)))"
                ),
            ),
        ],
    ),
    (
        "record_sample",
        SAMPLE,
        &[
            ("market", "repeat('m', 200)"),
            ("version_mark", "repeat('k', 200)"),
            ("venue_time", "'2026-12-17T11:59:58Z'"),
        ],
    ),
    (
        "record_node",
        NODE,
        &[
            ("event", "repeat('a', 20)"),
            ("version", "repeat('v', 200)"),
            ("build", "repeat('b', 200)"),
        ],
    ),
    (
        "record_status",
        STATUS,
        &[
            ("market", "repeat('m', 200)"),
            ("status", "repeat('s', 40)"),
            ("reason", "repeat('r', 40)"),
            ("previous", "repeat('p', 40)"),
            ("previous_reason", "repeat('q', 40)"),
        ],
    ),
    (
        "record_print",
        PRINT,
        &[
            ("market", "repeat('m', 200)"),
            ("version_mark", "repeat('k', 200)"),
            ("side", "repeat('s', 40)"),
            ("amount_base", "repeat('9', 39)"),
            ("trade_id", "repeat('t', 200)"),
        ],
    ),
    (
        "record_raw_exchange",
        RAW_EXCHANGE,
        &[
            ("venue", "repeat('v', 100)"),
            ("market", "repeat('m', 200)"),
        ],
    ),
    (
        "record_raw_chain",
        RAW_CHAIN,
        &[
            ("venue", "repeat('v', 100)"),
            ("market", "repeat('m', 200)"),
        ],
    ),
    (
        "record_task_state",
        TASK_STATE,
        &[
            ("task", "repeat('t', 200)"),
            ("kind", "repeat('k', 40)"),
            ("previous", "repeat('p', 40)"),
            ("state", "repeat('s', 40)"),
            ("failure", "repeat('f', 40)"),
            ("error", "repeat('e', 300)"),
            ("location", "repeat('l', 500)"),
        ],
    ),
];

const GOOD_ROWS: [(&str, Row); 8] = [
    ("record_gap", GAP),
    ("record_node", NODE),
    ("record_print", PRINT),
    ("record_raw_chain", RAW_CHAIN),
    ("record_raw_exchange", RAW_EXCHANGE),
    ("record_sample", SAMPLE),
    ("record_status", STATUS),
    ("record_task_state", TASK_STATE),
];

async fn record_tables(conn: &mut PgConnection) -> Vec<String> {
    sqlx::query_scalar(
        "SELECT table_name::text FROM information_schema.tables \
         WHERE table_schema = 'public' AND table_name LIKE 'record\\_%' \
         ORDER BY 1",
    )
    .fetch_all(conn)
    .await
    .expect("list tables")
}

#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn every_record_check_refuses_its_row_in_postgres() {
    let (_container, opener) = start().await;
    db::migrate(&opener).await.expect("migrate");
    let mut conn = db::connect(&opener).await.expect("connect");
    let names: Vec<&str> = GOOD_ROWS.iter().map(|(t, _)| *t).collect();
    assert_eq!(record_tables(&mut conn).await, names);
    // Migration 6 runs outside a transaction, so one cut short is applied
    // again from the top: a second run is taken, every check validated.
    sqlx::raw_sql(include_str!("../../../migrations/0006_sample_pool.up.sql"))
        .execute(&mut conn)
        .await
        .expect("migration 6 again");
    let open: i64 = sqlx::query_scalar("SELECT count(*) FROM pg_constraint WHERE NOT convalidated")
        .fetch_one(&mut conn)
        .await
        .expect("constraints");
    assert_eq!(open, 0, "a check left unvalidated");
    // The migrations make no day; the exchange rows and the samples need one.
    exec(&mut conn, DAY_TABLE).await;
    exec(&mut conn, SAMPLE_DAY_TABLE).await;
    assert!(RAW_EXCHANGE.iter().any(|(_, value)| value.contains(DAY)));
    // A day takes the parent's compression.
    let compression: String = sqlx::query_scalar(
        "SELECT attcompression::text FROM pg_attribute \
         WHERE attrelid = 'record_raw_exchange_20261217'::regclass AND attname = 'bytes'",
    )
    .fetch_one(&mut conn)
    .await
    .expect("compression");
    assert_eq!(compression, "l");
    // The two raw indexes beyond the keys.
    let indexes: Vec<String> = sqlx::query_scalar(
        "SELECT indexdef FROM pg_indexes WHERE indexname IN \
         ('record_raw_exchange_received', 'record_raw_chain_market_received') ORDER BY indexname",
    )
    .fetch_all(&mut conn)
    .await
    .expect("indexes");
    assert_eq!(indexes.len(), 2, "{indexes:?}");
    assert!(
        indexes[0].contains("USING btree (market, received)"),
        "{indexes:?}"
    );
    assert!(indexes[1].contains("USING brin (received)"), "{indexes:?}");
    // The sample table's two, which its day takes on.
    let indexes: Vec<String> = sqlx::query_scalar(
        "SELECT indexdef FROM pg_indexes WHERE tablename = 'record_sample_20261217' \
         AND indexdef NOT LIKE '%UNIQUE%' ORDER BY indexdef",
    )
    .fetch_all(&mut conn)
    .await
    .expect("sample indexes");
    assert_eq!(indexes.len(), 2, "{indexes:?}");
    assert!(indexes[0].contains("USING brin (at)"), "{indexes:?}");
    assert!(
        indexes[1].contains("USING btree (market, at)"),
        "{indexes:?}"
    );

    // Each case runs in a transaction rolled back after it. The good rows
    // go in, with no manifest row behind their market: no foreign key.
    let mut tx = conn.begin().await.expect("begin");
    for (table, row) in GOOD_ROWS {
        exec(&mut tx, &insert(table, row, &[])).await;
    }
    tx.rollback().await.expect("rollback");
    for (table, row, over, check) in CASES {
        let mut tx = conn.begin().await.expect("begin");
        refused(&mut tx, &insert(table, row, over), check).await;
        tx.rollback().await.expect("rollback");
    }

    // The widest value of every bounded column goes in, and so does an
    // unversioned print with every optional column empty.
    let unversioned = insert(
        "record_print",
        PRINT,
        &[
            ("seq", "5"),
            ("version_generation", "NULL"),
            ("version_count", "NULL"),
            ("version_mark", "NULL"),
            ("venue_time", "NULL"),
            ("trade_id", "NULL"),
        ],
    );
    let mut tx = conn.begin().await.expect("begin");
    for (table, row, over) in WIDEST {
        exec(&mut tx, &insert(table, row, over)).await;
    }
    exec(&mut tx, &unversioned).await;
    tx.rollback().await.expect("rollback");

    // A row written twice with ON CONFLICT DO NOTHING stores once, and is
    // stamped when stored.
    for (table, row) in GOOD_ROWS {
        let sql = format!("{} ON CONFLICT DO NOTHING", insert(table, row, &[]));
        exec(&mut conn, &sql).await;
        exec(&mut conn, &sql).await;
        let stored: i64 = sqlx::query_scalar(&format!(
            "SELECT count(*) FROM {table} WHERE stored_at IS NOT NULL"
        ))
        .fetch_one(&mut conn)
        .await
        .expect("count");
        assert_eq!(stored, 1, "{table}");
    }

    // Each change of a task's state is written and read back whole, its
    // empty columns empty, and its index orders the task newest first.
    for over in TASK_STATES {
        exec(&mut conn, &insert("record_task_state", TASK_STATE, over)).await;
    }
    let history: Vec<TaskStateRead> = sqlx::query_as(
        "SELECT seq, state, failure, error, location, failures FROM record_task_state \
         WHERE task = 'ingest:kraken' ORDER BY at DESC",
    )
    .fetch_all(&mut conn)
    .await
    .expect("history");
    let some = |s: &str| Some(s.to_owned());
    assert_eq!(
        history,
        vec![
            (11, "stopped".to_owned(), None, None, None, 3),
            (
                10,
                "backoff".to_owned(),
                some("panicked"),
                some("index out of bounds"),
                some("node/src/ingest/kraken.rs:120:9"),
                3
            ),
            (9, "parked".to_owned(), some("auth"), None, None, 2),
            (
                8,
                "backoff".to_owned(),
                some("failed"),
                some("connection refused"),
                None,
                1
            ),
            (7, "running".to_owned(), None, None, None, 0),
        ]
    );
    let index: String = sqlx::query_scalar(
        "SELECT indexdef FROM pg_indexes WHERE indexname = 'record_task_state_task_newest_first'",
    )
    .fetch_one(&mut conn)
    .await
    .expect("index");
    assert!(index.contains("(task, at DESC)"), "{index}");

    // A day the retention job detached and had not yet dropped is no
    // partition, so the down file drops it by name.
    exec(
        &mut conn,
        "CREATE TABLE record_raw_exchange_20261218 (LIKE record_raw_exchange)",
    )
    .await;

    // The whole tree reverts, rows and all, newest first, to no table.
    let done = db::revert(&opener, 0).await.expect("revert");
    let reverted = |version, description: &str| Reverted {
        version,
        description: description.to_owned(),
    };
    assert_eq!(
        done,
        RevertDone {
            reverted: vec![
                reverted(6, "sample pool"),
                reverted(5, "sample"),
                reverted(4, "task state"),
                reverted(3, "raw"),
                reverted(2, "records"),
                reverted(1, "manifest")
            ],
            rests_at: 0,
        }
    );
    assert!(record_tables(&mut conn).await.is_empty());
    assert_eq!(db::schema_version(&mut conn).await.expect("version"), None);
    conn.close().await.expect("close");
}
