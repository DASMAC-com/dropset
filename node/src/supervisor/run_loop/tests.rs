//! The loop against fake tasks. Every timing test but the blocked-worker
//! one runs on the runtime's paused clock, so a wait takes no real time
//! and lands exactly on its deadline.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use tokio::time::Instant;

use super::*;
use crate::model::{MarketId, Reason, Status};
use crate::supervisor::effects::fake::{Journal, Seen};
use crate::supervisor::panic_hook::{self, child};
use crate::supervisor::task::current_task;
use crate::supervisor::transition::LogLine;
use crate::supervisor::{ErrorKind, Runs};
use crate::writer::signal::fake::{at, START};
use crate::writer::Storage;

const SECOND: Duration = Duration::from_secs(1);

/// What one run of a fake task does.
#[derive(Clone)]
enum Act {
    Fail(AdapterError),
    Panic,
    /// Panics in `run`, before a future exists.
    PanicInRun,
    ReturnOk,
    /// Runs this long, then fails.
    FailAfter(Duration),
    /// Waits for its stop, then returns this.
    UntilStop(Result<(), AdapterError>),
    /// Ignores its stop and waits on a timer for good.
    IgnoreStop,
    /// Waits for its stop, then takes this long to return `Ok`.
    StopAfter(Duration),
    /// Waits for its stop, then panics.
    PanicOnStop,
}

fn failed(text: &str) -> Act {
    Act::Fail(AdapterError::Failed(text.into()))
}

fn ingest(name: &str) -> TaskId {
    TaskId::new(TaskKind::Ingest, Some(name)).unwrap()
}

/// The one market an ingest task owns, on the venue its name is; none for
/// a task with no name.
fn market_of(id: &TaskId) -> Option<MarketId> {
    let (_, venue) = id.as_str().split_once(':')?;
    MarketId::parse(&format!("{venue}:BTC-USD"))
}

/// A task whose n-th run does `acts[n]`, and the last act after that.
fn fake(journal: &Journal, id: &TaskId, runs: Runs, acts: Vec<Act>) -> TaskSpec {
    let journal = journal.clone();
    let count = AtomicUsize::new(0);
    let markets = market_of(id).into_iter().collect();
    let kind = if id.as_str() == "writer" {
        TaskKind::Writer
    } else {
        TaskKind::Ingest
    };
    TaskSpec::new(id.clone(), kind, markets, runs, move |context| {
        let n = count.fetch_add(1, Ordering::Relaxed);
        let act = acts[n.min(acts.len() - 1)].clone();
        journal.push(Seen::Ran(context.id.clone()));
        assert!(!matches!(act, Act::PanicInRun), "panicked in run");
        async move {
            match act {
                Act::Fail(error) => Err(error),
                Act::Panic => panic!("panicked in the future"),
                Act::ReturnOk | Act::PanicInRun => Ok(()),
                Act::FailAfter(ran_for) => {
                    tokio::time::sleep(ran_for).await;
                    Err(AdapterError::Failed("late".into()))
                }
                Act::UntilStop(result) => {
                    context.stop.wait().await;
                    result
                }
                Act::IgnoreStop => loop {
                    tokio::time::sleep(Duration::from_secs(3_600)).await;
                },
                Act::StopAfter(ending) => {
                    context.stop.wait().await;
                    tokio::time::sleep(ending).await;
                    Ok(())
                }
                Act::PanicOnStop => {
                    context.stop.wait().await;
                    panic!("panicked at the stop")
                }
            }
        }
    })
}

fn forever(journal: &Journal, id: &TaskId, acts: Vec<Act>) -> TaskSpec {
    fake(journal, id, Runs::Forever, acts)
}

/// Spawns a loop over `specs` with no random part in any wait.
fn start(journal: &Journal, specs: Vec<TaskSpec>) -> Handle {
    start_over(journal.effects(), specs)
}

/// `start`, over a store of the specs' markets whose status lines the
/// journal sees.
fn start_watched(journal: &Journal, specs: Vec<TaskSpec>) -> Handle {
    let markets: Vec<MarketId> = specs.iter().flat_map(|s| s.markets.clone()).collect();
    start_over(journal.effects_over(&markets), specs)
}

fn start_over(effects: Effects, specs: Vec<TaskSpec>) -> Handle {
    let (mut supervisor, handle) = Supervisor::with_random(effects, || 0);
    for spec in specs {
        supervisor.register(spec).unwrap();
    }
    tokio::spawn(supervisor.run());
    handle
}

fn line(id: &TaskId, line: LogLine, error: Option<&str>, wait: Option<Duration>) -> Seen {
    Seen::Line(TaskLine {
        id: id.clone(),
        line,
        error: error.map(str::to_owned),
        wait,
        panic: None,
    })
}

/// The store's exclusion of `id`'s market as the task's run ended.
fn disconnected(id: &TaskId) -> Seen {
    let market = market_of(id).unwrap();
    Seen::Status(market, Status::Excluded(Reason::Disconnected))
}

