//! The retention job: one supervised task, `retention`, registered when the
//! `record` module is on. At start and then once an hour it makes the
//! exchange raw table's and the sample table's day partitions for today and
//! the next seven UTC days, reads the retention rules from the manifest's
//! rows itself, and lets go of each exchange raw day the rules let go of: a
//! day every venue has let go of is dropped whole, and from a day only some
//! have, those venues' rows are deleted, once per venue set. Samples are kept
//! for good: no sample day is dropped, and `cuts_every_secs` is read and not
//! acted on, so samples are not thinned. See `docs/node/records.md`, "The
//! database".
//!
//! Each run opens its own connection through the opener and closes it after.
//! A failed run is the task's failure, so the supervisor's ordinary backoff
//! applies and the rest of the node runs on; a drop that cannot take its lock
//! within `LOCK_WAIT` is left to the next run, not a failure.

#[cfg(test)]
mod tests;

pub mod days;
mod rules;

use std::collections::BTreeMap;
use std::sync::Arc;
use std::time::Duration;

use sqlx::{Connection, PgConnection};
use tokio::time::{interval, MissedTickBehavior};

use self::days::{Day, EXCHANGE_TABLE, SAMPLE_TABLE};
use self::rules::{schedule, Plan};
use crate::db::{self, Opener};
use crate::logger::Line;
use crate::manifest;
use crate::model::AdapterError;
use crate::records::RecordsLog;
use crate::settings::{Module, Modules};
use crate::state::Clock;
use crate::supervisor::run_loop::{RegisterError, Supervisor};
use crate::supervisor::task::{Stop, TaskSpec};
use crate::supervisor::{Runs, TaskId, TaskKind};

/// How often the job runs, after its run at start.
pub const EVERY: Duration = Duration::from_secs(60 * 60);

/// The days past today the job makes partitions for.
pub const DAYS_AHEAD: i64 = 7;

/// The longest a statement waits for a lock: a long read holding a day
/// back makes its drop give up, so inserts never queue behind the drop.
const LOCK_WAIT: &str = "2s";

/// The limit on one statement of the job's: above the node's ordinary
/// limit, since deleting a venue's rows reads a whole day.
const STATEMENT_LIMIT: &str = "300s";

/// SQLSTATE `lock_not_available`, what a lock wait that ran out raises.
const LOCK_NOT_AVAILABLE: &str = "55P03";

/// SQLSTATE `query_canceled`, what the statement limit raises.
const QUERY_CANCELED: &str = "57014";

/// Every table named as a day of the exchange raw table, with whether it
/// is a partition and whether its detach is still to be finished. A day
/// detached and not yet dropped is no longer a partition.
const DAY_TABLES: &str = "\
    SELECT c.relname::text, i.inhrelid IS NOT NULL, coalesce(i.inhdetachpending, false) \
    FROM pg_class c \
    LEFT JOIN pg_inherits i \
        ON i.inhrelid = c.oid AND i.inhparent = 'record_raw_exchange'::regclass \
    WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' \
        AND c.relname ~ '^record_raw_exchange_[0-9]{8}$'";

/// The comment on every table named as a day that has one: the mark of the
/// delete done on it.
const DAY_MARKS: &str = "\
    SELECT c.relname::text, obj_description(c.oid, 'pg_class') FROM pg_class c \
    WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' \
        AND c.relname ~ '^record_raw_exchange_[0-9]{8}$' \
        AND obj_description(c.oid, 'pg_class') IS NOT NULL";

/// Every table named as a day of the sample table, partition or not.
const SAMPLE_DAY_TABLES: &str = "\
    SELECT c.relname::text FROM pg_class c \
    WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r' \
        AND c.relname ~ '^record_sample_[0-9]{8}$'";

/// Why a run failed: the database's error, or the manifest read's.
type Failed = Box<dyn std::error::Error + Send + Sync>;

/// What the job is given. Cheap to clone.
#[derive(Clone)]
pub struct RetentionParts {
    pub opener: Arc<Opener>,
    pub log: Arc<dyn RecordsLog>,
    /// Read once per run, for its today.
    pub clock: Clock,
}

