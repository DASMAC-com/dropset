//! The manifest's one read from the database, and the load built on it:
//! connect, read, validate (`docs/node/manifest.md`, "The manifest in memory"). The
//! start and the reload load through here; the load never migrates, so a
//! database without the manifest tables is a failed load like any other.
//! Beside the read, the writes and the change record: all of the manifest's
//! SQL is here, and no command module holds any.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;
use std::time::Duration;

use sqlx::{Connection, PgConnection, Postgres, Transaction};

use super::command::columns::entry;
use super::rows::{
    AssetRow, ChainRow, FeeRow, ManifestRows, MarketRow, RetentionRow, Row, TokenRow, VenueRow,
};
use super::{validate, Manifest, Violation};
use crate::db::{self, DbError, Opener};
use crate::model::UnixMicros;

/// The limit on the load's database part: the connect and the read. The
/// validation after it does no I/O.
pub const LOAD_LIMIT: Duration = Duration::from_secs(10);

/// Why a load gave no manifest.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum LoadError {
    /// The database was not read: the database error's own text, which
    /// names no secret, or the time limit's.
    Database(String),
    /// The rows of revision `rev` were read and validation refused them:
    /// one line per violation, as validation prints them, or one line
    /// naming the binary's fault when validation returned none.
    Refused { rev: u64, errors: Vec<String> },
}

/// Connects and reads the rows inside [`LOAD_LIMIT`], then validates them.
/// `rpc_chains` names the chains that have an RPC variable in the settings.
pub async fn load(
    opener: &Opener,
    rpc_chains: &BTreeSet<String>,
) -> Result<Arc<Manifest>, LoadError> {
    let attempt = async {
        let mut conn = db::connect(opener).await?;
        let rows = read(&mut conn).await;
        // A failed close changes nothing: the rows are read or not.
        let _ = conn.close().await;
        rows
    };
    let rows = match tokio::time::timeout(LOAD_LIMIT, attempt).await {
        Ok(Ok(rows)) => rows,
        Ok(Err(error)) => return Err(LoadError::Database(error.to_string())),
        Err(_) => {
            return Err(LoadError::Database(format!(
                "timed out after {} seconds",
                LOAD_LIMIT.as_secs()
            )))
        }
    };
    validate(&rows, rpc_chains)
        .map(Arc::new)
        .map_err(|violations| LoadError::Refused {
            rev: rows.revision,
            errors: refusal_lines(&violations),
        })
}

/// The violations' lines; with none, the one line naming the fault in this
/// binary that `validate` reports by an empty list.
pub(super) fn refusal_lines(violations: &[Violation]) -> Vec<String> {
    if violations.is_empty() {
        return vec![
            "error: the rows passed validation and did not convert, a fault in \
             this binary"
                .to_owned(),
        ];
    }
    violations.iter().map(ToString::to_string).collect()
}

/// An open transaction: every write takes one, and the caller commits it.
pub type Tx<'c> = Transaction<'c, Postgres>;

/// Reads the seven manifest tables and the revision in one read-only
/// transaction at repeatable read, so a change committed meanwhile is seen
/// whole or not at all.
pub async fn read(conn: &mut PgConnection) -> Result<ManifestRows, DbError> {
    let mut tx = conn.begin().await.map_err(failed("the manifest"))?;
    sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        .execute(&mut *tx)
        .await
        .map_err(failed("the manifest"))?;
    let rows = read_in(&mut tx).await?;
    tx.commit().await.map_err(failed("the manifest"))?;
    Ok(rows)
}

/// The read's queries inside a transaction the caller opened, set and
/// ends, so a change reads the rows it changes in its own transaction. The
/// revision is the highest `manifest_change.id`, 0 with none. Each column
/// goes to the row field of its name, as stored.
pub async fn read_in(tx: &mut Tx<'_>) -> Result<ManifestRows, DbError> {
    Ok(ManifestRows {
        revision: revision(tx).await?,
        assets: assets(tx).await?,
        chains: chains(tx).await?,
        tokens: tokens(tx).await?,
        venues: venues(tx).await?,
        markets: markets(tx).await?,
        fees: fees(tx).await?,
        retention: retention(tx).await?,
    })
}

