//! The manifest's writes and change record against a real PostgreSQL:
//! every table inserted, updated and, for the fee and retention rows,
//! deleted through the store, each read back with its change record
//! (`docs/node/records.md`, "The database").

use serde_json::Value;
use sqlx::{Connection, PgConnection};

use super::container::start;
use crate::db::{self, DbError};
use crate::manifest::cases::{chain_mut, fee_mut, fixture, market_mut, rule_mut, token_mut};
use crate::manifest::{self, entry, ChangeRecord, ManifestRows, Row, Table};
use crate::model::UnixMicros;

const BUILD: &str = "test-build";

/// `rows` in one order with no fee's `created_at`, which the database sets.
fn comparable(mut rows: ManifestRows) -> ManifestRows {
    fn by_debug<T: std::fmt::Debug>(list: &mut [T]) {
        list.sort_by_key(|row| format!("{row:?}"));
    }
    for fee in &mut rows.fees {
        fee.created_at = UnixMicros(0);
    }
    rows.revision = 0;
    by_debug(&mut rows.assets);
    by_debug(&mut rows.chains);
    by_debug(&mut rows.tokens);
    by_debug(&mut rows.venues);
    by_debug(&mut rows.markets);
    by_debug(&mut rows.fees);
    by_debug(&mut rows.retention);
    rows
}

/// One `manifest_change` row as written, oldest first.
#[derive(Debug, PartialEq)]
struct Record {
    command: String,
    tbl: String,
    row_key: String,
    before: Option<Value>,
    after: Option<Value>,
    build: String,
    note: Option<String>,
}

type RecordColumns = (
    String,
    String,
    String,
    Option<String>,
    Option<String>,
    String,
    Option<String>,
);

async fn records(conn: &mut PgConnection) -> Vec<Record> {
    let rows: Vec<RecordColumns> = sqlx::query_as(
        "SELECT command, tbl, row_key, before::text, after::text, build, note \
         FROM manifest_change ORDER BY id",
    )
    .fetch_all(&mut *conn)
    .await
    .expect("the change records");
    let json = |text: Option<String>| text.map(|t| serde_json::from_str(&t).expect("JSON"));
    rows.into_iter()
        .map(
            |(command, tbl, row_key, before, after, build, note)| Record {
                command,
                tbl,
                row_key,
                before: json(before),
                after: json(after),
                build,
                note,
            },
        )
        .collect()
}

async fn batches(conn: &mut PgConnection) -> i64 {
    sqlx::query_scalar("SELECT count(DISTINCT batch) FROM manifest_change")
        .fetch_one(conn)
        .await
        .expect("the batches")
}

fn expected(command: &str, before: Option<Row<'_>>, after: Option<Row<'_>>) -> Record {
    let row = after.or(before).expect("a row");
    Record {
        command: command.to_owned(),
        tbl: row.table().as_str().to_owned(),
        row_key: row.key(),
        before: before.map(|r| entry(r).object()),
        after: after.map(|r| entry(r).object()),
        build: BUILD.to_owned(),
        note: None,
    }
}

