//! The reload SIGHUP starts, over a scripted load and stand-in tasks.

use std::collections::{BTreeMap, VecDeque};
use std::sync::atomic::{AtomicUsize, Ordering};

use super::*;
use crate::manifest::{ChainKind, ChainSpec, DataFee, HandFee, LoadError, Manifest, VenueSpec};
use crate::model::{AssetId, ChainName, Exchange, FeeRate, UnixMicros};

/// One answer of the scripted load, after `after`.
type Step = (Duration, Result<Arc<Manifest>, LoadError>);

/// Revision `rev`, with exchange venues `venues`; `kraken` at `depth`.
fn manifest(rev: u64, venues: &[&str], depth: Option<u32>) -> Arc<Manifest> {
    let mut m = Manifest::for_test();
    m.revision = rev;
    for &id in venues {
        let spec = VenueSpec {
            id: VenueId::parse(id).unwrap(),
            exchange: Exchange::Kraken,
            chain: id
                .split_once('-')
                .map(|(_, c)| ChainName::parse(c).unwrap()),
            contracts: BTreeMap::new(),
            depth: if id == "kraken" { depth } else { None },
            reconcile_secs: None,
            markets: Vec::new(),
        };
        m.venues.insert(spec.id.clone(), spec);
    }
    Arc::new(m)
}

fn id(name: &str) -> TaskId {
    TaskId::new(TaskKind::Ingest, Some(name)).unwrap()
}

/// A node running `running`, its tasks stand-ins noting their stop in
/// `told`, whose reloads answer `script` in turn; the count of loads
/// asked for is returned.
fn node(
    test: &str,
    running: &Arc<Manifest>,
    script: Vec<Step>,
    told: &Arc<Mutex<Vec<String>>>,
) -> (Fake, Arc<AtomicUsize>) {
    let specs = crate::manifest::ingest_inputs(running)
        .unwrap()
        .keys()
        .map(|task_id| task(task_id, OnStop::End, told))
        .collect();
    // A short beat, for the heartbeat's manifest fields.
    let mut fake = Fake::new(test, "ingest", specs);
    fake.settings = Settings::from_env(
        [
            ("DROPSET_NODE_DB_HOST", "localhost"),
            ("DROPSET_NODE_DB_NAME", "dropset"),
            ("DROPSET_NODE_DB_PASSWORD", "local-only"),
            ("DROPSET_NODE_ENABLE", "ingest"),
            ("DROPSET_NODE_HEARTBEAT_SECS", "1"),
            ("DROPSET_NODE_RUN_DIR", fake.run_dir.to_str().unwrap()),
        ]
        .map(|(name, value)| (name.into(), value.into())),
    )
    .unwrap();
    fake.manifest = Arc::clone(running);
    let script = Arc::new(Mutex::new(VecDeque::from(script)));
    let loads = Arc::new(AtomicUsize::new(0));
    let counted = Arc::clone(&loads);
    fake.reloader.load = Box::new(move || {
        counted.fetch_add(1, Ordering::Relaxed);
        let (after, answer) = script.lock().unwrap().pop_front().expect("a scripted load");
        Box::pin(async move {
            tokio::time::sleep(after).await;
            answer
        })
    });
    let told = Arc::clone(told);
    fake.reloader.build = Box::new(move |task_id, _| Some(task(task_id, OnStop::End, &told)));
    (fake, loads)
}

fn list(line: &Value, field: &str) -> Vec<String> {
    let items = line[field].as_array().unwrap();
    items
        .iter()
        .map(|v| v.as_str().unwrap().to_owned())
        .collect()
}

const NOW: Duration = Duration::ZERO;

