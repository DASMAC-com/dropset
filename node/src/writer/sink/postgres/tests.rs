//! The PostgreSQL sink: its words, a store that is down when it is built,
//! and, against a real PostgreSQL 18 in a Docker container, every contract
//! the writer relies on. The container test is `#[ignore]`d, so the default
//! suite skips it; `make test-postgres` runs it (docs/ci/local-versus-ci.md, "Tests
//! (Postgres)"). Its cases share one container, each under a run of its own.

use std::sync::Arc;
use std::time::Duration;

use sqlx::{Connection, PgConnection};

use super::*;
use crate::db::tests::container::{exec, start};
use crate::db::tests::password_db;
use crate::model::{Amount, MarketId, Reason, VenueId};
use crate::orca::snapshot::body::tests::{kept_copy, KEPT_BODY};
use crate::records::drops::fake::Kept;
use crate::records::drops::Drops;
use crate::records::fixtures;
use crate::records::queue::queue;
use serde_json::json;

/// A time with whole seconds and microseconds both, in this century.
const T: u64 = 1_765_000_000_123_456;

/// Every word, listed beside the variant it spells. Each match makes a new
/// variant fail the build here until it is listed.
#[test]
fn every_stored_word_is_listed() {
    for event in [NodeEvent::Started, NodeEvent::Stopped] {
        let listed = match event {
            NodeEvent::Started => "started",
            NodeEvent::Stopped => "stopped",
        };
        assert_eq!(words::event(event), listed);
    }
    for side in [Side::SellBase, Side::BuyBase] {
        let listed = match side {
            Side::SellBase => "sell_base",
            Side::BuyBase => "buy_base",
        };
        assert_eq!(words::side(side), listed);
    }
    let statuses = [
        Status::Syncing,
        Status::Live,
        Status::Excluded(Reason::ChecksumMismatch),
    ];
    for status in statuses {
        let listed = match status {
            Status::Syncing => ("syncing", None),
            Status::Live => ("live", None),
            Status::Excluded(reason) => ("excluded", Some(reason.as_str())),
        };
        assert_eq!(words::status(status), listed);
    }
    let mut hash = [0u8; 32];
    hash[0] = 0xAB;
    hash[31] = 0x0F;
    let marks = [
        (Mark::Sequence(42), "sequence:42".to_owned()),
        (Mark::Checksum(7), "checksum:7".to_owned()),
        (Mark::Slot(9), "slot:9".to_owned()),
        (
            Mark::Block {
                number: 12,
                hash,
                log_index: 3,
            },
            format!("block:12:ab{}0f:3", "00".repeat(30)),
        ),
    ];
    for (mark, listed) in marks {
        match mark {
            Mark::Sequence(_) | Mark::Checksum(_) | Mark::Slot(_) | Mark::Block { .. } => {}
        }
        assert_eq!(words::mark(mark), listed);
    }
    let kinds = [
        TaskKind::Ingest,
        TaskKind::Refresher,
        TaskKind::Writer,
        TaskKind::Sampler,
        TaskKind::Retention,
    ];
    for kind in kinds {
        let listed = match kind {
            TaskKind::Ingest => "ingest",
            TaskKind::Refresher => "refresher",
            TaskKind::Writer => "writer",
            TaskKind::Sampler => "sampler",
            TaskKind::Retention => "retention",
        };
        assert_eq!(words::task_kind(kind), listed);
    }
    for state in [
        TaskState::Running,
        TaskState::Backoff,
        TaskState::Parked,
        TaskState::Stopped,
    ] {
        let listed = match state {
            TaskState::Running => "running",
            TaskState::Backoff => "backoff",
            TaskState::Parked => "parked",
            TaskState::Stopped => "stopped",
        };
        assert_eq!(words::task_state(state), listed);
    }
    let failures = [
        TaskFailure::Config,
        TaskFailure::Auth,
        TaskFailure::Failed,
        TaskFailure::Returned,
        TaskFailure::Panicked,
    ];
    for failure in failures {
        let listed = match failure {
            TaskFailure::Config => "config",
            TaskFailure::Auth => "auth",
            TaskFailure::Failed => "failed",
            TaskFailure::Returned => "returned",
            TaskFailure::Panicked => "panicked",
        };
        assert_eq!(words::task_failure(failure), listed);
    }
    let pool = fixtures::pool();
    let listed = match pool.as_ref() {
        PoolSnapshot::Whirlpool(_) => "whirlpool",
    };
    assert_eq!(words::pool_kind(&pool), listed);
    assert_eq!((words::BOOK, words::POOL), ("book", "pool"));
}