fn is_excluded(seen: &Seen) -> bool {
    matches!(seen, Seen::Status(_, Status::Excluded(_)))
}

fn is_ran(seen: &Seen) -> bool {
    matches!(seen, Seen::Ran(_))
}

fn is_line(seen: &Seen) -> bool {
    matches!(seen, Seen::Line(_))
}

/// Everything but the records, which have their own test.
fn effects(journal: &Journal) -> Vec<Seen> {
    let all = journal.all().into_iter().map(|(_, seen)| seen);
    all.filter(|seen| !matches!(seen, Seen::Record(_)))
        .collect()
}

fn lines(journal: &Journal) -> Vec<LogLine> {
    let all = journal.all().into_iter();
    all.filter_map(|(_, seen)| match seen {
        Seen::Line(line) => Some(line.line),
        _ => None,
    })
    .collect()
}

fn records(journal: &Journal) -> Vec<TaskStateRecord> {
    let all = journal.all().into_iter();
    all.filter_map(|(_, seen)| match seen {
        Seen::Record(record) => Some(record),
        _ => None,
    })
    .collect()
}

fn times(journal: &Journal, matches: impl Fn(&Seen) -> bool) -> Vec<Instant> {
    let all = journal.all().into_iter();
    all.filter(|(_, seen)| matches(seen))
        .map(|(at, _)| at)
        .collect()
}

#[tokio::test(start_paused = true)]
async fn an_error_excludes_markets_then_logs_then_restarts_after_the_wait() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let acts = vec![failed("socket closed"), Act::UntilStop(Ok(()))];
    start_watched(&journal, vec![forever(&journal, &id, acts)]);
    journal.until(2, is_ran).await;

    let failure = LogLine::Failed {
        error_kind: ErrorKind::Failed,
        failures: 1,
    };
    let restarted = LogLine::Restarted { failures: 1 };
    let expected = [
        Seen::Ran(id.clone()),
        disconnected(&id),
        line(&id, failure, Some("socket closed"), Some(SECOND)),
        line(&id, restarted, None, None),
        Seen::Ran(id.clone()),
    ];
    assert_eq!(effects(&journal), expected);
    let runs = times(&journal, is_ran);
    assert_eq!(runs[1] - runs[0], SECOND);
}

#[tokio::test(start_paused = true)]
async fn a_panic_is_a_failure_and_the_supervisor_keeps_running() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let acts = vec![Act::Panic, Act::PanicInRun, Act::UntilStop(Ok(()))];
    start_watched(&journal, vec![forever(&journal, &id, acts)]);
    journal.until(3, is_ran).await;

    use LogLine::{Panicked, Restarted};
    let expected = [
        Panicked { failures: 1 },
        Restarted { failures: 1 },
        Panicked { failures: 2 },
        Restarted { failures: 2 },
    ];
    assert_eq!(lines(&journal), expected);
    // No run republished the market, so the second panic finds it still
    // excluded and leaves it so.
    let excluded = effects(&journal);
    let excluded: Vec<&Seen> = excluded.iter().filter(|s| is_excluded(s)).collect();
    assert_eq!(excluded, [&disconnected(&id)]);
    let runs = times(&journal, is_ran);
    assert_eq!(runs[2] - runs[1], 2 * SECOND, "the second wait doubles");
    // Each panic's record says so; with no hook there is no note.
    use TaskState::{Backoff, Running};
    let panics: Vec<_> = records(&journal)
        .into_iter()
        .filter(|r| r.to == Backoff)
        .map(|r| (r.from, r.failure, r.error, r.panic, r.failures))
        .collect();
    let panicked = Some(TaskFailure::Panicked);
    let expected = [
        (Some(Running), panicked, None, None, 1),
        (Some(Running), panicked, None, None, 2),
    ];
    assert_eq!(panics, expected);
}

#[tokio::test(start_paused = true)]
async fn config_and_auth_park_with_their_failure_on_the_record() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let acts = vec![
        Act::Fail(AdapterError::Config("bad product".into())),
        Act::UntilStop(Ok(())),
    ];
    start(&journal, vec![forever(&journal, &id, acts)]);
    journal.until(1, is_line).await;
    let last = records(&journal).pop().unwrap();
    assert_eq!(
        (last.from, last.to, last.failure, last.error.as_deref()),
        (
            Some(TaskState::Running),
            TaskState::Parked,
            Some(TaskFailure::Config),
            Some("bad product")
        )
    );
}

#[test]
fn with_the_hook_a_panic_is_one_line_with_where_and_why() {
    child::run(&child::name(module_path!(), "panic_line_child"));
}

