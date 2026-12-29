//! The lines about a chain's one Geyser stream (`docs/node/solana.md`,
//! "The client task"). A host is always the host and port alone, and an
//! `error` the node's own words or a connect error, made before the token
//! is sent: a gRPC status's text never reaches these lines, since it could
//! echo the token.

use super::line::Msg;
use super::{Level, Value};

/// How much one subscribe request asks for.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Asked {
    pub subscribers: u64,
    /// The addresses whose writes are asked for, over every subscriber.
    pub accounts: u64,
    /// The addresses whose transactions are, likewise.
    pub mentions: u64,
}

/// One line about a chain's stream.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ChainLine {
    /// The stream delivered its first slot.
    Connected { chain: String, host: String },
    /// A connected stream ended, and every subscription with it.
    Lost {
        chain: String,
        host: String,
        cause: &'static str,
    },
    /// As `Lost`, for a stream that went `stall_ms` with no slot.
    Stalled {
        chain: String,
        host: String,
        stall_ms: u64,
    },
    /// The failover cursor moved: its own text, and what failed.
    Failover {
        chain: String,
        detail: String,
        error: String,
    },
    /// The request was sent again on the open stream.
    Changed { chain: String, asked: Asked },
    /// One subscription ended alone, the stream and the others going on.
    Ended {
        chain: String,
        /// The task that opened it, or its name on the stream.
        subscriber: String,
        cause: &'static str,
        /// What could not be read, for an `invalid` one.
        error: Option<&'static str>,
    },
    /// The provider refused the request as asked; the task parks.
    Refused {
        chain: String,
        host: String,
        asked: Asked,
    },
    /// A write or transaction named no subscriber, so reached nobody. Once
    /// per connection.
    Unrouted { chain: String, host: String },
    /// The backup endpoint's slots against the live one's. The figures are
    /// the backup's arrival less the live one's, so below zero where the
    /// backup was first; `None` with no slot to compare.
    BackupChecked {
        chain: String,
        host: String,
        backup: String,
        slots: u64,
        median_p99_us: Option<(i64, i64)>,
    },
    /// The backup could not be read; the live stream is untouched.
    BackupCheckFailed {
        chain: String,
        backup: String,
        error: String,
    },
    /// At each heartbeat, one per chain whose client task has started and
    /// has not been told to stop.
    Heartbeat(ChainBeat),
}

/// One chain's stream at a beat. A count covers the time since the
/// previous beat.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ChainBeat {
    /// The beat's number, the `heartbeat` line's `n`.
    pub n: u64,
    pub chain: String,
    /// The endpoint in use, or the last one tried while the stream is down.
    pub host: String,
    /// Whole seconds the stream has been up; `None` while it is down.
    pub up_secs: Option<u64>,
    pub reconnects: u64,
    /// The highest slot of the stream in use, or of the last one.
    pub newest_slot: Option<u64>,
    /// The distinct addresses subscribed now.
    pub addresses: u64,
    /// Bytes of the updates received.
    pub bytes_received: u64,
}

impl ChainLine {
    pub fn msg(&self) -> Msg {
        match self {
            ChainLine::Connected { .. } => Msg::ChainStreamConnected,
            ChainLine::Lost { .. } => Msg::ChainStreamLost,
            ChainLine::Stalled { .. } => Msg::ChainStreamStalled,
            ChainLine::Failover { .. } => Msg::ChainFailover,
            ChainLine::Changed { .. } => Msg::ChainSubscriptionChanged,
            ChainLine::Ended { .. } => Msg::ChainSubscriptionEnded,
            ChainLine::Refused { .. } => Msg::ChainSubscriptionRefused,
            ChainLine::Unrouted { .. } => Msg::ChainUpdateUnrouted,
            ChainLine::BackupChecked { .. } => Msg::ChainBackupChecked,
            ChainLine::BackupCheckFailed { .. } => Msg::ChainBackupCheckFailed,
            ChainLine::Heartbeat(_) => Msg::HeartbeatChain,
        }
    }