/// A task-state record from `previous` to `state`, its failure, text and
/// location as given.
fn change(
    previous: Option<TaskState>,
    state: TaskState,
    failure: Option<TaskFailure>,
    error: Option<&str>,
    location: Option<&str>,
) -> Record {
    let Record::TaskState { task, kind, .. } = fixtures::task_state() else {
        unreachable!()
    };
    Record::TaskState {
        task,
        kind,
        previous,
        state,
        failure,
        error: error.map(str::to_owned),
        location: location.map(str::to_owned),
        failures: 1,
        at: UnixMicros(T),
    }
}

fn rows_of(record: Record) -> Result<Rows, SinkError> {
    let kind_of: KindOf = Arc::new(|_| None);
    Rows::of(&[stamped(1, 1, record)], &kind_of)
}

#[test]
fn a_failure_is_set_exactly_on_a_running_tasks_change_to_backoff_or_parked() {
    use TaskState::{Backoff, Parked, Running, Stopped};
    let states = [
        None,
        Some(Running),
        Some(Backoff),
        Some(Parked),
        Some(Stopped),
    ];
    for previous in states {
        for state in [Running, Backoff, Parked, Stopped] {
            let failed = previous == Some(Running) && matches!(state, Backoff | Parked);
            let with = rows_of(change(previous, state, Some(TaskFailure::Auth), None, None));
            let without = rows_of(change(previous, state, None, None, None));
            let case = format!("{previous:?} to {state:?}");
            assert_eq!(with.is_ok(), failed, "with a failure, {case}");
            assert_eq!(without.is_ok(), !failed, "without one, {case}");
            let refused = if failed { without } else { with };
            assert!(
                matches!(refused, Err(SinkError::Rejected(_))),
                "{case}: {:?}",
                refused.err()
            );
        }
    }
}

#[test]
fn a_location_is_set_only_with_a_panic() {
    let running = Some(TaskState::Running);
    let at = Some("node/src/ingest.rs:7:9");
    let panicked = change(
        running,
        TaskState::Backoff,
        Some(TaskFailure::Panicked),
        None,
        at,
    );
    assert!(rows_of(panicked).is_ok());
    let failed = change(
        running,
        TaskState::Backoff,
        Some(TaskFailure::Failed),
        None,
        at,
    );
    assert!(matches!(rows_of(failed), Err(SinkError::Rejected(_))));
}

#[test]
fn an_error_is_set_only_with_a_failure() {
    let running = Some(TaskState::Running);
    let text = Some("socket closed");
    let failed = change(
        running,
        TaskState::Parked,
        Some(TaskFailure::Config),
        text,
        None,
    );
    assert!(rows_of(failed).is_ok());
    let stopped = change(running, TaskState::Stopped, None, text, None);
    assert!(matches!(rows_of(stopped), Err(SinkError::Rejected(_))));
}

/// The sink, its drops kept in a queue of its own, every venue an exchange.
fn new_sink(opener: Arc<Opener>) -> (PostgresSink, RecordSender) {
    new_sink_for(opener, Some(VenueKind::Exchange))
}

/// The sink, its drops kept in a queue of its own, every venue of `kind`.
fn new_sink_for(opener: Arc<Opener>, kind: Option<VenueKind>) -> (PostgresSink, RecordSender) {
    let (records, _receiver) = queue(usize::MAX, UnixMicros(T), Arc::new(Kept::default()));
    let kind_of: KindOf = Arc::new(move |_| kind);
    (PostgresSink::new(opener, kind_of, records.clone()), records)
}

/// An opener to a port nothing listens on.
async fn down() -> Arc<Opener> {
    Arc::new(Opener::load(password_db("127.0.0.1", 1)).await)
}

