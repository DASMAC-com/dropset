//! The load test: a synthetic adapter per venue instance, run by the real
//! supervisor, publishing through the real state store, its records going
//! through the real queue and writer into the counting sink. Nothing deploys
//! and nothing reaches a database; it all runs in this one test process.
//!
//! The CI pass asserts counts only. The full run, at the sustained rate for
//! a minute and then the burst, also asserts the update lag at the 99th
//! percentile, and is ignored but for `make node-load-test`, on a quiet
//! machine. See `docs/node/manifest.md`, "The load counters".
//!
//! It lives under `node/tests/` and is compiled into the binary's own test
//! build, never into the binary: the node is a binary crate, so a test
//! outside it could not reach the store, the queue or the writer.

mod synthetic;

use std::sync::{Arc, Mutex};
use std::time::Duration;

use tokio::sync::{mpsc, watch};
use tokio::time::{timeout, Instant};

use synthetic::{Phase, PhaseDone, Plan, Synthetic};

use crate::load::beat::Load;
use crate::load::histogram::Taken;
use crate::load::venue::venue_load;
use crate::logger::Line;
use crate::model::{Adapter, MarketId, UnixMicros, VenueId};
use crate::records::drops::fake::Kept;
use crate::records::queue;
use crate::records::queue::VenueKind;
use crate::settings::{Module, Modules};
use crate::state::StateStore;
use crate::supervisor::effects::fake::{Journal, Seen};
use crate::supervisor::heartbeat::Heartbeat;
use crate::supervisor::run_loop::Supervisor;
use crate::supervisor::task::{TaskContext, TaskSpec};
use crate::supervisor::{Runs, TaskId, TaskKind};
use crate::writer::run::{register_with, WriterStop};
use crate::writer::sink::CountingSink;
use crate::writer::{InHandSlot, WriterFigures, WriterParts};

// The figures the node is sized by.

/// Venue instances.
const VENUES: u64 = 8;
/// Markets on each venue instance.
const MARKETS_PER_VENUE: u64 = 5;
/// Markets across every venue instance.
const MARKETS: u64 = VENUES * MARKETS_PER_VENUE;

/// The updates a second the node holds, across every venue.
const SUSTAINED: u64 = 500;
/// The updates a second of a burst.
const BURST: u64 = 5_000;

/// The record queue's bound.
const QUEUE_BYTES: usize = 256 * 1024 * 1024;

/// The update lag the sustained rate must stay under at the 99th percentile.
const LAG_P99_MICROS: u64 = 1_000;

/// The memory the full run must stay under, the queue included.
const MEMORY_BYTES: u64 = 1_000_000_000;

/// How long a stop stage may take before the test fails.
const STAGE: Duration = Duration::from_secs(10);

/// What one run of the load leaves for the asserts.
struct Ran {
    /// Each venue's copies published, in venue order.
    published: Vec<(VenueId, u64)>,
    /// Each venue's update lag over each phase, in venue order.
    lags: Vec<(VenueId, Vec<Taken>)>,
    journal: Journal,
    /// The state store's lines.
    store_lines: Kept,
    /// The queue's drop lines.
    queue_lines: Kept,
    dropped: u64,
    restarts: u64,
    sunk: u64,
    unwritten: u64,
    overran: Vec<TaskId>,
}

impl Ran {
    /// Every count the CI pass asserts, the full run's too.
    fn assert_counts(&self) {
        assert!(self.overran.is_empty(), "overran: {:?}", self.overran);
        assert_eq!(self.restarts, 0, "a task failed");
        assert_eq!(self.dropped, 0, "records were dropped");
        assert_eq!(self.queue_lines.lines(), [], "the queue wrote a line");
        assert_eq!(self.unwritten, 0, "records were left unwritten");

        for (venue, published) in &self.published {
            let beats = self
                .journal
                .all()
                .into_iter()
                .filter_map(|(_, seen)| match seen {
                    Seen::Load(Line::HeartbeatVenue(beat)) if beat.venue == venue.as_str() => {
                        Some(beat.updates)
                    }
                    _ => None,
                });
            let counted: u64 = beats.sum();
            assert_eq!(counted, *published, "{venue}'s heartbeat updates");
        }

        // Each market goes live once and is excluded at the stop, and each
        // change is one line and one status record.
        let lines = self.store_lines.lines();
        let changes = lines
            .iter()
            .filter(|line| matches!(line, Line::MarketStatus { .. }))
            .count();
        let changes = u64::try_from(changes).unwrap();
        assert_eq!(changes, 2 * MARKETS, "status changes");

        // Every copy's raw message, each market's first status and one per
        // change, and the stop's `Node Stopped`.
        let raw: u64 = self.published.iter().map(|(_, n)| n).sum();
        let sent = raw + MARKETS + changes + 1;
        assert_eq!(self.sunk, sent, "the sink's count of the records sent");
    }
}