/// Inserts the row. A fee's `created_at` is the database's `now()`, when
/// it was set; the row's own is not written.
#[cfg_attr(not(test), expect(dead_code, reason = "the changing command calls it"))]
pub async fn insert(tx: &mut Tx<'_>, row: Row<'_>) -> Result<(), DbError> {
    let contracts = contracts_json(row)?;
    let query = match row {
        Row::Asset(r) => {
            sqlx::query("INSERT INTO manifest_asset (symbol) VALUES ($1)").bind(&r.symbol)
        }
        Row::Chain(r) => sqlx::query(
            "INSERT INTO manifest_chain (name, kind, chain_id, confirmations, undo_depth, \
             poll_secs, data_fee, gas_asset) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
        )
        .bind(&r.name)
        .bind(&r.kind)
        .bind(r.chain_id)
        .bind(r.confirmations)
        .bind(r.undo_depth)
        .bind(r.poll_secs)
        .bind(&r.data_fee)
        .bind(&r.gas_asset),
        Row::Token(r) => sqlx::query(
            "INSERT INTO manifest_token (asset, chain, address, decimals) VALUES ($1, $2, $3, $4)",
        )
        .bind(&r.asset)
        .bind(&r.chain)
        .bind(&r.address)
        .bind(r.decimals),
        Row::Venue(r) => sqlx::query(
            "INSERT INTO manifest_venue (name, exchange, chain, contracts, depth, \
             reconcile_secs, active) VALUES ($1, $2, $3, $4::jsonb, $5, $6, $7)",
        )
        .bind(&r.name)
        .bind(&r.exchange)
        .bind(&r.chain)
        .bind(contracts)
        .bind(r.depth)
        .bind(r.reconcile_secs)
        .bind(r.active),
        Row::Market(r) => sqlx::query(
            "INSERT INTO manifest_market (id, venue, base, quote, address, base_decimals, \
             quote_decimals, key_fee, key_tick_spacing, active) \
             VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)",
        )
        .bind(&r.id)
        .bind(&r.venue)
        .bind(&r.base)
        .bind(&r.quote)
        .bind(&r.address)
        .bind(r.base_decimals)
        .bind(r.quote_decimals)
        .bind(r.key_fee)
        .bind(r.key_tick_spacing)
        .bind(r.active),
        Row::Fee(r) => {
            sqlx::query("INSERT INTO manifest_fee (venue, market, taker_ppb) VALUES ($1, $2, $3)")
                .bind(&r.venue)
                .bind(&r.market)
                .bind(r.taker_ppb)
        }
        Row::Retention(r) => sqlx::query(
            "INSERT INTO manifest_retention (venue, after_days, keep, cuts_every_secs) \
             VALUES ($1, $2, $3, $4)",
        )
        .bind(&r.venue)
        .bind(r.after_days)
        .bind(&r.keep)
        .bind(r.cuts_every_secs),
    };
    query.execute(&mut **tx).await.map_err(wrote(row))?;
    Ok(())
}