#[tokio::test(start_paused = true)]
#[ignore = "run in its own process by the test above"]
async fn panic_line_child() {
    if !child::is_child() {
        return;
    }
    let journal = Journal::new();
    let scrub = |text: &str| text.replace("future", "[scrubbed]");
    panic_hook::install(Box::new(journal.clone()), scrub);
    let id = ingest("kraken");
    let acts = vec![Act::Panic, Act::UntilStop(Ok(()))];
    start(&journal, vec![forever(&journal, &id, acts)]);
    journal.until(2, is_ran).await;
    // Rust's own hook again, so a failed assertion below says why.
    drop(std::panic::take_hook());

    let seen = effects(&journal);
    assert!(
        !seen.iter().any(|s| matches!(s, Seen::Fatal(_))),
        "{seen:?}"
    );
    let panicked: Vec<&TaskLine> = seen
        .iter()
        .filter_map(|s| match s {
            Seen::Line(line) if matches!(line.line, LogLine::Panicked { .. }) => Some(line),
            _ => None,
        })
        .collect();
    let [line] = panicked.as_slice() else {
        panic!("not one panicked line: {seen:?}");
    };
    assert_eq!(line.line, LogLine::Panicked { failures: 1 });
    assert_eq!(line.wait, Some(SECOND));
    let note = line.panic.as_ref().unwrap();
    assert_eq!(note.message, "panicked in the [scrubbed]");
    let location = note.location.as_ref().unwrap();
    assert_eq!(location.file, file!());
    assert!(location.line > 0 && location.column > 0);
    // The record carries the same note as the line.
    let record = records(&journal)
        .into_iter()
        .find(|r| r.to == TaskState::Backoff)
        .unwrap();
    assert_eq!(record.failure, Some(TaskFailure::Panicked));
    assert_eq!(record.panic.as_ref(), Some(note));
}

#[tokio::test(start_paused = true)]
async fn a_quiet_return_is_a_failure_unless_the_task_runs_once() {
    let journal = Journal::new();
    let forever_id = ingest("kraken");
    let once_id = ingest("coinbase");
    let specs = vec![
        forever(
            &journal,
            &forever_id,
            vec![Act::ReturnOk, Act::UntilStop(Ok(()))],
        ),
        fake(&journal, &once_id, Runs::Once, vec![Act::ReturnOk]),
    ];
    start_watched(&journal, specs);
    journal.until(3, is_ran).await;

    let returned = LogLine::Failed {
        error_kind: ErrorKind::Returned,
        failures: 1,
    };
    let seen = effects(&journal);
    assert!(seen.contains(&line(&forever_id, returned, None, Some(SECOND))));
    assert!(seen.contains(&line(&once_id, LogLine::Finished, None, None)));
    let quiet = records(&journal)
        .into_iter()
        .find(|r| r.id == forever_id && r.to == TaskState::Backoff);
    assert_eq!(quiet.unwrap().failure, Some(TaskFailure::Returned));
    let once = records(&journal).into_iter().filter(|r| r.id == once_id);
    let once: Vec<_> = once.map(|r| (r.from, r.to)).collect();
    use TaskState::{Running, Stopped};
    assert_eq!(once, [(None, Running), (Some(Running), Stopped)]);
    assert!(
        seen.contains(&disconnected(&once_id)),
        "the store excludes on every ending, a finish included"
    );
}

#[tokio::test(start_paused = true)]
async fn config_and_auth_park_until_the_retry_call() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let acts = vec![
        Act::Fail(AdapterError::Config("bad product".into())),
        Act::Fail(AdapterError::Auth("key refused".into())),
        Act::UntilStop(Ok(())),
    ];
    let handle = start(&journal, vec![forever(&journal, &id, acts)]);
    journal.until(1, is_line).await;
    tokio::time::sleep(Duration::from_secs(3_600)).await;
    assert_eq!(times(&journal, is_ran).len(), 1, "nothing restarts it");
    assert_eq!(handle.counts().parked, 1);

    let retried = handle.apply(Plan::default()).await.unwrap();
    assert_eq!(retried.retried, std::slice::from_ref(&id));
    journal.until(3, is_line).await;
    handle.apply(Plan::default()).await.unwrap();
    journal.until(3, is_ran).await;

    // The retry sets the failures in a row to zero.
    let expected = [
        LogLine::Parked {
            error_kind: ErrorKind::Config,
            failures: 1,
        },
        LogLine::Restarted { failures: 0 },
        LogLine::Parked {
            error_kind: ErrorKind::Auth,
            failures: 1,
        },
        LogLine::Restarted { failures: 0 },
    ];
    assert_eq!(lines(&journal), expected);
    let parked = line(&id, expected[0], Some("bad product"), None);
    assert!(effects(&journal).contains(&parked), "a park has no wait");
    assert_eq!(handle.counts().running, 1);
}

