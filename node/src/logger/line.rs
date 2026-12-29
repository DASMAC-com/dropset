//! The node's one list of lines. A line is added here, with a fixture in
//! `fixtures/` and a row in the table in `docs/node/running.md`; the tests hold the
//! three together. A line whose event does not exist yet is listed here
//! with its fixture, and first written by the build that creates its
//! event.

use std::time::SystemTime;

use super::{time, ChainLine, Level, Value};
use crate::exit::Exit;
use crate::model::Status;
use crate::supervisor::ErrorKind;

/// Every line the node writes, with its fields.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Line {
    /// Once, when setup is over: the first line of every run that gets
    /// that far.
    Started {
        version: &'static str,
        build: &'static str,
        pid: u32,
        /// The async runtime's worker threads, the setting's value.
        workers: u64,
    },
    /// At each heartbeat, from the supervisor's loop.
    Heartbeat(Beat),
    /// Once, when the first stop signal arrives, before the first stage.
    Stopping { signal: StopSignal },
    /// A stop stage passed its deadline and its tasks were aborted.
    ShutdownStageOverran {
        /// 1, 2 or 3.
        stage: u64,
        /// The ids of the tasks aborted.
        tasks: Vec<String>,
        deadline_ms: u64,
    },
    /// One per setting after `started`, in name order. `value` is left out
    /// for a secret and an RPC list; `hosts` is only an RPC list's, each
    /// entry's HTTP host, with its port when not the default.
    Setting {
        name: String,
        value: Option<String>,
        hosts: Option<Vec<String>>,
        from: Origin,
    },
    /// After the `setting` lines, one per RPC list whose chain is not in
    /// the manifest: likely a mistyped name, which is not an error.
    SettingUnused { name: String },
    /// Just after `started`, when the pid file could not be written; the
    /// node runs on without it. `error` is the system's text for the
    /// failure, which names no secret.
    PidFileFailed { path: String, error: String },
    /// Just before `shutting down`, when the pid file could not be removed;
    /// the exit status is unchanged.
    PidFileRemovalFailed { path: String, error: String },
    /// The last line of a clean stop, before exit status 0.
    ShuttingDown {
        /// Records not stored at exit, counted once the writer has ended:
        /// the entries still queued plus those the writer held.
        records_unwritten: u64,
    },
    /// The last line of a failed run, which then exits with the code the
    /// line names.
    Fatal {
        error: FatalError,
        /// `file:line:column`, only for a panic outside every task.
        location: Option<String>,
    },
    /// A second stop signal arrived during the stop, which goes on.
    StopAlreadyInProgress { stage: u64, remaining_ms: u64 },
    /// The health file could not be written: at the first write, and
    /// after one that worked, never while writes keep failing.
    HealthFileFailed { path: String, error: String },
    /// Each time the storage signal goes down, and at the first failed
    /// write of a run never up. `error` is the failure's text; `since` is
    /// when storage went down, the run's start if it was never up.
    StorageDown { error: String, since: SystemTime },
    /// Each time the storage signal goes up, the first time in a run
    /// included, with the whole seconds it was down.
    StorageUp { down_secs: u64 },
    /// Once per run of drops: at the drop or lost batch that opens it, or
    /// at the clear that leaves one open. Its counts are those as it is
    /// written.
    RecordsDropped {
        dropped_raw: u64,
        dropped_kept: u64,
        first_seq: u64,
    },
    /// The first batch the sink rejected since the drop state was last
    /// cleared, beside its `records dropped`: its record count, its first
    /// and last `seq`, and the sink's text.
    BatchRejected {
        records: u64,
        first_seq: u64,
        last_seq: u64,
        error: String,
    },
    /// When a stored gap record is cleared: the run it closed.
    RecordsGapClosed {
        dropped_raw: u64,
        dropped_kept: u64,
        dropped_bytes: u64,
        first_seq: u64,
        last_seq: u64,
        from: SystemTime,
        to: SystemTime,
    },
    /// At each manifest load, before the `market` lines: a fee or
    /// retention row dropped because its venue's exchange is one this
    /// binary does not know. `table` is the table's name without
    /// `manifest_`; `key` is the row's venue.
    ManifestRowLeftOut { table: &'static str, key: String },
    /// At each manifest load, one per switched-on market in id order.
    /// `address` is a pool market's pool, left out on an exchange.
    Market {
        id: String,
        base_decimals: u8,
        quote_decimals: u8,
        address: Option<String>,
    },
    /// At each manifest load, after the `market` lines; at `warn` when no
    /// market is on.
    ManifestLoaded {
        rev: u64,
        chains: u64,
        venues: u64,
        markets: u64,
    },
    /// A load that gave no manifest. `rev` is the revision read, left out
    /// when the database was not read; `errors` is the violation lines, or
    /// the database's one.
    ManifestRefused {
        rev: Option<u64>,
        errors: Vec<String>,
    },
    /// Each time a market's status changes, never for its first state; at
    /// `warn` when the new status is excluded. `previous_secs` is how long
    /// the status before lasted, in whole seconds.
    MarketStatus {
        market: String,
        venue: String,
        status: Status,
        previous: Status,
        previous_secs: u64,
    },
    /// A task a plan stopped had not ended by the deadline, and was
    /// aborted.
    TaskStopOverran { task: String, deadline_ms: u64 },
    /// A task returned an error, or returned without being told to stop,
    /// and will be restarted. `error`, scrubbed, is left out for
    /// `returned`; `restart_in_ms` is the wait before the restart.
    TaskFailed {
        task: String,
        error_kind: ErrorKind,
        error: Option<String>,
        failures: u32,
        restart_in_ms: Option<u64>,
    },
    /// A task ended in a panic, even one told to stop. `location` is
    /// `file:line:column`; `message` is the hook's, scrubbed and cut;
    /// `restart_in_ms` is left out when it will not be started again.
    TaskPanicked {
        task: String,
        location: Option<String>,
        message: Option<String>,
        failures: u32,
        restart_in_ms: Option<u64>,
    },
    /// A failed or panicked task is started again, after its wait, with
    /// the count its failure line carried.
    TaskRestarted { task: String, failures: u32 },
    /// Once, when a `config` or `auth` error parks a running task.
    TaskParked {
        task: String,
        error_kind: ErrorKind,
        error: Option<String>,
        failures: u32,
    },
    /// Once, when a run-once task ends without an error.
    TaskFinished { task: String },
    /// At each heartbeat, straight after its `heartbeat` line: one per
    /// venue instance, in the manifest's order.
    HeartbeatVenue(VenueBeat),
    /// At the beat where a venue or the queue starts falling behind.
    FallingBehind(Behind),
    /// At the first beat where a condition `falling behind` started has
    /// ended.
    CaughtUp(Behind),
    /// Setup's migration of the database failed, just before `fatal`;
    /// `error` is the database error's text, which names no secret.
    MigrationRefused { error: String },
    /// A retention run made the exchange raw table's partition for `day`,
    /// a UTC date (`2026-12-17`).
    RetentionDayMade { day: String },
    /// A retention run dropped the day's partition, every venue having let
    /// it go.
    RetentionDayDropped { day: String },
    /// A retention run deleted, from a day some venues still keep, the
    /// `rows` of the venues that have let it go.
    RetentionRowsDeleted { day: String, rows: u64 },
    /// A retention run's drop of a day, or delete from one, gave up on a
    /// lock wait or the statement limit, its `error` the database's; the
    /// next run tries again.
    RetentionDeferred { day: String, error: String },
    /// A retention run found a refused row in a set of rules, so deleted
    /// nothing under them: `rules` is their venue, or `*` for the rules
    /// with no venue, and `error` the first refusal as the manifest's
    /// checks print it.
    RetentionRefused { rules: String, error: String },
    /// A reload that loaded, after the manifest's own lines: the four task
    /// lists `apply` answered, and whether the fee and retention rows
    /// changed. A reload with nothing to do has `rev` equal to `from_rev`.
    ManifestReloaded {
        rev: u64,
        from_rev: u64,
        started: Vec<String>,
        stopped: Vec<String>,
        restarted: Vec<String>,
        retried: Vec<String>,
        fees: bool,
        retention: bool,
    },
    /// A reload that did not load, which changed nothing. `rev` is the
    /// database's revision, left out when it was not read.
    ManifestReloadRefused {
        running_rev: u64,
        rev: Option<u64>,
        errors: Vec<String>,
    },
    /// At each load, once per ingest task no adapter is built for, or a
    /// Solana chain's with no Geyser list; the task is not started.
    IngestTaskNotBuilt { task: String },
    /// About a chain's one Geyser stream.
    Chain(ChainLine),
}