#[tokio::test]
async fn a_store_down_when_built_is_unavailable_at_the_first_write() {
    // Building the sink reaches for nothing.
    let (mut sink, records) = new_sink(down().await);
    let batch = [
        stamped(1, 1, node(NodeEvent::Started)),
        stamped(1, 2, raw()),
    ];
    let answer = sink.write(&batch).await;
    assert!(
        matches!(answer, Err(SinkError::Unavailable(_))),
        "{answer:?}"
    );
    // A batch not stored notes none of its records as dropped.
    assert!(records.drops().is_empty(), "{:?}", records.drops());
    assert!(sink.conn.is_none());
}

#[tokio::test]
async fn a_batch_with_nothing_to_store_is_ok_without_connecting() {
    // The store is down, and the batch holds nothing.
    let (mut sink, records) = new_sink_for(down().await, None);
    sink.write(&[]).await.expect("nothing to store");
    assert!(records.drops().is_empty(), "{:?}", records.drops());
    assert!(sink.conn.is_none(), "connected for nothing");
}

#[tokio::test]
async fn a_task_state_is_not_noted_as_a_drop() {
    // The store is down, so the task state's batch is unavailable whole,
    // with no drop noted for it.
    let (mut sink, records) = new_sink_for(down().await, None);
    let batch = [stamped(1, 3, fixtures::task_state())];
    let answer = sink.write(&batch).await;
    assert!(
        matches!(answer, Err(SinkError::Unavailable(_))),
        "{answer:?}"
    );
    assert!(records.drops().is_empty(), "{:?}", records.drops());
}

#[tokio::test]
async fn a_record_with_no_insert_is_noted_as_a_drop_without_connecting() {
    // The store is down, and a fee rate has no insert: it is noted as a kept
    // record's drop, and nothing is stored.
    let (mut sink, records) = new_sink_for(down().await, None);
    let batch = [stamped(1, 4, fixtures::fee_rate())];
    sink.write(&batch).await.expect("nothing to store");
    let drops = records.drops();
    assert_eq!(
        (
            drops.dropped_raw,
            drops.dropped_kept,
            drops.first_seq,
            drops.last_seq
        ),
        (0, 1, 4, 4)
    );
    assert!(sink.conn.is_none(), "connected for nothing");
}

#[tokio::test]
async fn a_pool_sample_is_not_noted_as_a_drop() {
    // The store is down, so the pool sample's batch is unavailable whole,
    // with no drop noted for it.
    let (mut sink, records) = new_sink_for(down().await, None);
    let batch = [stamped(1, 4, fixtures::pool_sample())];
    let answer = sink.write(&batch).await;
    assert!(
        matches!(answer, Err(SinkError::Unavailable(_))),
        "{answer:?}"
    );
    assert!(records.drops().is_empty(), "{:?}", records.drops());
}

fn stamped(run: u64, seq: u64, record: Record) -> Stamped {
    Stamped {
        run: UnixMicros(run),
        seq,
        record,
    }
}

fn node(event: NodeEvent) -> Record {
    Record::node(event, UnixMicros(T))
}

fn market() -> MarketId {
    MarketId::parse("coinbase:SOL-USDC").unwrap()
}

fn status(status: Status, previous: Option<Status>) -> Record {
    Record::Status {
        market: market(),
        status,
        previous,
        at: UnixMicros(T + 1),
    }
}

fn print(version: Option<StateVersion>, base_decimals: u8) -> Record {
    Record::Print {
        market: market(),
        version,
        venue_time: version.map(|_| UnixMicros(T + 2)),
        received: UnixMicros(T + 3),
        side: Side::SellBase,
        amount_base: Amount(1_500_000_000),
        amount_quote: Amount(u128::from(u64::MAX) * 1_000),
        base_decimals,
        quote_decimals: 6,
        trade_id: version.map(|_| "trade-1".to_owned()),
    }
}

fn gap(first_seq: u64) -> Record {
    Record::Gap {
        dropped_raw: 3,
        dropped_kept: 1,
        dropped_bytes: 4_096,
        first_seq,
        last_seq: first_seq + 3,
        from: UnixMicros(T + 4),
        to: UnixMicros(T + 5),
    }
}

fn raw() -> Record {
    Record::Raw {
        venue: VenueId::parse("coinbase").unwrap(),
        market: Some(market()),
        received: UnixMicros(T),
        bytes: bytes::Bytes::from_static(b"{}"),
    }
}