#[tokio::test(start_paused = true)]
async fn after_a_stop_an_error_ending_is_silent() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let acts = vec![Act::UntilStop(Err(AdapterError::Failed(
        "torn down".into(),
    )))];
    let handle = start(&journal, vec![forever(&journal, &id, acts)]);
    journal.until(1, is_ran).await;

    let aborted = handle.stage(&[TaskKind::Ingest], 5 * SECOND).await;
    assert_eq!(aborted, Vec::<TaskId>::new());
    assert_eq!(effects(&journal), [Seen::Ran(id)], "no market, no line");
    let last = records(&journal).pop().unwrap();
    assert_eq!(
        (last.from, last.to),
        (Some(TaskState::Running), TaskState::Stopped)
    );
    assert_eq!(
        (last.failure, last.error, last.panic),
        (None, None, None),
        "nor any text"
    );
    assert_eq!(handle.counts(), Counts::default());
}

#[tokio::test(start_paused = true)]
async fn after_a_stop_a_panic_ending_carries_no_failure() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let handle = start(
        &journal,
        vec![forever(&journal, &id, vec![Act::PanicOnStop])],
    );
    journal.until(1, is_ran).await;

    handle.stage(&[TaskKind::Ingest], 5 * SECOND).await;
    assert!(lines(&journal).is_empty(), "no panic line");
    let last = records(&journal).pop().unwrap();
    assert_eq!(
        (last.from, last.to, last.failure, last.error, last.panic),
        (
            Some(TaskState::Running),
            TaskState::Stopped,
            None,
            None,
            None
        )
    );
}

#[tokio::test(start_paused = true)]
async fn the_stage_call_aborts_and_names_a_task_that_ignores_its_stop() {
    let journal = Journal::new();
    let polite = ingest("kraken");
    let stubborn = ingest("coinbase");
    let writer = TaskId::new(TaskKind::Writer, None).unwrap();
    let writer_spec = forever(&journal, &writer, vec![Act::IgnoreStop]);
    let specs = vec![
        forever(&journal, &polite, vec![Act::UntilStop(Ok(()))]),
        forever(&journal, &stubborn, vec![Act::IgnoreStop]),
        writer_spec,
    ];
    let handle = start(&journal, specs);
    journal.until(3, is_ran).await;

    let asked = Instant::now();
    let aborted = handle.stage(&[TaskKind::Ingest], 5 * SECOND).await;
    assert_eq!(aborted, std::slice::from_ref(&stubborn));
    assert_eq!(Instant::now() - asked, 5 * SECOND);

    let stopped = |s: &Seen| matches!(s, Seen::Record(r) if r.to == TaskState::Stopped);
    journal.until(2, stopped).await;
    assert!(lines(&journal).is_empty(), "an abort is not a failure");
    let mut stops = records(&journal)
        .into_iter()
        .filter(|r| r.to == TaskState::Stopped);
    assert!(stops.all(|r| r.error.is_none()), "nor any text");
    let counts = handle.counts();
    assert_eq!(
        (counts.running, counts.backoff),
        (1, 0),
        "the writer runs on"
    );
}

#[tokio::test(start_paused = true)]
async fn one_record_per_transition_names_both_states() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let acts = vec![failed("socket closed"), Act::UntilStop(Ok(()))];
    let handle = start(&journal, vec![forever(&journal, &id, acts)]);
    journal.until(2, is_ran).await;
    handle.stage(&[TaskKind::Ingest], SECOND).await;

    use TaskState::{Backoff, Running, Stopped};
    let seen: Vec<_> = records(&journal)
        .into_iter()
        .map(|r| (r.from, r.to, r.failure, r.error, r.failures))
        .collect();
    let error = Some("socket closed".to_owned());
    let expected = [
        (None, Running, None, None, 0),
        (Some(Running), Backoff, Some(TaskFailure::Failed), error, 1),
        (Some(Backoff), Running, None, None, 1),
        (Some(Running), Stopped, None, None, 1),
    ];
    assert_eq!(seen, expected);
    assert!(records(&journal)
        .iter()
        .all(|r| r.kind == TaskKind::Ingest && r.id == id));
}

#[tokio::test(start_paused = true)]
async fn a_stop_during_the_wait_ends_it_at_once() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let handle = start(&journal, vec![forever(&journal, &id, vec![failed("x")])]);
    journal.until(1, is_line).await;
    assert_eq!(handle.counts().backoff, 1);

    let asked = Instant::now();
    // A deadline too far to add to the clock is taken, not a panic.
    let stage = handle.stage(&[TaskKind::Ingest], Duration::MAX);
    assert!(stage.await.is_empty());
    assert_eq!(Instant::now(), asked);
    tokio::time::sleep(Duration::from_secs(60)).await;
    assert_eq!(times(&journal, is_ran).len(), 1, "the restart was dropped");
    let last = records(&journal).pop().unwrap();
    assert_eq!(
        (last.from, last.to),
        (Some(TaskState::Backoff), TaskState::Stopped)
    );
    assert_eq!(handle.counts(), Counts::default());
}