#[tokio::test(start_paused = true)]
async fn a_good_reload_starts_stops_and_restarts_only_what_changed() {
    let told = Arc::default();
    let running = manifest(4, &["kraken", "coinbase"], None);
    let new = manifest(5, &["kraken", "orca-solana"], Some(25));
    let (fake, loads) = node("reload-good", &running, vec![(NOW, Ok(new))], &told);
    let topic = fake.reloader.handoff.topic.reader();
    send_after(&fake.sender, SECOND, Signal::Reload);
    send_after(&fake.sender, 3 * SECOND, TERM);
    let (exit, capture, _) = fake.run().await;

    assert_eq!(exit, ExitCode::SUCCESS);
    assert_eq!(loads.load(Ordering::Relaxed), 1);
    let reloaded = &capture.the("manifest reloaded")[0];
    assert_eq!(reloaded["level"], "info");
    assert_eq!(reloaded["rev"], 5);
    assert_eq!(reloaded["from_rev"], 4);
    assert_eq!(list(reloaded, "started"), ["ingest:orca-solana"]);
    assert_eq!(list(reloaded, "stopped"), ["ingest:coinbase"]);
    assert_eq!(list(reloaded, "restarted"), ["ingest:kraken"]);
    assert!(list(reloaded, "retried").is_empty());
    assert_eq!(reloaded["fees"], false);
    assert_eq!(reloaded["retention"], false);
    // The manifest's own lines come just before it.
    let msgs = capture.msgs();
    let at = msgs.iter().position(|m| m == "manifest reloaded").unwrap();
    assert_eq!(msgs[at - 1], "manifest loaded");
    assert_eq!(topic.value().revision, 5, "handed on");
    let beats = capture.the("heartbeat");
    assert_eq!(beats.first().unwrap()["manifest_rev"], 4);
    assert_eq!(beats.last().unwrap()["manifest_rev"], 5);
    // The node started on no venue the store held; from the first beat
    // after the reload, each of the new manifest's venues has its line.
    let last = beats.last().unwrap()["n"].clone();
    let venues: Vec<Value> = capture
        .the("heartbeat venue")
        .iter()
        .filter(|line| line["n"] == last)
        .map(|line| line["venue"].clone())
        .collect();
    assert_eq!(venues, ["kraken", "orca-solana"]);
    let mut told = told.lock().unwrap().clone();
    // The two old runs at the reload, then the new two at the stop.
    told.sort();
    assert_eq!(
        told,
        [
            "ingest:coinbase",
            "ingest:kraken",
            "ingest:kraken",
            "ingest:orca-solana"
        ]
    );
}

#[tokio::test(start_paused = true)]
async fn a_reload_with_nothing_to_do_says_so_on_its_one_line() {
    let told = Arc::default();
    let running = manifest(4, &["kraken"], None);
    let script = vec![(NOW, Ok(manifest(4, &["kraken"], None)))];
    let (fake, _) = node("reload-same", &running, script, &told);
    send_after(&fake.sender, SECOND, Signal::Reload);
    send_after(&fake.sender, 2 * SECOND, TERM);
    let (_, capture, _) = fake.run().await;

    let reloaded = &capture.the("manifest reloaded")[0];
    assert_eq!(reloaded["rev"], reloaded["from_rev"]);
    for field in ["started", "stopped", "restarted", "retried"] {
        assert!(list(reloaded, field).is_empty(), "{field}");
    }
    assert_eq!(*told.lock().unwrap(), ["ingest:kraken"], "only the stop's");
}

#[tokio::test(start_paused = true)]
async fn a_refusal_changes_nothing_and_stands_on_the_heartbeat_until_a_load() {
    let told = Arc::default();
    let running = manifest(4, &["kraken"], None);
    let script = vec![
        (
            NOW,
            Err(LoadError::Database("timed out after 10 seconds".into())),
        ),
        (
            NOW,
            Err(LoadError::Refused {
                rev: 6,
                errors: vec!["error: V16: chain base: no RPC list".into()],
            }),
        ),
        (NOW, Ok(manifest(7, &["kraken"], Some(25)))),
    ];
    let (fake, _) = node("reload-refused", &running, script, &told);
    let topic = fake.reloader.handoff.topic.reader();
    send_after(&fake.sender, Duration::from_millis(1_500), Signal::Reload);
    send_after(&fake.sender, Duration::from_millis(3_500), Signal::Reload);
    send_after(&fake.sender, Duration::from_millis(6_500), Signal::Reload);
    send_after(&fake.sender, Duration::from_millis(8_200), TERM);
    let (_, capture, _) = fake.run().await;

    let refused = capture.the("manifest reload refused");
    assert_eq!(refused.len(), 2);
    assert_eq!(refused[0]["level"], "error");
    assert_eq!(refused[0]["running_rev"], 4);
    assert!(refused[0].get("rev").is_none(), "the database was not read");
    assert_eq!(list(&refused[0], "errors"), ["timed out after 10 seconds"]);
    assert_eq!(refused[1]["rev"], 6);
    assert_eq!(capture.the("manifest reloaded")[0]["from_rev"], 4);
    assert_eq!(topic.value().revision, 7);
    // The beats at 0 s to 8 s: none standing, then counted from the first
    // refusal at 1.5 s, then gone once revision 7 loaded at 6.5 s.
    let standing: Vec<Option<u64>> = capture
        .the("heartbeat")
        .iter()
        .map(|beat| {
            beat.get("manifest_refused_secs")
                .map(|s| s.as_u64().unwrap())
        })
        .collect();
    assert_eq!(
        standing,
        [
            None,
            None,
            Some(0),
            Some(1),
            Some(2),
            Some(3),
            Some(4),
            None,
            None
        ]
    );
    // Only the stop's, and the restart at the good reload.
    assert_eq!(told.lock().unwrap().len(), 2);
}

