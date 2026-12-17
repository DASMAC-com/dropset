//! Migration 2's record tables against PostgreSQL 18: every named check
//! refuses its bad row, and a `(run, seq)` written twice stores once
//! (`docs/node.md`, "The database").

use sqlx::{Connection, PgConnection};

use super::container::{exec, refused, start};
use crate::db;

/// A good row as `(column, SQL expression)` pairs.
type Row = &'static [(&'static str, &'static str)];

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
];

const TABLES: [(&str, Row); 4] = [
    ("record_gap", GAP),
    ("record_node", NODE),
    ("record_print", PRINT),
    ("record_status", STATUS),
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
    let names: Vec<&str> = TABLES.iter().map(|(t, _)| *t).collect();
    assert_eq!(record_tables(&mut conn).await, names);

    // Each case runs in a transaction rolled back after it. The good rows
    // go in, with no manifest row behind their market: no foreign key.
    let mut tx = conn.begin().await.expect("begin");
    for (table, row) in TABLES {
        exec(&mut tx, &insert(table, row, &[])).await;
    }
    tx.rollback().await.expect("rollback");
    for (table, row, over, check) in CASES {
        let mut tx = conn.begin().await.expect("begin");
        refused(&mut tx, &insert(table, row, over), check).await;
        tx.rollback().await.expect("rollback");
    }

    // The widest amount and an unversioned print both go in.
    let edges = insert(
        "record_print",
        PRINT,
        &[
            ("amount_base", "repeat('9', 39)"),
            ("version_generation", "NULL"),
            ("version_count", "NULL"),
            ("version_mark", "NULL"),
            ("venue_time", "NULL"),
            ("trade_id", "NULL"),
        ],
    );
    let mut tx = conn.begin().await.expect("begin");
    exec(&mut tx, &edges).await;
    tx.rollback().await.expect("rollback");

    // A row written twice stores once, and is stamped when stored.
    for (table, row) in TABLES {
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
    conn.close().await.expect("close");
}