#[tokio::test(start_paused = true)]
async fn once_the_stop_begins_nothing_restarts_and_no_task_is_told() {
    let journal = Journal::new();
    let waiting = ingest("kraken");
    let failing = ingest("coinbase");
    let polite = ingest("binance");
    let specs = vec![
        forever(&journal, &waiting, vec![failed("x")]),
        forever(&journal, &failing, vec![Act::FailAfter(SECOND)]),
        forever(&journal, &polite, vec![Act::UntilStop(Ok(()))]),
    ];
    let handle = start(&journal, specs);
    journal.until(1, is_line).await;
    assert_eq!(handle.counts().backoff, 1);
    let before = lines(&journal);

    handle.begin_stop().await;
    tokio::time::sleep(60 * SECOND).await;
    assert_eq!(times(&journal, is_ran).len(), 3, "nothing restarted");
    assert_eq!(lines(&journal), before, "the failure after it is silent");
    let counts = handle.counts();
    assert_eq!(
        (counts.running, counts.backoff, counts.parked),
        (1, 0, 0),
        "the polite task runs on, never told to stop"
    );
    assert!(handle.stage(&[TaskKind::Ingest], SECOND).await.is_empty());
    assert_eq!(handle.counts(), Counts::default());
}

#[tokio::test(start_paused = true)]
async fn a_run_of_two_minutes_resets_the_count() {
    let journal = Journal::new();
    let long = ingest("kraken");
    let short = ingest("coinbase");
    let acts = |ran_for| vec![failed("x"), Act::FailAfter(ran_for), Act::UntilStop(Ok(()))];
    let specs = vec![
        forever(&journal, &long, acts(Duration::from_secs(120))),
        forever(&journal, &short, acts(Duration::from_secs(119))),
    ];
    start(&journal, specs);
    journal.until(6, is_ran).await;

    let second_failure = |id: &TaskId| {
        let mut failures = effects(&journal).into_iter().filter_map(|seen| match seen {
            Seen::Line(TaskLine {
                id: line_id,
                line: LogLine::Failed { failures, .. },
                ..
            }) if line_id == *id => Some(failures),
            _ => None,
        });
        failures.next_back().unwrap()
    };
    assert_eq!(second_failure(&long), 1);
    assert_eq!(second_failure(&short), 2);
}

#[tokio::test(start_paused = true)]
async fn counts_follow_every_state_and_restart() {
    let journal = Journal::new();
    let specs = vec![
        forever(&journal, &ingest("a"), vec![Act::UntilStop(Ok(()))]),
        forever(
            &journal,
            &ingest("b"),
            vec![failed("x"), Act::UntilStop(Ok(()))],
        ),
        forever(
            &journal,
            &ingest("c"),
            vec![Act::Fail(AdapterError::Auth("no".into()))],
        ),
    ];
    let handle = start(&journal, specs);
    journal.until(2, is_line).await;
    let counts = Counts {
        running: 1,
        backoff: 1,
        parked: 1,
        restarts: 0,
    };
    assert_eq!(handle.counts(), counts);

    journal.until(4, is_ran).await;
    let counts = Counts {
        running: 2,
        backoff: 0,
        parked: 1,
        restarts: 1,
    };
    assert_eq!(handle.counts(), counts);
}

#[test]
fn a_second_task_with_the_same_id_is_refused() {
    let journal = Journal::new();
    let (mut supervisor, _handle) = Supervisor::new(journal.effects());
    let id = ingest("kraken");
    supervisor
        .register(forever(&journal, &id, vec![Act::ReturnOk]))
        .unwrap();
    let again = supervisor.register(forever(&journal, &id, vec![Act::ReturnOk]));
    assert_eq!(again, Err(RegisterError::Duplicate(id)));
    let text = again.unwrap_err().to_string();
    assert_eq!(text, "task id ingest:kraken is registered twice");
}

#[test]
fn a_spec_whose_kind_is_not_its_ids_is_refused() {
    let journal = Journal::new();
    let (mut supervisor, _handle) = Supervisor::new(journal.effects());
    // `ingestion:x` only starts with the kind's text; it is not of it.
    for text in ["writer", "ingestion:x"] {
        let mut spec = forever(&journal, &ingest("kraken"), vec![Act::ReturnOk]);
        spec.id = TaskId(text.into());
        let refused = supervisor.register(spec);
        assert_eq!(
            refused,
            Err(RegisterError::KindMismatch(
                TaskId(text.into()),
                TaskKind::Ingest
            ))
        );
    }
    let text = RegisterError::KindMismatch(ingest("a"), TaskKind::Writer).to_string();
    assert_eq!(text, "task id ingest:a is not of kind writer");
}

#[tokio::test(start_paused = true)]
async fn the_random_part_reaches_the_wait() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let (mut supervisor, _handle) = Supervisor::with_random(journal.effects(), || u32::MAX);
    let acts = vec![failed("x"), Act::UntilStop(Ok(()))];
    supervisor.register(forever(&journal, &id, acts)).unwrap();
    tokio::spawn(supervisor.run());
    journal.until(2, is_ran).await;
    let runs = times(&journal, is_ran);
    assert_eq!(runs[1] - runs[0], Duration::from_millis(1_250));
}

