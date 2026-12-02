//! The node's settings: its environment, read once at the top of `main`
//! and turned into one [`Settings`] value or the full list of what is
//! wrong with it. The node never starts half-configured. See
//! `docs/node.md`.
//!
//! The environment is read in [`mod@env`] and nowhere else; everything here
//! works on the snapshot it takes, so tests never touch the real one.

pub mod env;
mod error;
mod load;

use std::collections::BTreeSet;
use std::time::Duration;

use secrecy::SecretString;

pub use error::{SettingsError, LINE_PREFIX};
// Each `expect` below marks scaffolding the spec requires now: once its
// consumer uses the item, the expectation goes unmet, the build fails, and
// the attribute must be deleted. Items the tests already use expect only
// outside a test build.
#[expect(unused_imports, reason = "called by the manifest command")]
pub use load::db_from_env;

pub(crate) const ENABLE: &str = "DROPSET_NODE_ENABLE";
pub(crate) const QUEUE_MB: &str = "DROPSET_NODE_QUEUE_MB";
pub(crate) const FEE_REFRESH_SECS: &str = "DROPSET_NODE_FEE_REFRESH_SECS";
pub(crate) const HEARTBEAT_SECS: &str = "DROPSET_NODE_HEARTBEAT_SECS";
pub(crate) const SAMPLE_SECS: &str = "DROPSET_NODE_SAMPLE_SECS";
pub(crate) const DB_HOST: &str = "DROPSET_NODE_DB_HOST";
pub(crate) const DB_NAME: &str = "DROPSET_NODE_DB_NAME";
pub(crate) const DB_PORT: &str = "DROPSET_NODE_DB_PORT";
pub(crate) const DB_USER: &str = "DROPSET_NODE_DB_USER";
pub(crate) const DB_PASSWORD: &str = "DROPSET_NODE_DB_PASSWORD";
pub(crate) const AWS_REGION: &str = "AWS_REGION";

/// A module of the node, switched on by `DROPSET_NODE_ENABLE`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Module {
    Ingest,
    Record,
}

impl Module {
    /// Every module this build contains, in the order the error lists them.
    pub const ALL: [Module; 2] = [Module::Ingest, Module::Record];

    pub fn name(self) -> &'static str {
        match self {
            Module::Ingest => "ingest",
            Module::Record => "record",
        }
    }
}

/// The modules switched on.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Modules(BTreeSet<Module>);

impl Modules {
    /// Whether `module` is switched on: the one question the rest of the
    /// node asks of the set.
    #[cfg_attr(not(test), expect(dead_code, reason = "asked by the runtime"))]
    pub fn has(&self, module: Module) -> bool {
        self.0.contains(&module)
    }
}

/// How the node logs in to its database.
#[derive(Debug)]
pub enum DbAuth {
    /// The IAM login, chosen when no password is set, in the region the
    /// host gives in `AWS_REGION`.
    Iam { region: String },
    /// A password, for local runs and tests only; `SecretString` prints as
    /// redacted.
    #[cfg_attr(not(test), expect(dead_code, reason = "read by the database client"))]
    Password(SecretString),
}

/// Where the node's database is and how it logs in.
#[derive(Debug)]
pub struct Db {
    host: String,
    port: u16,
    name: String,
    user: String,
    auth: DbAuth,
}

/// The per-chain RPC lists: an empty placeholder the secrets module fills.
#[derive(Debug)]
pub struct RpcMap {}

/// Kraken's credentials: an empty placeholder the secrets module fills.
#[derive(Debug)]
pub struct KrakenCredentials {}

/// Coinbase's credentials: an empty placeholder the secrets module fills.
#[derive(Debug)]
pub struct CoinbaseCredentials {}

/// Everything the rest of the node is told about its configuration. Built
/// once and never changed: no field is public, and there is no `Default`,
/// so a test must say what it means.
#[derive(Debug)]
pub struct Settings {
    modules: Modules,
    queue_bytes: usize,
    fee_refresh: Duration,
    heartbeat: Duration,
    sample: Duration,
    db: Db,
    #[expect(dead_code, reason = "filled by the secrets build")]
    rpc: RpcMap,
    #[expect(dead_code, reason = "filled by the secrets build")]
    kraken: Option<KrakenCredentials>,
    #[expect(dead_code, reason = "filled by the secrets build")]
    coinbase: Option<CoinbaseCredentials>,
    /// The variables that were set rather than defaulted, for the start log.
    set: BTreeSet<&'static str>,
}

impl Settings {
    /// Builds the settings from an environment snapshot, or returns every
    /// error in it, sorted by variable name.
    pub fn from_env<I>(snapshot: I) -> Result<Settings, Vec<SettingsError>>
    where
        I: IntoIterator<Item = (std::ffi::OsString, std::ffi::OsString)>,
    {
        load::settings(snapshot)
    }

    /// How long the node waits between heartbeats.
    pub fn heartbeat(&self) -> Duration {
        self.heartbeat
    }

    /// The start log: one line per setting, in name order, each naming the
    /// value and whether it was `set` or is the `default`. A secret logs
    /// only `set` or `unset`.
    pub fn log_lines(&self) -> Vec<String> {
        let origin = |var: &str| {
            if self.set.contains(var) {
                "set"
            } else {
                "default"
            }
        };
        let line = |var: &str, value: String| {
            format!("dropset-node setting {var} {value} {}", origin(var))
        };
        let modules: Vec<&str> = self.modules.0.iter().map(|m| m.name()).collect();
        let mut lines = Vec::new();
        if let DbAuth::Iam { region } = &self.db.auth {
            lines.push(format!("dropset-node setting {AWS_REGION} {region} set"));
        }
        lines.push(line(DB_HOST, self.db.host.clone()));
        lines.push(line(DB_NAME, self.db.name.clone()));
        let password = match self.db.auth {
            DbAuth::Password(_) => "set",
            DbAuth::Iam { .. } => "unset",
        };
        lines.push(format!("dropset-node setting {DB_PASSWORD} {password}"));
        lines.push(line(DB_PORT, self.db.port.to_string()));
        lines.push(line(DB_USER, self.db.user.clone()));
        lines.push(line(ENABLE, modules.join(",")));
        lines.push(line(
            FEE_REFRESH_SECS,
            self.fee_refresh.as_secs().to_string(),
        ));
        lines.push(line(HEARTBEAT_SECS, self.heartbeat.as_secs().to_string()));
        lines.push(line(QUEUE_MB, (self.queue_bytes >> 20).to_string()));
        lines.push(line(SAMPLE_SECS, self.sample.as_secs().to_string()));
        lines
    }
}