/// Runs `phases` across the venues, the heartbeat beating `every`.
async fn run(phases: Vec<Phase>, every: Duration) -> Ran {
    let journal = Journal::new();
    let queue_lines = Kept::default();
    let store_lines = Kept::default();
    let (records, receiver) = queue(
        QUEUE_BYTES,
        UnixMicros::now(),
        Arc::new(queue_lines.clone()),
    );

    let mut venues = vec![];
    let mut markets = vec![];
    let mut readers = vec![];
    for v in 1..=VENUES {
        let venue = VenueId::parse(&format!("coinbase-load{v}")).unwrap();
        let (load, reader) = venue_load();
        let ids: Vec<MarketId> = (1..=MARKETS_PER_VENUE)
            .map(|m| MarketId::parse(&format!("{venue}:A{m}-USD")).unwrap())
            .collect();
        markets.extend(ids.iter().map(|id| (id.clone(), load.clone())));
        readers.push((venue.clone(), reader));
        venues.push((venue, ids, load));
    }
    let store = StateStore::new(markets, records.clone(), Arc::new(store_lines.clone()));

    let writer_figures = WriterFigures::default();
    let mut effects = journal.effects();
    effects.state = Arc::new(store);
    effects.record_figures = records.figures();
    effects.writer_figures = writer_figures.clone();
    let record_figures = records.figures();
    let (supervisor, handle) = Supervisor::new(effects);
    let load = Load::new(readers, u64::try_from(QUEUE_BYTES).unwrap());
    let heartbeat = Heartbeat::new(every, Instant::now()).with_load(load);
    let mut supervisor = supervisor.with_heartbeat(heartbeat);

    let sink = CountingSink::new();
    let sunk = sink.counts();
    let sink = Mutex::new(Some(sink));
    let parts = WriterParts {
        queue: Arc::new(tokio::sync::Mutex::new(receiver)),
        records: records.clone(),
        storage: supervisor.storage_marks(),
        figures: writer_figures,
        in_hand: InHandSlot::default(),
        kind_of: Arc::new(|_| Some(VenueKind::Exchange)),
    };
    let writer = WriterStop::new(
        records.clone(),
        Arc::clone(&parts.queue),
        parts.in_hand.clone(),
    );
    let modules = Modules::of(&[Module::Ingest, Module::Record]);
    // One sink for the run: a restarted writer's new one counts nothing
    // here, which the asserts catch.
    let make_sink = move || sink.lock().unwrap().take().unwrap_or_default();
    assert!(register_with(&mut supervisor, &modules, parts, make_sink).unwrap());

    let (go, go_reader) = watch::channel(0);
    let (done, mut done_reader) = mpsc::unbounded_channel();
    let plan = Arc::new(Plan {
        venues: VENUES,
        phases: phases.clone(),
        records,
        go: go_reader,
        done,
    });
    for (venue, ids, _) in &venues {
        let adapter = (venue.clone(), ids.clone(), Arc::clone(&plan));
        let spec = TaskSpec::new(
            TaskId::ingest_venue(venue),
            TaskKind::Ingest,
            ids.clone(),
            Runs::Forever,
            move |ctx: TaskContext| {
                let (venue, markets, plan) = adapter.clone();
                Synthetic {
                    venue,
                    markets,
                    plan,
                }
                .run(ctx)
            },
        );
        supervisor.register(spec).unwrap();
    }
    drop(plan);
    tokio::spawn(supervisor.run());

    // Each phase, then each venue's lag over it, read while none publishes.
    let total: u64 = phases.iter().map(|phase| phase.secs).sum();
    let limit = Duration::from_secs(total + 30);
    let mut published = vec![0; venues.len()];
    let mut so_far: Vec<Taken> = vec![Taken::default(); venues.len()];
    let mut lags: Vec<Vec<Taken>> = vec![vec![]; venues.len()];
    for index in 0..phases.len() {
        for _ in 0..venues.len() {
            let PhaseDone {
                venue,
                phase,
                published: n,
            } = timeout(limit, done_reader.recv()).await.unwrap().unwrap();
            assert_eq!(phase, index, "{venue} ran ahead");
            let at = venues.iter().position(|(id, _, _)| *id == venue).unwrap();
            published[at] = n;
        }
        for (at, (_, _, load)) in venues.iter().enumerate() {
            let now = load.update_lag_so_far();
            lags[at].push(now.since(&so_far[at]));
            so_far[at] = now;
        }
        go.send(index + 1).unwrap();
    }

    // The stop, as the node's: the adapters, then the writer once the queue
    // is closed. A beat begun after the last publish counts the last of it;
    // its venue lines follow its `heartbeat` line, so the wait is for the
    // venue lines of every beat begun so far and of one more, each beat
    // writing one per venue.
    let mut overran = handle.stage(&[TaskKind::Ingest], STAGE).await;
    let is_beat = |seen: &Seen| matches!(seen, Seen::Beat(_));
    let is_venue_line = |seen: &Seen| matches!(seen, Seen::Load(Line::HeartbeatVenue(_)));
    let begun = journal
        .all()
        .iter()
        .filter(|(_, seen)| is_beat(seen))
        .count();
    let lines = usize::try_from(VENUES).unwrap() * (begun + 1);
    timeout(STAGE, journal.until(lines, is_venue_line))
        .await
        .unwrap();
    writer.close();
    overran.extend(handle.stage(&[TaskKind::Writer], STAGE).await);

    let ids = venues.iter().map(|(id, _, _)| id.clone());
    Ran {
        published: ids.clone().zip(published).collect(),
        lags: ids.zip(lags).collect(),
        dropped: record_figures.read().dropped_total,
        restarts: handle.counts().restarts,
        sunk: sunk.records(),
        unwritten: writer.unwritten().await,
        journal,
        store_lines,
        queue_lines,
        overran,
    }
}