/// Sets every column of the row with the same key to the row's values but
/// the key and `created_at`. A fee whose `taker_ppb` changes gets `now()`
/// as its `created_at`, when it was set. No row with the key is an error.
#[cfg_attr(not(test), expect(dead_code, reason = "the changing command calls it"))]
pub async fn update(tx: &mut Tx<'_>, row: Row<'_>) -> Result<(), DbError> {
    let contracts = contracts_json(row)?;
    let query = match row {
        // The key is the whole row: this only finds it.
        Row::Asset(r) => {
            sqlx::query("UPDATE manifest_asset SET symbol = $1 WHERE symbol = $1").bind(&r.symbol)
        }
        Row::Chain(r) => sqlx::query(
            "UPDATE manifest_chain SET kind = $2, chain_id = $3, confirmations = $4, \
             undo_depth = $5, poll_secs = $6, data_fee = $7, gas_asset = $8 WHERE name = $1",
        )
        .bind(&r.name)
        .bind(&r.kind)
        .bind(r.chain_id)
        .bind(r.confirmations)
        .bind(r.undo_depth)
        .bind(r.poll_secs)
        .bind(&r.data_fee)
        .bind(&r.gas_asset),
        Row::Token(r) => sqlx::query(
            "UPDATE manifest_token SET address = $3, decimals = $4 \
             WHERE asset = $1 AND chain = $2",
        )
        .bind(&r.asset)
        .bind(&r.chain)
        .bind(&r.address)
        .bind(r.decimals),
        Row::Venue(r) => sqlx::query(
            "UPDATE manifest_venue SET exchange = $2, chain = $3, contracts = $4::jsonb, \
             depth = $5, reconcile_secs = $6, active = $7 WHERE name = $1",
        )
        .bind(&r.name)
        .bind(&r.exchange)
        .bind(&r.chain)
        .bind(contracts)
        .bind(r.depth)
        .bind(r.reconcile_secs)
        .bind(r.active),
        Row::Market(r) => sqlx::query(
            "UPDATE manifest_market SET venue = $2, base = $3, quote = $4, address = $5, \
             base_decimals = $6, quote_decimals = $7, key_fee = $8, key_tick_spacing = $9, \
             active = $10 WHERE id = $1",
        )
        .bind(&r.id)
        .bind(&r.venue)
        .bind(&r.base)
        .bind(&r.quote)
        .bind(&r.address)
        .bind(r.base_decimals)
        .bind(r.quote_decimals)
        .bind(r.key_fee)
        .bind(r.key_tick_spacing)
        .bind(r.active),
        Row::Fee(r) => sqlx::query(
            // A fee set to what it was keeps when it was set.
            "UPDATE manifest_fee SET taker_ppb = $3, created_at = CASE \
             WHEN taker_ppb = $3 THEN created_at ELSE now() END \
             WHERE venue = $1 AND market IS NOT DISTINCT FROM $2",
        )
        .bind(&r.venue)
        .bind(&r.market)
        .bind(r.taker_ppb),
        Row::Retention(r) => sqlx::query(
            "UPDATE manifest_retention SET keep = $3, cuts_every_secs = $4 \
             WHERE venue IS NOT DISTINCT FROM $1 AND after_days = $2",
        )
        .bind(&r.venue)
        .bind(r.after_days)
        .bind(&r.keep)
        .bind(r.cuts_every_secs),
    };
    let done = query.execute(&mut **tx).await.map_err(wrote(row))?;
    one_row(done.rows_affected(), row)
}

/// Deletes the fee row with the fee's key: its venue and market.
#[cfg_attr(not(test), expect(dead_code, reason = "the changing command calls it"))]
pub async fn delete_fee(tx: &mut Tx<'_>, fee: &FeeRow) -> Result<(), DbError> {
    let done =
        sqlx::query("DELETE FROM manifest_fee WHERE venue = $1 AND market IS NOT DISTINCT FROM $2")
            .bind(&fee.venue)
            .bind(&fee.market)
            .execute(&mut **tx)
            .await
            .map_err(wrote(Row::Fee(fee)))?;
    one_row(done.rows_affected(), Row::Fee(fee))
}

/// Deletes the retention row with the rule's key: its venue and age.
#[cfg_attr(not(test), expect(dead_code, reason = "the changing command calls it"))]
pub async fn delete_retention(tx: &mut Tx<'_>, rule: &RetentionRow) -> Result<(), DbError> {
    let done = sqlx::query(
        "DELETE FROM manifest_retention \
         WHERE venue IS NOT DISTINCT FROM $1 AND after_days = $2",
    )
    .bind(&rule.venue)
    .bind(rule.after_days)
    .execute(&mut **tx)
    .await
    .map_err(wrote(Row::Retention(rule)))?;
    one_row(done.rows_affected(), Row::Retention(rule))
}

/// One run's `batch`: a UUID the database makes, as text.
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "the changing command makes one")
)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Batch(String);

/// A new batch for a run's change records.
#[cfg_attr(not(test), expect(dead_code, reason = "the changing command calls it"))]
pub async fn batch(tx: &mut Tx<'_>) -> Result<Batch, DbError> {
    sqlx::query_scalar("SELECT gen_random_uuid()::text")
        .fetch_one(&mut **tx)
        .await
        .map(Batch)
        .map_err(failed("a batch"))
}