    pub fn level(&self) -> Level {
        match self {
            ChainLine::Connected { .. }
            | ChainLine::Changed { .. }
            | ChainLine::BackupChecked { .. }
            | ChainLine::Heartbeat(_) => Level::Info,
            ChainLine::Lost { .. }
            | ChainLine::Stalled { .. }
            | ChainLine::Failover { .. }
            | ChainLine::Ended { .. }
            | ChainLine::Unrouted { .. }
            | ChainLine::BackupCheckFailed { .. } => Level::Warn,
            ChainLine::Refused { .. } => Level::Error,
        }
    }

    pub fn fields(&self) -> Vec<(&'static str, Value)> {
        let number = Value::Number;
        let text = |text: &str| Value::Text(text.to_owned());
        let counts = |asked: &Asked| {
            [
                ("subscribers", number(asked.subscribers)),
                ("accounts", number(asked.accounts)),
                ("mentions", number(asked.mentions)),
            ]
        };
        match self {
            ChainLine::Connected { chain, host } | ChainLine::Unrouted { chain, host } => {
                vec![("chain", text(chain)), ("host", text(host))]
            }
            ChainLine::Lost { chain, host, cause } => vec![
                ("chain", text(chain)),
                ("host", text(host)),
                ("cause", text(cause)),
            ],
            ChainLine::Stalled {
                chain,
                host,
                stall_ms,
            } => vec![
                ("chain", text(chain)),
                ("host", text(host)),
                ("stall_ms", number(*stall_ms)),
            ],
            ChainLine::Failover {
                chain,
                detail,
                error,
            } => vec![
                ("chain", text(chain)),
                ("detail", text(detail)),
                ("error", text(error)),
            ],
            ChainLine::Changed { chain, asked } => {
                let mut fields = vec![("chain", text(chain))];
                fields.extend(counts(asked));
                fields
            }
            ChainLine::Ended {
                chain,
                subscriber,
                cause,
                error,
            } => {
                let mut fields = vec![
                    ("chain", text(chain)),
                    ("subscriber", text(subscriber)),
                    ("cause", text(cause)),
                ];
                if let Some(error) = error {
                    fields.push(("error", text(error)));
                }
                fields
            }
            ChainLine::Refused { chain, host, asked } => {
                let mut fields = vec![("chain", text(chain)), ("host", text(host))];
                fields.extend(counts(asked));
                fields
            }
            ChainLine::BackupChecked {
                chain,
                host,
                backup,
                slots,
                median_p99_us,
            } => {
                let mut fields = vec![
                    ("chain", text(chain)),
                    ("host", text(host)),
                    ("backup", text(backup)),
                    ("slots", number(*slots)),
                ];
                if let Some((median, p99)) = median_p99_us {
                    fields.push(("median_us", Value::Signed(*median)));
                    fields.push(("p99_us", Value::Signed(*p99)));
                }
                fields
            }
            ChainLine::BackupCheckFailed {
                chain,
                backup,
                error,
            } => vec![
                ("chain", text(chain)),
                ("backup", text(backup)),
                ("error", text(error)),
            ],
            ChainLine::Heartbeat(beat) => {
                let mut fields = vec![
                    ("n", number(beat.n)),
                    ("chain", text(&beat.chain)),
                    ("host", text(&beat.host)),
                    ("up", Value::Bool(beat.up_secs.is_some())),
                ];
                if let Some(secs) = beat.up_secs {
                    fields.push(("up_secs", number(secs)));
                }
                fields.push(("reconnects", number(beat.reconnects)));
                if let Some(slot) = beat.newest_slot {
                    fields.push(("newest_slot", number(slot)));
                }
                fields.extend([
                    ("addresses", number(beat.addresses)),
                    ("bytes_received", number(beat.bytes_received)),
                ]);
                fields
            }
        }
    }
}
