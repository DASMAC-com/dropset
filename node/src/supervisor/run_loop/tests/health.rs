//! The health file as the loop writes it: its own timer beside the
//! heartbeat's, the beat it names, its end at `stopping`, and its failure
//! line. The file is real; its `ts` is read from the paused clock.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

use super::*;
use crate::health::{Alive, HealthFile, FILE_NAME, WRITE_EVERY};

/// The `ts` the file names at the loop's start.
const BASE: u64 = 1_796_288_400;

/// A fresh directory under the system's temporary one.
fn scratch(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!(
        "dropset-node-loop-health-{name}-{}",
        std::process::id()
    ));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

/// The file's contents now.
fn alive(dir: &Path) -> Alive {
    Alive::parse(&fs::read(dir.join(FILE_NAME)).unwrap()).expect("a valid file")
}

/// A file in `dir` every `every`, its `ts` `BASE` plus the paused
/// clock's time since now, each write's moment kept in the returned list.
fn health_file(dir: &Path, every: Duration) -> (HealthFile, Arc<Mutex<Vec<Instant>>>) {
    let origin = Instant::now();
    let writes = Arc::<Mutex<Vec<Instant>>>::default();
    let kept = Arc::clone(&writes);
    let clock = move || {
        let now = Instant::now();
        kept.lock().unwrap().push(now);
        UNIX_EPOCH + Duration::from_secs(BASE) + (now - origin)
    };
    (HealthFile::with(dir, every, clock), writes)
}

/// Sleeps until `secs` after `origin` on the paused clock.
async fn until(origin: Instant, secs: f64) {
    tokio::time::sleep_until(origin + Duration::from_secs_f64(secs)).await;
}

fn failures(journal: &Journal) -> Vec<crate::health::WriteFailed> {
    effects(journal)
        .into_iter()
        .filter_map(|seen| match seen {
            Seen::HealthFileFailed(failed) => Some(failed),
            _ => None,
        })
        .collect()
}

#[tokio::test(start_paused = true)]
async fn the_file_follows_beat_zero_then_every_ten_seconds_whatever_the_heartbeat() {
    let dir = scratch("timer");
    let journal = Journal::new();
    let origin = Instant::now();
    let (supervisor, _handle) = beating(&journal, 60 * SECOND);
    let (file, writes) = health_file(&dir, WRITE_EVERY);
    tokio::spawn(supervisor.with_health_file(file).run());

    until(origin, 5.0).await;
    let first = Alive {
        ts: BASE,
        n: 0,
        max_age_secs: 30,
    };
    assert_eq!(alive(&dir), first);
    until(origin, 25.0).await;
    assert_eq!(
        alive(&dir),
        Alive {
            ts: BASE + 20,
            ..first
        }
    );
    until(origin, 65.0).await;
    // Beat 1 came at 60 s, with the write due there too, and first.
    assert_eq!(
        alive(&dir),
        Alive {
            ts: BASE + 60,
            n: 1,
            ..first
        }
    );
    let at: Vec<Duration> = writes
        .lock()
        .unwrap()
        .iter()
        .map(|at| *at - origin)
        .collect();
    let tens: Vec<Duration> = (0..=6).map(|i| i * WRITE_EVERY).collect();
    assert_eq!(at, tens);
    fs::remove_dir_all(&dir).unwrap();
}

#[tokio::test(start_paused = true)]
async fn a_beat_and_a_write_due_together_come_beat_first() {
    let dir = scratch("together");
    let journal = Journal::new();
    let origin = Instant::now();
    let (supervisor, _handle) = beating(&journal, WRITE_EVERY);
    let (file, _writes) = health_file(&dir, WRITE_EVERY);
    tokio::spawn(supervisor.with_health_file(file).run());
    for (secs, n) in [(5.0, 0), (15.0, 1), (25.0, 2)] {
        until(origin, secs).await;
        assert_eq!(alive(&dir).n, n, "at {secs} s");
    }
    fs::remove_dir_all(&dir).unwrap();
}