/// A book sample whose prices and sizes pass 2^53 and `BIGINT`, so a value
/// stored as a number would not read back digit for digit.
fn sample() -> Record {
    Record::Sample {
        market: market(),
        version: StateVersion {
            generation: 3,
            count: 41,
            mark: Mark::Sequence(9_007_199_254_740_993),
        },
        at: UnixMicros(T + 6),
        venue_time: Some(UnixMicros(T + 2)),
        received: UnixMicros(T + 3),
        base_decimals: 9,
        quote_decimals: 6,
        body: SampleBody::Book {
            price_decimals: 4,
            bids: Arc::from([
                Level {
                    price: u64::MAX,
                    size: Amount(u128::MAX),
                },
                Level {
                    price: 9_007_199_254_740_993,
                    size: Amount(0),
                },
            ]),
            asks: Arc::from([]),
        },
    }
}

/// A sample of the Whirlpool whose body is kept in the repo, taken on the
/// day the test makes.
fn pool_sample() -> Record {
    let pool = Arc::new(PoolSnapshot::Whirlpool(kept_copy()));
    let mut record = fixtures::pool_sample_of(pool);
    if let Record::Sample { at, .. } = &mut record {
        *at = UnixMicros(T + 7);
    }
    record
}

/// A `TIMESTAMPTZ` column read back as whole microseconds.
macro_rules! back {
    ($column:literal) => {
        concat!("(EXTRACT(EPOCH FROM ", $column, ") * 1000000)::BIGINT")
    };
}

async fn count(conn: &mut PgConnection, table: &str, run: u64) -> i64 {
    let sql = format!("SELECT count(*) FROM {table} WHERE run = $1");
    sqlx::query_scalar(&sql)
        .bind(i64::try_from(run).unwrap())
        .fetch_one(conn)
        .await
        .unwrap_or_else(|e| panic!("{sql}: {e}"))
}

#[tokio::test]
#[ignore = "requires a Docker daemon: starts PostgreSQL 18 in a container"]
async fn the_sink_against_postgres_18() {
    let (_container, opener) = start().await;
    db::migrate(&opener).await.expect("migrate");
    let opener = Arc::new(opener);
    let mut conn = db::connect(&opener).await.expect("connect");
    // The day the raw messages are received and the samples taken on, as
    // the retention job makes it.
    let day = Day::of(UnixMicros(T));
    for (table, parent) in [
        (day.table(), "record_raw_exchange"),
        (day.sample_table(), "record_sample"),
    ] {
        exec(
            &mut conn,
            &format!(
                "CREATE TABLE {table} PARTITION OF {parent} FOR VALUES FROM ('{}') TO ('{}')",
                day.iso(),
                day.plus(1).iso()
            ),
        )
        .await;
    }

    every_kind_is_stored_field_for_field(&opener, &mut conn).await;
    a_repeated_batch_stores_once(&opener, &mut conn).await;
    a_late_gap_is_stored(&opener, &mut conn).await;
    a_bad_value_is_rejected_whole(&opener, &mut conn).await;
    a_dropped_write_stores_nothing(&opener, &mut conn).await;
    // Last: it drops a table.
    a_missing_table_is_unavailable(&opener, &mut conn).await;
}

