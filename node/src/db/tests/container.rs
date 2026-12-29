//! The database test: migration 1, the runner's refusals and the revert,
//! against a real PostgreSQL 18 in a Docker container. The runner's proofs
//! take migration 1 alone as the binary's set (`set_with`), so a later
//! migration changes none of their versions. `#[ignore]`d, so the
//! default suite skips it; `make test-postgres` runs it (docs/ci/local-versus-ci.md, "Tests
//! (Postgres)").

use std::borrow::Cow;
use std::time::{Duration, Instant};

use sqlx::migrate::{Migrate, Migration, MigrationType, Migrator};
use sqlx::{Connection, PgConnection};
use testcontainers::core::{IntoContainerPort, WaitFor};
use testcontainers::runners::AsyncRunner;
use testcontainers::{ContainerAsync, GenericImage, ImageExt};

use super::{password_db, PASSWORD};
use crate::db::migrate::{migrate_with, plan_with, revert_with, status_with, ROWS_NOT_RESTORED};
use crate::db::{self, DbError, Opener, PlanStep, RevertDone, Reverted, Status, Verdict, MIGRATOR};
use crate::settings::{DB_HOST, DB_NAME, DB_PASSWORD, DB_PORT, DB_USER};

/// Pinned by tag to the Aurora engine version (`infra/aws/node-database.yml`'s
/// `EngineVersion` default and the prod parameter file) and to the process
/// tests' `NODE_TEST_POSTGRES` in the Makefile; bump all four together, which
/// `postgres_version_sync.py` holds at lint.
const IMAGE: (&str, &str) = ("postgres", "18.6");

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

pub(crate) async fn start() -> (ContainerAsync<GenericImage>, Opener) {
    let container = GenericImage::new(IMAGE.0, IMAGE.1)
        .with_wait_for(WaitFor::message_on_stdout(
            "PostgreSQL init process complete; ready for start up.",
        ))
        .with_exposed_port(5432.tcp())
        .with_env_var("POSTGRES_PASSWORD", PASSWORD)
        .start()
        .await
        .expect("start the PostgreSQL container");
    let deadline = Instant::now() + Duration::from_secs(30);
    // Docker can publish the port a moment after the container starts.
    let port = loop {
        match container.get_host_port_ipv4(5432).await {
            Ok(port) => break port,
            Err(error) if Instant::now() > deadline => panic!("no mapped port: {error}"),
            Err(_) => tokio::time::sleep(Duration::from_millis(250)).await,
        }
    };
    let opener = Opener::load(password_db("127.0.0.1", port)).await;
    // The server restarts once after its first-run setup; wait it out.
    let deadline = Instant::now() + Duration::from_secs(30);
    loop {
        match db::connect(&opener).await {
            Ok(conn) => {
                let _ = conn.close().await;
                break;
            }
            Err(error) if Instant::now() > deadline => panic!("never ready: {error}"),
            Err(_) => tokio::time::sleep(Duration::from_millis(250)).await,
        }
    }
    (container, opener)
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
pub(super) async fn refused(conn: &mut PgConnection, sql: &str, constraint: &str) {
    let error = sqlx::query(sql)
        .execute(&mut *conn)
        .await
        .expect_err(&format!("refused: {sql}"));
    let broke = error.as_database_error().and_then(|e| e.constraint());
    assert_eq!(broke, Some(constraint), "{sql}: {error}");
}

pub(crate) async fn exec(conn: &mut PgConnection, sql: &str) {
    sqlx::query(sql)
        .execute(&mut *conn)
        .await
        .unwrap_or_else(|e| panic!("{sql}: {e}"));
}

#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn migration_1_and_the_runner_against_postgres_18() {
    let (_container, opener) = start().await;
    let first = set_with(&[]);
    let mut conn = db::connect(&opener).await.expect("connect");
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
    let port = opener.db().port().to_string();
    wrong_db.extend([
        (DB_HOST, "127.0.0.1"),
        (DB_PORT, port.as_str()),
        (DB_NAME, "postgres"),
        (DB_USER, "postgres"),
    ]);
    let error = db::connect(&Opener::load(super::db(&wrong_db)).await)
        .await
        .expect_err("wrong password");
    assert!(matches!(error, DbError::Connect { .. }), "{error}");
    for text in [error.to_string(), format!("{error:?}")] {
        assert!(!text.contains(wrong), "password in {text}");
        assert!(!text.contains(PASSWORD), "password in {text}");
    }

    // An empty database migrates to the eight tables; again, no change.
    migrate_with(&opener, &first).await.expect("migrate");
    assert_eq!(tables(&mut conn).await, TABLES);
    assert_eq!(
        db::schema_version(&mut conn).await.expect("version"),
        Some(1)
    );
    migrate_with(&opener, &first).await.expect("migrate again");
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
    let mut holder = db::connect(&opener).await.expect("connect");
    holder.lock().await.expect("take the migration lock");
    let started = Instant::now();
    let release = async {
        tokio::time::sleep(Duration::from_secs(2)).await;
        holder.unlock().await.expect("release the migration lock");
    };
    let (migrated, ()) = tokio::join!(migrate_with(&opener, &first), release);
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
    let error = migrate_with(&opener, &first).await.expect_err("changed");
    assert!(
        matches!(error, DbError::Changed { version: 1, .. }),
        "{error}"
    );
    let error = revert_with(&opener, &first, 0).await.expect_err("changed");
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
    let error = migrate_with(&opener, &first).await.expect_err("ahead");
    assert!(
        error.to_string().ends_with(
            "is at 7, this binary knows up to 1; run `dropset-node db revert --to 1` \
             from the newer image"
        ),
        "{error}"
    );
    let error = revert_with(&opener, &first, 0).await.expect_err("ahead");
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
    let none = revert_with(&opener, &first, 1)
        .await
        .expect("nothing above 1");
    assert_eq!(
        none,
        RevertDone {
            reverted: Vec::new(),
            rests_at: 1,
        }
    );
    let done = revert_with(&opener, &first, 0).await.expect("revert");
    assert_eq!(
        done,
        RevertDone {
            reverted: vec![Reverted {
                version: 1,
                description: "manifest".to_owned(),
            }],
            rests_at: 0,
        }
    );
    assert!(tables(&mut conn).await.is_empty());
    assert_eq!(db::schema_version(&mut conn).await.expect("version"), None);
    let left = revert_with(&opener, &first, 0).await.expect("nothing left");
    assert!(left.reverted.is_empty(), "{left:?}");
    migrate_with(&opener, &first)
        .await
        .expect("migrate after the revert");
    assert_eq!(tables(&mut conn).await, TABLES);
    conn.close().await.expect("close");
}