/// One change to record: the row before and after it, an add with no
/// `before` and a clear with no `after`. The table and the key are the
/// row's, so a change record names a row as a violation line does.
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "the changing command makes one")
)]
#[derive(Clone, Copy, Debug)]
pub struct ChangeRecord<'a> {
    /// The subcommand as typed: `add-market`, `set-active`, `import`.
    pub command: &'a str,
    pub before: Option<Row<'a>>,
    pub after: Option<Row<'a>>,
    /// The binary's build string, as the `started` line prints it.
    pub build: &'a str,
    pub note: Option<&'a str>,
}

/// Writes the change's `manifest_change` row in `batch` and gives its id.
/// A change whose `before` and `after` are the same row writes nothing and
/// gives `None`, so a run that changes nothing leaves the revision as it
/// was. A `before` and `after` of two different rows is refused.
#[cfg_attr(not(test), expect(dead_code, reason = "the changing command calls it"))]
pub async fn record(
    tx: &mut Tx<'_>,
    batch: &Batch,
    change: &ChangeRecord<'_>,
) -> Result<Option<i64>, DbError> {
    let Some(row) = change.after.or(change.before) else {
        return Ok(None);
    };
    if let (Some(before), Some(after)) = (change.before, change.after) {
        if (before.table(), before.key()) != (after.table(), after.key()) {
            return Err(DbError::Write {
                table: "change",
                key: after.key(),
                source: sqlx::Error::InvalidArgument(format!(
                    "before is {} {}, after is {} {}",
                    before.table(),
                    before.key(),
                    after.table(),
                    after.key()
                )),
            });
        }
    }
    let before = change.before.map(|r| entry(r).object());
    let after = change.after.map(|r| entry(r).object());
    if before == after {
        return Ok(None);
    }
    let id = sqlx::query_scalar(
        "INSERT INTO manifest_change (batch, command, tbl, row_key, before, after, build, note) \
         VALUES ($1::uuid, $2, $3, $4, $5::jsonb, $6::jsonb, $7, $8) RETURNING id",
    )
    .bind(&batch.0)
    .bind(change.command)
    .bind(row.table().as_str())
    .bind(row.key())
    .bind(before.map(|v| v.to_string()))
    .bind(after.map(|v| v.to_string()))
    .bind(change.build)
    .bind(change.note)
    .fetch_one(&mut **tx)
    .await
    .map_err(|source| DbError::Write {
        table: "change",
        key: row.key(),
        source,
    })?;
    Ok(Some(id))
}

/// The revision as the transaction sees it, its own writes included: the
/// highest change id, 0 with none.
#[cfg_attr(not(test), expect(dead_code, reason = "the changing command calls it"))]
pub async fn revision_in(tx: &mut Tx<'_>) -> Result<u64, DbError> {
    revision(tx).await
}

/// A venue's `contracts` as JSON text, for the `jsonb` column; `None` for
/// any other row.
fn contracts_json(row: Row<'_>) -> Result<Option<String>, DbError> {
    let Row::Venue(venue) = row else {
        return Ok(None);
    };
    serde_json::to_string(&venue.contracts)
        .map(Some)
        .map_err(|error| wrote(row)(sqlx::Error::Encode(Box::new(error))))
}

fn wrote(row: Row<'_>) -> impl FnOnce(sqlx::Error) -> DbError {
    let (table, key) = (row.table().as_str(), row.key());
    move |source| DbError::Write { table, key, source }
}

/// A write by key touched one row, or none, which is the error.
fn one_row(affected: u64, row: Row<'_>) -> Result<(), DbError> {
    if affected == 1 {
        Ok(())
    } else {
        Err(wrote(row)(sqlx::Error::RowNotFound))
    }
}

/// One `manifest_change` row as `manifest log` prints it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ChangeEntry {
    pub id: i64,
    /// `at`, in UTC to the second: `2026-12-17T09:30:00Z`.
    pub at: String,
    pub command: String,
    pub table: String,
    pub key: String,
    /// `added` with no `before`, `cleared` with no `after`, else `changed`.
    pub kind: &'static str,
    pub note: Option<String>,
}