/// One venue's numbers at a beat. A count covers the time since the
/// previous beat, but `live`, `syncing` and `excluded`, which are now.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct VenueBeat {
    /// The beat's number, the `heartbeat` line's `n`.
    pub n: u64,
    /// The venue instance's id.
    pub venue: String,
    pub live: u64,
    pub syncing: u64,
    pub excluded: u64,
    /// Live copies published.
    pub updates: u64,
    /// The update lag's 99th percentile, whole milliseconds rounded up;
    /// `None` with no update.
    pub lag_ms_p99: Option<u64>,
    /// The venue lag's, likewise; `None` with nothing measured.
    pub venue_lag_ms_p99: Option<u64>,
    /// Changes into syncing.
    pub resyncs: u64,
    /// Bytes of the venue's records in batches the sink accepted.
    pub bytes_recorded: u64,
}

/// What a `falling behind` or `caught up` line is about.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Behind {
    /// A venue's update lag, with the figure its venue line of the same
    /// beat carries: `None` only for a `caught up` on a beat with no
    /// update.
    Lag {
        venue: String,
        lag_ms_p99: Option<u64>,
    },
    /// The record queue, with its byte count at the beat.
    Queue { queue_bytes: u64 },
}

impl Behind {
    fn fields(&self) -> Vec<(&'static str, Value)> {
        match self {
            Behind::Lag { venue, lag_ms_p99 } => {
                let mut fields = vec![
                    ("cause", Value::Text("lag".to_owned())),
                    ("venue", Value::Text(venue.clone())),
                ];
                if let Some(millis) = lag_ms_p99 {
                    fields.push(("lag_ms_p99", Value::Number(*millis)));
                }
                fields
            }
            Behind::Queue { queue_bytes } => vec![
                ("cause", Value::Text("queue".to_owned())),
                ("queue_bytes", Value::Number(*queue_bytes)),
            ],
        }
    }
}