#[tokio::test(start_paused = true)]
async fn ten_hang_ups_during_a_reload_are_one_more() {
    let told = Arc::default();
    let running = manifest(4, &["kraken"], None);
    let slow = Duration::from_secs(2);
    let script = vec![
        (slow, Ok(manifest(5, &["kraken"], None))),
        (slow, Ok(manifest(6, &["kraken"], None))),
    ];
    let (fake, loads) = node("reload-ten", &running, script, &told);
    send_after(&fake.sender, SECOND, Signal::Reload);
    for _ in 0..10 {
        send_after(&fake.sender, 2 * SECOND, Signal::Reload);
    }
    send_after(&fake.sender, 10 * SECOND, TERM);
    let (_, capture, _) = fake.run().await;

    assert_eq!(loads.load(Ordering::Relaxed), 2);
    let revs: Vec<Value> = capture
        .the("manifest reloaded")
        .iter()
        .map(|line| line["rev"].clone())
        .collect();
    assert_eq!(revs, [5, 6]);
}

#[tokio::test(start_paused = true)]
async fn a_stop_during_the_load_drops_the_reload_with_no_line() {
    let told = Arc::default();
    let running = manifest(4, &["kraken"], None);
    let script = vec![(10 * SECOND, Ok(manifest(5, &[], None)))];
    let (fake, _) = node("reload-stop-load", &running, script, &told);
    let topic = fake.reloader.handoff.topic.reader();
    send_after(&fake.sender, SECOND, Signal::Reload);
    send_after(&fake.sender, 2 * SECOND, TERM);
    let start = Instant::now();
    let (exit, capture, _) = fake.run().await;

    assert_eq!(exit, ExitCode::SUCCESS);
    assert_eq!(
        capture.msgs(),
        ["started", "manifest loaded", "stopping", "shutting down"]
    );
    assert!(Instant::now() - start < 3 * SECOND, "the stop did not wait");
    assert_eq!(topic.value().revision, 0, "nothing was handed on");
}

#[tokio::test(start_paused = true)]
async fn a_stop_just_after_the_plan_stops_what_the_plan_started() {
    let told = Arc::default();
    let running = manifest(4, &[], None);
    let script = vec![(NOW, Ok(manifest(5, &["kraken"], None)))];
    let (mut fake, _) = node("reload-stop-plan", &running, script, &told);
    // The stop is sent as the plan's task is built, so it waits on the
    // stream until the plan is applied.
    let sender = fake.sender.clone();
    let stand_in = Arc::clone(&told);
    fake.reloader.build = Box::new(move |task_id, _| {
        sender.send(TERM).unwrap();
        Some(task(task_id, OnStop::End, &stand_in))
    });
    send_after(&fake.sender, SECOND, Signal::Reload);
    let (exit, capture, _) = fake.run().await;

    assert_eq!(exit, ExitCode::SUCCESS);
    assert_eq!(
        capture.msgs(),
        [
            "started",
            "manifest loaded",
            "manifest loaded",
            "manifest reloaded",
            "stopping",
            "shutting down"
        ]
    );
    assert_eq!(
        *told.lock().unwrap(),
        ["ingest:kraken"],
        "started, then stopped"
    );
}