#[tokio::test(start_paused = true)]
async fn every_run_sees_its_own_task_id() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let spec = TaskSpec::new(id.clone(), TaskKind::Ingest, vec![], Runs::Forever, |_| {
        let in_run = current_task().unwrap();
        async move {
            let in_future = current_task().unwrap();
            Err(AdapterError::Failed(format!("{in_run} {in_future}")))
        }
    });
    start(&journal, vec![spec]);
    journal.until(1, is_line).await;
    let line = line(
        &id,
        LogLine::Failed {
            error_kind: ErrorKind::Failed,
            failures: 1,
        },
        Some("ingest:kraken ingest:kraken"),
        Some(SECOND),
    );
    assert_eq!(effects(&journal), [line]);
    assert_eq!(current_task(), None);
}

#[tokio::test(start_paused = true)]
async fn the_loop_returns_once_every_handle_is_gone_and_nothing_runs() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let (mut supervisor, handle) = Supervisor::with_random(journal.effects(), || 0);
    let acts = vec![Act::Fail(AdapterError::Config("bad".into()))];
    supervisor.register(forever(&journal, &id, acts)).unwrap();
    drop(handle);
    supervisor.run().await;
    assert_eq!(lines(&journal).len(), 1, "it returned once the task parked");
}

/// The spec reads the worker threads as what drives the timers. With
/// every worker blocked, a restart due must wait until one is free; the
/// heartbeat design leans on the same reading.
///
/// The restart's wait is drawn on the loop's own thread, off the workers,
/// before its due time is read from the clock: the draw holds there until
/// both blockers hold their workers, so the wait starts only then, however
/// late either was scheduled.
#[test]
fn with_every_worker_blocked_no_restart_fires() {
    const BLOCKED: Duration = Duration::from_secs(2);
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_time()
        .build()
        .unwrap();
    runtime.block_on(async {
        let journal = Journal::new();
        let flaky = ingest("kraken");
        let failed_line = |seen: &Seen| {
            matches!(
                seen,
                Seen::Line(TaskLine {
                    line: LogLine::Failed { .. },
                    ..
                })
            )
        };
        // Opened by the draw, woken from off the workers, so neither
        // blocker waits in a slot another worker cannot take it from.
        let (drawn_tx, _) = tokio::sync::watch::channel(false);
        // The draw and both blockers: all three pass only together.
        let holding = Arc::new(std::sync::Barrier::new(3));
        let blocker = |kind| {
            let drawn_rx = drawn_tx.subscribe();
            let holding = Arc::clone(&holding);
            let id = TaskId::new(kind, None).unwrap();
            TaskSpec::new(id, kind, vec![], Runs::Forever, move |context| {
                let mut drawn_rx = drawn_rx.clone();
                let holding = Arc::clone(&holding);
                async move {
                    drawn_rx.wait_for(|drawn| *drawn).await.unwrap();
                    holding.wait();
                    std::thread::sleep(BLOCKED);
                    context.stop.wait().await;
                    Ok(())
                }
            })
        };
        let specs = vec![
            forever(&journal, &flaky, vec![failed("x"), Act::UntilStop(Ok(()))]),
            blocker(TaskKind::Writer),
            blocker(TaskKind::Sampler),
        ];
        let mut drawn = false;
        let draw = move || {
            if !std::mem::replace(&mut drawn, true) {
                drawn_tx.send_replace(true);
                holding.wait();
            }
            0
        };
        let (mut supervisor, _handle) = Supervisor::with_random(journal.effects(), draw);
        for spec in specs {
            supervisor.register(spec).unwrap();
        }
        let restarted = |seen: &Seen| {
            matches!(
                seen,
                Seen::Line(TaskLine {
                    line: LogLine::Restarted { .. },
                    ..
                })
            )
        };
        tokio::select! {
            () = supervisor.run() => panic!("the loop ended"),
            () = journal.until(1, restarted) => {}
        }
        let failed_at = times(&journal, failed_line)[0];
        let restarted_at = times(&journal, restarted)[0];
        let waited = restarted_at - failed_at;
        assert!(waited >= BLOCKED - Duration::from_millis(100), "{waited:?}");
    });
}

fn is_beat(seen: &Seen) -> bool {
    matches!(seen, Seen::Beat(_))
}

fn beats(journal: &Journal) -> Vec<crate::logger::Beat> {
    effects(journal)
        .into_iter()
        .filter_map(|seen| match seen {
            Seen::Beat(beat) => Some(beat),
            _ => None,
        })
        .collect()
}