/// A status's name on a line, without its reason.
fn status_name(status: Status) -> &'static str {
    match status {
        Status::Syncing => "syncing",
        Status::Live => "live",
        Status::Excluded(_) => "excluded",
    }
}

/// Where a setting's value came from; a secret is only `Set` or `Unset`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Origin {
    Default,
    Set,
    Unset,
}

impl Origin {
    pub fn as_str(self) -> &'static str {
        match self {
            Origin::Default => "default",
            Origin::Set => "set",
            Origin::Unset => "unset",
        }
    }
}

/// One heartbeat's numbers. A count with no ending covers the time since
/// the previous beat; one ending `_total` covers the time since start.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Beat {
    /// The beat's number, from 0.
    pub n: u64,
    /// Whole seconds since `started`, rounded down.
    pub uptime_secs: u64,
    /// Milliseconds since the previous beat, or since `started` on beat 0.
    pub interval_ms: u64,
    pub running: u64,
    pub backoff: u64,
    pub parked: u64,
    pub restarts: u64,
    pub restarts_total: u64,
    /// Whole seconds storage has been down, `None` while it is up.
    pub storage_down_secs: Option<u64>,
    /// The queue's byte count now: everything not yet stored.
    pub queue_bytes: u64,
    /// Records dropped, of every kind and from both sources.
    pub records_dropped: u64,
    pub records_dropped_total: u64,
    /// Of those, the kept-for-good kinds: all but an exchange's raw
    /// messages.
    pub records_dropped_kept: u64,
    pub records_dropped_kept_total: u64,
    /// Batches the sink accepted.
    pub batches: u64,
    /// Records in those batches.
    pub records_written: u64,
    /// The 99th percentile of the times of the writes since the previous
    /// beat, `None` with no write.
    pub write_ms_p99: Option<u64>,
    /// The running manifest's revision.
    pub manifest_rev: u64,
    /// Whole seconds since the first of the reload refusals now standing,
    /// `None` once a reload has loaded.
    pub manifest_refused_secs: Option<u64>,
}

