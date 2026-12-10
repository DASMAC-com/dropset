//! The migration runner, its revert (planned, then applied) and the status
//! check. The migrations are the pairs in `node/migrations/`, compiled into
//! the binary; nothing else applies or undoes one. Each entry point has a
//! `_with` form taking the migration set, so a test can stand two sets in
//! for two binaries. See `docs/node.md`, "The database".

use std::time::Duration;

use sqlx::migrate::{AppliedMigration, Migrate, MigrateError, Migration, Migrator};
use sqlx::{Connection, PgConnection};

use super::{connect, connect_with, target, DbError, Opener, Target};

/// Every migration this binary carries, up and down files both.
pub static MIGRATOR: Migrator = sqlx::migrate!("./migrations");

/// The first line of a down file that cannot give back the rows its up file
/// removed. The plan warns on each one.
pub const ROWS_NOT_RESTORED: &str = "-- revert: rows not restored";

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

/// What an applied revert did: the down files it ran, newest first, and the
/// highest version still applied after them (0 for none).
#[derive(Debug, PartialEq, Eq)]
pub struct RevertDone {
    pub reverted: Vec<Reverted>,
    pub rests_at: i64,
}

/// One down file the revert would run.
#[derive(Debug, PartialEq, Eq)]
pub struct PlanStep {
    pub version: i64,
    pub description: String,
    /// The down file's full text.
    pub sql: String,
    /// Its first line is [`ROWS_NOT_RESTORED`].
    pub rows_not_restored: bool,
}

/// The database's highest applied version (0 for none) beside the highest
/// this binary knows.
#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub struct Status {
    pub database: i64,
    pub binary: i64,
}

/// How the two versions of a [`Status`] compare.
#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub enum Verdict {
    Match,
    DatabaseBehind,
    DatabaseAhead,
}

impl Status {
    pub fn verdict(self) -> Verdict {
        match self.database.cmp(&self.binary) {
            std::cmp::Ordering::Equal => Verdict::Match,
            std::cmp::Ordering::Less => Verdict::DatabaseBehind,
            std::cmp::Ordering::Greater => Verdict::DatabaseAhead,
        }
    }
}

impl Verdict {
    /// The word `db status` prints.
    pub fn word(self) -> &'static str {
        match self {
            Verdict::Match => "match",
            Verdict::DatabaseBehind => "database-behind",
            Verdict::DatabaseAhead => "database-ahead",
        }
    }
}

/// The highest up migration in `set`; for `MIGRATOR`, the highest this
/// binary knows.
pub(super) fn known_version_of(set: &Migrator) -> i64 {
    set.iter()
        .filter(|m| !m.migration_type.is_down_migration())
        .map(|m| m.version)
        .max()
        .unwrap_or(0)
}