async fn every_kind_is_stored_field_for_field(opener: &Arc<Opener>, conn: &mut PgConnection) {
    const RUN: u64 = 1;
    let version = StateVersion {
        generation: 2,
        count: 7,
        mark: Mark::Checksum(99),
    };
    let batch = [
        stamped(RUN, 1, node(NodeEvent::Started)),
        stamped(RUN, 2, status(Status::Syncing, None)),
        stamped(RUN, 3, raw()),
        stamped(
            RUN,
            4,
            status(
                Status::Excluded(Reason::Gap),
                Some(Status::Excluded(Reason::Silent)),
            ),
        ),
        stamped(RUN, 5, print(Some(version), 9)),
        stamped(RUN, 6, print(None, 0)),
        stamped(RUN, 7, gap(10)),
        stamped(RUN, 8, sample()),
        stamped(RUN, 9, fixtures::task_state()),
        stamped(RUN, 10, pool_sample()),
    ];
    let (mut sink, records) = new_sink(Arc::clone(opener));
    sink.write(&batch).await.expect("stored");

    let node: (i64, i64, String, i64, String, String) = sqlx::query_as(concat!(
        "SELECT run, seq, event, ",
        back!("at"),
        ", version, build FROM record_node WHERE run = 1"
    ))
    .fetch_one(&mut *conn)
    .await
    .expect("node row");
    let build = crate::build().to_owned();
    let version_text = env!("CARGO_PKG_VERSION").to_owned();
    assert_eq!(
        node,
        (1, 1, "started".into(), T as i64, version_text, build)
    );

    type StatusRow = (
        i64,
        String,
        String,
        Option<String>,
        Option<String>,
        Option<String>,
        i64,
    );
    let statuses: Vec<StatusRow> = sqlx::query_as(concat!(
        "SELECT seq, market, status, reason, previous, previous_reason, ",
        back!("at"),
        " FROM record_status WHERE run = 1 ORDER BY seq"
    ))
    .fetch_all(&mut *conn)
    .await
    .expect("status rows");
    let market = "coinbase:SOL-USDC".to_owned();
    let at = (T + 1) as i64;
    assert_eq!(
        statuses,
        [
            (2, market.clone(), "syncing".into(), None, None, None, at),
            (
                4,
                market.clone(),
                "excluded".into(),
                Some("gap".into()),
                Some("excluded".into()),
                Some("silent".into()),
                at
            ),
        ]
    );

    // Twelve columns, the most a tuple prints; `seq` is the order.
    type PrintRow = (
        String,
        Option<i64>,
        Option<i64>,
        Option<String>,
        Option<i64>,
        i64,
        String,
        String,
        String,
        i16,
        i16,
        Option<String>,
    );
    let prints: Vec<PrintRow> = sqlx::query_as(concat!(
        "SELECT market, version_generation, version_count, version_mark, ",
        back!("venue_time"),
        ", ",
        back!("received"),
        ", side, amount_base, amount_quote, base_decimals, quote_decimals, ",
        "trade_id FROM record_print WHERE run = 1 ORDER BY seq"
    ))
    .fetch_all(&mut *conn)
    .await
    .expect("print rows");
    let order: Vec<i64> =
        sqlx::query_scalar("SELECT seq FROM record_print WHERE run = 1 ORDER BY seq")
            .fetch_all(&mut *conn)
            .await
            .expect("print order");
    assert_eq!(order, [5, 6]);
    let quote = (u128::from(u64::MAX) * 1_000).to_string();
    let received = (T + 3) as i64;
    let row = |version: Option<(i64, i64, &str)>, venue_time, decimals, trade: Option<&str>| {
        (
            market.clone(),
            version.map(|v| v.0),
            version.map(|v| v.1),
            version.map(|v| v.2.to_owned()),
            venue_time,
            received,
            "sell_base".to_owned(),
            "1500000000".to_owned(),
            quote.clone(),
            decimals,
            6,
            trade.map(str::to_owned),
        )
    };
    assert_eq!(
        prints,
        [
            row(
                Some((2, 7, "checksum:99")),
                Some((T + 2) as i64),
                9,
                Some("trade-1")
            ),
            row(None, None, 0, None),
        ]
    );

    let gap: (i64, i64, i64, i64, i64, i64, i64, i64) = sqlx::query_as(concat!(
        "SELECT seq, dropped_raw, dropped_kept, dropped_bytes, first_seq, ",
        "last_seq, ",
        back!("dropped_from"),
        ", ",
        back!("dropped_to"),
        " FROM record_gap WHERE run = 1"
    ))
    .fetch_one(&mut *conn)
    .await
    .expect("gap row");
    assert_eq!(
        gap,
        (7, 3, 1, 4_096, 10, 13, (T + 4) as i64, (T + 5) as i64)
    );

    // The raw message goes to its day, byte for byte.
    let stored: (String, Option<String>, i64, Vec<u8>) = sqlx::query_as(concat!(
        "SELECT venue, market, ",
        back!("received"),
        ", bytes FROM record_raw_exchange WHERE run = 1"
    ))
    .fetch_one(&mut *conn)
    .await
    .expect("raw row");
    assert_eq!(
        stored,
        (
            "coinbase".into(),
            Some(market.clone()),
            T as i64,
            b"{}".to_vec()
        )
    );

    // Each sample, every column and the body digit for digit.
    type SampleRow = (
        i64,
        String,
        i64,
        i64,
        String,
        i64,
        Option<i64>,
        i64,
        i16,
        i16,
        String,
        Option<String>,
    );
    let rows: Vec<SampleRow> = {
        sqlx::query_as(concat!(
            "SELECT seq, market, version_generation, version_count, version_mark, ",
            back!("at"),
            ", ",
            back!("venue_time"),
            ", ",
            back!("received"),
            ", base_decimals, quote_decimals, shape, kind ",
            "FROM record_sample WHERE run = 1 ORDER BY seq"
        ))
        .fetch_all(&mut *conn)
        .await
        .expect("sample rows")
    };
    assert_eq!(
        rows,
        [
            (
                8,
                market.clone(),
                3,
                41,
                "sequence:9007199254740993".into(),
                (T + 6) as i64,
                Some((T + 2) as i64),
                (T + 3) as i64,
                9,
                6,
                "book".into(),
                None
            ),
            (
                10,
                fixtures::market().as_str().to_owned(),
                0,
                4,
                "slot:300".into(),
                (T + 7) as i64,
                Some(1_700_000_000_000_000),
                2_000_000,
                9,
                6,
                "pool".into(),
                Some("whirlpool".into())
            ),
        ]
    );
    let bodies: Vec<String> =
        sqlx::query_scalar("SELECT body::TEXT FROM record_sample WHERE run = 1 ORDER BY seq")
            .fetch_all(&mut *conn)
            .await
            .expect("sample bodies");
    let bodies: Vec<serde_json::Value> = bodies
        .iter()
        .map(|body| serde_json::from_str(body).expect("a JSON body"))
        .collect();
    assert_eq!(
        bodies,
        [
            json!({
                "format": 1,
                "price_decimals": 4,
                "bids": [
                    [u64::MAX.to_string(), u128::MAX.to_string()],
                    ["9007199254740993", "0"],
                ],
                "asks": [],
            }),
            serde_json::from_str(KEPT_BODY).expect("the kept body"),
        ]
    );

    let task_state: TaskStateRow = sqlx::query_as(concat!(
        "SELECT seq, task, kind, previous, state, failure, error, location, ",
        "failures, ",
        back!("at"),
        " FROM record_task_state WHERE run = 1"
    ))
    .fetch_one(&mut *conn)
    .await
    .expect("task-state row");
    assert_eq!(
        task_state,
        (
            9,
            "ingest:coinbase".into(),
            "ingest".into(),
            Some("running".into()),
            "backoff".into(),
            Some("panicked".into()),
            Some("index out of bounds".into()),
            Some("node/src/ingest.rs:7:9".into()),
            2,
            6_000
        )
    );

    // Every kind in the batch has its insert, so none is noted as a drop.
    let drops: Drops = records.drops();
    assert!(drops.is_empty(), "{drops:?}");
}