/// The two signals that stop the node.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StopSignal {
    Term,
    Int,
}

impl StopSignal {
    pub fn as_str(self) -> &'static str {
        match self {
            StopSignal::Term => "SIGTERM",
            StopSignal::Int => "SIGINT",
        }
    }
}

/// The failures that end the node with a `fatal` line. Each one's text is
/// the node's own wording, from the name of the step that failed, never an
/// error's description: no library or system text reaches the line.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FatalError {
    /// The stop and reload signal handlers could not be installed.
    SignalHandler,
    /// The async runtime could not be built.
    Runtime,
    /// The signal stream ended without a stop signal.
    SignalThreadEnded,
    /// The supervisor's loop returned while the node was running.
    SupervisorEnded,
    /// The manifest could not be loaded at start.
    ManifestNotLoaded,
    /// Setup could not migrate the database.
    NotMigrated,
    /// A panic outside every supervised task, which the panic hook writes.
    Panic,
}

impl FatalError {
    pub fn text(self) -> &'static str {
        match self {
            FatalError::SignalHandler => "cannot install the signal handler",
            FatalError::Runtime => "cannot build the async runtime",
            FatalError::SignalThreadEnded => "the signal thread ended unexpectedly",
            FatalError::SupervisorEnded => "the supervisor loop ended unexpectedly",
            FatalError::ManifestNotLoaded => "the manifest could not be loaded",
            FatalError::NotMigrated => "the database could not be migrated",
            FatalError::Panic => "panicked outside any task",
        }
    }

    /// How the node ends; the line names the number too: `Setting` for
    /// setup, `Failed` for a failure while running, `Panic` for a panic.
    pub fn exit(self) -> Exit {
        match self {
            FatalError::SignalHandler
            | FatalError::Runtime
            | FatalError::ManifestNotLoaded
            | FatalError::NotMigrated => Exit::Setting,
            FatalError::SignalThreadEnded | FatalError::SupervisorEnded => Exit::Failed,
            FatalError::Panic => Exit::Panic,
        }
    }
}

/// Declares `Msg` and its full list from one table, so no `msg` can exist
/// outside the list the tests walk.
macro_rules! msgs {
    ($($variant:ident => $name:literal,)*) => {
        /// A line's `msg`, the name it is known by: unique across the node,
        /// and never renamed or reused.
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        pub enum Msg {
            $($variant,)*
        }

        impl Msg {
            /// Every `msg`, in the order `docs/node/running.md` tables them.
            #[cfg(test)]
            pub const ALL: &[Msg] = &[$(Msg::$variant,)*];

            pub fn as_str(self) -> &'static str {
                match self {
                    $(Msg::$variant => $name,)*
                }
            }
        }
    };
}

msgs! {
    Started => "started",
    Setting => "setting",
    SettingUnused => "setting unused",
    Heartbeat => "heartbeat",
    Stopping => "stopping",
    ShutdownStageOverran => "shutdown stage overran",
    PidFileFailed => "pid file failed",
    PidFileRemovalFailed => "pid file removal failed",
    ShuttingDown => "shutting down",
    Fatal => "fatal",
    StopAlreadyInProgress => "stop already in progress",
    HealthFileFailed => "health file failed",
    StorageDown => "storage down",
    StorageUp => "storage up",
    RecordsDropped => "records dropped",
    BatchRejected => "batch rejected",
    RecordsGapClosed => "records gap closed",
    ManifestRowLeftOut => "manifest row left out",
    Market => "market",
    ManifestLoaded => "manifest loaded",
    ManifestRefused => "manifest refused",
    MarketStatus => "market status",
    TaskStopOverran => "task stop overran",
    TaskFailed => "task failed",
    TaskPanicked => "task panicked",
    TaskRestarted => "task restarted",
    TaskParked => "task parked",
    TaskFinished => "task finished",
    HeartbeatVenue => "heartbeat venue",
    FallingBehind => "falling behind",
    CaughtUp => "caught up",
    MigrationRefused => "migration refused",
    RetentionDayMade => "retention day made",
    RetentionDayDropped => "retention day dropped",
    RetentionRowsDeleted => "retention rows deleted",
    RetentionDeferred => "retention deferred",
    RetentionRefused => "retention refused",
    ManifestReloaded => "manifest reloaded",
    ManifestReloadRefused => "manifest reload refused",
    IngestTaskNotBuilt => "ingest task not built",
    ChainStreamConnected => "chain stream connected",
    ChainStreamLost => "chain stream lost",
    ChainStreamStalled => "chain stream stalled",
    ChainFailover => "chain failover",
    ChainSubscriptionChanged => "chain subscription changed",
    ChainSubscriptionEnded => "chain subscription ended",
    ChainSubscriptionRefused => "chain subscription refused",
    ChainUpdateUnrouted => "chain update unrouted",
    ChainBackupChecked => "chain backup checked",
    ChainBackupCheckFailed => "chain backup check failed",
    HeartbeatChain => "heartbeat chain",
}

