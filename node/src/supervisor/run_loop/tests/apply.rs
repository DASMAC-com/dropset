//! A plan carried out by the running loop: its stops, starts and
//! replacements, the abort of a task that ignores its stop, the stop of
//! the node around a plan, and the retry of every parked task. Every test
//! runs on the paused clock.

use super::*;

use TaskState::{Backoff, Parked, Running, Stopped};

fn stop(ids: &[&TaskId]) -> Plan {
    Plan {
        stop: ids.iter().map(|&id| id.clone()).collect(),
        ..Plan::default()
    }
}

fn is_stopped(seen: &Seen) -> bool {
    matches!(seen, Seen::Record(record) if record.to == Stopped)
}

/// `(running, backoff, parked)`.
fn tasks(handle: &Handle) -> (u64, u64, u64) {
    let counts = handle.counts();
    (counts.running, counts.backoff, counts.parked)
}

/// Each record's `(from, to, failures)`, for one task.
fn moves(journal: &Journal, id: &TaskId) -> Vec<(Option<TaskState>, TaskState, u32)> {
    let all = records(journal).into_iter().filter(|r| r.id == *id);
    all.map(|r| (r.from, r.to, r.failures)).collect()
}

#[tokio::test(start_paused = true)]
async fn a_plan_stops_a_running_task_then_forgets_it() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let polite = || forever(&journal, &id, vec![Act::UntilStop(Ok(()))]);
    let handle = start_watched(&journal, vec![polite()]);
    journal.until(1, is_ran).await;

    let applied = handle.apply(stop(&[&id])).await.unwrap();
    assert_eq!(applied.stopped, std::slice::from_ref(&id));
    journal.until(1, is_stopped).await;
    let expected = [Seen::Ran(id.clone()), disconnected(&id)];
    assert_eq!(effects(&journal), expected, "its markets, and no line");
    assert_eq!(
        moves(&journal, &id),
        [(None, Running, 0), (Some(Running), Stopped, 0)]
    );
    assert!(records(&journal).iter().all(|r| r.error.is_none()));
    assert_eq!(handle.counts(), Counts::default());

    // Forgotten, so its id can be started again.
    let again = Plan {
        start: vec![polite()],
        ..Plan::default()
    };
    let applied = handle.apply(again).await.unwrap();
    assert_eq!(applied.started, std::slice::from_ref(&id));
    journal.until(2, is_ran).await;
    assert_eq!(tasks(&handle), (1, 0, 0));
}

#[tokio::test(start_paused = true)]
async fn a_plan_sets_the_stop_a_waiting_tasks_last_run_shared() {
    let journal = Journal::new();
    let id = ingest("solana");
    let shared = Arc::new(std::sync::Mutex::new(None));
    let kept = Arc::clone(&shared);
    let spec = TaskSpec::new(
        id.clone(),
        TaskKind::Ingest,
        vec![],
        Runs::Forever,
        move |context: TaskContext| {
            *kept.lock().unwrap() = Some(context.stop);
            async { Err(AdapterError::Failed("x".into())) }
        },
    );
    let handle = start(&journal, vec![spec]);
    journal.until(1, is_line).await;
    let last = shared.lock().unwrap().clone().unwrap();
    assert!(!last.is_set(), "a failure is no stop");
    handle.apply(stop(&[&id])).await.unwrap();
    assert!(last.is_set());
}

