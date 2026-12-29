use std::io;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use super::*;
use crate::model::{Reason, Status};
use crate::supervisor::ErrorKind;

/// The fixed clock every fixture is written at: 2026-11-30T14:03:22.123456Z.
fn fixed() -> SystemTime {
    UNIX_EPOCH + Duration::new(1_796_047_402, 123_456_000)
}

/// Each `msg`'s sample lines with fixed values, and the fixture they must
/// render to byte for byte. The match is exhaustive, so a line added to
/// the list without a fixture here does not compile.
fn sample(msg: Msg) -> (Vec<Line>, &'static str) {
    match msg {
        Msg::Started => (
            vec![Line::Started {
                version: "0.1.0",
                build: "abc1234",
                pid: 4242,
                workers: 4,
            }],
            include_str!("fixtures/started.jsonl"),
        ),
        Msg::Setting => {
            let line =
                |name: &str, value: Option<&str>, hosts: Option<&[&str]>, from| Line::Setting {
                    name: name.to_owned(),
                    value: value.map(str::to_owned),
                    hosts: hosts.map(|h| h.iter().map(|&s| s.to_owned()).collect()),
                    from,
                };
            let lines = vec![
                line("AWS_REGION", Some("us-east-2"), None, Origin::Set),
                line("DROPSET_NODE_DB_PASSWORD", None, None, Origin::Unset),
                line("DROPSET_NODE_DB_PORT", Some("5432"), None, Origin::Default),
                line("DROPSET_NODE_HEARTBEAT_SECS", Some("5"), None, Origin::Set),
                line("DROPSET_NODE_KRAKEN_SECRET", None, None, Origin::Set),
                line(
                    "DROPSET_NODE_RPC_BASE",
                    None,
                    Some(&["one.example", "two.example:8443"]),
                    Origin::Set,
                ),
            ];
            (lines, include_str!("fixtures/setting.jsonl"))
        }
        Msg::SettingUnused => (
            vec![Line::SettingUnused {
                name: "DROPSET_NODE_RPC_BASES".to_owned(),
            }],
            include_str!("fixtures/setting_unused.jsonl"),
        ),
        Msg::Heartbeat => (
            vec![
                Line::Heartbeat(Beat {
                    interval_ms: 2,
                    storage_down_secs: Some(0),
                    ..Beat::default()
                }),
                Line::Heartbeat(Beat {
                    n: 42,
                    uptime_secs: 2_520,
                    interval_ms: 60_004,
                    running: 5,
                    backoff: 1,
                    parked: 2,
                    restarts: 3,
                    restarts_total: 17,
                    storage_down_secs: None,
                    queue_bytes: 1_048_576,
                    records_dropped: 2,
                    records_dropped_total: 9,
                    records_dropped_kept: 1,
                    records_dropped_kept_total: 4,
                    batches: 12,
                    records_written: 8_400,
                    write_ms_p99: Some(38),
                    manifest_rev: 42,
                    manifest_refused_secs: Some(90),
                }),
            ],
            include_str!("fixtures/heartbeat.jsonl"),
        ),
        Msg::Stopping => (
            vec![
                Line::Stopping {
                    signal: StopSignal::Term,
                },
                Line::Stopping {
                    signal: StopSignal::Int,
                },
            ],
            include_str!("fixtures/stopping.jsonl"),
        ),
        Msg::ShutdownStageOverran => (
            vec![Line::ShutdownStageOverran {
                stage: 2,
                tasks: vec!["ingest:kraken".into(), "sampler".into()],
                deadline_ms: 2_000,
            }],
            include_str!("fixtures/shutdown_stage_overran.jsonl"),
        ),
        Msg::PidFileFailed => (
            vec![Line::PidFileFailed {
                path: "/tmp/dropset-node.pid".to_owned(),
                error: "Permission denied (os error 13)".to_owned(),
            }],
            include_str!("fixtures/pid_file_failed.jsonl"),
        ),
        Msg::PidFileRemovalFailed => (
            vec![Line::PidFileRemovalFailed {
                path: "/tmp/dropset-node.pid".to_owned(),
                error: "Permission denied (os error 13)".to_owned(),
            }],
            include_str!("fixtures/pid_file_removal_failed.jsonl"),
        ),
        Msg::ShuttingDown => (
            vec![Line::ShuttingDown {
                records_unwritten: 0,
            }],
            include_str!("fixtures/shutting_down.jsonl"),
        ),
        Msg::Fatal => {
            let mut lines: Vec<Line> = [
                FatalError::SignalHandler,
                FatalError::Runtime,
                FatalError::SignalThreadEnded,
                FatalError::SupervisorEnded,
                FatalError::ManifestNotLoaded,
                FatalError::NotMigrated,
            ]
            .into_iter()
            .map(|error| Line::Fatal {
                error,
                location: None,
            })
            .collect();
            lines.push(Line::Fatal {
                error: FatalError::Panic,
                location: Some("node/src/main.rs:12:5".into()),
            });
            (lines, include_str!("fixtures/fatal.jsonl"))
        }
        Msg::StopAlreadyInProgress => (
            vec![Line::StopAlreadyInProgress {
                stage: 1,
                remaining_ms: 12_345,
            }],
            include_str!("fixtures/stop_already_in_progress.jsonl"),
        ),
        Msg::HealthFileFailed => (
            vec![Line::HealthFileFailed {
                path: "/run/dropset-node.health".into(),
                error: "no space left on device".into(),
            }],
            include_str!("fixtures/health_file_failed.jsonl"),
        ),
        Msg::StorageDown => (
            vec![Line::StorageDown {
                error: "connection refused".to_owned(),
                since: fixed() - Duration::from_secs(30),
            }],
            include_str!("fixtures/storage_down.jsonl"),
        ),
        Msg::MigrationRefused => (
            vec![Line::MigrationRefused {
                error: "cannot connect to node@db.internal:5432: connection refused".to_owned(),
            }],
            include_str!("fixtures/migration_refused.jsonl"),
        ),
        Msg::StorageUp => (
            vec![Line::StorageUp { down_secs: 30 }],
            include_str!("fixtures/storage_up.jsonl"),
        ),
        Msg::RecordsDropped => (
            vec![Line::RecordsDropped {
                dropped_raw: 1,
                dropped_kept: 0,
                first_seq: 1_204,
            }],
            include_str!("fixtures/records_dropped.jsonl"),
        ),
        Msg::BatchRejected => (
            vec![Line::BatchRejected {
                records: 1_000,
                first_seq: 1_204,
                last_seq: 2_203,
                error: "value too long for type character varying(64)".to_owned(),
            }],
            include_str!("fixtures/batch_rejected.jsonl"),
        ),
        Msg::RecordsGapClosed => (
            vec![Line::RecordsGapClosed {
                dropped_raw: 310,
                dropped_kept: 12,
                dropped_bytes: 418_200,
                first_seq: 1_204,
                last_seq: 1_590,
                from: fixed() - Duration::from_secs(45),
                to: fixed() - Duration::from_secs(2),
            }],
            include_str!("fixtures/records_gap_closed.jsonl"),
        ),
        Msg::ManifestRowLeftOut => (
            vec![Line::ManifestRowLeftOut {
                table: "fee",
                key: "nowhere".to_owned(),
            }],
            include_str!("fixtures/manifest_row_left_out.jsonl"),
        ),
        Msg::Market => (
            vec![
                Line::Market {
                    id: "aerodrome-base:EURC-USDC".to_owned(),
                    base_decimals: 6,
                    quote_decimals: 6,
                    address: Some("0xcdac0d6c6c59727a65f871236188350531885c43".to_owned()),
                },
                Line::Market {
                    id: "kraken:tGBP-USD".to_owned(),
                    base_decimals: 8,
                    quote_decimals: 4,
                    address: None,
                },
            ],
            include_str!("fixtures/market.jsonl"),
        ),
        Msg::ManifestLoaded => (
            vec![
                Line::ManifestLoaded {
                    rev: 41,
                    chains: 3,
                    venues: 6,
                    markets: 13,
                },
                Line::ManifestLoaded {
                    rev: 42,
                    chains: 0,
                    venues: 0,
                    markets: 0,
                },
            ],
            include_str!("fixtures/manifest_loaded.jsonl"),
        ),
        Msg::ManifestRefused => (
            vec![
                Line::ManifestRefused {
                    rev: Some(42),
                    errors: vec!["error: V16: chain base: no RPC list".to_owned()],
                },
                Line::ManifestRefused {
                    rev: None,
                    errors: vec!["timed out after 10 seconds".to_owned()],
                },
            ],
            include_str!("fixtures/manifest_refused.jsonl"),
        ),
        Msg::MarketStatus => {
            let line = |status, previous, previous_secs| Line::MarketStatus {
                market: "kraken:tGBP-USD".to_owned(),
                venue: "kraken".to_owned(),
                status,
                previous,
                previous_secs,
            };
            let gap = Status::Excluded(Reason::Gap);
            let lines = vec![
                line(Status::Live, Status::Syncing, 3),
                line(gap, Status::Live, 2_520),
                line(Status::Excluded(Reason::Disconnected), gap, 0),
            ];
            (lines, include_str!("fixtures/market_status.jsonl"))
        }
        Msg::TaskStopOverran => (
            vec![Line::TaskStopOverran {
                task: "ingest:kraken".into(),
                deadline_ms: 2_000,
            }],
            include_str!("fixtures/task_stop_overran.jsonl"),
        ),
        Msg::TaskFailed => (
            vec![
                Line::TaskFailed {
                    task: "ingest:kraken".into(),
                    error_kind: ErrorKind::Failed,
                    error: Some("connection reset by peer".into()),
                    failures: 3,
                    restart_in_ms: Some(4_620),
                },
                Line::TaskFailed {
                    task: "ingest:kraken".into(),
                    error_kind: ErrorKind::Returned,
                    error: None,
                    failures: 1,
                    restart_in_ms: Some(1_180),
                },
            ],
            include_str!("fixtures/task_failed.jsonl"),
        ),
        Msg::TaskPanicked => (
            vec![
                Line::TaskPanicked {
                    task: "ingest:kraken".into(),
                    location: Some("node/src/ingest/kraken.rs:88:14".into()),
                    message: Some("index out of bounds".into()),
                    failures: 2,
                    restart_in_ms: Some(2_310),
                },
                // While the node stops: no restart follows.
                Line::TaskPanicked {
                    task: "ingest:kraken".into(),
                    location: Some("node/src/ingest/kraken.rs:88:14".into()),
                    message: Some("index out of bounds".into()),
                    failures: 1,
                    restart_in_ms: None,
                },
            ],
            include_str!("fixtures/task_panicked.jsonl"),
        ),
        Msg::TaskRestarted => (
            vec![Line::TaskRestarted {
                task: "ingest:kraken".into(),
                failures: 3,
            }],
            include_str!("fixtures/task_restarted.jsonl"),
        ),
        Msg::TaskParked => (
            vec![Line::TaskParked {
                task: "ingest:kraken".into(),
                error_kind: ErrorKind::Auth,
                error: Some("invalid API key".into()),
                failures: 1,
            }],
            include_str!("fixtures/task_parked.jsonl"),
        ),
        Msg::TaskFinished => (
            vec![Line::TaskFinished {
                task: "refresher:base".into(),
            }],
            include_str!("fixtures/task_finished.jsonl"),
        ),
        Msg::HeartbeatVenue => {
            let busy = VenueBeat {
                n: 42,
                venue: "kraken".to_owned(),
                live: 3,
                syncing: 1,
                excluded: 0,
                updates: 1_250,
                lag_ms_p99: Some(4),
                venue_lag_ms_p99: Some(31),
                resyncs: 1,
                bytes_recorded: 524_288,
            };
            // A quiet venue, and one that gives no time.
            let quiet = VenueBeat {
                n: 42,
                venue: "coinbase".to_owned(),
                live: 2,
                ..VenueBeat::default()
            };
            let no_time = VenueBeat {
                venue: "uniswap-v3".to_owned(),
                venue_lag_ms_p99: None,
                ..busy.clone()
            };
            let lines = [busy, quiet, no_time].map(Line::HeartbeatVenue).to_vec();
            (lines, include_str!("fixtures/heartbeat_venue.jsonl"))
        }
        Msg::FallingBehind => (
            vec![
                Line::FallingBehind(Behind::Lag {
                    venue: "kraken".to_owned(),
                    lag_ms_p99: Some(380),
                }),
                Line::FallingBehind(Behind::Queue {
                    queue_bytes: 70_000_000,
                }),
            ],
            include_str!("fixtures/falling_behind.jsonl"),
        ),
        Msg::CaughtUp => {
            let lag = |lag_ms_p99| {
                Line::CaughtUp(Behind::Lag {
                    venue: "kraken".to_owned(),
                    lag_ms_p99,
                })
            };
            let lines = vec![
                lag(Some(12)),
                // Ended on a beat with no update.
                lag(None),
                Line::CaughtUp(Behind::Queue {
                    queue_bytes: 1_048_576,
                }),
            ];
            (lines, include_str!("fixtures/caught_up.jsonl"))
        }
        Msg::RetentionDayMade => (
            vec![Line::RetentionDayMade {
                day: "2026-12-24".to_owned(),
            }],
            include_str!("fixtures/retention_day_made.jsonl"),
        ),
        Msg::RetentionDayDropped => (
            vec![Line::RetentionDayDropped {
                day: "2026-11-23".to_owned(),
            }],
            include_str!("fixtures/retention_day_dropped.jsonl"),
        ),
        Msg::RetentionRowsDeleted => (
            vec![Line::RetentionRowsDeleted {
                day: "2026-11-23".to_owned(),
                rows: 182_044,
            }],
            include_str!("fixtures/retention_rows_deleted.jsonl"),
        ),
        Msg::RetentionDeferred => (
            vec![Line::RetentionDeferred {
                day: "2026-11-23".to_owned(),
                error: "error returned from database: canceling statement due to lock timeout"
                    .to_owned(),
            }],
            include_str!("fixtures/retention_deferred.jsonl"),
        ),
        Msg::RetentionRefused => (
            vec![Line::RetentionRefused {
                rules: "kraken".to_owned(),
                error: "error: V8: retention kraken/90: keeps more than the rule at 7 days"
                    .to_owned(),
            }],
            include_str!("fixtures/retention_refused.jsonl"),
        ),
        Msg::ManifestReloaded => {
            let ids = |list: &[&str]| list.iter().map(|id| (*id).to_owned()).collect();
            let lines = vec![
                Line::ManifestReloaded {
                    rev: 43,
                    from_rev: 42,
                    started: ids(&["ingest:orca-solana"]),
                    stopped: ids(&["ingest:kraken"]),
                    restarted: ids(&["ingest:base"]),
                    retried: ids(&["ingest:coinbase"]),
                    fees: true,
                    retention: false,
                },
                // Nothing to do.
                Line::ManifestReloaded {
                    rev: 42,
                    from_rev: 42,
                    started: vec![],
                    stopped: vec![],
                    restarted: vec![],
                    retried: vec![],
                    fees: false,
                    retention: false,
                },
            ];
            (lines, include_str!("fixtures/manifest_reloaded.jsonl"))
        }
        Msg::ManifestReloadRefused => (
            vec![
                Line::ManifestReloadRefused {
                    running_rev: 42,
                    rev: Some(43),
                    errors: vec!["error: V16: chain base: no RPC list".to_owned()],
                },
                Line::ManifestReloadRefused {
                    running_rev: 42,
                    rev: None,
                    errors: vec!["timed out after 10 seconds".to_owned()],
                },
            ],
            include_str!("fixtures/manifest_reload_refused.jsonl"),
        ),
        Msg::IngestTaskNotBuilt => (
            vec![Line::IngestTaskNotBuilt {
                task: "ingest:kraken".to_owned(),
            }],
            include_str!("fixtures/ingest_task_not_built.jsonl"),
        ),
        Msg::ChainStreamConnected => (
            vec![ChainLine::Connected {
                chain: "solana".to_owned(),
                host: "ewr.example".to_owned(),
            }]
            .into_iter()
            .map(Line::Chain)
            .collect(),
            include_str!("fixtures/chain_stream_connected.jsonl"),
        ),
        Msg::ChainStreamLost => (
            vec![ChainLine::Lost {
                chain: "solana".to_owned(),
                host: "ewr.example".to_owned(),
                cause: "disconnected",
            }]
            .into_iter()
            .map(Line::Chain)
            .collect(),
            include_str!("fixtures/chain_stream_lost.jsonl"),
        ),
        Msg::ChainStreamStalled => (
            vec![ChainLine::Stalled {
                chain: "solana".to_owned(),
                host: "ewr.example".to_owned(),
                stall_ms: 5_000,
            }]
            .into_iter()
            .map(Line::Chain)
            .collect(),
            include_str!("fixtures/chain_stream_stalled.jsonl"),
        ),
        Msg::ChainFailover => (
            vec![ChainLine::Failover {
                chain: "solana".to_owned(),
                detail: "stream failed (timeout) on ewr.example; trying fra.example:2053"
                    .to_owned(),
                error: "no slot".to_owned(),
            }]
            .into_iter()
            .map(Line::Chain)
            .collect(),
            include_str!("fixtures/chain_failover.jsonl"),
        ),
        Msg::ChainSubscriptionChanged => (
            vec![ChainLine::Changed {
                chain: "solana".to_owned(),
                asked: Asked {
                    subscribers: 2,
                    accounts: 11,
                    mentions: 1,
                },
            }]
            .into_iter()
            .map(Line::Chain)
            .collect(),
            include_str!("fixtures/chain_subscription_changed.jsonl"),
        ),
        Msg::ChainSubscriptionEnded => (
            vec![
                ChainLine::Ended {
                    chain: "solana".to_owned(),
                    subscriber: "ingest:orca-solana".to_owned(),
                    cause: "lagged",
                    error: None,
                },
                ChainLine::Ended {
                    chain: "solana".to_owned(),
                    subscriber: "s2".to_owned(),
                    cause: "invalid",
                    error: Some("a transaction carries no meta"),
                },
            ]
            .into_iter()
            .map(Line::Chain)
            .collect(),
            include_str!("fixtures/chain_subscription_ended.jsonl"),
        ),
        Msg::ChainSubscriptionRefused => (
            vec![ChainLine::Refused {
                chain: "solana".to_owned(),
                host: "ewr.example".to_owned(),
                asked: Asked {
                    subscribers: 2,
                    accounts: 11,
                    mentions: 1,
                },
            }]
            .into_iter()
            .map(Line::Chain)
            .collect(),
            include_str!("fixtures/chain_subscription_refused.jsonl"),
        ),
        Msg::ChainUpdateUnrouted => (
            vec![ChainLine::Unrouted {
                chain: "solana".to_owned(),
                host: "ewr.example".to_owned(),
            }]
            .into_iter()
            .map(Line::Chain)
            .collect(),
            include_str!("fixtures/chain_update_unrouted.jsonl"),
        ),
        Msg::ChainBackupChecked => (
            vec![
                ChainLine::BackupChecked {
                    chain: "solana".to_owned(),
                    host: "ewr.example".to_owned(),
                    backup: "fra.example:2053".to_owned(),
                    slots: 74,
                    median_p99_us: Some((-1_250, 48_000)),
                },
                ChainLine::BackupChecked {
                    chain: "solana".to_owned(),
                    host: "ewr.example".to_owned(),
                    backup: "fra.example:2053".to_owned(),
                    slots: 0,
                    median_p99_us: None,
                },
            ]
            .into_iter()
            .map(Line::Chain)
            .collect(),
            include_str!("fixtures/chain_backup_checked.jsonl"),
        ),
        Msg::ChainBackupCheckFailed => (
            vec![ChainLine::BackupCheckFailed {
                chain: "solana".to_owned(),
                backup: "fra.example:2053".to_owned(),
                error: "no answer in time".to_owned(),
            }]
            .into_iter()
            .map(Line::Chain)
            .collect(),
            include_str!("fixtures/chain_backup_check_failed.jsonl"),
        ),
        Msg::HeartbeatChain => (
            vec![
                ChainLine::Heartbeat(ChainBeat {
                    n: 42,
                    chain: "solana".to_owned(),
                    host: "ewr.example".to_owned(),
                    up_secs: Some(3_600),
                    reconnects: 1,
                    newest_slot: Some(485_193_000),
                    addresses: 12,
                    bytes_received: 1_048_576,
                }),
                ChainLine::Heartbeat(ChainBeat {
                    n: 42,
                    chain: "solana".to_owned(),
                    host: "fra.example:2053".to_owned(),
                    ..ChainBeat::default()
                }),
            ]
            .into_iter()
            .map(Line::Chain)
            .collect(),
            include_str!("fixtures/heartbeat_chain.jsonl"),
        ),
    }
}

