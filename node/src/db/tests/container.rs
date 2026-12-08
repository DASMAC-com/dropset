//! The database test: migration 1, the runner's refusals and the revert,
//! against a real PostgreSQL 18 in a Docker container. `#[ignore]`d, so the
//! default suite skips it; `make test-postgres` runs it (docs/ci.md, "Tests
//! (Postgres)").

use std::time::{Duration, Instant};

use sqlx::migrate::Migrate;
use sqlx::{Connection, PgConnection};
use testcontainers::core::{IntoContainerPort, WaitFor};
use testcontainers::runners::AsyncRunner;
use testcontainers::{ContainerAsync, GenericImage, ImageExt};

use super::{password_db, PASSWORD};
use crate::db::{self, DbError, Reverted};
use crate::settings::{Db, DB_HOST, DB_NAME, DB_PASSWORD, DB_PORT, DB_USER};

/// Pinned by tag; bump it by hand.
const IMAGE: (&str, &str) = ("postgres", "18.1");

const TABLES: [&str; 8] = [
    "manifest_asset",
    "manifest_chain",
    "manifest_change",
    "manifest_fee",
    "manifest_market",
    "manifest_retention",
    "manifest_token",
    "manifest_venue",
];

async fn start() -> (ContainerAsync<GenericImage>, Db) {
    let container = GenericImage::new(IMAGE.0, IMAGE.1)
        .with_wait_for(WaitFor::message_on_stdout(
            "PostgreSQL init process complete; ready for start up.",
        ))
        .with_exposed_port(5432.tcp())
        .with_env_var("POSTGRES_PASSWORD", PASSWORD)
        .start()
        .await
        .expect("start the PostgreSQL container");
    let port = container
        .get_host_port_ipv4(5432)
        .await
        .expect("the mapped port");
    let db = password_db("127.0.0.1", port);
    // The server restarts once after its first-run setup; wait it out.
    let deadline = Instant::now() + Duration::from_secs(30);
    loop {
        match db::connect(&db).await {
            Ok(conn) => {
                let _ = conn.close().await;
                break;
            }
            Err(error) if Instant::now() > deadline => panic!("never ready: {error}"),
            Err(_) => tokio::time::sleep(Duration::from_millis(250)).await,
        }
    }
    (container, db)
}

async fn tables(conn: &mut PgConnection) -> Vec<String> {
    sqlx::query_scalar(
        "SELECT table_name::text FROM information_schema.tables \
         WHERE table_schema = 'public' AND table_name LIKE 'manifest\\_%' \
         ORDER BY 1",
    )
    .fetch_all(conn)
    .await
    .expect("list tables")
}

/// The constraint or index an insert broke, which must be the one named.
async fn refused(conn: &mut PgConnection, sql: &str, constraint: &str) {
    let error = sqlx::query(sql)
        .execute(&mut *conn)
        .await
        .expect_err(&format!("refused: {sql}"));
    let broke = error.as_database_error().and_then(|e| e.constraint());
    assert_eq!(broke, Some(constraint), "{sql}: {error}");
}

async fn exec(conn: &mut PgConnection, sql: &str) {
    sqlx::query(sql)
        .execute(&mut *conn)
        .await
        .unwrap_or_else(|e| panic!("{sql}: {e}"));
}