/// Migration 1 alone plus `extra`, each `(version, description, up, down)`:
/// a binary's set standing in for an image. Built on migration 1 only, so a
/// later migration in the tree never collides with a test's versions.
pub(super) fn set_with(extra: &[(i64, &'static str, &'static str, &'static str)]) -> Migrator {
    let mut migrations: Vec<Migration> = MIGRATOR
        .iter()
        .filter(|m| m.version == 1)
        .cloned()
        .collect();
    for &(version, description, up, down) in extra {
        for (kind, sql) in [
            (MigrationType::ReversibleUp, up),
            (MigrationType::ReversibleDown, down),
        ] {
            migrations.push(Migration::new(
                version,
                Cow::Borrowed(description),
                kind,
                Cow::Borrowed(sql),
                false,
            ));
        }
    }
    Migrator {
        migrations: Cow::Owned(migrations),
        ignore_missing: false,
        locking: true,
        no_tx: false,
    }
}

/// The bookkeeping rows as they stand, or none when the table is absent.
async fn applied(conn: &mut PgConnection) -> Vec<(i64, bool, Vec<u8>)> {
    if !probe_exists(conn, "_sqlx_migrations").await {
        return Vec::new();
    }
    sqlx::query_as("SELECT version, success, checksum FROM _sqlx_migrations ORDER BY version")
        .fetch_all(conn)
        .await
        .expect("applied")
}

async fn probe_exists(conn: &mut PgConnection, table: &str) -> bool {
    sqlx::query_scalar("SELECT to_regclass($1) IS NOT NULL")
        .bind(table)
        .fetch_one(conn)
        .await
        .expect("to_regclass")
}

const FILLS_DOWN: &str = "-- revert: rows not restored\nDROP TABLE fill_probe;\n";

/// The refusal proof: two sets stand in for the binaries at N+1 and N, in
/// one database, through the whole sequence the rollback runs.
#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn an_older_set_refuses_until_the_plan_is_applied() {
    let (_container, opener) = start().await;
    let mut conn = db::connect(&opener).await.expect("connect");
    let first = set_with(&[]);
    let newer = set_with(&[(
        2,
        "fills",
        "CREATE TABLE fill_probe (id bigint PRIMARY KEY);\
         INSERT INTO fill_probe VALUES (1);",
        FILLS_DOWN,
    )]);
    assert!(FILLS_DOWN.starts_with(ROWS_NOT_RESTORED));

    // On an empty database the plan does not even create the bookkeeping.
    assert_eq!(plan_with(&opener, &newer, 0).await.expect("empty plan"), []);
    assert!(applied(&mut conn).await.is_empty());
    let empty = status_with(&opener, &newer).await.expect("status on empty");
    assert_eq!(
        empty,
        Status {
            database: 0,
            binary: 2,
        }
    );
    assert_eq!(empty.verdict(), Verdict::DatabaseBehind);

    // The newer set migrates to 2, and matches.
    migrate_with(&opener, &newer)
        .await
        .expect("migrate the newer set");
    let both = Status {
        database: 2,
        binary: 2,
    };
    assert_eq!(status_with(&opener, &newer).await.expect("status"), both);

    // The older set refuses, with the exact refusal message, and reads the
    // database as ahead of it.
    let error = migrate_with(&opener, &first).await.expect_err("ahead");
    assert_eq!(
        error.to_string(),
        format!(
            "the database postgres@127.0.0.1:{} is at 2, this binary knows up to 1; \
             run `dropset-node db revert --to 1` from the newer image",
            opener.db().port()
        )
    );
    let older = status_with(&opener, &first).await.expect("status");
    assert_eq!(older.verdict(), Verdict::DatabaseAhead);

    // The plan names version 2 with its marked down file and changes nothing.
    let before = applied(&mut conn).await;
    let plan = plan_with(&opener, &newer, 1).await.expect("plan");
    assert_eq!(
        plan,
        [PlanStep {
            version: 2,
            description: "fills".to_owned(),
            sql: FILLS_DOWN.to_owned(),
            rows_not_restored: true,
        }]
    );
    assert_eq!(applied(&mut conn).await, before, "the plan wrote nothing");
    assert!(probe_exists(&mut conn, "fill_probe").await);

    // The apply reverts to 1; the older set then matches and starts.
    let done = revert_with(&opener, &newer, 1).await.expect("apply");
    assert_eq!(
        done,
        RevertDone {
            reverted: vec![Reverted {
                version: 2,
                description: "fills".to_owned(),
            }],
            rests_at: 1,
        }
    );
    assert!(!probe_exists(&mut conn, "fill_probe").await);
    let status = status_with(&opener, &first).await.expect("status");
    assert_eq!(status.verdict(), Verdict::Match, "{status:?}");
    let newer_status = status_with(&opener, &newer).await.expect("status");
    assert_eq!(newer_status.verdict(), Verdict::DatabaseBehind);
    migrate_with(&opener, &first)
        .await
        .expect("the older set starts");
    assert_eq!(tables(&mut conn).await, TABLES);
    conn.close().await.expect("close");
}

/// A revert across two versions whose second down file fails: the first
/// stays reverted, the second rolls back whole, and the error names where
/// the database rests.
#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn a_revert_failing_partway_rests_at_a_whole_version() {
    let (_container, opener) = start().await;
    let mut conn = db::connect(&opener).await.expect("connect");
    let set = set_with(&[
        (
            2,
            "two",
            "CREATE TABLE probe_two (id bigint);",
            "DROP TABLE probe_two; DROP TABLE no_such_table;",
        ),
        (
            3,
            "three",
            "CREATE TABLE probe_three (id bigint);",
            "DROP TABLE probe_three;",
        ),
    ]);
    migrate_with(&opener, &set).await.expect("migrate to 3");

    let error = revert_with(&opener, &set, 1)
        .await
        .expect_err("2's down fails");
    assert!(
        matches!(&error, DbError::Revert { version: 2, above, .. } if above == &[3]),
        "{error}"
    );
    assert!(
        error
            .to_string()
            .contains("failed after reverting 3; the database rests at 2: "),
        "{error}"
    );
    assert_eq!(
        db::schema_version(&mut conn).await.expect("version"),
        Some(2)
    );
    assert!(!probe_exists(&mut conn, "probe_three").await);
    assert!(
        probe_exists(&mut conn, "probe_two").await,
        "rolled back whole"
    );
    let status = status_with(&opener, &set).await.expect("status");
    assert_eq!(status.verdict(), Verdict::DatabaseBehind);
    conn.close().await.expect("close");
}