/// A heartbeat line numbered `n`, for the tests of the writing itself.
fn beat(n: u64) -> Line {
    Line::Heartbeat(Beat {
        n,
        ..Beat::default()
    })
}

#[test]
fn every_line_matches_its_fixture() {
    for &msg in Msg::ALL {
        let (lines, fixture) = sample(msg);
        let rendered: String = lines.iter().map(|line| render(line, fixed())).collect();
        assert_eq!(rendered, fixture, "the {:?} fixture", msg.as_str());
        for line in &lines {
            assert_eq!(
                line.msg(),
                msg,
                "a {:?} sample is another line",
                msg.as_str()
            );
        }
    }
}

#[test]
fn names_follow_the_format() {
    let word = |w: &str| !w.is_empty() && w.bytes().all(|b| b.is_ascii_lowercase());
    // A field's word may end in digits after a letter, as in `p99`.
    let field_word = |w: &str| {
        let letters = w.trim_end_matches(|c: char| c.is_ascii_digit());
        word(letters)
    };
    for &msg in Msg::ALL {
        let name = msg.as_str();
        assert!(name.split(' ').all(word), "msg {name:?}");
        for line in sample(msg).0 {
            for (field, _) in line.fields() {
                assert!(
                    field.split('_').all(field_word),
                    "field {field:?} of {name:?}"
                );
            }
        }
    }
}