/// Whether a down file carries the [`ROWS_NOT_RESTORED`] first line.
pub(super) fn marked_rows_not_restored(sql: &str) -> bool {
    sql.lines().next().map(str::trim_end) == Some(ROWS_NOT_RESTORED)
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
pub async fn migrate(opener: &Opener) -> Result<(), DbError> {
    migrate_with(opener, &MIGRATOR).await
}

#[cfg_attr(not(test), expect(dead_code, reason = "called by the start sequence"))]
pub(super) async fn migrate_with(opener: &Opener, set: &Migrator) -> Result<(), DbError> {
    let target = target(opener.db());
    let mut conn = connect_with(opener, MIGRATION_STATEMENT_TIMEOUT).await?;
    let outcome = match lock_and_check(&mut conn, &target, set, Bookkeeping::Create).await {
        // The lock is held, so the set checked is the set SQLx applies to.
        // SQLx takes the same lock again (a session's advisory locks stack)
        // and its own checks pass, so it only applies what is missing.
        Ok(_) => set.run(&mut conn).await.map_err(|source| DbError::Migrate {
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

/// The revert's plan: the down file of every applied migration above `to`,
/// newest first, with its full text. It changes nothing (it does not even
/// create the bookkeeping table) and refuses as the revert does.
pub async fn plan(opener: &Opener, to: i64) -> Result<Vec<PlanStep>, DbError> {
    plan_with(opener, &MIGRATOR, to).await
}

pub(super) async fn plan_with(
    opener: &Opener,
    set: &Migrator,
    to: i64,
) -> Result<Vec<PlanStep>, DbError> {
    let target = target(opener.db());
    let mut conn = connect_with(opener, MIGRATION_STATEMENT_TIMEOUT).await?;
    let outcome = async {
        let applied = lock_and_check(&mut conn, &target, set, Bookkeeping::Read).await?;
        Ok(downs_above(set, &applied, to)
            .map(|down| PlanStep {
                version: down.version,
                description: down.description.to_string(),
                sql: down.sql.to_string(),
                rows_not_restored: marked_rows_not_restored(&down.sql),
            })
            .collect())
    }
    .await;
    let _ = conn.close().await;
    outcome
}

/// Runs the plan: the down file of every applied migration above `to`,
/// newest first, each in its own transaction. It refuses, running none, when
/// the database is dirty, holds a migration this binary does not know, or
/// holds one whose file has changed. A down file that fails rolls back alone,
/// so the database rests at that file's version, which the error names.
pub async fn revert(opener: &Opener, to: i64) -> Result<RevertDone, DbError> {
    revert_with(opener, &MIGRATOR, to).await
}

pub(super) async fn revert_with(
    opener: &Opener,
    set: &Migrator,
    to: i64,
) -> Result<RevertDone, DbError> {
    let target = target(opener.db());
    let mut conn = connect_with(opener, MIGRATION_STATEMENT_TIMEOUT).await?;
    let outcome = revert_on(&mut conn, &target, set, to).await;
    let _ = conn.close().await;
    outcome
}

async fn revert_on(
    conn: &mut PgConnection,
    target: &Target,
    set: &Migrator,
    to: i64,
) -> Result<RevertDone, DbError> {
    let applied = lock_and_check(conn, target, set, Bookkeeping::Create).await?;
    let mut reverted = Vec::new();
    for down in downs_above(set, &applied, to) {
        conn.revert(down).await.map_err(|source| DbError::Revert {
            target: target.clone(),
            version: down.version,
            above: reverted.iter().map(|r: &Reverted| r.version).collect(),
            source: Box::new(source),
        })?;
        reverted.push(Reverted {
            version: down.version,
            description: down.description.to_string(),
        });
    }
    // Known without a query: the lock is held and the applied set was read
    // under it, so nothing a later read could fail on stands between the
    // committed down files and the report of them.
    let rests_at = applied
        .iter()
        .map(|row| row.version)
        .filter(|version| !reverted.iter().any(|r| r.version == *version))
        .max()
        .unwrap_or(0);
    // Every down file has committed; closing the connection releases the
    // lock anyway, so a failed unlock must not report the revert as failed.
    let _ = conn.unlock().await;
    Ok(RevertDone { reverted, rests_at })
}

/// The down files of the applied migrations above `to`, newest first.
fn downs_above<'a>(
    set: &'a Migrator,
    applied: &'a [AppliedMigration],
    to: i64,
) -> impl Iterator<Item = &'a Migration> {
    set.iter()
        .rev()
        .filter(move |m| m.migration_type.is_down_migration() && m.version > to)
        .filter(|m| applied.iter().any(|row| row.version == m.version))
}

/// `db status`: the database's highest applied version beside this
/// binary's. It takes no lock and applies nothing.
pub async fn status(opener: &Opener) -> Result<Status, DbError> {
    status_with(opener, &MIGRATOR).await
}

pub(super) async fn status_with(opener: &Opener, set: &Migrator) -> Result<Status, DbError> {
    let target = target(opener.db());
    let mut conn = connect(opener).await?;
    let database = schema_version(&mut conn)
        .await
        .map_err(|e| execute_failed(&target, e));
    let _ = conn.close().await;
    Ok(Status {
        database: database?.unwrap_or(0),
        binary: known_version_of(set),
    })
}

/// Whether the check may create the bookkeeping table: the plan may not,
/// since it changes nothing.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Bookkeeping {
    Create,
    Read,
}

/// Takes the migration lock, then checks every applied migration before
/// anything runs, in one order for every caller: a dirty database, then
/// each applied version in ascending order, unknown or changed. Returns the
/// applied set, with the lock still held. With [`Bookkeeping::Read`], a
/// database without the bookkeeping table has nothing applied.
///
/// The lock wait has its own limit, [`MIGRATION_LOCK_WAIT`], rather than the
/// statement limit: a second node waits out the first node's whole run.
async fn lock_and_check(
    conn: &mut PgConnection,
    target: &Target,
    set: &Migrator,
    bookkeeping: Bookkeeping,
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
    match bookkeeping {
        Bookkeeping::Create => conn.ensure_migrations_table().await.map_err(fail)?,
        Bookkeeping::Read => {
            if !bookkeeping_exists(conn)
                .await
                .map_err(|e| execute_failed(target, e))?
            {
                return Ok(Vec::new());
            }
        }
    }
    if let Some(version) = conn.dirty_version().await.map_err(fail)? {
        return Err(fail(MigrateError::Dirty(version)));
    }
    let applied = conn.list_applied_migrations().await.map_err(fail)?;
    for row in &applied {
        let Some(file) = set
            .iter()
            .find(|m| m.version == row.version && !m.migration_type.is_down_migration())
        else {
            let source = MigrateError::VersionMissing(row.version);
            return Err(unknown(conn, target.clone(), set, source).await);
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
async fn unknown(
    conn: &mut PgConnection,
    target: Target,
    set: &Migrator,
    source: MigrateError,
) -> DbError {
    let binary = known_version_of(set);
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
    if !bookkeeping_exists(conn).await? {
        return Ok(None);
    }
    sqlx::query_scalar("SELECT max(version) FROM _sqlx_migrations WHERE success")
        .fetch_one(&mut *conn)
        .await
}

/// A bookkeeping query of the node's own that failed.
fn execute_failed(target: &Target, source: sqlx::Error) -> DbError {
    DbError::Migrate {
        target: target.clone(),
        source: MigrateError::Execute(source),
    }
}

/// Whether the bookkeeping table exists. `to_regclass` makes a missing table
/// an ordinary NULL, not an error.
async fn bookkeeping_exists(conn: &mut PgConnection) -> Result<bool, sqlx::Error> {
    sqlx::query_scalar("SELECT to_regclass('_sqlx_migrations') IS NOT NULL")
        .fetch_one(&mut *conn)
        .await
}
