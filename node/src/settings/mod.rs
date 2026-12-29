//! The node's settings: its environment, read once at the top of `main`
//! and turned into one [`Settings`] value or the full list of what is
//! wrong with it. The node never starts half-configured. See
//! `docs/node/settings.md`.
//!
//! The environment is read in [`mod@env`] and nowhere else; everything here
//! works on the snapshot it takes, so tests never touch the real one.

pub mod env;
mod error;
mod load;

use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};
use std::time::Duration;

use secrecy::SecretString;

use crate::logger::{Line, Origin};
use crate::secrets::{
    geyser_var, rpc_var, CoinbaseCredentials, GeyserMap, KrakenCredentials, RpcMap,
};

pub use error::{GeyserFault, SettingsError, LINE_PREFIX};
// The secrets canary builds every error kind, `BadName` among them, so the
// re-export takes the canary's own gate.
#[cfg(all(test, unix))]
pub use error::NameKind;
pub use load::db_from_env;
pub use load::rpc_chains_from_env;
pub use load::run_dir_from_env;
pub use load::solana_rpc_from_env;
// Each `expect` below marks scaffolding the spec requires now: once its
// consumer uses the item, the expectation goes unmet, the build fails, and
// the attribute must be deleted. Items the tests already use expect only
// outside a test build.

pub(crate) const ENABLE: &str = "DROPSET_NODE_ENABLE";
pub(crate) const QUEUE_MB: &str = "DROPSET_NODE_QUEUE_MB";
pub(crate) const FEE_REFRESH_SECS: &str = "DROPSET_NODE_FEE_REFRESH_SECS";
pub(crate) const HEARTBEAT_SECS: &str = "DROPSET_NODE_HEARTBEAT_SECS";
pub(crate) const SAMPLE_SECS: &str = "DROPSET_NODE_SAMPLE_SECS";
pub(crate) const WORKER_THREADS: &str = "DROPSET_NODE_WORKER_THREADS";
pub(crate) const RUN_DIR: &str = "DROPSET_NODE_RUN_DIR";
pub(crate) const DB_MODE: &str = "DROPSET_NODE_DB_MODE";
pub(crate) const DB_HOST: &str = "DROPSET_NODE_DB_HOST";
pub(crate) const DB_NAME: &str = "DROPSET_NODE_DB_NAME";
pub(crate) const DB_PORT: &str = "DROPSET_NODE_DB_PORT";
pub(crate) const DB_USER: &str = "DROPSET_NODE_DB_USER";
pub(crate) const DB_PASSWORD: &str = "DROPSET_NODE_DB_PASSWORD";
pub(crate) const AWS_REGION: &str = "AWS_REGION";
pub(crate) const KRAKEN_KEY_ID: &str = "DROPSET_NODE_KRAKEN_KEY_ID";
pub(crate) const KRAKEN_SECRET: &str = "DROPSET_NODE_KRAKEN_SECRET";
pub(crate) const COINBASE_KEY_ID: &str = "DROPSET_NODE_COINBASE_KEY_ID";
pub(crate) const COINBASE_SECRET: &str = "DROPSET_NODE_COINBASE_SECRET";
/// The name every chain's RPC rate limit starts with; the chain's name in
/// capitals follows.
pub(crate) const RPC_RPS_PREFIX: &str = "DROPSET_NODE_RPC_RPS_";
/// A chain's RPC rate limit, in requests a second, when its variable is
/// unset, and the most it may be set to.
pub(crate) const RPC_RPS_DEFAULT: u32 = 50;
pub(crate) const RPC_RPS_MAX: u64 = 10_000;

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
    pub fn has(&self, module: Module) -> bool {
        self.0.contains(&module)
    }

    /// Just `modules` switched on, for a test.
    #[cfg(test)]
    pub fn of(modules: &[Module]) -> Self {
        Self(modules.iter().copied().collect())
    }
}

/// How the node logs in to its database.
#[derive(Clone, Debug)]
pub enum DbAuth {
    /// The IAM login, chosen when no password is set, in the region the
    /// host gives in `AWS_REGION`.
    Iam { region: String },
    /// A password, for local runs and tests only; `SecretString` prints as
    /// redacted.
    Password(SecretString),
}

/// Where the node's database is and how it logs in. Cloned once, for the
/// opener; the password inside stays a `SecretString`.
#[derive(Clone, Debug)]
pub struct Db {
    host: String,
    port: u16,
    name: String,
    user: String,
    auth: DbAuth,
}

impl Db {
    pub fn host(&self) -> &str {
        &self.host
    }

    pub fn port(&self) -> u16 {
        self.port
    }

    pub fn name(&self) -> &str {
        &self.name
    }