/// Registers the job when the `record` module is on; true if it did.
pub fn register(
    supervisor: &mut Supervisor,
    modules: &Modules,
    parts: RetentionParts,
) -> Result<bool, RegisterError> {
    if !modules.has(Module::Record) {
        return Ok(false);
    }
    supervisor.register(spec(parts))?;
    Ok(true)
}

/// The job's task. It owns no market, and it ends `Ok` on its stop.
pub fn spec(parts: RetentionParts) -> TaskSpec {
    let id = TaskId::new(TaskKind::Retention, None).unwrap_or_else(|_| unreachable!("no name"));
    TaskSpec::new(
        id,
        TaskKind::Retention,
        vec![],
        Runs::Forever,
        move |context| {
            let parts = parts.clone();
            async move { parts.run(&context.stop).await }
        },
    )
}

/// The state of one table named as a day.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum Held {
    Attached,
    /// A `DETACH … CONCURRENTLY` that did not finish.
    DetachPending,
    /// No longer a partition: detached and not yet dropped, or made and not
    /// yet attached.
    Loose,
}

impl RetentionParts {
    /// A run at once, then one every `EVERY`, until the stop; a late run is
    /// followed by a full interval, with no catch-up.
    async fn run(&self, stop: &Stop) -> Result<(), AdapterError> {
        let mut ticks = interval(EVERY);
        ticks.set_missed_tick_behavior(MissedTickBehavior::Delay);
        loop {
            tokio::select! {
                biased;
                () = stop.wait() => return Ok(()),
                _ = ticks.tick() => {}
            }
            tokio::select! {
                biased;
                () = stop.wait() => return Ok(()),
                done = self.once() => done.map_err(AdapterError::Failed)?,
            }
        }
    }

    /// One run on its own connection, closed after, whatever its end.
    pub async fn once(&self) -> Result<(), String> {
        let mut conn = db::connect(&self.opener)
            .await
            .map_err(|error| error.to_string())?;
        let done = self.once_on(&mut conn).await;
        let _ = conn.close().await;
        done.map_err(|error| error.to_string())
    }

    /// The run, today read once at its start. Days from today on are only
    /// made, never dropped or deleted from: the sink still writes to them.
    async fn once_on(&self, conn: &mut PgConnection) -> Result<(), Failed> {
        let today = Day::of((self.clock)());
        statement(conn, &format!("SET lock_timeout = '{LOCK_WAIT}'")).await?;
        statement(
            conn,
            &format!("SET statement_timeout = '{STATEMENT_LIMIT}'"),
        )
        .await?;
        let mut held = day_tables(conn).await?;
        let marks = day_marks(conn).await?;
        for day in (0..=DAYS_AHEAD).map(|n| today.plus(n)) {
            // A table of the name, partition or not, is left as it is.
            if held.iter().any(|(d, _)| *d == day) {
                continue;
            }
            if make(conn, EXCHANGE_TABLE, day).await.or_else(deferred)? {
                self.log.write(&Line::RetentionDayMade { day: day.iso() });
                held.push((day, Held::Attached));
            }
        }
        // The sample days, made and never let go of. Not logged: the line
        // names the exchange raw table's day.
        let samples: Vec<String> = sqlx::query_scalar(SAMPLE_DAY_TABLES)
            .fetch_all(&mut *conn)
            .await?;
        for day in (0..=DAYS_AHEAD).map(|n| today.plus(n)) {
            if !samples.contains(&day.sample_table()) {
                make(conn, SAMPLE_TABLE, day).await.or_else(deferred)?;
            }
        }
        let rows = manifest::read(conn).await?;
        let schedule = schedule(&rows);
        for (rules, error) in &schedule.refused {
            self.log.write(&Line::RetentionRefused {
                rules: rules.clone(),
                error: error.clone(),
            });
        }
        // PostgreSQL refuses a detach while another of the same table is
        // pending, so a pending one is finished first, and once a detach
        // gives up, the run detaches nothing more.
        held.sort_by_key(|(day, state)| (*state != Held::DetachPending, *day));
        let mut detaching = true;
        for (day, state) in held {
            if day >= today {
                continue;
            }
            let plan = schedule.plan(day, today);
            let done = match (&plan, state) {
                (Plan::Drop, Held::Attached) if !detaching => true,
                (Plan::Drop, _) => self.drop_day(conn, day, state, true).await?,
                // A detach the rules no longer ask for is finished, since
                // no other detach can start while it is pending, and the
                // day is left detached with its rows: never dropped, and
                // never attached again, which could refuse or scan.
                (_, Held::DetachPending) => self.drop_day(conn, day, state, false).await?,
                (_, Held::Loose) | (Plan::Keep, Held::Attached) => true,
                (Plan::Delete(_) | Plan::DeleteAllBut(_), Held::Attached) => {
                    let marked = marks.get(&day).map(String::as_str);
                    self.delete_once(conn, day, today, &plan, marked).await?;
                    true
                }
            };
            if !done && state != Held::Loose {
                detaching = false;
            }
        }
        Ok(())
    }