impl Line {
    pub fn msg(&self) -> Msg {
        match self {
            Line::Started { .. } => Msg::Started,
            Line::Heartbeat(_) => Msg::Heartbeat,
            Line::Stopping { .. } => Msg::Stopping,
            Line::ShutdownStageOverran { .. } => Msg::ShutdownStageOverran,
            Line::Setting { .. } => Msg::Setting,
            Line::SettingUnused { .. } => Msg::SettingUnused,
            Line::PidFileFailed { .. } => Msg::PidFileFailed,
            Line::PidFileRemovalFailed { .. } => Msg::PidFileRemovalFailed,
            Line::ShuttingDown { .. } => Msg::ShuttingDown,
            Line::Fatal { .. } => Msg::Fatal,
            Line::StopAlreadyInProgress { .. } => Msg::StopAlreadyInProgress,
            Line::HealthFileFailed { .. } => Msg::HealthFileFailed,
            Line::StorageDown { .. } => Msg::StorageDown,
            Line::StorageUp { .. } => Msg::StorageUp,
            Line::RecordsDropped { .. } => Msg::RecordsDropped,
            Line::BatchRejected { .. } => Msg::BatchRejected,
            Line::RecordsGapClosed { .. } => Msg::RecordsGapClosed,
            Line::ManifestRowLeftOut { .. } => Msg::ManifestRowLeftOut,
            Line::Market { .. } => Msg::Market,
            Line::ManifestLoaded { .. } => Msg::ManifestLoaded,
            Line::ManifestRefused { .. } => Msg::ManifestRefused,
            Line::MarketStatus { .. } => Msg::MarketStatus,
            Line::TaskStopOverran { .. } => Msg::TaskStopOverran,
            Line::TaskFailed { .. } => Msg::TaskFailed,
            Line::TaskPanicked { .. } => Msg::TaskPanicked,
            Line::TaskRestarted { .. } => Msg::TaskRestarted,
            Line::TaskParked { .. } => Msg::TaskParked,
            Line::TaskFinished { .. } => Msg::TaskFinished,
            Line::HeartbeatVenue(_) => Msg::HeartbeatVenue,
            Line::FallingBehind(_) => Msg::FallingBehind,
            Line::CaughtUp(_) => Msg::CaughtUp,
            Line::MigrationRefused { .. } => Msg::MigrationRefused,
            Line::RetentionDayMade { .. } => Msg::RetentionDayMade,
            Line::RetentionDayDropped { .. } => Msg::RetentionDayDropped,
            Line::RetentionRowsDeleted { .. } => Msg::RetentionRowsDeleted,
            Line::RetentionDeferred { .. } => Msg::RetentionDeferred,
            Line::RetentionRefused { .. } => Msg::RetentionRefused,
            Line::ManifestReloaded { .. } => Msg::ManifestReloaded,
            Line::ManifestReloadRefused { .. } => Msg::ManifestReloadRefused,
            Line::IngestTaskNotBuilt { .. } => Msg::IngestTaskNotBuilt,
            Line::Chain(line) => line.msg(),
        }
    }

