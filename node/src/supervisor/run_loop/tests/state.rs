//! The loop and the state store: each run's handle, the ending's
//! exclusion, and an ended run's clones.

use std::sync::{Arc, Mutex};

use tokio::sync::oneshot;

use super::*;
use crate::logger::Line;
use crate::model::{Mark, Publish, Reason, Status};
use crate::records::{QueueReceiver, Record};
use crate::state::{fake, StateStore};

fn kraken() -> MarketId {
    MarketId::parse("kraken:BTC-USD").unwrap()
}

/// Spawns a loop over `spec` whose store holds the kraken market.
fn start_with_store(journal: &Journal, spec: TaskSpec) -> (Handle, Arc<StateStore>, Stored) {
    let (store, records, lines) = fake::store(&[kraken()]);
    let mut effects = journal.effects();
    effects.state = Arc::clone(&store);
    let (mut supervisor, handle) = Supervisor::with_random(effects, || 0);
    supervisor.register(spec).unwrap();
    tokio::spawn(supervisor.run());
    (handle, store, Stored { records, lines })
}

/// What the store sent and wrote.
struct Stored {
    records: QueueReceiver,
    lines: crate::records::drops::fake::Kept,
}

impl Stored {
    /// Every status record queued since the last call.
    fn statuses(&mut self) -> Vec<Status> {
        let mut seen = vec![];
        while let Ok(queued) = self.records.try_recv() {
            if let Record::Status { status, .. } = queued.stamped.record {
                seen.push(status);
            }
        }
        seen
    }

    fn status_lines(&self) -> usize {
        let lines = self.lines.lines().into_iter();
        lines
            .filter(|line| matches!(line, Line::MarketStatus { .. }))
            .count()
    }
}

fn status(store: &StateStore) -> Status {
    store.get(&kraken()).unwrap().status()
}

fn is_failure(seen: &Seen) -> bool {
    matches!(
        seen,
        Seen::Line(TaskLine {
            line: LogLine::Failed { .. } | LogLine::Panicked { .. },
            ..
        })
    )
}

#[tokio::test(start_paused = true)]
async fn a_run_publishes_its_own_market_and_its_ending_excludes_it_once() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let spec = TaskSpec::new(id, TaskKind::Ingest, vec![kraken()], Runs::Forever, {
        |context: TaskContext| async move {
            context
                .state
                .publish(&kraken(), Publish::Excluded(Reason::Gap));
            context.state.publish(&kraken(), Publish::Syncing);
            context.stop.wait().await;
            Ok(())
        }
    });
    let (handle, store, mut stored) = start_with_store(&journal, spec);
    // A stop is an ending too: the store hears of every one.
    handle.stage(&[TaskKind::Ingest], SECOND).await;

    let excluded = Status::Excluded(Reason::Disconnected);
    assert_eq!(status(&store), excluded);
    let expected = [
        Status::Syncing,
        Status::Excluded(Reason::Gap),
        Status::Syncing,
        excluded,
    ];
    assert_eq!(
        stored.statuses(),
        expected,
        "the first, the run's, the ending's"
    );
    assert_eq!(stored.status_lines(), 3, "the first state writes no line");
}

#[tokio::test(start_paused = true)]
async fn a_publish_for_a_market_it_does_not_own_fails_the_task_not_the_node() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let ran = journal.clone();
    let spec = TaskSpec::new(
        id.clone(),
        TaskKind::Ingest,
        vec![kraken()],
        Runs::Forever,
        {
            move |context: TaskContext| {
                ran.push(Seen::Ran(context.id.clone()));
                async move {
                    let other = MarketId::parse("coinbase:EURC-USDC").unwrap();
                    context.state.publish(&other, Publish::Syncing);
                    Ok(())
                }
            }
        },
    );
    let (_handle, store, _stored) = start_with_store(&journal, spec);
    journal.until(2, is_ran).await;

    let lines = lines(&journal);
    assert_eq!(lines[0], LogLine::Panicked { failures: 1 });
    assert_eq!(lines[1], LogLine::Restarted { failures: 1 });
    assert_eq!(status(&store), Status::Excluded(Reason::Disconnected));
}

#[tokio::test(start_paused = true)]
async fn no_clone_of_an_ended_run_publishes_or_moves_a_label() {
    let journal = Journal::new();
    let id = ingest("kraken");
    let ran = journal.clone();
    // The first run takes generation 0 and leaves a clone running, told
    // when to act; every run after it notes the label its first
    // `next_version` gets, then its first `new_generation`'s, so a label
    // the clone moved shows in either.
    let (go, wait) = oneshot::channel::<oneshot::Sender<()>>();
    let wait = Mutex::new(Some(wait));
    let labels = Arc::new(Mutex::new(vec![]));
    let noted = Arc::clone(&labels);
    let spec = TaskSpec::new(
        id.clone(),
        TaskKind::Ingest,
        vec![kraken()],
        Runs::Forever,
        {
            move |context: TaskContext| {
                ran.push(Seen::Ran(context.id.clone()));
                let left = wait.lock().unwrap().take();
                let noted = Arc::clone(&noted);
                async move {
                    let state = &context.state;
                    let Some(wait) = left else {
                        let next = state.next_version(&kraken(), Mark::Slot(1));
                        let fresh = state.new_generation(&kraken(), Mark::Slot(1));
                        let seen = [
                            (next.generation, next.count),
                            (fresh.generation, fresh.count),
                        ];
                        noted.lock().unwrap().extend(seen);
                        context.stop.wait().await;
                        return Ok(());
                    };
                    state.new_generation(&kraken(), Mark::Slot(1));
                    let clone = state.clone();
                    tokio::spawn(async move {
                        let done = wait.await.unwrap();
                        clone.next_version(&kraken(), Mark::Slot(1));
                        clone.new_generation(&kraken(), Mark::Slot(1));
                        clone.next_version(&kraken(), Mark::Slot(1));
                        clone.publish(&kraken(), Publish::Excluded(Reason::Halted));
                        let _ = done.send(());
                    });
                    Err(AdapterError::Failed("socket closed".into()))
                }
            }
        },
    );
    let (_handle, store, mut stored) = start_with_store(&journal, spec);
    journal.until(1, is_failure).await;
    let (done, acted) = oneshot::channel();
    go.send(done).unwrap();
    acted.await.unwrap();

    let excluded = Status::Excluded(Reason::Disconnected);
    assert_eq!(
        status(&store),
        excluded,
        "the clone's publish changed nothing"
    );
    assert_eq!(stored.statuses(), [Status::Syncing, excluded]);
    journal.until(2, is_ran).await;
    // The first run's generation 0 handed out count 0, so the next count
    // is 1 and the next generation 1, as if the clone had never called.
    assert_eq!(
        *labels.lock().unwrap(),
        [(0, 1), (1, 0)],
        "the clone's labels moved nothing"
    );
    assert_eq!(stored.statuses(), [], "and the restart published nothing");
}
