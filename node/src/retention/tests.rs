//! The retention job and the sink's raw inserts against a real PostgreSQL
//! 18 in a Docker container: a day is made, a row for a day not made is
//! `Unavailable` until it is, an empty rule table drops nothing, a day is
//! dropped and a day's released venues deleted, a late row for a dropped day
//! left out of its batch, a released day read once and an owed one caught
//! up, a refused rule set holds back only its own venues, a long read makes
//! a drop give up without holding up inserts, and yesterday is deleted from
//! every run. `#[ignore]`d like every container test; `make test-postgres`
//! runs it. The cases share one container, in order.

use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use sqlx::{Connection, PgConnection};

use super::*;
use crate::db::tests::container::{exec, start};
use crate::model::{MarketId, UnixMicros, VenueId};
use crate::records::drops::fake::Kept;
use crate::records::queue::{queue, RecordSender, VenueKind};
use crate::records::{NodeEvent, Record, Stamped};
use crate::writer::run::KindOf;
use crate::writer::sink::postgres::PostgresSink;
use crate::writer::sink::{Sink, SinkError};

/// 2026-12-17, the test's today unless a case moves it.
const TODAY: Day = Day(20_804);

const MICROS_PER_DAY: u64 = 86_400_000_000;

/// Noon on `day`.
fn noon(day: Day) -> UnixMicros {
    let start = u64::try_from(day.0).unwrap() * MICROS_PER_DAY;
    UnixMicros(start + MICROS_PER_DAY / 2)
}

/// The job, its clock settable and its lines kept.
struct Job {
    parts: RetentionParts,
    lines: Kept,
    today: Arc<Mutex<Day>>,
}

impl Job {
    fn new(opener: &Arc<Opener>) -> Job {
        let lines = Kept::default();
        let today = Arc::new(Mutex::new(TODAY));
        let read = Arc::clone(&today);
        let parts = RetentionParts {
            opener: Arc::clone(opener),
            log: Arc::new(lines.clone()),
            clock: Arc::new(move || noon(*read.lock().unwrap())),
        };
        Job {
            parts,
            lines,
            today,
        }
    }

    fn on(&self, day: Day) -> &Self {
        *self.today.lock().unwrap() = day;
        self
    }

    /// One run, returning the `msg` and day of each line it wrote.
    async fn run(&self) -> Vec<(String, String)> {
        let before = self.lines.lines().len();
        self.parts.once().await.expect("a retention run");
        self.lines.lines()[before..]
            .iter()
            .map(|line| {
                let day = line
                    .fields()
                    .into_iter()
                    .find(|(name, _)| *name == "day" || *name == "rules")
                    .map(|(_, value)| format!("{value:?}"))
                    .unwrap_or_default();
                (line.msg().as_str().to_owned(), day)
            })
            .collect()
    }
}

fn msgs(lines: &[(String, String)], msg: &str) -> usize {
    lines.iter().filter(|(m, _)| m == msg).count()
}

/// The days with a table, attached or not, in order.
async fn days(conn: &mut PgConnection) -> Vec<Day> {
    let mut days: Vec<Day> = day_tables(conn)
        .await
        .expect("day tables")
        .into_iter()
        .map(|(day, _)| day)
        .collect();
    days.sort();
    days
}

fn raw(venue: &str, received: UnixMicros) -> Record {
    Record::Raw {
        venue: VenueId::parse(venue).unwrap(),
        market: Some(MarketId::parse(&format!("{venue}:ETH-USDC")).unwrap()),
        received,
        bytes: bytes::Bytes::from_static(b"{\"type\":\"trade\"}"),
    }
}

/// The fixture book sample, taken at `at`.
fn sample(at: UnixMicros) -> Record {
    taken(crate::records::fixtures::sample(), at)
}

/// The fixture pool sample, taken at `at`.
fn pool_sample(at: UnixMicros) -> Record {
    taken(crate::records::fixtures::pool_sample(), at)
}

fn taken(mut record: Record, at: UnixMicros) -> Record {
    if let Record::Sample { at: taken, .. } = &mut record {
        *taken = at;
    }
    record
}