#[tokio::test(start_paused = true)]
async fn a_plan_stops_a_waiting_and_a_parked_task_at_once() {
    let journal = Journal::new();
    let waiting = ingest("kraken");
    let parked = ingest("coinbase");
    let config = Act::Fail(AdapterError::Config("bad product".into()));
    let specs = vec![
        forever(&journal, &waiting, vec![failed("x")]),
        forever(&journal, &parked, vec![config]),
    ];
    let handle = start(&journal, specs);
    journal.until(2, is_line).await;
    assert_eq!(tasks(&handle), (0, 1, 1));

    let asked = Instant::now();
    let absent = ingest("binance");
    let applied = handle
        .apply(stop(&[&waiting, &parked, &absent]))
        .await
        .unwrap();
    assert_eq!(applied.stopped, [waiting.clone(), parked.clone()]);
    assert!(
        applied.retried.is_empty(),
        "a parked task it names is not retried"
    );
    assert_eq!(Instant::now(), asked);
    assert_eq!(tasks(&handle), (0, 0, 0));

    tokio::time::sleep(60 * SECOND).await;
    assert_eq!(times(&journal, is_ran).len(), 2, "the restart was dropped");
    assert_eq!(
        lines(&journal).len(),
        2,
        "only the two failures wrote a line"
    );
    assert_eq!(
        moves(&journal, &waiting).pop().unwrap(),
        (Some(Backoff), Stopped, 1)
    );
    assert_eq!(
        moves(&journal, &parked).pop().unwrap(),
        (Some(Parked), Stopped, 1)
    );
}

#[tokio::test(start_paused = true)]
async fn a_task_that_ignores_a_plans_stop_is_aborted_at_two_seconds() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let handle = start_watched(
        &journal,
        vec![forever(&journal, &id, vec![Act::IgnoreStop])],
    );
    journal.until(1, is_ran).await;

    let asked = Instant::now();
    handle.apply(stop(&[&id])).await.unwrap();
    assert_eq!(tasks(&handle), (1, 0, 0), "running until it ends");
    journal.until(1, is_stopped).await;

    let overran = |seen: &Seen| matches!(seen, Seen::StopOverran(..));
    assert_eq!(times(&journal, overran), [asked + 2 * SECOND]);
    let expected = [
        Seen::Ran(id.clone()),
        Seen::StopOverran(id.clone(), 2 * SECOND),
        disconnected(&id),
    ];
    assert_eq!(effects(&journal), expected, "the abort is no failure line");
    assert_eq!(handle.counts(), Counts::default());
}

#[tokio::test(start_paused = true)]
async fn a_plan_starts_a_task_and_leaves_out_one_it_cannot() {
    let journal = Journal::new();
    let held = ingest("kraken");
    let polite = |id: &TaskId| forever(&journal, id, vec![Act::UntilStop(Ok(()))]);
    let handle = start(&journal, vec![polite(&held)]);
    journal.until(1, is_ran).await;

    let added = ingest("coinbase");
    let mut mismatched = polite(&ingest("binance"));
    mismatched.id = TaskId("writer".into());
    let plan = Plan {
        start: vec![polite(&added), polite(&held), mismatched],
        ..Plan::default()
    };
    let applied = handle.apply(plan).await.unwrap();
    assert_eq!(applied.started, std::slice::from_ref(&added));
    journal.until(2, is_ran).await;

    assert_eq!(moves(&journal, &added), [(None, Running, 0)]);
    let held_runs = |s: &Seen| matches!(s, Seen::Ran(id) if *id == held);
    assert_eq!(
        times(&journal, held_runs).len(),
        1,
        "the held one is left as it is"
    );
    assert!(lines(&journal).is_empty());
    assert_eq!(tasks(&handle), (2, 0, 0));
}

#[tokio::test(start_paused = true)]
async fn a_replacement_starts_only_once_the_old_run_has_ended() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let old = forever(&journal, &id, vec![Act::StopAfter(SECOND)]);
    let handle = start_watched(&journal, vec![old]);
    journal.until(1, is_ran).await;

    let asked = Instant::now();
    let new = forever(&journal, &id, vec![Act::UntilStop(Ok(()))]);
    let plan = Plan {
        replace: vec![new],
        ..Plan::default()
    };
    let applied = handle.apply(plan).await.unwrap();
    assert_eq!(applied.replaced, std::slice::from_ref(&id));
    assert_eq!(tasks(&handle), (1, 0, 0));
    journal.until(2, is_ran).await;

    assert_eq!(times(&journal, is_ran)[1] - asked, SECOND);
    let expected = [
        Seen::Ran(id.clone()),
        disconnected(&id),
        Seen::Ran(id.clone()),
    ];
    assert_eq!(effects(&journal), expected, "no line of its own");
    let started = (None, Running, 0);
    assert_eq!(
        moves(&journal, &id),
        [started, (Some(Running), Stopped, 0), started]
    );
    assert_eq!(tasks(&handle), (1, 0, 0));

    // The new run has a stop handle of its own, not the old one's, set.
    tokio::time::sleep(60 * SECOND).await;
    assert_eq!(tasks(&handle), (1, 0, 0));
    handle.apply(stop(&[&id])).await.unwrap();
    journal.until(2, is_stopped).await;
    assert_eq!(handle.counts(), Counts::default());
}