    pub fn level(&self) -> Level {
        match self {
            Line::ManifestLoaded { markets: 0, .. }
            | Line::MarketStatus {
                status: Status::Excluded(_),
                ..
            } => Level::Warn,
            Line::MarketStatus { .. } => Level::Info,
            Line::Chain(line) => line.level(),
            Line::Started { .. }
            | Line::Heartbeat(_)
            | Line::Stopping { .. }
            | Line::Setting { .. }
            | Line::ShuttingDown { .. }
            | Line::StopAlreadyInProgress { .. }
            | Line::StorageUp { .. }
            | Line::Market { .. }
            | Line::ManifestLoaded { .. }
            | Line::ManifestReloaded { .. }
            | Line::TaskRestarted { .. }
            | Line::TaskFinished { .. }
            | Line::HeartbeatVenue(_)
            | Line::CaughtUp(_)
            | Line::RetentionDayMade { .. }
            | Line::RetentionDayDropped { .. }
            | Line::RetentionRowsDeleted { .. } => Level::Info,
            Line::RetentionDeferred { .. } | Line::RetentionRefused { .. } => Level::Warn,
            Line::ShutdownStageOverran { .. }
            | Line::FallingBehind(_)
            | Line::SettingUnused { .. }
            | Line::PidFileFailed { .. }
            | Line::PidFileRemovalFailed { .. }
            | Line::HealthFileFailed { .. }
            | Line::RecordsGapClosed { .. }
            | Line::ManifestRowLeftOut { .. }
            | Line::IngestTaskNotBuilt { .. }
            | Line::TaskStopOverran { .. } => Level::Warn,
            Line::Fatal { .. }
            | Line::MigrationRefused { .. }
            | Line::StorageDown { .. }
            | Line::RecordsDropped { .. }
            | Line::BatchRejected { .. }
            | Line::ManifestRefused { .. }
            | Line::ManifestReloadRefused { .. }
            | Line::TaskFailed { .. }
            | Line::TaskPanicked { .. }
            | Line::TaskParked { .. } => Level::Error,
        }
    }