/// The supervisor with a heartbeat every `every`, counted from now.
fn beating(journal: &Journal, every: Duration) -> (Supervisor, Handle) {
    let (supervisor, handle) = Supervisor::with_random(journal.effects(), || 0);
    let heartbeat = Heartbeat::new(every, Instant::now());
    (supervisor.with_heartbeat(heartbeat), handle)
}

#[tokio::test(start_paused = true)]
async fn beat_zero_is_the_loops_first_act_then_one_per_interval() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let (mut supervisor, _handle) = beating(&journal, SECOND);
    supervisor
        .register(forever(&journal, &id, vec![Act::UntilStop(Ok(()))]))
        .unwrap();
    let started = Instant::now();
    tokio::spawn(supervisor.run());
    journal.until(3, is_beat).await;

    let all = effects(&journal);
    assert!(is_beat(&all[0]), "first: {all:?}");
    assert!(is_ran(&all[1]), "then the task starts: {all:?}");
    let at: Vec<Duration> = times(&journal, is_beat)
        .into_iter()
        .map(|at| at - started)
        .collect();
    assert_eq!(at, [Duration::ZERO, SECOND, 2 * SECOND]);
    let numbers: Vec<u64> = beats(&journal).iter().map(|beat| beat.n).collect();
    assert_eq!(numbers, [0, 1, 2]);
    // The task started after beat 0, so only the later beats count it.
    let running: Vec<u64> = beats(&journal).iter().map(|beat| beat.running).collect();
    assert_eq!(running, [0, 1, 1]);
}

#[tokio::test(start_paused = true)]
async fn no_beat_is_written_once_the_heartbeat_is_ended() {
    let journal = Journal::new();
    let (supervisor, handle) = beating(&journal, SECOND);
    tokio::spawn(supervisor.run());
    journal.until(2, is_beat).await;
    handle.begin_stop().await;
    let ended = beats(&journal).len();
    tokio::time::sleep(10 * SECOND).await;
    assert_eq!(beats(&journal).len(), ended);
}

/// With every worker thread blocked no beat is written, which proves the
/// reading that the workers make the loop's timer fire. The beat that
/// comes once one is free is late, and the next is a full interval after
/// it: the timer neither fires twice to catch up nor skips a number.
#[test]
fn with_every_worker_blocked_no_beat_is_written() {
    // Not a whole number of intervals, so a beat back on the original
    // schedule would come half an interval early.
    const BLOCKED: Duration = Duration::from_millis(2_500);
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_time()
        .build()
        .unwrap();
    runtime.block_on(async {
        let journal = Journal::new();
        let blocker = |kind| {
            let journal = journal.clone();
            let id = TaskId::new(kind, None).unwrap();
            TaskSpec::new(id, kind, vec![], Runs::Forever, move |context| {
                let journal = journal.clone();
                async move {
                    journal.until(1, is_beat).await;
                    std::thread::sleep(BLOCKED);
                    context.stop.wait().await;
                    Ok(())
                }
            })
        };
        let (mut supervisor, _handle) = beating(&journal, SECOND);
        for kind in [TaskKind::Writer, TaskKind::Sampler] {
            supervisor.register(blocker(kind)).unwrap();
        }
        tokio::select! {
            () = supervisor.run() => panic!("the loop ended"),
            () = journal.until(3, is_beat) => {}
        }
        let at = times(&journal, is_beat);
        let late = at[1] - at[0];
        assert!(late >= BLOCKED - Duration::from_millis(100), "{late:?}");
        let next = at[2] - at[1];
        assert!(next >= SECOND, "a short beat after a late one: {next:?}");
        let beats = beats(&journal);
        let numbers: Vec<u64> = beats.iter().map(|beat| beat.n).collect();
        assert_eq!(numbers, [0, 1, 2]);
        assert!(beats[1].interval_ms >= 2_400, "{:?}", beats[1]);
    });
}

/// A loop over one writer doing `acts`, with the storage marks lent out.
fn writer_loop(journal: &Journal, acts: Vec<Act>) -> (Handle, StorageMarks) {
    let writer = TaskId::new(TaskKind::Writer, None).unwrap();
    let (mut supervisor, handle) = Supervisor::with_random(journal.effects(), || 0);
    let marks = supervisor.storage_marks();
    supervisor
        .register(forever(journal, &writer, acts))
        .unwrap();
    tokio::spawn(supervisor.run());
    (handle, marks)
}

#[tokio::test(start_paused = true)]
async fn a_failed_writer_marks_storage_down_and_a_stopped_one_does_not() {
    let journal = Journal::new();
    let acts = vec![Act::FailAfter(3 * SECOND), Act::UntilStop(Ok(()))];
    let (handle, marks) = writer_loop(&journal, acts);
    marks.accepted();
    journal.until(1, is_line).await;
    let mut storage = marks.signal();
    assert_eq!(storage.latest(), Storage::Down { since: at(3) });

    // The second run, a second later, is accepted, then stopped.
    journal.until(2, is_ran).await;
    marks.accepted();
    handle.stage(&[TaskKind::Writer], 5 * SECOND).await;
    assert_eq!(storage.latest(), Storage::Up);
    let kept = journal.storage.lines();
    assert_eq!(kept.len(), 3, "{kept:?}");
    assert_eq!(kept[0], "storage up down_secs=0");
    assert!(
        kept[1].starts_with("storage down error=\"the writer failed: late\" since="),
        "{kept:?}"
    );
    assert_eq!(kept[2], "storage up down_secs=1");
}