#[tokio::test(start_paused = true)]
async fn a_replacement_of_a_parked_task_starts_at_once() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let config = Act::Fail(AdapterError::Config("bad product".into()));
    let handle = start(&journal, vec![forever(&journal, &id, vec![config])]);
    journal.until(1, is_line).await;
    assert_eq!(tasks(&handle), (0, 0, 1));

    let asked = Instant::now();
    let absent = ingest("coinbase");
    let polite = |id: &TaskId| forever(&journal, id, vec![Act::UntilStop(Ok(()))]);
    let plan = Plan {
        replace: vec![polite(&id), polite(&absent)],
        ..Plan::default()
    };
    let applied = handle.apply(plan).await.unwrap();
    assert_eq!(applied.replaced, std::slice::from_ref(&id));
    assert_eq!(
        applied.started,
        std::slice::from_ref(&absent),
        "an id not held is a start"
    );
    assert!(applied.retried.is_empty());
    assert_eq!(tasks(&handle), (2, 0, 0));
    journal.until(3, is_ran).await;

    assert!(times(&journal, is_ran)[1..].iter().all(|&at| at == asked));
    assert_eq!(
        moves(&journal, &id),
        [
            (None, Running, 0),
            (Some(Running), Parked, 1),
            (Some(Parked), Stopped, 1),
            (None, Running, 0),
        ]
    );
    assert_eq!(lines(&journal).len(), 1, "only the park wrote a line");
}

#[tokio::test(start_paused = true)]
async fn once_the_stop_begins_a_plan_does_nothing() {
    let journal = Journal::new();
    let held = ingest("kraken");
    let handle = start(
        &journal,
        vec![forever(&journal, &held, vec![Act::UntilStop(Ok(()))])],
    );
    journal.until(1, is_ran).await;

    handle.begin_stop().await;
    let added = ingest("coinbase");
    let plan = Plan {
        stop: vec![held.clone()],
        start: vec![forever(&journal, &added, vec![Act::UntilStop(Ok(()))])],
        replace: vec![],
    };
    assert_eq!(handle.apply(plan).await, None);
    tokio::time::sleep(10 * SECOND).await;
    assert_eq!(times(&journal, is_ran).len(), 1, "nothing started");
    assert_eq!(effects(&journal), [Seen::Ran(held)], "nothing excluded");
    assert_eq!(tasks(&handle), (1, 0, 0), "the held task was not told");
}

#[tokio::test(start_paused = true)]
async fn a_replacement_never_starts_once_the_stop_has_begun() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let handle = start(
        &journal,
        vec![forever(&journal, &id, vec![Act::StopAfter(SECOND)])],
    );
    journal.until(1, is_ran).await;

    let plan = Plan {
        replace: vec![forever(&journal, &id, vec![Act::UntilStop(Ok(()))])],
        ..Plan::default()
    };
    handle.apply(plan).await.unwrap();
    handle.begin_stop().await;
    tokio::time::sleep(10 * SECOND).await;

    assert_eq!(
        times(&journal, is_ran).len(),
        1,
        "the new run never started"
    );
    assert_eq!(
        moves(&journal, &id).pop().unwrap(),
        (Some(Running), Stopped, 0)
    );
    assert_eq!(handle.counts(), Counts::default());
}