type Change = (
    i64,
    String,
    String,
    String,
    String,
    bool,
    bool,
    Option<String>,
);

/// The newest `limit` change records, newest first.
pub async fn changes(conn: &mut PgConnection, limit: u16) -> Result<Vec<ChangeEntry>, DbError> {
    let rows: Vec<Change> = sqlx::query_as(
        "SELECT id, to_char(at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"'), \
         command, tbl, row_key, before IS NULL, after IS NULL, note \
         FROM manifest_change ORDER BY id DESC LIMIT $1",
    )
    .bind(i64::from(limit))
    .fetch_all(conn)
    .await
    .map_err(failed("manifest_change"))?;
    Ok(rows
        .into_iter()
        .map(
            |(id, at, command, table, key, no_before, no_after, note)| ChangeEntry {
                id,
                at,
                command,
                table,
                key,
                kind: match (no_before, no_after) {
                    (true, _) => "added",
                    (_, true) => "cleared",
                    _ => "changed",
                },
                note,
            },
        )
        .collect())
}

fn failed(what: &'static str) -> impl FnOnce(sqlx::Error) -> DbError {
    move |source| DbError::Read { what, source }
}

fn unreadable(table: &'static str, key: &str, what: String) -> DbError {
    DbError::Unreadable {
        table,
        key: key.to_owned(),
        what,
    }
}

async fn revision(conn: &mut PgConnection) -> Result<u64, DbError> {
    let id: i64 = sqlx::query_scalar("SELECT coalesce(max(id), 0) FROM manifest_change")
        .fetch_one(conn)
        .await
        .map_err(failed("manifest_change"))?;
    u64::try_from(id).map_err(|_| unreadable("manifest_change", "id", format!("{id} is negative")))
}

async fn assets(conn: &mut PgConnection) -> Result<Vec<AssetRow>, DbError> {
    let rows: Vec<(String,)> = sqlx::query_as("SELECT symbol FROM manifest_asset ORDER BY symbol")
        .fetch_all(conn)
        .await
        .map_err(failed("manifest_asset"))?;
    Ok(rows
        .into_iter()
        .map(|(symbol,)| AssetRow { symbol })
        .collect())
}

type Chain = (
    String,
    String,
    Option<i64>,
    i32,
    i32,
    Option<i32>,
    String,
    String,
);

async fn chains(conn: &mut PgConnection) -> Result<Vec<ChainRow>, DbError> {
    let rows: Vec<Chain> = sqlx::query_as(
        "SELECT name, kind, chain_id, confirmations, undo_depth, poll_secs, data_fee, \
         gas_asset FROM manifest_chain ORDER BY name",
    )
    .fetch_all(conn)
    .await
    .map_err(failed("manifest_chain"))?;
    Ok(rows
        .into_iter()
        .map(
            |(name, kind, chain_id, confirmations, undo_depth, poll_secs, data_fee, gas_asset)| {
                ChainRow {
                    name,
                    kind,
                    chain_id,
                    confirmations,
                    undo_depth,
                    poll_secs,
                    data_fee,
                    gas_asset,
                }
            },
        )
        .collect())
}

async fn tokens(conn: &mut PgConnection) -> Result<Vec<TokenRow>, DbError> {
    let rows: Vec<(String, String, String, i16)> = sqlx::query_as(
        "SELECT asset, chain, address, decimals FROM manifest_token ORDER BY asset, chain",
    )
    .fetch_all(conn)
    .await
    .map_err(failed("manifest_token"))?;
    Ok(rows
        .into_iter()
        .map(|(asset, chain, address, decimals)| TokenRow {
            asset,
            chain,
            address,
            decimals,
        })
        .collect())
}

type Venue = (
    String,
    String,
    Option<String>,
    String,
    Option<i32>,
    Option<i32>,
    bool,
);

