// cspell:word timestamptz

//! The code and the SQL agree: every `V1` case of the manifest's first
//! pass is refused by migration 1 too, by the check, key or index the case
//! names (`docs/node.md`, "The manifest rows"). The pass's own test holds
//! the same cases to their lines, so the two cannot drift apart.

use sqlx::{Connection, PgConnection};

use super::container::start;
use crate::db;
use crate::manifest::cases::{fixture, v1_cases};
use crate::manifest::ManifestRows;

/// Inserts `rows` table by table, each row its own statement, and returns
/// the name of the first check, key or index refused, or `None` when every
/// row went in. A duplicate key is refused at its second row. A fee keeps
/// its `created_at`, so the read test gets back what it wrote.
pub(super) async fn insert(conn: &mut PgConnection, rows: &ManifestRows) -> Option<String> {
    let mut statements = Vec::new();
    for a in &rows.assets {
        statements
            .push(sqlx::query("INSERT INTO manifest_asset (symbol) VALUES ($1)").bind(&a.symbol));
    }
    for c in &rows.chains {
        statements.push(
            sqlx::query(
                "INSERT INTO manifest_chain (name, kind, chain_id, confirmations, undo_depth, \
                 poll_secs, data_fee, gas_asset) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
            )
            .bind(&c.name)
            .bind(&c.kind)
            .bind(c.chain_id)
            .bind(c.confirmations)
            .bind(c.undo_depth)
            .bind(c.poll_secs)
            .bind(&c.data_fee)
            .bind(&c.gas_asset),
        );
    }
    for t in &rows.tokens {
        statements.push(
            sqlx::query(
                "INSERT INTO manifest_token (asset, chain, address, decimals) \
                 VALUES ($1, $2, $3, $4)",
            )
            .bind(&t.asset)
            .bind(&t.chain)
            .bind(&t.address)
            .bind(t.decimals),
        );
    }
    for v in &rows.venues {
        let contracts = serde_json::to_string(&v.contracts).expect("contracts as JSON");
        statements.push(
            sqlx::query(
                "INSERT INTO manifest_venue (name, exchange, chain, contracts, depth, \
                 reconcile_secs, active) VALUES ($1, $2, $3, $4::jsonb, $5, $6, $7)",
            )
            .bind(&v.name)
            .bind(&v.exchange)
            .bind(&v.chain)
            .bind(contracts)
            .bind(v.depth)
            .bind(v.reconcile_secs)
            .bind(v.active),
        );
    }
    for m in &rows.markets {
        statements.push(
            sqlx::query(
                "INSERT INTO manifest_market (id, venue, base, quote, address, base_decimals, \
                 quote_decimals, key_fee, key_tick_spacing, active) \
                 VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)",
            )
            .bind(&m.id)
            .bind(&m.venue)
            .bind(&m.base)
            .bind(&m.quote)
            .bind(&m.address)
            .bind(m.base_decimals)
            .bind(m.quote_decimals)
            .bind(m.key_fee)
            .bind(m.key_tick_spacing)
            .bind(m.active),
        );
    }
    for f in &rows.fees {
        let micros = i64::try_from(f.created_at.0).expect("a fee set before 2262");
        statements.push(
            sqlx::query(
                "INSERT INTO manifest_fee (venue, market, taker_ppb, created_at) \
                 VALUES ($1, $2, $3, 'epoch'::timestamptz + $4 * interval '1 microsecond')",
            )
            .bind(&f.venue)
            .bind(&f.market)
            .bind(f.taker_ppb)
            .bind(micros),
        );
    }
    for r in &rows.retention {
        statements.push(
            sqlx::query(
                "INSERT INTO manifest_retention (venue, after_days, keep, cuts_every_secs) \
                 VALUES ($1, $2, $3, $4)",
            )
            .bind(&r.venue)
            .bind(r.after_days)
            .bind(&r.keep)
            .bind(r.cuts_every_secs),
        );
    }
    for statement in statements {
        if let Err(error) = statement.execute(&mut *conn).await {
            let name = error.as_database_error().and_then(|e| e.constraint());
            return Some(name.map_or_else(|| format!("no constraint: {error}"), str::to_owned));
        }
    }
    None
}

#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn every_v1_case_is_refused_by_its_check_in_postgres() {
    let (_container, opener) = start().await;
    db::migrate(&opener).await.expect("migrate");
    let mut conn = db::connect(&opener).await.expect("connect");

    // Each case runs in a transaction rolled back after it, on an empty
    // manifest: the fixture alone goes in whole.
    let mut tx = conn.begin().await.expect("begin");
    assert_eq!(insert(&mut tx, &fixture()).await, None, "the fixture");
    tx.rollback().await.expect("rollback");
    for case in v1_cases() {
        let mut rows = fixture();
        (case.case.change)(&mut rows);
        let mut tx = conn.begin().await.expect("begin");
        let refused = insert(&mut tx, &rows).await;
        tx.rollback().await.expect("rollback");
        assert_eq!(refused.as_deref(), Some(case.sql), "{}", case.case.line);
    }
    conn.close().await.expect("close");
}