/// A `record_task_state` row as read back, `stored_at` left out.
type TaskStateRow = (
    i64,
    String,
    String,
    Option<String>,
    String,
    Option<String>,
    Option<String>,
    Option<String>,
    i64,
    i64,
);

async fn a_repeated_batch_stores_once(opener: &Arc<Opener>, conn: &mut PgConnection) {
    const RUN: u64 = 2;
    let batch = [
        stamped(RUN, 1, node(NodeEvent::Started)),
        stamped(RUN, 2, status(Status::Live, Some(Status::Syncing))),
        stamped(RUN, 3, print(None, 9)),
        stamped(RUN, 5, sample()),
        stamped(RUN, 6, fixtures::task_state()),
        stamped(RUN, 7, pool_sample()),
    ];
    let (mut sink, _records) = new_sink(Arc::clone(opener));
    sink.write(&batch).await.expect("first");
    // A write that finished keeps its connection for the next.
    assert!(sink.conn.is_some(), "the connection was not kept");
    // A new sink, as after a failed run, and the same one again.
    let (mut again, _records) = new_sink(Arc::clone(opener));
    again.write(&batch).await.expect("second");
    sink.write(&batch).await.expect("third");
    // A gap record alone, tried again as after an unanswered write.
    let gap = [stamped(RUN, 4, gap(1))];
    sink.write(&gap).await.expect("gap");
    sink.write(&gap).await.expect("gap again");
    for (table, rows) in [
        ("record_node", 1),
        ("record_status", 1),
        ("record_print", 1),
        ("record_gap", 1),
        // The book's and the pool's.
        ("record_sample", 2),
        ("record_task_state", 1),
    ] {
        assert_eq!(count(conn, table, RUN).await, rows, "{table}");
    }
}