/// The days with a sample table, in order; every one within a week of the
/// test's today, or a day past it.
async fn sample_days(conn: &mut PgConnection) -> Vec<Day> {
    let names: Vec<String> = sqlx::query_scalar(SAMPLE_DAY_TABLES)
        .fetch_all(&mut *conn)
        .await
        .expect("sample day tables");
    let days: Vec<Day> = (-DAYS_AHEAD..=DAYS_AHEAD + 1)
        .map(|n| TODAY.plus(n))
        .filter(|day| names.contains(&day.sample_table()))
        .collect();
    assert_eq!(days.len(), names.len(), "{names:?}");
    days
}

fn stamped(run: u64, seq: u64, record: Record) -> Stamped {
    Stamped {
        run: UnixMicros(run),
        seq,
        record,
    }
}

/// `aerodrome-base` a chain venue and every other an exchange.
fn kinds() -> KindOf {
    Arc::new(|venue: &VenueId| {
        Some(if venue.as_str() == "aerodrome-base" {
            VenueKind::Chain
        } else {
            VenueKind::Exchange
        })
    })
}

/// The sink, with `kinds`.
fn sink(opener: &Arc<Opener>) -> PostgresSink {
    sink_with(opener, kinds())
}

/// The sink with `kinds`, and the sender it notes its drops on.
fn counted(opener: &Arc<Opener>) -> (PostgresSink, RecordSender) {
    let (records, _receiver) = queue(usize::MAX, UnixMicros(1), Arc::new(Kept::default()));
    let sink = PostgresSink::new(Arc::clone(opener), kinds(), records.clone())
        .with_clock(Arc::new(|| noon(TODAY)));
    (sink, records)
}

/// The sink with `kind_of`, its today the test's.
fn sink_with(opener: &Arc<Opener>, kind_of: KindOf) -> PostgresSink {
    let (records, _receiver) = queue(usize::MAX, UnixMicros(1), Arc::new(Kept::default()));
    PostgresSink::new(Arc::clone(opener), kind_of, records).with_clock(Arc::new(|| noon(TODAY)))
}

async fn count(conn: &mut PgConnection, sql: &str) -> i64 {
    sqlx::query_scalar(sql)
        .fetch_one(conn)
        .await
        .unwrap_or_else(|e| panic!("{sql}: {e}"))
}

#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn the_retention_job_against_postgres_18() {
    let (_container, opener) = start().await;
    db::migrate(&opener).await.expect("migrate");
    let opener = Arc::new(opener);
    let mut conn = db::connect(&opener).await.expect("connect");
    let job = Job::new(&opener);

    a_row_for_a_day_not_made_is_unavailable_until_it_is(&opener, &job, &mut conn).await;
    a_day_is_made_once(&job, &mut conn).await;
    a_chain_venue_lands_in_the_chain_table(&opener, &mut conn).await;
    an_empty_rule_table_drops_nothing(&job, &mut conn).await;
    a_day_is_dropped_and_released_venues_deleted(&opener, &job, &mut conn).await;
    a_released_day_is_read_once_and_an_owed_one_caught_up(&opener, &job, &mut conn).await;
    a_refused_rule_set_deletes_nothing_for_its_venues(&opener, &job, &mut conn).await;
    a_released_venue_is_deleted_and_a_loose_day_left_alone(&opener, &job, &mut conn).await;
    a_long_read_makes_the_drop_give_up_not_inserts_wait(&opener, &job, &mut conn).await;
    yesterday_is_deleted_from_every_run_and_never_marked(&opener, &job, &mut conn).await;
    conn.close().await.expect("close");
}