#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn migration_1_and_the_runner_against_postgres_18() {
    let (_container, db) = start().await;
    let mut conn = db::connect(&db).await.expect("connect");
    assert_eq!(db::schema_version(&mut conn).await.expect("version"), None);

    // The server applies the ordinary statement limit.
    let limit: String = sqlx::query_scalar("SHOW statement_timeout")
        .fetch_one(&mut conn)
        .await
        .expect("show");
    assert_eq!(limit, "10s");

    // A login the server refuses names the user, never the password.
    let wrong = "MARKED-WRONG-PASSWORD-51c0";
    let mut wrong_db = vec![(DB_PASSWORD, wrong)];
    let port = db.port().to_string();
    wrong_db.extend([
        (DB_HOST, "127.0.0.1"),
        (DB_PORT, port.as_str()),
        (DB_NAME, "postgres"),
        (DB_USER, "postgres"),
    ]);
    let error = db::connect(&super::db(&wrong_db))
        .await
        .expect_err("wrong password");
    assert!(matches!(error, DbError::Connect { .. }), "{error}");
    for text in [error.to_string(), format!("{error:?}")] {
        assert!(!text.contains(wrong), "password in {text}");
        assert!(!text.contains(PASSWORD), "password in {text}");
    }

    // An empty database migrates to the eight tables; again, no change.
    db::migrate(&db).await.expect("migrate");
    assert_eq!(tables(&mut conn).await, TABLES);
    assert_eq!(
        db::schema_version(&mut conn).await.expect("version"),
        Some(1)
    );
    db::migrate(&db).await.expect("migrate again");
    assert_eq!(tables(&mut conn).await, TABLES);
    let rows: i64 = sqlx::query_scalar("SELECT count(*) FROM _sqlx_migrations")
        .fetch_one(&mut conn)
        .await
        .expect("count");
    assert_eq!(rows, 1);

    // One insert per added row check.
    exec(
        &mut conn,
        "INSERT INTO manifest_asset (symbol) VALUES ('ETH'), ('USDC')",
    )
    .await;
    refused(
        &mut conn,
        "INSERT INTO manifest_asset (symbol) VALUES ('Eth')",
        "manifest_asset_symbol_ignoring_case",
    )
    .await;
    exec(
        &mut conn,
        "INSERT INTO manifest_chain (name, kind, undo_depth, gas_asset) \
         VALUES ('base', 'evm', 0, 'ETH')",
    )
    .await;
    refused(
        &mut conn,
        "INSERT INTO manifest_token (asset, chain, address, decimals) VALUES \
         ('USDC', 'base', '0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913', 6)",
        "hex_address_is_lower_case",
    )
    .await;
    refused(
        &mut conn,
        "INSERT INTO manifest_venue (name, exchange, contracts) \
         VALUES ('kraken', 'kraken', '{\"router\": \"x\"}')",
        "contracts_need_a_chain",
    )
    .await;
    exec(
        &mut conn,
        "INSERT INTO manifest_venue (name, exchange) \
         VALUES ('kraken', 'kraken'), ('coinbase', 'coinbase')",
    )
    .await;
    exec(
        &mut conn,
        "INSERT INTO manifest_market (id, venue, base, quote) \
         VALUES ('kraken:ETH-USDC', 'kraken', 'ETH', 'USDC')",
    )
    .await;
    refused(
        &mut conn,
        "INSERT INTO manifest_fee (venue, market, taker_ppb) \
         VALUES ('coinbase', 'kraken:ETH-USDC', 1000)",
        "market_is_of_venue",
    )
    .await;
    refused(
        &mut conn,
        "INSERT INTO manifest_market (id, venue, base, quote, address) VALUES \
         ('kraken:0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913', 'kraken', \
         'ETH', 'USDC', '0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913')",
        "hex_address_is_lower_case",
    )
    .await;

    // Two nodes at once: while another session holds the migration lock,
    // migrate waits for it, then finds nothing to do.
    let mut holder = db::connect(&db).await.expect("connect");
    holder.lock().await.expect("take the migration lock");
    let started = Instant::now();
    let release = async {
        tokio::time::sleep(Duration::from_secs(2)).await;
        holder.unlock().await.expect("release the migration lock");
    };
    let (migrated, ()) = tokio::join!(db::migrate(&db), release);
    migrated.expect("migrate after waiting for the lock");
    assert!(started.elapsed() >= Duration::from_secs(2), "it waited");
    assert_eq!(tables(&mut conn).await, TABLES);

    // A changed applied file refuses.
    let checksum: Vec<u8> =
        sqlx::query_scalar("SELECT checksum FROM _sqlx_migrations WHERE version = 1")
            .fetch_one(&mut conn)
            .await
            .expect("checksum");
    exec(
        &mut conn,
        "UPDATE _sqlx_migrations SET checksum = '\\x00' WHERE version = 1",
    )
    .await;
    let error = db::migrate(&db).await.expect_err("changed");
    assert!(
        matches!(error, DbError::Changed { version: 1, .. }),
        "{error}"
    );
    let error = db::revert(&db, 0).await.expect_err("changed");
    assert!(
        matches!(error, DbError::Changed { version: 1, .. }),
        "{error}"
    );
    sqlx::query("UPDATE _sqlx_migrations SET checksum = $1 WHERE version = 1")
        .bind(&checksum)
        .execute(&mut conn)
        .await
        .expect("restore the checksum");

    // A later version this binary does not know refuses, naming the line.
    exec(
        &mut conn,
        "INSERT INTO _sqlx_migrations \
         (version, description, success, checksum, execution_time) \
         VALUES (7, 'future', TRUE, '\\x00', 0)",
    )
    .await;
    let error = db::migrate(&db).await.expect_err("ahead");
    assert!(
        error.to_string().ends_with(
            "is at 7, this binary knows up to 1; run `dropset-node db revert --to 1` \
             from the newer image"
        ),
        "{error}"
    );
    let error = db::revert(&db, 0).await.expect_err("ahead");
    assert!(
        matches!(
            error,
            DbError::Ahead {
                database: 7,
                binary: 1,
                ..
            }
        ),
        "{error}"
    );
    exec(&mut conn, "DELETE FROM _sqlx_migrations WHERE version = 7").await;

    // Revert to 0 leaves no table; migrating again restores them.
    assert_eq!(db::revert(&db, 1).await.expect("nothing above 1"), []);
    let done = db::revert(&db, 0).await.expect("revert");
    assert_eq!(
        done,
        [Reverted {
            version: 1,
            description: "manifest".to_owned(),
        }]
    );
    assert!(tables(&mut conn).await.is_empty());
    assert_eq!(db::schema_version(&mut conn).await.expect("version"), None);
    assert_eq!(db::revert(&db, 0).await.expect("nothing left"), []);
    db::migrate(&db).await.expect("migrate after the revert");
    assert_eq!(tables(&mut conn).await, TABLES);
    conn.close().await.expect("close");
}
