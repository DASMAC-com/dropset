//! The migration runner and its revert. The migrations are the pairs in
//! `node/migrations/`, compiled into the binary; nothing else applies or
//! undoes one. See `docs/node.md`, "The database".

use std::time::Duration;

use sqlx::migrate::{AppliedMigration, Migrate, MigrateError, Migrator};
use sqlx::{Connection, PgConnection};

use super::{connect_with, target, DbError, Target};
use crate::settings::Db;

/// Every migration this binary carries, up and down files both.
pub static MIGRATOR: Migrator = sqlx::migrate!("./migrations");

/// The limit on one statement of a migration. A constant: a migration that
/// needs longer needs its own design.
pub const MIGRATION_STATEMENT_TIMEOUT: Duration = Duration::from_secs(60);

/// How long a node waits for the migration lock another node holds: long
/// enough for that node's whole run, finite so a hung session cannot hold
/// the next one back forever.
pub const MIGRATION_LOCK_WAIT: Duration = Duration::from_secs(600);

/// One down file the revert ran.
#[derive(Debug, PartialEq, Eq)]
pub struct Reverted {
    pub version: i64,
    pub description: String,
}

/// The highest migration this binary knows.
pub fn known_version() -> i64 {
    MIGRATOR
        .iter()
        .filter(|m| !m.migration_type.is_down_migration())
        .map(|m| m.version)
        .max()
        .unwrap_or(0)
}

/// Applies every migration the database is missing, each in its own
/// transaction, over one connection that is closed again before it returns.
/// Two nodes starting at once take turns on the migration lock: the second
/// waits up to [`MIGRATION_LOCK_WAIT`], then finds nothing to do.
///
/// Refuses, applying nothing, when the database is dirty, an applied
/// migration's file has changed, or the database holds a migration this
/// binary does not know.
#[cfg_attr(not(test), expect(dead_code, reason = "called by the start sequence"))]
pub async fn migrate(db: &Db) -> Result<(), DbError> {
    let target = target(db);
    let mut conn = connect_with(db, MIGRATION_STATEMENT_TIMEOUT).await?;
    let outcome = match lock_and_check(&mut conn, &target).await {
        // The lock is held, so the set checked is the set SQLx applies to.
        // SQLx takes the same lock again (a session's advisory locks stack)
        // and its own checks pass, so it only applies what is missing.
        Ok(_) => MIGRATOR
            .run(&mut conn)
            .await
            .map_err(|source| DbError::Migrate {
                target: target.clone(),
                source,
            }),
        Err(error) => Err(error),
    };
    // Closing ends the session, and with it the advisory lock, however many
    // times it was taken; a failed close loses nothing.
    let _ = conn.close().await;
    outcome
}

/// Runs the down file of every applied migration above `to`, newest first,
/// each in its own transaction, and returns what it ran. It refuses, running
/// none, when the database is dirty, holds a migration this binary does not
/// know, or holds one whose file has changed.
pub async fn revert(db: &Db, to: i64) -> Result<Vec<Reverted>, DbError> {
    let target = target(db);
    let mut conn = connect_with(db, MIGRATION_STATEMENT_TIMEOUT).await?;
    let outcome = revert_on(&mut conn, &target, to).await;
    let _ = conn.close().await;
    outcome
}

async fn revert_on(
    conn: &mut PgConnection,
    target: &Target,
    to: i64,
) -> Result<Vec<Reverted>, DbError> {
    let applied = lock_and_check(conn, target).await?;
    let mut done = Vec::new();
    for down in MIGRATOR
        .iter()
        .rev()
        .filter(|m| m.migration_type.is_down_migration() && m.version > to)
        .filter(|m| applied.iter().any(|row| row.version == m.version))
    {
        conn.revert(down).await.map_err(|source| DbError::Revert {
            target: target.clone(),
            version: down.version,
            source,
        })?;
        done.push(Reverted {
            version: down.version,
            description: down.description.to_string(),
        });
    }
    conn.unlock().await.map_err(|source| DbError::Migrate {
        target: target.clone(),
        source,
    })?;
    Ok(done)
}

/// Takes the migration lock, then checks every applied migration before
/// anything runs, in one order for both directions: a dirty database, then
/// each applied version in ascending order, unknown or changed. Returns the
/// applied set, with the lock still held.
///
/// The lock wait has its own limit, [`MIGRATION_LOCK_WAIT`], rather than the
/// statement limit: a second node waits out the first node's whole run.
async fn lock_and_check(
    conn: &mut PgConnection,
    target: &Target,
) -> Result<Vec<AppliedMigration>, DbError> {
    let fail = |source| DbError::Migrate {
        target: target.clone(),
        source,
    };
    set_statement_timeout(conn, MIGRATION_LOCK_WAIT)
        .await
        .map_err(fail)?;
    conn.lock().await.map_err(fail)?;
    set_statement_timeout(conn, MIGRATION_STATEMENT_TIMEOUT)
        .await
        .map_err(fail)?;
    conn.ensure_migrations_table().await.map_err(fail)?;
    if let Some(version) = conn.dirty_version().await.map_err(fail)? {
        return Err(fail(MigrateError::Dirty(version)));
    }
    let applied = conn.list_applied_migrations().await.map_err(fail)?;
    for row in &applied {
        let Some(file) = MIGRATOR
            .iter()
            .find(|m| m.version == row.version && !m.migration_type.is_down_migration())
        else {
            let source = MigrateError::VersionMissing(row.version);
            return Err(unknown(conn, target.clone(), source).await);
        };
        if file.checksum != row.checksum {
            return Err(DbError::Changed {
                target: target.clone(),
                version: row.version,
            });
        }
    }
    Ok(applied)
}

/// Sets the session's statement limit; the value is the node's own
/// constant, never input.
async fn set_statement_timeout(
    conn: &mut PgConnection,
    limit: Duration,
) -> Result<(), MigrateError> {
    let sql = format!("SET statement_timeout = '{}s'", limit.as_secs());
    sqlx::query(&sql)
        .execute(&mut *conn)
        .await
        .map(drop)
        .map_err(MigrateError::Execute)
}

/// The error for an applied migration this binary does not carry: the
/// database being ahead when its highest version is above the binary's,
/// otherwise SQLx's own refusal, since a gap is not something a revert by a
/// newer image fixes.
async fn unknown(conn: &mut PgConnection, target: Target, source: MigrateError) -> DbError {
    let binary = known_version();
    match schema_version(conn).await {
        Ok(Some(database)) if database > binary => DbError::Ahead {
            target,
            database,
            binary,
        },
        _ => DbError::Migrate { target, source },
    }
}

/// The highest successfully applied migration, or none when nothing has
/// been applied (or the bookkeeping table does not exist yet).
pub async fn schema_version(conn: &mut PgConnection) -> Result<Option<i64>, sqlx::Error> {
    // `to_regclass` makes a missing table an ordinary NULL, not an error.
    let exists: bool = sqlx::query_scalar("SELECT to_regclass('_sqlx_migrations') IS NOT NULL")
        .fetch_one(&mut *conn)
        .await?;
    if !exists {
        return Ok(None);
    }
    sqlx::query_scalar("SELECT max(version) FROM _sqlx_migrations WHERE success")
        .fetch_one(&mut *conn)
        .await
}