async fn venues(conn: &mut PgConnection) -> Result<Vec<VenueRow>, DbError> {
    let rows: Vec<Venue> = sqlx::query_as(
        // Each value that is not text comes back as text naming its JSON
        // type, a space and its JSON: no JSON number or nesting the parse
        // below could refuse, and the space no address spelling has.
        "SELECT name, exchange, chain, \
         (SELECT coalesce(jsonb_object_agg(key, CASE jsonb_typeof(value) \
         WHEN 'string' THEN value \
         ELSE to_jsonb(jsonb_typeof(value) || ' ' || value::text) END), '{}'::jsonb) \
         FROM jsonb_each(contracts))::text, \
         depth, reconcile_secs, active FROM manifest_venue ORDER BY name",
    )
    .fetch_all(conn)
    .await
    .map_err(failed("manifest_venue"))?;
    rows.into_iter()
        .map(
            |(name, exchange, chain, contracts, depth, reconcile_secs, active)| {
                Ok(VenueRow {
                    contracts: contracts_of(&name, &contracts)?,
                    name,
                    exchange,
                    chain,
                    depth,
                    reconcile_secs,
                    active,
                })
            },
        )
        .collect()
}

/// A venue's `contracts`, name to address text. The read has already
/// turned each value that is not text into its type, a space and its JSON
/// (`number 7`); a value reaching here that is not text gets the same form.
/// The space is what keeps such a value from ever passing as an address:
/// bare digits can be a valid Solana address. So validation reports it
/// under `V2` rather than the read failing.
fn contracts_of(venue: &str, json: &str) -> Result<BTreeMap<String, String>, DbError> {
    let object: BTreeMap<String, serde_json::Value> = serde_json::from_str(json)
        .map_err(|error| unreadable("manifest_venue", venue, format!("contracts: {error}")))?;
    Ok(object
        .into_iter()
        .map(|(name, value)| match value {
            serde_json::Value::String(address) => (name, address),
            other => (name, format!("{} {other}", json_type(&other))),
        })
        .collect())
}

/// The JSON type's name, as PostgreSQL's `jsonb_typeof` gives it.
fn json_type(value: &serde_json::Value) -> &'static str {
    match value {
        serde_json::Value::Null => "null",
        serde_json::Value::Bool(_) => "boolean",
        serde_json::Value::Number(_) => "number",
        serde_json::Value::String(_) => "string",
        serde_json::Value::Array(_) => "array",
        serde_json::Value::Object(_) => "object",
    }
}

type Market = (
    String,
    String,
    String,
    String,
    Option<String>,
    Option<i16>,
    Option<i16>,
    Option<i32>,
    Option<i32>,
    bool,
);

async fn markets(conn: &mut PgConnection) -> Result<Vec<MarketRow>, DbError> {
    let rows: Vec<Market> = sqlx::query_as(
        "SELECT id, venue, base, quote, address, base_decimals, quote_decimals, key_fee, \
         key_tick_spacing, active FROM manifest_market ORDER BY id",
    )
    .fetch_all(conn)
    .await
    .map_err(failed("manifest_market"))?;
    Ok(rows
        .into_iter()
        .map(
            |(
                id,
                venue,
                base,
                quote,
                address,
                base_decimals,
                quote_decimals,
                key_fee,
                key_tick_spacing,
                active,
            )| MarketRow {
                id,
                venue,
                base,
                quote,
                address,
                base_decimals,
                quote_decimals,
                key_fee,
                key_tick_spacing,
                active,
            },
        )
        .collect())
}

async fn fees(conn: &mut PgConnection) -> Result<Vec<FeeRow>, DbError> {
    // `extract` gives the exact microseconds as a numeric.
    let rows: Vec<(String, Option<String>, i32, i64)> = sqlx::query_as(
        "SELECT venue, market, taker_ppb, \
         (extract(epoch FROM created_at) * 1000000)::bigint \
         FROM manifest_fee ORDER BY venue, market NULLS FIRST",
    )
    .fetch_all(conn)
    .await
    .map_err(failed("manifest_fee"))?;
    rows.into_iter()
        .map(|(venue, market, taker_ppb, micros)| {
            let row = FeeRow {
                venue,
                market,
                taker_ppb,
                created_at: UnixMicros(0),
            };
            let created_at = u64::try_from(micros).map_err(|_| {
                unreadable(
                    "manifest_fee",
                    &row.key(),
                    "created_at is before 1970".to_owned(),
                )
            })?;
            Ok(FeeRow {
                created_at: UnixMicros(created_at),
                ..row
            })
        })
        .collect()
}