async fn a_late_gap_is_stored(opener: &Arc<Opener>, conn: &mut PgConnection) {
    const RUN: u64 = 3;
    let (mut sink, _records) = new_sink(Arc::clone(opener));
    sink.write(&[stamped(RUN, 5, node(NodeEvent::Started))])
        .await
        .expect("records");
    // The gap carries a higher seq than records written after it.
    sink.write(&[stamped(RUN, 9, gap(2))]).await.expect("gap");
    sink.write(&[stamped(RUN, 6, node(NodeEvent::Stopped))])
        .await
        .expect("after the gap");
    assert_eq!(count(conn, "record_gap", RUN).await, 1);
    assert_eq!(count(conn, "record_node", RUN).await, 2);
}

async fn a_bad_value_is_rejected_whole(opener: &Arc<Opener>, conn: &mut PgConnection) {
    const RUN: u64 = 4;
    let (mut sink, _records) = new_sink(Arc::clone(opener));
    // 37 decimals breaks `base_decimals_range`, a class 23 refusal.
    let batch = [
        stamped(RUN, 1, node(NodeEvent::Started)),
        stamped(RUN, 2, print(None, 37)),
    ];
    let answer = sink.write(&batch).await;
    assert!(matches!(answer, Err(SinkError::Rejected(_))), "{answer:?}");
    assert!(sink.conn.is_none(), "a failed write kept its connection");
    assert_eq!(count(conn, "record_node", RUN).await, 0);
    assert_eq!(count(conn, "record_print", RUN).await, 0);
    // The sink takes the next batch.
    sink.write(&batch[..1]).await.expect("after a rejection");
    assert_eq!(count(conn, "record_node", RUN).await, 1);
}

async fn a_dropped_write_stores_nothing(opener: &Arc<Opener>, conn: &mut PgConnection) {
    const RUN: u64 = 5;
    let batch = [
        stamped(RUN, 1, node(NodeEvent::Started)),
        stamped(RUN, 2, print(None, 9)),
    ];
    // Another connection holds `record_print`, so the write waits there,
    // its node row already inserted, until it is dropped.
    let mut blocker = db::connect(opener).await.expect("blocker");
    exec(&mut blocker, "BEGIN").await;
    exec(
        &mut blocker,
        "LOCK TABLE record_print IN ACCESS EXCLUSIVE MODE",
    )
    .await;
    let (mut sink, _records) = new_sink(Arc::clone(opener));
    // A write that finishes first, so the sink holds a connection to lose.
    sink.write(&[stamped(RUN, 9, gap(1))])
        .await
        .expect("a lone gap");
    assert!(sink.conn.is_some());
    let cut = tokio::time::timeout(Duration::from_millis(500), sink.write(&batch)).await;
    assert!(cut.is_err(), "the write finished under the lock");
    assert!(sink.conn.is_none(), "a cancelled write kept its connection");
    assert_eq!(count(conn, "record_node", RUN).await, 0, "nothing stored");
    exec(&mut blocker, "ROLLBACK").await;
    blocker.close().await.expect("close the blocker");
    sink.write(&batch).await.expect("the same batch again");
    assert_eq!(count(conn, "record_node", RUN).await, 1);
    assert_eq!(count(conn, "record_print", RUN).await, 1);
}

async fn a_missing_table_is_unavailable(opener: &Arc<Opener>, conn: &mut PgConnection) {
    const RUN: u64 = 6;
    exec(conn, "DROP TABLE record_gap").await;
    let (mut sink, _records) = new_sink(Arc::clone(opener));
    let answer = sink.write(&[stamped(RUN, 1, gap(1))]).await;
    assert!(
        matches!(answer, Err(SinkError::Unavailable(_))),
        "{answer:?}"
    );
}