    /// Runs a plan's delete on a day once per venue set. With no index on
    /// `venue`, a delete reads the whole day, so a day whose delete is done
    /// is marked with the plan, in its table's comment, and a later run whose
    /// plan matches the mark leaves it unread. What is still owed is every
    /// attached day not marked with its plan: a delete that gave up, a run
    /// missed or a node down when the day came due, and a rule change that
    /// changes the set, each done at the next run. Yesterday is deleted and
    /// left unmarked, since a late row may still reach it.
    async fn delete_once(
        &self,
        conn: &mut PgConnection,
        day: Day,
        today: Day,
        plan: &Plan,
        marked: Option<&str>,
    ) -> Result<(), sqlx::Error> {
        let table = day.table();
        let (sql, what, venues) = match plan {
            Plan::Delete(venues) => ("venue = ANY($1)", "deleted", venues),
            Plan::DeleteAllBut(venues) => ("venue <> ALL($1)", "deleted all but", venues),
            Plan::Keep | Plan::Drop => return Ok(()),
        };
        let sql = format!("DELETE FROM {table} WHERE {sql}");
        // The venues come sorted from the schedule, so a set has one mark;
        // each is quoted, so no two sets share one.
        let mark = format!("retention {what}: {venues:?}");
        if marked == Some(mark.as_str()) {
            return Ok(());
        }
        if !self.delete(conn, day, &sql, venues).await? || day.plus(1) >= today {
            return Ok(());
        }
        let comment = format!("COMMENT ON TABLE {table} IS '{}'", mark.replace('\'', "''"));
        match statement(conn, &comment).await {
            // An unwritten mark only costs the next run a second delete.
            Err(error) if !gave_up(&error) => Err(error),
            _ => Ok(()),
        }
    }

    /// Deletes the venues' rows from the day; true if it ran. One that gives
    /// up, on a lock wait or the statement limit, is left to the next run,
    /// and the run goes on to the next day.
    async fn delete(
        &self,
        conn: &mut PgConnection,
        day: Day,
        sql: &str,
        venues: &[String],
    ) -> Result<bool, sqlx::Error> {
        match sqlx::query(sql).bind(venues).execute(&mut *conn).await {
            Ok(done) => {
                if done.rows_affected() > 0 {
                    self.log.write(&Line::RetentionRowsDeleted {
                        day: day.iso(),
                        rows: done.rows_affected(),
                    });
                }
                Ok(true)
            }
            Err(error) if gave_up(&error) => {
                self.log.write(&Line::RetentionDeferred {
                    day: day.iso(),
                    error: error.to_string(),
                });
                Ok(false)
            }
            Err(error) => Err(error),
        }
    }