#[test]
fn msg_values_are_unique() {
    for (i, a) in Msg::ALL.iter().enumerate() {
        for b in &Msg::ALL[i + 1..] {
            assert_ne!(a.as_str(), b.as_str());
        }
    }
}

/// The `msg` cell of each row of the table of lines in `docs/node/running.md`.
fn docs_table_msgs(doc: &str) -> Vec<String> {
    doc.lines()
        .skip_while(|line| *line != "## What it prints")
        .skip(1)
        .take_while(|line| !line.starts_with("## "))
        .filter_map(|line| line.strip_prefix("| `"))
        .filter_map(|rest| rest.split_once('`'))
        .map(|(msg, _)| msg.to_owned())
        .collect()
}

#[test]
fn the_docs_table_lists_exactly_the_lines() {
    let doc = include_str!("../../../docs/node/running.md");
    let tabled = docs_table_msgs(doc);
    let listed: Vec<String> = Msg::ALL.iter().map(|m| m.as_str().to_owned()).collect();
    assert_eq!(tabled, listed, "docs/node/running.md, \"What it prints\"");
}

#[test]
fn the_docs_table_reader_sees_rows_only() {
    let doc = "## What it prints\n\n| Line | Level |\n| --- | --- |\n\
               | `a b` | info |\n| `c` | error |\n\n## Next\n\n| `d` | info |\n";
    assert_eq!(docs_table_msgs(doc), ["a b", "c"]);
}