#[tokio::test(start_paused = true)]
async fn a_restart_with_no_adapter_stops_the_old_task_and_says_so_after_the_load() {
    let told = Arc::default();
    let running = manifest(4, &["kraken", "coinbase"], None);
    // Kraken changed, and no adapter builds it now; a fee row changed too.
    let mut new = (*manifest(5, &["kraken", "coinbase"], Some(25))).clone();
    new.fees.push(HandFee {
        venue: VenueId::parse("coinbase").unwrap(),
        market: None,
        taker: FeeRate::from_ppb(2_600_000).unwrap(),
        created_at: UnixMicros(1),
    });
    let script = vec![(NOW, Ok(Arc::new(new)))];
    let (mut fake, _) = node("reload-no-adapter", &running, script, &told);
    let stand_in = Arc::clone(&told);
    fake.reloader.build = Box::new(move |task_id, _| {
        (task_id != &id("kraken")).then(|| task(task_id, OnStop::End, &stand_in))
    });
    send_after(&fake.sender, SECOND, Signal::Reload);
    send_after(&fake.sender, 2 * SECOND, TERM);
    let (_, capture, _) = fake.run().await;

    let reloaded = &capture.the("manifest reloaded")[0];
    assert_eq!(list(reloaded, "stopped"), ["ingest:kraken"]);
    assert!(list(reloaded, "restarted").is_empty());
    assert_eq!(reloaded["fees"], true);
    assert_eq!(reloaded["retention"], false);
    let msgs = capture.msgs();
    let at = msgs
        .iter()
        .position(|m| m == "ingest task not built")
        .unwrap();
    assert_eq!(
        msgs[at - 1..=at + 1],
        [
            "manifest loaded",
            "ingest task not built",
            "manifest reloaded"
        ],
        "after the load's lines, as at start"
    );
    assert_eq!(
        capture.the("ingest task not built")[0]["task"],
        "ingest:kraken"
    );
    assert_eq!(
        *told.lock().unwrap(),
        ["ingest:kraken", "ingest:coinbase"],
        "kraken at the reload, coinbase at the stop"
    );
}

/// Revision 5, whose EVM chain named `kraken` takes the exchange venue's
/// task id.
fn clash_manifest() -> Arc<Manifest> {
    let mut clash = (*manifest(5, &["kraken", "aerodrome-kraken"], None)).clone();
    let kraken = ChainName::parse("kraken").unwrap();
    clash.chains.insert(
        kraken.clone(),
        ChainSpec {
            name: kraken,
            kind: ChainKind::Evm,
            chain_id: Some(8453),
            confirmations: 0,
            undo_depth: 0,
            poll_secs: None,
            data_fee: DataFee::None,
            gas_asset: AssetId::parse("ETH").unwrap(),
        },
    );
    Arc::new(clash)
}

#[tokio::test(start_paused = true)]
async fn two_tasks_with_one_id_refuse_the_reload() {
    let told = Arc::default();
    let running = manifest(4, &["kraken"], None);
    let script = vec![(NOW, Ok(clash_manifest()))];
    let (fake, _) = node("reload-clash", &running, script, &told);
    let topic = fake.reloader.handoff.topic.reader();
    send_after(&fake.sender, SECOND, Signal::Reload);
    send_after(&fake.sender, 2 * SECOND, TERM);
    let (_, capture, _) = fake.run().await;

    let refused = &capture.the("manifest reload refused")[0];
    assert_eq!(refused["running_rev"], 4);
    assert_eq!(refused["rev"], 5);
    assert_eq!(
        list(refused, "errors"),
        ["two tasks would be named ingest:kraken"]
    );
    assert!(capture.the("manifest reloaded").is_empty());
    assert_eq!(topic.value().revision, 0, "nothing was handed on");
    assert_eq!(*told.lock().unwrap(), ["ingest:kraken"], "only the stop's");
}