#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn every_write_goes_in_with_its_change_record() {
    let (_container, opener) = start().await;
    db::migrate(&opener).await.expect("migrate");
    let mut conn = db::connect(&opener).await.expect("connect");

    // One run adds every fixture row, in validation's table order, which
    // is the order the foreign keys need.
    let rows = fixture();
    let mut want = Vec::new();
    let mut tx = conn.begin().await.expect("begin");
    let run = manifest::batch(&mut tx).await.expect("a batch");
    for table in Table::ALL {
        for row in rows.of(table) {
            manifest::insert(&mut tx, row).await.expect("insert");
            let change = ChangeRecord {
                command: "import",
                before: None,
                after: Some(row),
                build: BUILD,
                note: None,
            };
            let id = manifest::record(&mut tx, &run, &change)
                .await
                .expect("record");
            assert!(id.is_some());
            want.push(expected("import", None, Some(row)));
        }
    }
    let added = u64::try_from(want.len()).expect("a count");
    assert_eq!(
        manifest::revision_in(&mut tx).await.expect("revision"),
        added
    );
    let read = manifest::read_in(&mut tx).await.expect("read in");
    assert_eq!(read.revision, added);
    let set_at = |rows: &ManifestRows, key: &str| {
        rows.fees
            .iter()
            .find(|f| f.key() == key)
            .expect("the fee")
            .created_at
    };
    // A fee's `created_at` is the database's, not the row's.
    assert!(set_at(&read, "kraken").0 > 0);
    let inserted = read.clone();
    assert_eq!(comparable(read), comparable(rows.clone()));
    tx.commit().await.expect("commit");

    // A second run changes one row of each table with columns to change.
    let mut changed = rows.clone();
    chain_mut(&mut changed, "base").confirmations = 5;
    token_mut(&mut changed, "EURC@base").decimals = 7;
    changed
        .venues
        .iter_mut()
        .find(|v| v.name == "kraken")
        .expect("kraken")
        .active = false;
    market_mut(&mut changed, "kraken:ETH-USD").base_decimals = Some(9);
    fee_mut(&mut changed, "kraken:ETH-USD").taker_ppb = 900_000;
    rule_mut(&mut changed, "*/30").cuts_every_secs = Some(120);
    let mut tx = conn.begin().await.expect("begin");
    let run = manifest::batch(&mut tx).await.expect("a batch");
    for table in Table::ALL {
        let command = format!("set-{table}");
        for (before, after) in rows.of(table).into_iter().zip(changed.of(table)) {
            manifest::update(&mut tx, after).await.expect("update");
            let change = ChangeRecord {
                command: &command,
                before: Some(before),
                after: Some(after),
                build: BUILD,
                note: Some("by hand"),
            };
            let id = manifest::record(&mut tx, &run, &change)
                .await
                .expect("record");
            // A row left as it was writes no record.
            assert_eq!(id.is_some(), before != after, "{}", after.key());
            if before != after {
                let mut record = expected(&command, Some(before), Some(after));
                record.note = Some("by hand".to_owned());
                want.push(record);
            }
        }
    }
    // A fee set to what it was keeps when it was set; a changed one is set
    // now, in this later transaction.
    let updated = manifest::read_in(&mut tx).await.expect("read in");
    assert_eq!(set_at(&updated, "kraken"), set_at(&inserted, "kraken"));
    assert!(set_at(&updated, "kraken:ETH-USD") > set_at(&inserted, "kraken:ETH-USD"));
    // A before and an after of two rows is refused.
    let (base, solana) = (
        Row::Chain(&changed.chains[0]),
        Row::Chain(&changed.chains[1]),
    );
    let mixed = ChangeRecord {
        command: "set-chain",
        before: Some(base),
        after: Some(solana),
        build: BUILD,
        note: None,
    };
    let error = manifest::record(&mut tx, &run, &mixed)
        .await
        .expect_err("two rows");
    assert!(
        matches!(
            &error,
            DbError::Write {
                table: "change",
                source: sqlx::Error::InvalidArgument(_),
                ..
            }
        ),
        "{error:?}"
    );
    // A write by a key no row has finds nothing, and says so.
    let mut missing = changed
        .chains
        .iter()
        .find(|c| c.name == "base")
        .cloned()
        .expect("base");
    missing.name = "nowhere".to_owned();
    let error = manifest::update(&mut tx, Row::Chain(&missing))
        .await
        .expect_err("no such chain");
    assert!(
        matches!(&error, DbError::Write { table: "chain", key, source: sqlx::Error::RowNotFound } if key == "nowhere"),
        "{error:?}"
    );
    // The same run clears a fee and a retention rule, each keyed by a null.
    let fee = changed.fees.iter().find(|f| f.key() == "kraken").cloned();
    let rule = changed.retention.iter().find(|r| r.key() == "*/0").cloned();
    let (fee, rule) = (fee.expect("the fee"), rule.expect("the rule"));
    manifest::delete_fee(&mut tx, &fee)
        .await
        .expect("delete fee");
    manifest::delete_retention(&mut tx, &rule)
        .await
        .expect("delete rule");
    for (command, row) in [
        ("set-fee", Row::Fee(&fee)),
        ("set-retention", Row::Retention(&rule)),
    ] {
        let change = ChangeRecord {
            command,
            before: Some(row),
            after: None,
            build: BUILD,
            note: None,
        };
        manifest::record(&mut tx, &run, &change)
            .await
            .expect("record");
        want.push(expected(command, Some(row), None));
    }
    // Nothing to record writes nothing.
    let nothing = ChangeRecord {
        command: "set-fee",
        before: None,
        after: None,
        build: BUILD,
        note: None,
    };
    assert_eq!(
        manifest::record(&mut tx, &run, &nothing)
            .await
            .expect("record"),
        None
    );
    tx.commit().await.expect("commit");

    // Read back: the rows as changed, less the two cleared, and every record.
    changed.fees.retain(|f| f.key() != "kraken");
    changed.retention.retain(|r| r.key() != "*/0");
    let read = manifest::read(&mut conn).await.expect("read");
    assert_eq!(read.revision, u64::try_from(want.len()).expect("a count"));
    assert_eq!(comparable(read), comparable(changed));
    assert_eq!(records(&mut conn).await, want);
    // One batch per run: the import's and the set's.
    assert_eq!(batches(&mut conn).await, 2);

    // A cleared row is gone: clearing it again finds nothing.
    let mut tx = conn.begin().await.expect("begin");
    let error = manifest::delete_fee(&mut tx, &fee).await.expect_err("gone");
    assert!(
        matches!(&error, DbError::Write { table: "fee", .. }),
        "{error:?}"
    );
    let error = manifest::delete_retention(&mut tx, &rule)
        .await
        .expect_err("gone");
    assert!(
        matches!(&error, DbError::Write { table: "retention", key, .. } if key == "*/0"),
        "{error:?}"
    );
    tx.rollback().await.expect("rollback");
    conn.close().await.expect("close");
}