#[test]
fn free_text_and_lists_are_cut() {
    assert_eq!(cut_text("short", 10), "short");
    assert_eq!(cut_text("abcdef", 4), "abc…");
    // Characters, not bytes: a cut never splits one.
    assert_eq!(cut_text("→→→→→", 3), "→→…");
    let list: Vec<String> = (0..5).map(|i| i.to_string()).collect();
    assert_eq!(cut_list(&list, 5), list);
    assert_eq!(cut_list(&list, 3), ["0", "1", "…"]);

    let long = "x".repeat(TEXT_LIMIT + 10);
    let written = json_value(&Value::Text(long));
    assert_eq!(
        written.chars().count(),
        TEXT_LIMIT + 2,
        "the limit plus quotes"
    );
    assert!(written.ends_with("…\""));
    let many: Vec<String> = (0..LIST_LIMIT + 5).map(|i| i.to_string()).collect();
    let written: Vec<String> = serde_json::from_str(&json_value(&Value::List(many))).unwrap();
    assert_eq!(written.len(), LIST_LIMIT);
    assert_eq!(written.last().map(String::as_str), Some("…"));
    assert_eq!(json_value(&Value::Bool(true)), "true");
}

#[test]
fn a_value_is_escaped_inside_its_one_line() {
    let line = render(
        &Line::Started {
            version: "1\n\"2\"",
            build: "b",
            pid: 1,
            workers: 1,
        },
        fixed(),
    );
    assert_eq!(line.matches('\n').count(), 1);
    assert!(line.ends_with("}\n"));
    let parsed: serde_json::Value = serde_json::from_str(&line).unwrap();
    assert_eq!(parsed["version"], "1\n\"2\"");
}