async fn retention(conn: &mut PgConnection) -> Result<Vec<RetentionRow>, DbError> {
    let rows: Vec<(Option<String>, i32, String, Option<i32>)> = sqlx::query_as(
        "SELECT venue, after_days, keep, cuts_every_secs FROM manifest_retention \
         ORDER BY venue NULLS FIRST, after_days",
    )
    .fetch_all(conn)
    .await
    .map_err(failed("manifest_retention"))?;
    Ok(rows
        .into_iter()
        .map(|(venue, after_days, keep, cuts_every_secs)| RetentionRow {
            venue,
            after_days,
            keep,
            cuts_every_secs,
        })
        .collect())
}

#[cfg(test)]
#[allow(clippy::unwrap_used, clippy::panic, reason = "a test panics to fail")]
mod tests {
    use super::*;
    use crate::manifest::{Rule, Table, Violation};

    #[test]
    fn a_contract_that_is_not_text_reaches_validation_as_a_v2() {
        let read = contracts_of("aerodrome-base", r#"{"router": "0xab"}"#).unwrap();
        assert_eq!(read.get("router").map(String::as_str), Some("0xab"));
        let mut rows = crate::manifest::cases::fixture();
        let venue = rows
            .venues
            .iter_mut()
            .find(|v| v.name == "aerodrome-base")
            .unwrap();
        venue.contracts = contracts_of("aerodrome-base", r#"{"router": 7}"#).unwrap();
        assert_eq!(
            venue.contracts.get("router").map(String::as_str),
            Some("number 7")
        );
        // Bare, these 32 digits are a valid Solana address; marked, never.
        let orca = rows
            .venues
            .iter_mut()
            .find(|v| v.name == "orca-solana")
            .unwrap();
        orca.contracts.insert(
            "program".to_owned(),
            "number 11111111111111111111111111111111".to_owned(),
        );
        let violations = validate(&rows, &BTreeSet::new()).unwrap_err();
        let lines = refusal_lines(&violations);
        assert!(
            lines
                .iter()
                .any(|line| line.starts_with("error: V2: venue aerodrome-base: contract router: ")),
            "{lines:?}"
        );
        assert!(
            lines
                .iter()
                .any(|line| line.starts_with("error: V2: venue orca-solana: contract program: ")),
            "{lines:?}"
        );
    }

    #[test]
    fn a_refusal_prints_each_violation_or_names_the_fault() {
        let violation = Violation {
            rule: Rule::V16,
            table: Table::Chain,
            key: "base".to_owned(),
            what: "no RPC list".to_owned(),
        };
        assert_eq!(
            refusal_lines(&[violation]),
            ["error: V16: chain base: no RPC list"]
        );
        assert_eq!(refusal_lines(&[]).len(), 1);
    }

    /// Nothing listens on port 1: the connect is refused, and the load
    /// fails with the database's own text.
    #[tokio::test]
    async fn a_database_that_is_down_is_a_failed_load() {
        use crate::settings::{self, DB_HOST, DB_NAME, DB_PASSWORD, DB_PORT, DB_USER};
        let vars = [
            (DB_HOST, "127.0.0.1"),
            (DB_PORT, "1"),
            (DB_NAME, "postgres"),
            (DB_USER, "postgres"),
            (DB_PASSWORD, "local-only"),
        ];
        let db = settings::db_from_env(vars.map(|(k, v)| (k.into(), v.into()))).unwrap();
        let opener = Opener::load(db).await;
        let error = load(&opener, &BTreeSet::new()).await.unwrap_err();
        let LoadError::Database(text) = error else {
            panic!("{error:?}");
        };
        assert!(
            text.starts_with("cannot connect to postgres@127.0.0.1:1"),
            "{text}"
        );
    }
}