/// The first write comes after beat 0's line and before any task starts:
/// the clock `ts` is read from counts what the journal holds by then.
#[tokio::test(start_paused = true)]
async fn the_first_write_follows_beat_zero_and_precedes_the_tasks() {
    let dir = scratch("first");
    let journal = Journal::new();
    let seen_at_write = Arc::<Mutex<Vec<(usize, usize)>>>::default();
    let kept = Arc::clone(&seen_at_write);
    let watched = journal.clone();
    let clock = move || {
        let all = effects(&watched);
        let beats = all.iter().filter(|seen| is_beat(seen)).count();
        let runs = all.iter().filter(|seen| is_ran(seen)).count();
        kept.lock().unwrap().push((beats, runs));
        SystemTime::now()
    };
    let (mut supervisor, _handle) = beating(&journal, 60 * SECOND);
    let id = ingest("kraken");
    supervisor
        .register(forever(&journal, &id, vec![Act::UntilStop(Ok(()))]))
        .unwrap();
    let file = HealthFile::with(&dir, WRITE_EVERY, clock);
    tokio::spawn(supervisor.with_health_file(file).run());
    journal.until(1, is_ran).await;
    assert_eq!(seen_at_write.lock().unwrap()[0], (1, 0));
    fs::remove_dir_all(&dir).unwrap();
}

#[tokio::test(start_paused = true)]
async fn the_file_is_not_rewritten_once_the_heartbeat_is_ended_and_stays() {
    let dir = scratch("ended");
    let journal = Journal::new();
    let origin = Instant::now();
    let (supervisor, handle) = beating(&journal, SECOND);
    let (file, writes) = health_file(&dir, WRITE_EVERY);
    let run = tokio::spawn(supervisor.with_health_file(file).run());
    until(origin, 15.0).await;
    handle.end_heartbeat().await;
    let ended = writes.lock().unwrap().len();
    let last = alive(&dir);
    until(origin, 60.0).await;
    assert_eq!(writes.lock().unwrap().len(), ended);
    drop(handle);
    run.await.unwrap();
    // The loop has returned, and the file is as the last write left it.
    assert_eq!(alive(&dir), last);
    fs::remove_dir_all(&dir).unwrap();
}

#[tokio::test(start_paused = true)]
async fn a_failed_write_logs_once_then_again_only_after_one_that_worked() {
    let dir = scratch("failing");
    // Not there yet, so every write fails until it is made.
    let missing = dir.join("run");
    let journal = Journal::new();
    let origin = Instant::now();
    let (supervisor, _handle) = beating(&journal, 60 * SECOND);
    let (file, _writes) = health_file(&missing, WRITE_EVERY);
    tokio::spawn(supervisor.with_health_file(file).run());

    until(origin, 25.0).await;
    let failed = failures(&journal);
    assert_eq!(failed.len(), 1, "once, over three failed writes");
    assert_eq!(
        failed[0].path,
        missing.join(FILE_NAME).display().to_string()
    );
    fs::create_dir(&missing).unwrap();
    until(origin, 45.0).await;
    assert_eq!(
        failures(&journal).len(),
        1,
        "no line when writes work again"
    );
    assert_eq!(alive(&missing).ts, BASE + 40);
    fs::remove_dir_all(&missing).unwrap();
    until(origin, 65.0).await;
    assert_eq!(failures(&journal).len(), 2, "again after one that worked");
    fs::remove_dir_all(&dir).unwrap();
}

/// With every worker thread blocked the file is not written, as no beat
/// is: a healthy answer proves the loop turned. The write that comes once
/// one is free is late, and the next is a full interval after it.
#[test]
fn with_every_worker_blocked_no_write() {
    const BLOCKED: Duration = Duration::from_millis(2_500);
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(2)
        .enable_time()
        .build()
        .unwrap();
    let dir = scratch("blocked");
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
        // A beat far off, so only the file's own timer is due.
        let (mut supervisor, _handle) = beating(&journal, 3_600 * SECOND);
        for kind in [TaskKind::Writer, TaskKind::Sampler] {
            supervisor.register(blocker(kind)).unwrap();
        }
        let (file, writes) = health_file(&dir, SECOND);
        let three = async {
            while writes.lock().unwrap().len() < 3 {
                tokio::time::sleep(Duration::from_millis(20)).await;
            }
        };
        tokio::select! {
            () = supervisor.with_health_file(file).run() => panic!("the loop ended"),
            () = three => {}
        }
        let at = writes.lock().unwrap().clone();
        let late = at[1] - at[0];
        assert!(late >= BLOCKED - Duration::from_millis(100), "{late:?}");
        let next = at[2] - at[1];
        assert!(next >= SECOND, "a short write after a late one: {next:?}");
    });
    fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn the_written_ts_is_the_wall_clock_by_default() {
    let dir = scratch("wall");
    let before = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs();
    assert_eq!(HealthFile::new(&dir).write(3), None);
    let after = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs();
    let written = alive(&dir);
    assert!((before..=after).contains(&written.ts), "{written:?}");
    assert_eq!((written.n, written.max_age_secs), (3, 30));
    fs::remove_dir_all(&dir).unwrap();
}