async fn a_row_for_a_day_not_made_is_unavailable_until_it_is(
    opener: &Arc<Opener>,
    job: &Job,
    conn: &mut PgConnection,
) {
    assert!(days(conn).await.is_empty(), "the migration made a day");
    assert!(
        sample_days(conn).await.is_empty(),
        "the migration made a day"
    );
    let mut sink = sink(opener);
    let batch = [stamped(1, 1, raw("kraken", noon(TODAY)))];
    let samples = [stamped(1, 2, sample(noon(TODAY)))];
    for (batch, table) in [
        (&batch, "record_raw_exchange_20261217"),
        (&samples, "record_sample_20261217"),
    ] {
        match sink.write(batch).await {
            Err(SinkError::Unavailable(text)) => assert!(text.contains(table), "{text}"),
            other => panic!("{other:?}"),
        }
    }
    job.run().await;
    sink.write(&batch).await.expect("the day is made");
    sink.write(&samples).await.expect("the sample day is made");
    // A repeated batch stores once.
    sink.write(&batch).await.expect("again");
    sink.write(&samples).await.expect("again");
    for table in ["record_raw_exchange", "record_sample"] {
        let sql = format!("SELECT count(*) FROM {table} WHERE run = 1");
        assert_eq!(count(conn, &sql).await, 1, "{table}");
    }
}

async fn a_day_is_made_once(job: &Job, conn: &mut PgConnection) {
    let made: Vec<Day> = (0..=DAYS_AHEAD).map(|n| TODAY.plus(n)).collect();
    assert_eq!(days(conn).await, made);
    assert_eq!(sample_days(conn).await, made);
    // Every day is there, so the next run makes none.
    let lines = job.run().await;
    assert_eq!(msgs(&lines, "retention day made"), 0, "{lines:?}");
    // A day on, the one new day is made, in both tables.
    let lines = job.on(TODAY.plus(1)).run().await;
    assert_eq!(msgs(&lines, "retention day made"), 1, "{lines:?}");
    assert_eq!(
        sample_days(conn).await.last(),
        Some(&TODAY.plus(DAYS_AHEAD + 1))
    );
    job.on(TODAY);
}

async fn a_chain_venue_lands_in_the_chain_table(opener: &Arc<Opener>, conn: &mut PgConnection) {
    let mut sink = sink(opener);
    let batch = [
        stamped(2, 1, raw("aerodrome-base", noon(TODAY))),
        stamped(2, 2, raw("coinbase", noon(TODAY))),
    ];
    sink.write(&batch).await.expect("stored");
    sink.write(&batch).await.expect("again");
    let chain = "SELECT count(*) FROM record_raw_chain WHERE run = 2 AND venue = 'aerodrome-base'";
    assert_eq!(count(conn, chain).await, 1);
    let exchange = "SELECT count(*) FROM record_raw_exchange WHERE run = 2 AND venue = 'coinbase'";
    assert_eq!(count(conn, exchange).await, 1);
    let bytes: Vec<u8> = sqlx::query_scalar("SELECT bytes FROM record_raw_chain WHERE run = 2")
        .fetch_one(&mut *conn)
        .await
        .expect("bytes");
    assert_eq!(bytes, b"{\"type\":\"trade\"}");
    // A venue the manifest does not list is kept for good, with the chain's.
    let mut unlisted = sink_with(opener, Arc::new(|_: &VenueId| None));
    unlisted
        .write(&[stamped(2, 3, raw("coinbase", noon(TODAY)))])
        .await
        .expect("an unlisted venue's raw");
    let kept = "SELECT count(*) FROM record_raw_chain WHERE run = 2 AND venue = 'coinbase'";
    assert_eq!(count(conn, kept).await, 1);
}

async fn an_empty_rule_table_drops_nothing(job: &Job, conn: &mut PgConnection) {
    // Thirty days ago, as the job saw it then: those days are made.
    job.on(TODAY.plus(-30)).run().await;
    job.on(TODAY);
    let before = days(conn).await;
    assert_eq!(before.first(), Some(&TODAY.plus(-30)));
    let lines = job.run().await;
    assert!(lines.is_empty(), "{lines:?}");
    assert_eq!(days(conn).await, before);
}