#[tokio::test(start_paused = true)]
async fn a_writer_failing_while_down_keeps_since() {
    let journal = Journal::new();
    let (_handle, marks) = writer_loop(&journal, vec![Act::Panic, failed("no sink")]);
    journal.until(2, is_line).await;
    assert_eq!(marks.signal().latest(), Storage::Down { since: START });
    // Never up: only the first failure of the run writes the line.
    let kept = journal.storage.lines();
    assert_eq!(kept.len(), 1, "{kept:?}");
    assert!(kept[0].starts_with("storage down error=\"the writer panicked\""));
}

#[tokio::test(start_paused = true)]
async fn a_writer_that_returns_marks_storage_down() {
    let journal = Journal::new();
    let (_handle, marks) = writer_loop(&journal, vec![Act::ReturnOk, Act::UntilStop(Ok(()))]);
    marks.accepted();
    journal.until(1, is_line).await;
    assert_eq!(marks.signal().latest(), Storage::Down { since: START });
    let kept = journal.storage.lines();
    assert!(
        kept[1].starts_with("storage down error=\"the writer returned\""),
        "{kept:?}"
    );
}

#[tokio::test(start_paused = true)]
async fn every_task_reads_the_one_signal() {
    let journal = Journal::new();
    let seen = Arc::new(std::sync::Mutex::new(vec![]));
    let kept = Arc::clone(&seen);
    let ran = journal.clone();
    let id = ingest("kraken");
    let spec = TaskSpec::new(id, TaskKind::Ingest, vec![], Runs::Once, move |context| {
        let kept = Arc::clone(&kept);
        let ran = ran.clone();
        async move {
            let mut storage = context.topics.storage();
            kept.lock().unwrap().push(storage.latest());
            ran.push(Seen::Ran(context.id));
            let changed = storage.changed().await;
            kept.lock().unwrap().push(changed);
            Ok(())
        }
    });
    let (mut supervisor, _handle) = Supervisor::with_random(journal.effects(), || 0);
    let marks = supervisor.storage_marks();
    supervisor.register(spec).unwrap();
    tokio::spawn(supervisor.run());
    journal.until(1, is_ran).await;
    marks.accepted();
    journal.until(1, is_line).await;
    let down = Storage::Down { since: START };
    assert_eq!(*seen.lock().unwrap(), [down, Storage::Up]);
}

#[tokio::test(start_paused = true)]
async fn the_heartbeat_reports_storage() {
    let journal = Journal::new();
    let (supervisor, _handle) = beating(&journal, 30 * SECOND);
    let marks = supervisor.storage_marks();
    tokio::spawn(supervisor.run());
    journal.until(2, is_beat).await;
    marks.accepted();
    journal.until(3, is_beat).await;
    let storage: Vec<Option<u64>> = beats(&journal)
        .iter()
        .map(|beat| beat.storage_down_secs)
        .collect();
    assert_eq!(storage, [Some(0), Some(30), None]);
}

#[tokio::test(start_paused = true)]
async fn the_load_lines_follow_each_beat_and_none_follows_the_stop() {
    use crate::load::beat::Load;
    use crate::load::venue::venue_load;
    use crate::model::{UnixMicros, VenueId};

    let journal = Journal::new();
    let (venue, reader) = venue_load();
    let load = Load::new([(VenueId::parse("kraken").unwrap(), reader)], 1_000);
    let (supervisor, handle) = Supervisor::with_random(journal.effects(), || 0);
    let heartbeat = Heartbeat::new(SECOND, Instant::now()).with_load(load);
    tokio::spawn(supervisor.with_heartbeat(heartbeat).run());
    journal.until(1, is_beat).await;
    // A 300 ms update lag before beat 1.
    venue.record_live(UnixMicros(300_000), UnixMicros(0), None);
    journal.until(2, is_beat).await;
    handle.begin_stop().await;
    tokio::time::sleep(10 * SECOND).await;

    let seen: Vec<&str> = effects(&journal)
        .iter()
        .filter_map(|seen| match seen {
            Seen::Beat(_) => Some("heartbeat"),
            Seen::Load(line) => Some(line.msg().as_str()),
            _ => None,
        })
        .collect();
    assert_eq!(
        seen,
        [
            "heartbeat",
            "heartbeat venue",
            "heartbeat",
            "heartbeat venue",
            "falling behind",
        ]
    );
}

mod apply;
mod health;
mod state;