    /// Detaches the day without blocking inserts, then, with `and_drop`,
    /// drops it. A step that gives up leaves the day as it stands for the
    /// next run: one detach left pending is finished there, and a detached
    /// day dropped. True if every step ran.
    async fn drop_day(
        &self,
        conn: &mut PgConnection,
        day: Day,
        state: Held,
        and_drop: bool,
    ) -> Result<bool, sqlx::Error> {
        let table = day.table();
        let detach = match state {
            Held::Attached => Some("CONCURRENTLY"),
            Held::DetachPending => Some("FINALIZE"),
            Held::Loose => None,
        };
        let mut steps = Vec::new();
        if let Some(how) = detach {
            steps.push(format!(
                "ALTER TABLE {EXCHANGE_TABLE} DETACH PARTITION {table} {how}"
            ));
        }
        if and_drop {
            steps.push(format!("DROP TABLE {table}"));
        }
        for step in steps {
            match statement(conn, &step).await {
                Ok(()) => {}
                Err(error) if gave_up(&error) => {
                    self.log.write(&Line::RetentionDeferred {
                        day: day.iso(),
                        error: error.to_string(),
                    });
                    return Ok(false);
                }
                Err(error) => return Err(error),
            }
        }
        if and_drop {
            self.log
                .write(&Line::RetentionDayDropped { day: day.iso() });
        }
        Ok(true)
    }
}

/// Every table named as a day, by day. A name that is no real date is not
/// one the job made, and is left alone.
async fn day_tables(conn: &mut PgConnection) -> Result<Vec<(Day, Held)>, sqlx::Error> {
    let tables: Vec<(String, bool, bool)> =
        sqlx::query_as(DAY_TABLES).fetch_all(&mut *conn).await?;
    Ok(tables
        .into_iter()
        .filter_map(|(name, attached, pending)| {
            let held = match (attached, pending) {
                (true, true) => Held::DetachPending,
                (true, false) => Held::Attached,
                (false, _) => Held::Loose,
            };
            Day::from_table(&name).map(|day| (day, held))
        })
        .collect())
}

/// The mark on each day whose table carries one, by day.
async fn day_marks(conn: &mut PgConnection) -> Result<BTreeMap<Day, String>, sqlx::Error> {
    let marks: Vec<(String, String)> = sqlx::query_as(DAY_MARKS).fetch_all(&mut *conn).await?;
    Ok(marks
        .into_iter()
        .filter_map(|(name, mark)| Day::from_table(&name).map(|day| (day, mark)))
        .collect())
}

/// Makes the day's partition of `parent`, which takes the table's columns,
/// checks, compression and indexes. Always true; the caller's `deferred`
/// turns a lock wait that ran out into false, for the next run to try again.
async fn make(conn: &mut PgConnection, parent: &str, day: Day) -> Result<bool, sqlx::Error> {
    let (table, from, to) = (day.partition_of(parent), day.iso(), day.plus(1).iso());
    let sql = format!(
        "CREATE TABLE IF NOT EXISTS {table} PARTITION OF {parent} \
         FOR VALUES FROM ('{from} 00:00:00+00') TO ('{to} 00:00:00+00')"
    );
    statement(conn, &sql).await?;
    Ok(true)
}

/// A make that gave up is a day not made this run, not a failure.
fn deferred(error: sqlx::Error) -> Result<bool, sqlx::Error> {
    if gave_up(&error) {
        Ok(false)
    } else {
        Err(error)
    }
}

/// Whether a statement gave up waiting: a lock wait that ran out, or the
/// statement limit.
fn gave_up(error: &sqlx::Error) -> bool {
    matches!(
        code(error).as_deref(),
        Some(LOCK_NOT_AVAILABLE | QUERY_CANCELED)
    )
}

fn code(error: &sqlx::Error) -> Option<String> {
    error
        .as_database_error()
        .and_then(|e| e.code())
        .map(|code| code.into_owned())
}

/// One statement with no parameters, not kept as a prepared statement:
/// each day's names its own table. Not `raw_sql`, whose future the
/// compiler cannot prove `Send` inside a supervised task.
async fn statement(conn: &mut PgConnection, sql: &str) -> Result<(), sqlx::Error> {
    sqlx::query(sql)
        .persistent(false)
        .execute(&mut *conn)
        .await
        .map(|_| ())
}