async fn a_day_is_dropped_and_released_venues_deleted(
    opener: &Arc<Opener>,
    job: &Job,
    conn: &mut PgConnection,
) {
    // Raw goes at 7 days for everyone but kraken, which keeps it until 25.
    exec(
        conn,
        "INSERT INTO manifest_venue (name, exchange) VALUES ('kraken', 'kraken')",
    )
    .await;
    exec(
        conn,
        "INSERT INTO manifest_retention (venue, after_days, keep) VALUES \
         (NULL, 0, 'all'), (NULL, 7, 'none'), ('kraken', 0, 'all'), ('kraken', 25, 'none')",
    )
    .await;
    let old = TODAY.plus(-24);
    let mut sink = sink(opener);
    sink.write(&[
        stamped(3, 1, raw("kraken", noon(old))),
        // Not in the manifest: the rules with no venue govern it.
        stamped(3, 2, raw("coinbase", noon(old))),
    ])
    .await
    .expect("old rows");
    let lines = job.run().await;
    // Days 30 to 25 ago are let go of by every rule set: dropped whole.
    assert_eq!(msgs(&lines, "retention day dropped"), 6, "{lines:?}");
    assert_eq!(days(conn).await.first(), Some(&TODAY.plus(-24)));
    // From 24 ago, kraken's row stays and every other venue's goes.
    assert_eq!(msgs(&lines, "retention rows deleted"), 1, "{lines:?}");
    let left: Vec<String> =
        sqlx::query_scalar("SELECT venue FROM record_raw_exchange WHERE run = 3")
            .fetch_all(&mut *conn)
            .await
            .expect("rows left");
    assert_eq!(left, ["kraken"]);
    // A second run finds nothing more to do.
    let lines = job.run().await;
    assert!(lines.is_empty(), "{lines:?}");
    // A row for a dropped day is never made a home again: it is left out and
    // counted a raw drop, and the rest of its batch is stored, not rejected
    // and so not retried. A sample for a day before today with no partition,
    // a book's or a pool's, is left out the same way, a kept drop, though its table's name sorts
    // after the exchange table's.
    let (mut counted, records) = counted(opener);
    let node = Record::Node {
        event: NodeEvent::Started,
        at: noon(TODAY),
        version: "0.0.0".into(),
        build: "test".into(),
    };
    counted
        .write(&[
            stamped(3, 3, raw("coinbase", noon(TODAY.plus(-30)))),
            stamped(3, 4, node),
            stamped(3, 5, raw("coinbase", noon(TODAY))),
            // A day no run made: the earliest, at -30, made -30 to -23.
            stamped(3, 6, sample(noon(TODAY.plus(-31)))),
            stamped(3, 7, sample(noon(TODAY))),
            stamped(3, 8, pool_sample(noon(TODAY.plus(-31)))),
            stamped(3, 9, pool_sample(noon(TODAY))),
        ])
        .await
        .expect("the batch less its late rows");
    assert_eq!(records.drops().dropped_raw, 1);
    assert_eq!(records.drops().dropped_kept, 2);
    let node = "SELECT count(*) FROM record_node WHERE run = 3 AND seq = 4";
    assert_eq!(count(conn, node).await, 1);
    let today = "SELECT count(*) FROM record_raw_exchange WHERE run = 3 AND seq = 5";
    assert_eq!(count(conn, today).await, 1);
    let samples = "SELECT count(*) FROM record_sample WHERE run = 3";
    assert_eq!(count(conn, samples).await, 2);
}

async fn a_released_day_is_read_once_and_an_owed_one_caught_up(
    opener: &Arc<Opener>,
    job: &Job,
    conn: &mut PgConnection,
) {
    // A row written to a day already deleted from stays: no run reads the
    // day again while its venue set holds.
    let day = TODAY.plus(-24);
    sink(opener)
        .write(&[stamped(7, 1, raw("coinbase", noon(day)))])
        .await
        .expect("a row");
    let lines = job.run().await;
    assert!(lines.is_empty(), "{lines:?}");
    let row = "SELECT count(*) FROM record_raw_exchange WHERE run = 7";
    assert_eq!(count(conn, row).await, 1);
    // A day without its mark, as one no run reached since it came due, is
    // owed its delete: the next run catches it up, and marks it.
    forget(conn, day).await;
    let lines = job.run().await;
    let deleted = (
        "retention rows deleted".to_owned(),
        format!("Text({:?})", day.iso()),
    );
    assert_eq!(lines, [deleted], "{lines:?}");
    assert_eq!(count(conn, row).await, 0);
    let marks = day_marks(conn).await.expect("marks");
    assert_eq!(
        marks.get(&day).map(String::as_str),
        Some("retention deleted all but: [\"kraken\"]")
    );
}