/// A sink the test can read back.
#[derive(Clone, Default)]
struct Shared(Arc<Mutex<Vec<u8>>>);

impl io::Write for Shared {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        self.0.lock().unwrap().write(buf)
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

impl Shared {
    fn text(&self) -> String {
        String::from_utf8(self.0.lock().unwrap().clone()).unwrap()
    }
}

/// A sink whose reader has gone.
struct Gone;

impl io::Write for Gone {
    fn write(&mut self, _: &[u8]) -> io::Result<usize> {
        Err(io::Error::from(io::ErrorKind::BrokenPipe))
    }
    fn flush(&mut self) -> io::Result<()> {
        Err(io::Error::from(io::ErrorKind::BrokenPipe))
    }
}

#[test]
fn the_logger_stamps_with_its_clock() {
    let sink = Shared::default();
    let logger = Logger::new(Box::new(fixed), Box::new(sink.clone()));
    logger.log(&beat(1));
    assert_eq!(sink.text(), render(&beat(1), fixed()));
}

/// A sink that keeps each write apart, and can stop the first one halfway.
#[derive(Clone, Default)]
struct Writes(Arc<Mutex<Vec<Vec<u8>>>>, bool);

impl io::Write for Writes {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        let mut writes = self.0.lock().unwrap();
        // Torn: half of the first write goes out, then the rest fails.
        if self.1 {
            if writes.is_empty() {
                let half = buf.len() / 2;
                writes.push(buf[..half].to_vec());
                return Ok(half);
            }
            self.1 = false;
            return Err(io::Error::from(io::ErrorKind::WouldBlock));
        }
        writes.push(buf.to_vec());
        Ok(buf.len())
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

#[test]
fn each_line_is_one_write() {
    let sink = Writes::default();
    let logger = Logger::new(Box::new(fixed), Box::new(sink.clone()));
    let lines = [beat(1), beat(2)];
    for line in &lines {
        logger.log(line);
    }
    let writes = sink.0.lock().unwrap().clone();
    let expected: Vec<Vec<u8>> = lines
        .iter()
        .map(|l| render(l, fixed()).into_bytes())
        .collect();
    assert_eq!(writes, expected);
}

#[test]
fn a_line_after_a_torn_write_starts_on_its_own() {
    let sink = Writes(Arc::default(), true);
    let logger = Logger::new(Box::new(fixed), Box::new(sink.clone()));
    logger.log(&beat(1));
    logger.log(&beat(2));
    logger.log(&beat(3));
    let text = String::from_utf8(sink.0.lock().unwrap().concat()).unwrap();
    let lines: Vec<&str> = text.lines().collect();
    // The fragment of the first line, then the next two, each whole.
    assert_eq!(lines.len(), 3, "{text:?}");
    for (line, n) in lines[1..].iter().zip([2, 3]) {
        assert_eq!(format!("{line}\n"), render(&beat(n), fixed()));
    }
}

/// A sink whose first write fails before any byte goes out.
struct RefusesOnce(bool, Shared);

impl io::Write for RefusesOnce {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        if !self.0 {
            self.0 = true;
            return Err(io::Error::from(io::ErrorKind::StorageFull));
        }
        self.1.write(buf)
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

#[test]
fn a_write_refused_whole_leaves_no_empty_line() {
    let sink = Shared::default();
    let logger = Logger::new(Box::new(fixed), Box::new(RefusesOnce(false, sink.clone())));
    logger.log(&beat(1));
    logger.log(&beat(2));
    assert_eq!(sink.text(), render(&beat(2), fixed()));
}

#[test]
fn lines_from_many_threads_never_mix() {
    let sink = Shared::default();
    let logger = Arc::new(Logger::new(Box::new(fixed), Box::new(sink.clone())));
    let threads: Vec<_> = (0..8)
        .map(|_| {
            let logger = Arc::clone(&logger);
            thread::spawn(move || {
                for n in 0..200 {
                    logger.log(&beat(n));
                }
            })
        })
        .collect();
    for handle in threads {
        handle.join().unwrap();
    }
    let text = sink.text();
    assert_eq!(text.lines().count(), 8 * 200);
    for line in text.lines() {
        let parsed: serde_json::Value = serde_json::from_str(line).unwrap();
        assert_eq!(parsed["msg"], "heartbeat");
    }
}

#[test]
fn a_failed_write_is_ignored() {
    let logger = Logger::new(Box::new(fixed), Box::new(Gone));
    logger.log(&beat(1));
    logger.log(&beat(2));
}

#[test]
fn a_panic_inside_the_logger_loses_one_line_only() {
    let sink = Shared::default();
    let calls = AtomicUsize::new(0);
    let clock = move || {
        assert!(
            calls.fetch_add(1, Ordering::Relaxed) != 0,
            "the first stamp fails"
        );
        fixed()
    };
    let logger = Logger::new(Box::new(clock), Box::new(sink.clone()));
    logger.log(&beat(1));
    logger.log(&beat(2));
    assert_eq!(sink.text(), render(&beat(2), fixed()));
}

/// A sink that panics on its first write, while the logger holds its lock.
struct PanicsOnce(bool, Shared);

impl io::Write for PanicsOnce {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        if !self.0 {
            self.0 = true;
            panic!("the sink fails");
        }
        self.1.write(buf)
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

#[test]
fn a_panic_under_the_lock_does_not_shut_it() {
    let sink = Shared::default();
    let logger = Logger::new(Box::new(fixed), Box::new(PanicsOnce(false, sink.clone())));
    logger.log(&beat(1));
    logger.log(&beat(2));
    // The panicking write may have stopped partway, so the next line is
    // started on a line of its own.
    assert_eq!(sink.text(), format!("\n{}", render(&beat(2), fixed())));
}