#[tokio::test(start_paused = true)]
async fn a_plan_retries_every_parked_task_it_does_not_name_from_zero() {
    let journal = Journal::new();
    let named = ingest("kraken");
    let other = ingest("coinbase");
    let acts = || {
        vec![
            Act::Fail(AdapterError::Auth("key refused".into())),
            Act::UntilStop(Ok(())),
        ]
    };
    let specs = vec![
        forever(&journal, &named, acts()),
        forever(&journal, &other, acts()),
    ];
    let handle = start(&journal, specs);
    journal.until(2, is_line).await;
    assert_eq!(tasks(&handle), (0, 0, 2));

    let applied = handle.apply(stop(&[&named])).await.unwrap();
    assert_eq!(applied.stopped, std::slice::from_ref(&named));
    assert_eq!(applied.retried, std::slice::from_ref(&other));
    journal.until(3, is_ran).await;

    let restarted = line(&other, LogLine::Restarted { failures: 0 }, None, None);
    assert!(effects(&journal).contains(&restarted));
    assert_eq!(
        moves(&journal, &other).pop().unwrap(),
        (Some(Parked), Running, 0)
    );
    let counts = handle.counts();
    assert_eq!((counts.running, counts.parked, counts.restarts), (1, 0, 1));
}

/// A task a plan stopped, ending while a stage waits on it and on a task
/// after it, is forgotten without the stage losing track of the other.
#[tokio::test(start_paused = true)]
async fn a_stage_waiting_on_a_task_a_plan_stopped_settles_on_the_rest() {
    let journal = Journal::new();
    let first = ingest("kraken");
    let second = ingest("coinbase");
    let specs = vec![
        forever(&journal, &first, vec![Act::StopAfter(SECOND)]),
        forever(&journal, &second, vec![Act::StopAfter(3 * SECOND)]),
    ];
    let handle = start(&journal, specs);
    journal.until(2, is_ran).await;

    handle.apply(stop(&[&first])).await.unwrap();
    handle.begin_stop().await;
    let asked = Instant::now();
    let aborted = handle.stage(&[TaskKind::Ingest], 10 * SECOND).await;
    assert!(aborted.is_empty());
    assert_eq!(
        Instant::now() - asked,
        3 * SECOND,
        "it waited on the second"
    );
    assert_eq!(handle.counts(), Counts::default());
}

#[tokio::test(start_paused = true)]
async fn a_later_plans_stop_drops_a_pending_replacement() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let handle = start_watched(
        &journal,
        vec![forever(&journal, &id, vec![Act::StopAfter(SECOND)])],
    );
    journal.until(1, is_ran).await;

    let plan = Plan {
        replace: vec![forever(&journal, &id, vec![Act::UntilStop(Ok(()))])],
        ..Plan::default()
    };
    handle.apply(plan).await.unwrap();
    let applied = handle.apply(stop(&[&id])).await.unwrap();
    assert_eq!(applied.stopped, std::slice::from_ref(&id));
    tokio::time::sleep(10 * SECOND).await;

    assert_eq!(times(&journal, is_ran).len(), 1, "no new run");
    let expected = [Seen::Ran(id.clone()), disconnected(&id)];
    assert_eq!(effects(&journal), expected);
    assert_eq!(handle.counts(), Counts::default());
}

#[tokio::test(start_paused = true)]
async fn a_writer_a_plan_stops_leaves_storage_up() {
    let journal = Journal::new();
    let (handle, marks) = writer_loop(&journal, vec![Act::UntilStop(Ok(()))]);
    marks.accepted();
    journal.until(1, is_ran).await;

    let writer = TaskId::new(TaskKind::Writer, None).unwrap();
    handle.apply(stop(&[&writer])).await.unwrap();
    journal.until(1, is_stopped).await;
    assert_eq!(marks.signal().latest(), Storage::Up);
    let kept = journal.storage.lines();
    assert_eq!(kept.len(), 1, "no storage down line: {kept:?}");
}