/// Takes the day's delete mark off, so the next run deletes from it again.
async fn forget(conn: &mut PgConnection, day: Day) {
    exec(conn, &format!("COMMENT ON TABLE {} IS NULL", day.table())).await;
}

async fn a_refused_rule_set_deletes_nothing_for_its_venues(
    opener: &Arc<Opener>,
    job: &Job,
    conn: &mut PgConnection,
) {
    // A hand edit: kraken keeps all again past the age it let raw go.
    exec(
        conn,
        "INSERT INTO manifest_retention (venue, after_days, keep) VALUES ('kraken', 26, 'all')",
    )
    .await;
    let old = TODAY.plus(-23);
    // The day's set is unchanged by the refusal, so its mark would leave it
    // unread; taken off, the run reads the new rows.
    forget(conn, old).await;
    sink(opener)
        .write(&[
            stamped(4, 1, raw("kraken", noon(old))),
            stamped(4, 2, raw("coinbase", noon(old))),
        ])
        .await
        .expect("rows");
    let lines = job.run().await;
    assert_eq!(
        lines.first(),
        Some(&(
            "retention refused".to_owned(),
            "Text(\"kraken\")".to_owned()
        )),
        "{lines:?}"
    );
    // Everyone else's rows still go; no day is dropped while kraken's are held.
    assert_eq!(msgs(&lines, "retention day dropped"), 0, "{lines:?}");
    let left: Vec<String> =
        sqlx::query_scalar("SELECT venue FROM record_raw_exchange WHERE run = 4")
            .fetch_all(&mut *conn)
            .await
            .expect("rows left");
    assert_eq!(left, ["kraken"]);
    exec(
        conn,
        "DELETE FROM manifest_retention WHERE venue = 'kraken'",
    )
    .await;
}

async fn a_released_venue_is_deleted_and_a_loose_day_left_alone(
    opener: &Arc<Opener>,
    job: &Job,
    conn: &mut PgConnection,
) {
    // Everyone keeps all but kraken, whose raw goes at 2 days.
    exec(
        conn,
        "DELETE FROM manifest_retention WHERE venue IS NULL AND after_days = 7",
    )
    .await;
    exec(
        conn,
        "INSERT INTO manifest_retention (venue, after_days, keep) VALUES \
         ('kraken', 0, 'all'), ('kraken', 2, 'none')",
    )
    .await;
    let day = TODAY.plus(-23);
    sink(opener)
        .write(&[
            stamped(6, 1, raw("kraken", noon(day))),
            stamped(6, 2, raw("coinbase", noon(day))),
        ])
        .await
        .expect("rows");
    let lines = job.run().await;
    assert!(msgs(&lines, "retention rows deleted") >= 1, "{lines:?}");
    assert_eq!(msgs(&lines, "retention day dropped"), 0, "{lines:?}");
    let left: Vec<String> =
        sqlx::query_scalar("SELECT venue FROM record_raw_exchange WHERE run = 6")
            .fetch_all(&mut *conn)
            .await
            .expect("rows left");
    assert_eq!(left, ["coinbase"]);

    // A day detached by hand, which the rules keep, is left as it is.
    exec(
        conn,
        &format!(
            "ALTER TABLE record_raw_exchange DETACH PARTITION {}",
            day.table()
        ),
    )
    .await;
    let lines = job.run().await;
    assert!(lines.is_empty(), "{lines:?}");
    let held = day_tables(conn).await.expect("day tables");
    assert!(held.contains(&(day, Held::Loose)), "{held:?}");

    // Back to raw going at 7 days for everyone, and eight later days made,
    // as the job saw them 22 days ago.
    exec(
        conn,
        "DELETE FROM manifest_retention WHERE venue = 'kraken'",
    )
    .await;
    exec(
        conn,
        "INSERT INTO manifest_retention (venue, after_days, keep) VALUES (NULL, 7, 'none')",
    )
    .await;
    job.on(TODAY.plus(-22)).run().await;
    job.on(TODAY);
}