    /// The line's own fields after `ts`, `level` and `msg`, in their fixed
    /// order. A field added later goes last.
    pub fn fields(&self) -> Vec<(&'static str, Value)> {
        let number = Value::Number;
        let text = |text: &str| Value::Text(text.to_owned());
        match self {
            Line::Started {
                version,
                build,
                pid,
                workers,
            } => vec![
                ("version", text(version)),
                ("build", text(build)),
                ("pid", number(u64::from(*pid))),
                ("workers", number(*workers)),
            ],
            Line::Heartbeat(beat) => {
                let storage = if beat.storage_down_secs.is_some() {
                    "down"
                } else {
                    "up"
                };
                let mut fields = vec![
                    ("n", number(beat.n)),
                    ("uptime_secs", number(beat.uptime_secs)),
                    ("interval_ms", number(beat.interval_ms)),
                    (
                        "tasks",
                        Value::Counts(vec![
                            ("running", beat.running),
                            ("backoff", beat.backoff),
                            ("parked", beat.parked),
                        ]),
                    ),
                    ("restarts", number(beat.restarts)),
                    ("restarts_total", number(beat.restarts_total)),
                    ("storage", text(storage)),
                ];
                if let Some(secs) = beat.storage_down_secs {
                    fields.push(("storage_down_secs", number(secs)));
                }
                fields.extend([
                    ("queue_bytes", number(beat.queue_bytes)),
                    ("records_dropped", number(beat.records_dropped)),
                    ("records_dropped_total", number(beat.records_dropped_total)),
                    ("records_dropped_kept", number(beat.records_dropped_kept)),
                    (
                        "records_dropped_kept_total",
                        number(beat.records_dropped_kept_total),
                    ),
                    ("batches", number(beat.batches)),
                    ("records_written", number(beat.records_written)),
                ]);
                if let Some(millis) = beat.write_ms_p99 {
                    fields.push(("write_ms_p99", number(millis)));
                }
                fields.push(("manifest_rev", number(beat.manifest_rev)));
                if let Some(secs) = beat.manifest_refused_secs {
                    fields.push(("manifest_refused_secs", number(secs)));
                }
                fields
            }
            Line::Stopping { signal } => vec![("signal", text(signal.as_str()))],
            Line::ShutdownStageOverran {
                stage,
                tasks,
                deadline_ms,
            } => vec![
                ("stage", number(*stage)),
                ("tasks", Value::List(tasks.clone())),
                ("deadline_ms", number(*deadline_ms)),
            ],
            Line::Setting {
                name,
                value,
                hosts,
                from,
            } => {
                let mut fields = vec![("name", text(name))];
                if let Some(value) = value {
                    fields.push(("value", text(value)));
                }
                if let Some(hosts) = hosts {
                    fields.push(("hosts", Value::List(hosts.clone())));
                }
                fields.push(("from", text(from.as_str())));
                fields
            }
            Line::SettingUnused { name } => vec![("name", text(name))],
            Line::ShuttingDown { records_unwritten } => {
                vec![("records_unwritten", number(*records_unwritten))]
            }
            Line::Fatal { error, location } => {
                let mut fields = vec![("error", text(error.text()))];
                if let Some(location) = location {
                    fields.push(("location", text(location)));
                }
                fields.push(("exit_code", number(u64::from(error.exit().code()))));
                fields
            }
            Line::StopAlreadyInProgress {
                stage,
                remaining_ms,
            } => vec![
                ("stage", number(*stage)),
                ("remaining_ms", number(*remaining_ms)),
            ],
            Line::PidFileFailed { path, error }
            | Line::PidFileRemovalFailed { path, error }
            | Line::HealthFileFailed { path, error } => {
                vec![("path", text(path)), ("error", text(error))]
            }
            Line::StorageDown { error, since } => vec![
                ("error", text(error)),
                ("since", Value::Text(time::rfc3339_micros(*since))),
            ],
            Line::StorageUp { down_secs } => vec![("down_secs", number(*down_secs))],
            Line::RecordsDropped {
                dropped_raw,
                dropped_kept,
                first_seq,
            } => vec![
                ("dropped_raw", number(*dropped_raw)),
                ("dropped_kept", number(*dropped_kept)),
                ("first_seq", number(*first_seq)),
            ],
            Line::BatchRejected {
                records,
                first_seq,
                last_seq,
                error,
            } => vec![
                ("records", number(*records)),
                ("first_seq", number(*first_seq)),
                ("last_seq", number(*last_seq)),
                ("error", text(error)),
            ],
            Line::RecordsGapClosed {
                dropped_raw,
                dropped_kept,
                dropped_bytes,
                first_seq,
                last_seq,
                from,
                to,
            } => vec![
                ("dropped_raw", number(*dropped_raw)),
                ("dropped_kept", number(*dropped_kept)),
                ("dropped_bytes", number(*dropped_bytes)),
                ("first_seq", number(*first_seq)),
                ("last_seq", number(*last_seq)),
                ("from", Value::Text(time::rfc3339_micros(*from))),
                ("to", Value::Text(time::rfc3339_micros(*to))),
            ],
            Line::ManifestRowLeftOut { table, key } => {
                vec![("table", text(table)), ("key", text(key))]
            }
            Line::Market {
                id,
                base_decimals,
                quote_decimals,
                address,
            } => {
                let mut fields = vec![
                    ("id", text(id)),
                    ("base_decimals", number(u64::from(*base_decimals))),
                    ("quote_decimals", number(u64::from(*quote_decimals))),
                ];
                if let Some(address) = address {
                    fields.push(("address", text(address)));
                }
                fields
            }
            Line::ManifestLoaded {
                rev,
                chains,
                venues,
                markets,
            } => vec![
                ("rev", number(*rev)),
                ("chains", number(*chains)),
                ("venues", number(*venues)),
                ("markets", number(*markets)),
            ],
            Line::ManifestRefused { rev, errors } => {
                let mut fields = Vec::new();
                if let Some(rev) = rev {
                    fields.push(("rev", number(*rev)));
                }
                fields.push(("errors", Value::List(errors.clone())));
                fields
            }
            Line::MarketStatus {
                market,
                venue,
                status,
                previous,
                previous_secs,
            } => {
                let mut fields = vec![
                    ("market", text(market)),
                    ("venue", text(venue)),
                    ("status", text(status_name(*status))),
                ];
                if let Status::Excluded(reason) = status {
                    fields.push(("reason", text(reason.as_str())));
                }
                fields.extend([
                    ("previous", text(status_name(*previous))),
                    ("previous_secs", number(*previous_secs)),
                ]);
                fields
            }
            Line::TaskStopOverran { task, deadline_ms } => {
                vec![("task", text(task)), ("deadline_ms", number(*deadline_ms))]
            }
            Line::TaskFailed {
                task,
                error_kind,
                error,
                failures,
                restart_in_ms,
            } => {
                let mut fields = vec![
                    ("task", text(task)),
                    ("error_kind", text(error_kind.as_str())),
                ];
                if let Some(error) = error {
                    fields.push(("error", text(error)));
                }
                fields.push(("failures", number(u64::from(*failures))));
                if let Some(millis) = restart_in_ms {
                    fields.push(("restart_in_ms", number(*millis)));
                }
                fields
            }
            Line::TaskPanicked {
                task,
                location,
                message,
                failures,
                restart_in_ms,
            } => {
                let mut fields = vec![("task", text(task))];
                if let Some(location) = location {
                    fields.push(("location", text(location)));
                }
                if let Some(message) = message {
                    fields.push(("message", text(message)));
                }
                fields.push(("failures", number(u64::from(*failures))));
                if let Some(millis) = restart_in_ms {
                    fields.push(("restart_in_ms", number(*millis)));
                }
                fields
            }
            Line::TaskRestarted { task, failures } => vec![
                ("task", text(task)),
                ("failures", number(u64::from(*failures))),
            ],
            Line::TaskParked {
                task,
                error_kind,
                error,
                failures,
            } => {
                let mut fields = vec![
                    ("task", text(task)),
                    ("error_kind", text(error_kind.as_str())),
                ];
                if let Some(error) = error {
                    fields.push(("error", text(error)));
                }
                fields.push(("failures", number(u64::from(*failures))));
                fields
            }
            Line::TaskFinished { task } => vec![("task", text(task))],
            Line::HeartbeatVenue(beat) => {
                let mut fields = vec![
                    ("n", number(beat.n)),
                    ("venue", text(&beat.venue)),
                    ("live", number(beat.live)),
                    ("syncing", number(beat.syncing)),
                    ("excluded", number(beat.excluded)),
                    ("updates", number(beat.updates)),
                ];
                if let Some(millis) = beat.lag_ms_p99 {
                    fields.push(("lag_ms_p99", number(millis)));
                }
                if let Some(millis) = beat.venue_lag_ms_p99 {
                    fields.push(("venue_lag_ms_p99", number(millis)));
                }
                fields.extend([
                    ("resyncs", number(beat.resyncs)),
                    ("bytes_recorded", number(beat.bytes_recorded)),
                ]);
                fields
            }
            Line::FallingBehind(behind) | Line::CaughtUp(behind) => behind.fields(),
            Line::MigrationRefused { error } => vec![("error", text(error))],
            Line::RetentionDayMade { day } | Line::RetentionDayDropped { day } => {
                vec![("day", text(day))]
            }
            Line::RetentionRowsDeleted { day, rows } => {
                vec![("day", text(day)), ("rows", number(*rows))]
            }
            Line::RetentionDeferred { day, error } => {
                vec![("day", text(day)), ("error", text(error))]
            }
            Line::RetentionRefused { rules, error } => {
                vec![("rules", text(rules)), ("error", text(error))]
            }
            Line::ManifestReloaded {
                rev,
                from_rev,
                started,
                stopped,
                restarted,
                retried,
                fees,
                retention,
            } => vec![
                ("rev", number(*rev)),
                ("from_rev", number(*from_rev)),
                ("started", Value::List(started.clone())),
                ("stopped", Value::List(stopped.clone())),
                ("restarted", Value::List(restarted.clone())),
                ("retried", Value::List(retried.clone())),
                ("fees", Value::Bool(*fees)),
                ("retention", Value::Bool(*retention)),
            ],
            Line::ManifestReloadRefused {
                running_rev,
                rev,
                errors,
            } => {
                let mut fields = vec![("running_rev", number(*running_rev))];
                if let Some(rev) = rev {
                    fields.push(("rev", number(*rev)));
                }
                fields.push(("errors", Value::List(errors.clone())));
                fields
            }
            Line::IngestTaskNotBuilt { task } => vec![("task", text(task))],
            Line::Chain(line) => line.fields(),
        }
    }
}