#[tokio::test(flavor = "multi_thread")]
async fn the_ci_pass_drops_nothing_and_counts_every_update_and_record() {
    let phases = vec![Phase {
        rate: SUSTAINED,
        secs: 2,
    }];
    let ran = run(phases, Duration::from_millis(250)).await;
    ran.assert_counts();
}

/// `make node-load-test`: the sustained minute and the burst, on a quiet
/// machine. A figure that fails is reported, never tuned here.
#[tokio::test(flavor = "multi_thread")]
#[ignore = "the full run: a minute and more, run by `make node-load-test`"]
async fn the_full_run_holds_the_sustained_lag_and_reports_the_burst() {
    let phases = vec![
        Phase {
            rate: SUSTAINED,
            secs: 60,
        },
        Phase {
            rate: BURST,
            secs: 10,
        },
    ];
    let ran = run(phases, Duration::from_secs(1)).await;
    ran.assert_counts();

    let mut slow = vec![];
    for (venue, lags) in &ran.lags {
        let sustained = lags[0].p99_micros().unwrap();
        let burst = lags[1].p99_micros().unwrap();
        println!("{venue}: update lag p99 {sustained} us sustained, {burst} us in the burst");
        // The histogram reads a bucket's top, at most about a fifth above the
        // true value, so passing here is passing the figure.
        if sustained >= LAG_P99_MICROS {
            slow.push(venue.clone());
        }
    }
    match peak_memory() {
        Some(bytes) => {
            println!("peak memory: {bytes} bytes");
            assert!(bytes < MEMORY_BYTES, "peak memory {bytes} bytes");
        }
        None => println!("peak memory: not read on this platform"),
    }
    assert_eq!(slow, [], "over {LAG_P99_MICROS} us at the 99th percentile");
}

/// The process's peak resident memory, read on Linux only.
fn peak_memory() -> Option<u64> {
    if !cfg!(target_os = "linux") {
        return None;
    }
    let status = std::fs::read_to_string("/proc/self/status").ok()?;
    let line = status.lines().find(|line| line.starts_with("VmHWM:"))?;
    let kib: u64 = line.split_whitespace().nth(1)?.parse().ok()?;
    Some(kib * 1024)
}