async fn a_long_read_makes_the_drop_give_up_not_inserts_wait(
    opener: &Arc<Opener>,
    job: &Job,
    conn: &mut PgConnection,
) {
    // Every venue now lets raw go at 7 days, and a long read holds the
    // oldest day open.
    let oldest = days(conn).await[0];
    let mut reader = db::connect(opener).await.expect("reader");
    exec(&mut reader, "BEGIN").await;
    exec(
        &mut reader,
        &format!("SELECT count(*) FROM {}", oldest.table()),
    )
    .await;

    let mut sink = sink(opener);
    let insert = async {
        tokio::time::sleep(Duration::from_millis(300)).await;
        let started = Instant::now();
        sink.write(&[stamped(5, 1, raw("coinbase", noon(TODAY)))])
            .await
            .expect("an insert beside the drop");
        started.elapsed()
    };
    let started = Instant::now();
    let (lines, waited) = tokio::join!(job.run(), insert);
    assert!(
        waited < Duration::from_millis(1_500),
        "the insert waited {waited:?}"
    );
    assert!(
        started.elapsed() < Duration::from_secs(10),
        "{:?}",
        started.elapsed()
    );
    assert!(
        lines.contains(&(
            "retention deferred".to_owned(),
            format!("Text({:?})", oldest.iso())
        )),
        "{lines:?}"
    );
    // The detach waits on the read after marking the day pending, so the
    // day is left pending, and the run detached no later day after it; the
    // loose day, which needs no detach, is dropped.
    let held = day_tables(conn).await.expect("day tables");
    assert!(held.contains(&(oldest, Held::DetachPending)), "{held:?}");
    assert!(
        !held.iter().any(|(day, _)| *day == oldest.plus(1)),
        "{held:?}"
    );
    assert!(held.contains(&(oldest.plus(2), Held::Attached)), "{held:?}");

    // Once the read ends, the next run finishes the drop.
    exec(&mut reader, "ROLLBACK").await;
    reader.close().await.expect("close the reader");
    let lines = job.run().await;
    assert!(
        lines.contains(&(
            "retention day dropped".to_owned(),
            format!("Text({:?})", oldest.iso())
        )),
        "{lines:?}"
    );
    assert!(!days(conn).await.contains(&oldest));
}

async fn yesterday_is_deleted_from_every_run_and_never_marked(
    opener: &Arc<Opener>,
    job: &Job,
    conn: &mut PgConnection,
) {
    // Yesterday made, as the job saw it then, and kraken's raw going at 1 day.
    job.on(TODAY.plus(-1)).run().await;
    job.on(TODAY);
    exec(
        conn,
        "INSERT INTO manifest_retention (venue, after_days, keep) VALUES \
         ('kraken', 0, 'all'), ('kraken', 1, 'none')",
    )
    .await;
    let yesterday = TODAY.plus(-1);
    let row = "SELECT count(*) FROM record_raw_exchange WHERE run = 8";
    let deleted = (
        "retention rows deleted".to_owned(),
        format!("Text({:?})", yesterday.iso()),
    );
    // A late row may still reach yesterday, so each run deletes again.
    for seq in 1..=2 {
        sink(opener)
            .write(&[stamped(8, seq, raw("kraken", noon(yesterday)))])
            .await
            .expect("a row");
        let lines = job.run().await;
        assert!(lines.contains(&deleted), "{lines:?}");
        assert_eq!(count(conn, row).await, 0);
        let marks = day_marks(conn).await.expect("marks");
        assert!(!marks.contains_key(&yesterday), "{marks:?}");
    }
}