    pub fn user(&self) -> &str {
        &self.user
    }

    pub fn auth(&self) -> &DbAuth {
        &self.auth
    }
}

/// Everything the rest of the node is told about its configuration. Built
/// once and never changed: no field is public, and there is no `Default`,
/// so a test must say what it means. Its `Debug` is safe by construction:
/// every secret field prints a host or `[REDACTED]`.
#[derive(Debug)]
pub struct Settings {
    /// The modules that run: those enabled, less `record` with no database.
    modules: Modules,
    /// The modules `DROPSET_NODE_ENABLE` names, for the start log.
    enabled: Modules,
    queue_bytes: usize,
    fee_refresh: Duration,
    heartbeat: Duration,
    sample: Duration,
    /// The async runtime's worker threads, fixed for the run.
    worker_threads: usize,
    /// The directory the pid file is written to.
    run_dir: PathBuf,
    /// `None` when `DROPSET_NODE_DB_MODE` is `none`.
    db: Option<Db>,
    rpc: RpcMap,
    geyser: GeyserMap,
    /// Each `DROPSET_NODE_RPC_RPS_<CHAIN>` set, by chain.
    rpc_rps: BTreeMap<String, u32>,
    kraken: Option<KrakenCredentials>,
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

    /// The record queue's bound, in bytes as `Record::size` counts them.
    pub fn queue_bytes(&self) -> usize {
        self.queue_bytes
    }

    /// How long the node waits between heartbeats.
    pub fn heartbeat(&self) -> Duration {
        self.heartbeat
    }

    /// How long the sampler waits between samples of each live book and pool.
    pub fn sample(&self) -> Duration {
        self.sample
    }

    /// How many worker threads the async runtime is to be built with: the
    /// setting, never the CPU count.
    pub fn worker_threads(&self) -> usize {
        self.worker_threads
    }

    /// The directory the pid file lives in.
    pub fn run_dir(&self) -> &Path {
        &self.run_dir
    }

    /// The modules that run: those switched on, less `record` when the node
    /// has no database, since it stores to one.
    pub fn modules(&self) -> &Modules {
        &self.modules
    }

    /// The database the node migrates at start, reads its manifest from
    /// and stores to; `None` when `DROPSET_NODE_DB_MODE` is `none`, and the
    /// node then starts on the empty manifest with nothing stored.
    pub fn db(&self) -> Option<&Db> {
        self.db.as_ref()
    }

    /// The chains that have an RPC variable, by the name the variable
    /// gives: what the manifest's validation reads of the surroundings.
    pub fn rpc_chains(&self) -> BTreeSet<String> {
        self.rpc.chains().map(str::to_owned).collect()
    }

    /// Every chain's Geyser list, which its client task streams from.
    pub fn geyser(&self) -> &GeyserMap {
        &self.geyser
    }