#[test]
fn a_task_with_no_adapter_is_not_started_and_has_its_line() {
    let capture = Capture::default();
    let log = Logger::new(Box::new(SystemTime::now), Box::new(capture.clone()));
    let (records, _queued) = crate::records::queue(
        1 << 20,
        crate::model::UnixMicros(1),
        Arc::new(crate::records::drops::fake::Kept::default()),
    );
    let build: crate::runtime::reload::BuildFn = Box::new(move |id, input| {
        crate::ingest::ingest_spec(id, input, &records, &Default::default())
    });
    let on = settings("ingest", "/tmp");
    let (built, not_built) = crate::runtime::reload::build_tasks(
        &build,
        &manifest(1, &["kraken", "coinbase"], None),
        on.modules(),
    )
    .unwrap();
    assert!(built.is_empty());
    assert_eq!(not_built, [id("coinbase"), id("kraken")]);
    crate::runtime::reload::not_built_lines(&log, &not_built);
    let lines = capture.the("ingest task not built");
    assert_eq!(lines.len(), 2);
    assert_eq!(lines[0]["level"], "warn");
    assert_eq!(lines[1]["task"], "ingest:kraken");
}

/// A build that would give every task, its stand-ins noting their stop in
/// `told`, counting its calls.
fn counting_build(
    calls: &Arc<AtomicUsize>,
    told: &Arc<Mutex<Vec<String>>>,
) -> crate::runtime::reload::BuildFn {
    let calls = Arc::clone(calls);
    let told = Arc::clone(told);
    Box::new(move |task_id, _| {
        calls.fetch_add(1, Ordering::Relaxed);
        Some(task(task_id, OnStop::End, &told))
    })
}

#[test]
fn the_start_builds_ingest_tasks_only_with_the_module_on() {
    let calls = Arc::new(AtomicUsize::new(0));
    let build = counting_build(&calls, &Arc::default());
    let m = manifest(1, &["kraken", "coinbase"], None);
    let build_with = |enable| {
        crate::runtime::reload::build_tasks(&build, &m, settings(enable, "/tmp").modules()).unwrap()
    };

    let (built, not_built) = build_with("record");
    assert!(built.is_empty() && not_built.is_empty(), "off: nothing");
    assert_eq!(calls.load(Ordering::Relaxed), 0, "off: never asked");

    let (built, not_built) = build_with("ingest,record");
    assert_eq!(
        built.into_keys().collect::<Vec<_>>(),
        [id("coinbase"), id("kraken")]
    );
    assert!(not_built.is_empty());
    assert_eq!(calls.load(Ordering::Relaxed), 2);
}

#[test]
fn a_clash_is_refused_with_the_ingest_module_off() {
    let build: crate::runtime::reload::BuildFn = Box::new(|_, _| None);
    let off = settings("record", "/tmp");
    let refused = crate::runtime::reload::build_tasks(&build, &clash_manifest(), off.modules());
    assert_eq!(refused.unwrap_err(), id("kraken"));
}

#[tokio::test(start_paused = true)]
async fn a_reload_with_the_ingest_module_off_starts_no_ingest_task() {
    let told = Arc::default();
    let running = manifest(4, &[], None);
    let new = manifest(5, &["kraken", "orca-solana"], None);
    let (mut fake, loads) = node("reload-ingest-off", &running, vec![(NOW, Ok(new))], &told);
    fake.settings = settings("record", fake.run_dir.to_str().unwrap());
    let calls = Arc::new(AtomicUsize::new(0));
    fake.reloader.build = counting_build(&calls, &told);
    let topic = fake.reloader.handoff.topic.reader();
    send_after(&fake.sender, SECOND, Signal::Reload);
    send_after(&fake.sender, 2 * SECOND, TERM);
    let (exit, capture, _) = fake.run().await;

    assert_eq!(exit, ExitCode::SUCCESS);
    assert_eq!(loads.load(Ordering::Relaxed), 1);
    let reloaded = &capture.the("manifest reloaded")[0];
    assert_eq!(reloaded["rev"], 5);
    assert!(list(reloaded, "started").is_empty());
    assert!(list(reloaded, "restarted").is_empty());
    assert!(capture.the("ingest task not built").is_empty());
    assert_eq!(calls.load(Ordering::Relaxed), 0, "never asked to build");
    assert_eq!(topic.value().revision, 5, "still handed on");
    assert!(told.lock().unwrap().is_empty(), "no task ran");
}