    /// `chain`'s RPC rate limit, in requests a second, shared by each of its
    /// provider hosts' callers: the setting, or 50.
    #[cfg_attr(
        not(test),
        expect(
            dead_code,
            reason = "read by the first task that reads Solana accounts"
        )
    )]
    pub fn rpc_rps(&self, chain: &str) -> u32 {
        self.rpc_rps.get(chain).copied().unwrap_or(RPC_RPS_DEFAULT)
    }

    /// The start log: one `setting` line per setting, in name order, each
    /// naming the value and whether it was `set` or is the `default`. A
    /// secret logs only `set` or `unset`; an RPC list logs each entry's
    /// HTTP host, with its port when not the default, in order, and nothing
    /// else of its URLs.
    pub fn log_lines(&self) -> Vec<Line> {
        // Keyed by the variable's name, the sort key.
        let setting = |var: &str, value: Option<String>, hosts, from| {
            let line = Line::Setting {
                name: var.to_owned(),
                value,
                hosts,
                from,
            };
            (var.to_owned(), line)
        };
        let line = |var: &str, value: String| {
            let from = if self.set.contains(var) {
                Origin::Set
            } else {
                Origin::Default
            };
            setting(var, Some(value), None, from)
        };
        let secret = |var: &str, set: bool| {
            let from = if set { Origin::Set } else { Origin::Unset };
            setting(var, None, None, from)
        };
        let modules: Vec<&str> = self.enabled.0.iter().map(|m| m.name()).collect();
        let mut lines = Vec::new();
        let mode = if self.db.is_some() {
            "postgres"
        } else {
            "none"
        };
        lines.push(line(DB_MODE, mode.to_owned()));
        // With no database, its variables are unset by rule and not logged.
        if let Some(db) = &self.db {
            if let DbAuth::Iam { region } = &db.auth {
                lines.push(setting(AWS_REGION, Some(region.clone()), None, Origin::Set));
            }
            lines.push(line(DB_HOST, db.host.clone()));
            lines.push(line(DB_NAME, db.name.clone()));
            lines.push(secret(DB_PASSWORD, matches!(db.auth, DbAuth::Password(_))));
            lines.push(line(DB_PORT, db.port.to_string()));
            lines.push(line(DB_USER, db.user.clone()));
        }
        lines.push(line(ENABLE, modules.join(",")));
        lines.push(line(
            FEE_REFRESH_SECS,
            self.fee_refresh.as_secs().to_string(),
        ));
        lines.push(line(HEARTBEAT_SECS, self.heartbeat.as_secs().to_string()));
        lines.push(line(QUEUE_MB, (self.queue_bytes >> 20).to_string()));
        lines.push(line(RUN_DIR, self.run_dir.display().to_string()));
        lines.push(line(SAMPLE_SECS, self.sample.as_secs().to_string()));
        lines.push(line(WORKER_THREADS, self.worker_threads.to_string()));
        for var in [KRAKEN_KEY_ID, KRAKEN_SECRET] {
            lines.push(secret(var, self.kraken.is_some()));
        }
        for var in [COINBASE_KEY_ID, COINBASE_SECRET] {
            lines.push(secret(var, self.coinbase.is_some()));
        }
        for chain in self.rpc.chains() {
            // `RpcUrl` prints as its host and any port alone, never the path
            // or query a provider's key sits in.
            let hosts: Vec<String> = self
                .rpc
                .for_chain(chain)
                .into_iter()
                .flat_map(|list| list.iter())
                .map(|endpoint| endpoint.http.to_string())
                .collect();
            lines.push(setting(&rpc_var(chain), None, Some(hosts), Origin::Set));
        }
        for chain in self.geyser.chains() {
            // `GeyserUrl` prints as its host and any port alone, never the
            // query its token sits in.
            let hosts: Vec<String> = self
                .geyser
                .for_chain(chain)
                .into_iter()
                .flat_map(|list| list.iter())
                .map(ToString::to_string)
                .collect();
            lines.push(setting(&geyser_var(chain), None, Some(hosts), Origin::Set));
        }
        // Only a rate limit that is set: a chain is not known until the
        // manifest is read, so none can be logged as defaulted.
        for (chain, rate) in &self.rpc_rps {
            let var = format!("{RPC_RPS_PREFIX}{}", chain.to_ascii_uppercase());
            lines.push(setting(&var, Some(rate.to_string()), None, Origin::Set));
        }
        lines.sort_by(|(a, _), (b, _)| a.cmp(b));
        lines.into_iter().map(|(_, line)| line).collect()
    }

    /// The one settings check that waits for the manifest: every chain with
    /// an active market, named as the manifest names it, must have an RPC
    /// list, and each of them in `streamed` (the active chains read over a
    /// Geyser stream, Solana's) a Geyser list too. Takes plain names, so it
    /// does not depend on the manifest's types.
    #[cfg_attr(
        not(test),
        expect(dead_code, reason = "called once the manifest is read")
    )]
    pub fn check_chains(
        &self,
        active: &[&str],
        streamed: &[&str],
    ) -> Result<(), Vec<SettingsError>> {
        let missing = |chain: &str, var: String| SettingsError::RpcMissing {
            var,
            chain: chain.to_owned(),
        };
        let mut errors: Vec<SettingsError> = active
            .iter()
            .filter(|chain| self.rpc.for_chain(chain).is_none())
            .map(|chain| missing(chain, rpc_var(chain)))
            .chain(
                streamed
                    .iter()
                    .filter(|chain| self.geyser.for_chain(chain).is_none())
                    .map(|chain| missing(chain, geyser_var(chain))),
            )
            .collect();
        errors.sort_by(|a, b| a.var().cmp(b.var()));
        errors.dedup_by(|a, b| a.var() == b.var());
        if errors.is_empty() {
            Ok(())
        } else {
            Err(errors)
        }
    }

    /// One `setting unused` line per RPC or Geyser list whose chain is not
    /// among the manifest's `chains`: likely a mistyped name, which is not
    /// an error, since the chain it was meant for is caught by
    /// [`Settings::check_chains`].
    pub fn unmatched_rpc_lines(&self, chains: &[&str]) -> Vec<Line> {
        let unused = |chain: &&str| !chains.contains(chain);
        let rpc = self.rpc.chains().filter(unused).map(rpc_var);
        let geyser = self.geyser.chains().filter(unused).map(geyser_var);
        let mut names: Vec<String> = rpc.chain(geyser).collect();
        names.sort();
        names
            .into_iter()
            .map(|name| Line::SettingUnused { name })
            .collect()
    }
}
