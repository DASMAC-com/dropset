//! The pure loader: an environment snapshot in, settings or every error
//! out. Each value is trimmed of ASCII whitespace, then judged: unset
//! means the default (or an error, if required), set but empty is always
//! an error, and a `DROPSET_NODE_` name the node does not know is an error.
//!
//! A secret's text is never copied out of the snapshot as a plain string:
//! it is borrowed, parsed by the secrets module, and wrapped before that
//! parser returns. The snapshot goes when loading ends.

use std::collections::{BTreeMap, BTreeSet};
use std::ffi::OsString;
use std::net::IpAddr;
use std::path::PathBuf;
use std::time::Duration;

use secrecy::SecretString;

use super::error::{NameKind, SettingsError};
use super::*;
use crate::secrets::{self, ChainMap, RpcEndpoints, GEYSER_PREFIX, RPC_PREFIX};

const PREFIX: &str = "DROPSET_NODE_";

/// The build stamp, baked in at compile time. An image that also exports
/// it must not trip the unknown-name check, so it is known and ignored.
const BUILD: &str = "DROPSET_NODE_BUILD";

/// The exchange credentials, read as pairs by `Reader::pair`.
const EXCHANGE: [&str; 4] = [
    KRAKEN_KEY_ID,
    KRAKEN_SECRET,
    COINBASE_KEY_ID,
    COINBASE_SECRET,
];

/// Every plain and database variable this loader reads.
const READ: [&str; 13] = [
    ENABLE,
    QUEUE_MB,
    FEE_REFRESH_SECS,
    HEARTBEAT_SECS,
    SAMPLE_SECS,
    WORKER_THREADS,
    RUN_DIR,
    DB_MODE,
    DB_HOST,
    DB_NAME,
    DB_PORT,
    DB_USER,
    DB_PASSWORD,
];

/// Whether `name` is a `DROPSET_NODE_` variable the node knows. One RPC
/// list per chain, `DROPSET_NODE_RPC_<CHAIN>` with the chain's name in
/// capitals and digits, is known whatever the chain, and its value is
/// validated at start; whether the chain exists waits for the manifest. A
/// Geyser list, `DROPSET_NODE_GEYSER_<CHAIN>`, and a rate limit,
/// `DROPSET_NODE_RPC_RPS_<CHAIN>`, are the same. A rate limit's name is no
/// RPC list's, since a chain's name holds no underscore.
fn known(name: &str) -> bool {
    if READ.contains(&name) || name == BUILD || EXCHANGE.contains(&name) {
        return true;
    }
    rpc_chain(name).is_some()
        || list_chain(GEYSER_PREFIX, name).is_some()
        || list_chain(RPC_RPS_PREFIX, name).is_some()
}

/// The chain an RPC list's name is for, in the manifest's lower case.
fn rpc_chain(name: &str) -> Option<String> {
    list_chain(RPC_PREFIX, name)
}

/// The chain a per-chain list's name is for, after its `prefix`.
fn list_chain(prefix: &str, name: &str) -> Option<String> {
    name.strip_prefix(prefix)
        .filter(|chain| {
            !chain.is_empty()
                && chain
                    .bytes()
                    .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit())
        })
        .map(str::to_ascii_lowercase)
}

/// One variable's value, as far as the generic rules can judge it.
enum Raw {
    Unset,
    /// Already reported: empty or not UTF-8.
    Bad,
    Value(String),
}

/// The snapshot, cut down to the variables the loader may read, and the
/// errors found so far.
struct Reader {
    values: BTreeMap<String, OsString>,
    errors: Vec<SettingsError>,
}

impl Reader {
    /// Keeps the `DROPSET_NODE_` variables and `AWS_REGION`, reporting
    /// every unknown `DROPSET_NODE_` name. A name that is not UTF-8 is
    /// judged by its readable part.
    fn new<I>(snapshot: I) -> Reader
    where
        I: IntoIterator<Item = (OsString, OsString)>,
    {
        let mut values = BTreeMap::new();
        let mut errors = Vec::new();
        for (name, value) in snapshot {
            let name = name.to_string_lossy().into_owned();
            if name == AWS_REGION {
                values.insert(name, value);
            } else if name.starts_with(PREFIX) {
                if known(&name) {
                    values.insert(name, value);
                } else {
                    errors.push(SettingsError::Unknown { var: name });
                }
            }
        }
        Reader { values, errors }
    }

    fn raw(&mut self, var: &str) -> Raw {
        let Some(value) = self.values.get(var) else {
            return Raw::Unset;
        };
        let Some(text) = value.to_str() else {
            self.errors.push(SettingsError::NotUtf8 { var: var.into() });
            return Raw::Bad;
        };
        let text = text.trim_matches(|c: char| c.is_ascii_whitespace());
        if text.is_empty() {
            self.errors.push(SettingsError::Empty { var: var.into() });
            return Raw::Bad;
        }
        Raw::Value(text.to_owned())
    }

    /// A secret: the generic rules, then `parse` on the trimmed text,
    /// borrowed from the snapshot, which returns it already wrapped.
    /// `Some(None)` is unset; `None` is reported.
    fn secret<T>(
        &mut self,
        var: &str,
        parse: impl FnOnce(&str) -> Result<T, Vec<SettingsError>>,
    ) -> Option<Option<T>> {
        let Some(value) = self.values.get(var) else {
            return Some(None);
        };
        let Some(text) = value.to_str() else {
            self.errors.push(SettingsError::NotUtf8 { var: var.into() });
            return None;
        };
        let text = text.trim_matches(|c: char| c.is_ascii_whitespace());
        if text.is_empty() {
            self.errors.push(SettingsError::Empty { var: var.into() });
            return None;
        }
        match parse(text) {
            Ok(value) => Some(Some(value)),
            Err(errors) => {
                self.errors.extend(errors);
                None
            }
        }
    }

    /// An exchange's two halves: both or neither. One set without the other
    /// is an error naming both, whatever the set half holds.
    fn pair<A, B, T>(
        &mut self,
        (a_var, a): (&'static str, Option<Option<A>>),
        (b_var, b): (&'static str, Option<Option<B>>),
        make: fn(A, B) -> T,
    ) -> Option<Option<T>> {
        match (
            self.values.contains_key(a_var),
            self.values.contains_key(b_var),
        ) {
            (true, false) => self.errors.push(SettingsError::HalfPair {
                var: a_var,
                other: b_var,
            }),
            (false, true) => self.errors.push(SettingsError::HalfPair {
                var: b_var,
                other: a_var,
            }),
            _ => {}
        }
        match (a?, b?) {
            (Some(a), Some(b)) => Some(Some(make(a, b))),
            (None, None) => Some(None),
            _ => None,
        }
    }

    /// Every list under `prefix` set, the RPC or the Geyser lists, each
    /// validated now by `parse`; whether its chain exists waits for the
    /// manifest.
    fn lists<T>(
        &mut self,
        prefix: &str,
        parse: fn(&str, &str) -> Result<T, Vec<SettingsError>>,
    ) -> Option<ChainMap<T>> {
        let lists: Vec<(String, String)> = self
            .values
            .keys()
            .filter_map(|var| list_chain(prefix, var).map(|chain| (var.clone(), chain)))
            .collect();
        let mut map = ChainMap::default();
        let mut ok = true;
        for (var, chain) in lists {
            match self.secret(&var, |text| parse(&var, text)) {
                Some(Some(endpoints)) => map.insert(chain, endpoints),
                _ => ok = false,
            }
        }
        ok.then_some(map)
    }

    /// Every `DROPSET_NODE_RPC_RPS_<CHAIN>` set, each a whole number of
    /// requests a second; a chain with none takes the default.
    fn rates(&mut self) -> Option<BTreeMap<String, u32>> {
        let vars: Vec<(String, String)> = self
            .values
            .keys()
            .filter_map(|var| list_chain(RPC_RPS_PREFIX, var).map(|chain| (var.clone(), chain)))
            .collect();
        let mut rates = BTreeMap::new();
        let mut ok = true;
        for (var, chain) in vars {
            let rate = self.whole(&var, u64::from(RPC_RPS_DEFAULT), 1, RPC_RPS_MAX);
            match rate.and_then(|rate| u32::try_from(rate).ok()) {
                Some(rate) => {
                    rates.insert(chain, rate);
                }
                None => ok = false,
            }
        }
        ok.then_some(rates)
    }

    /// A whole number in `min..=max`: ASCII digits only, no sign, no
    /// spaces inside, no underscores, no unit. `None` once reported.
    fn whole(&mut self, var: &str, default: u64, min: u64, max: u64) -> Option<u64> {
        let value = match self.raw(var) {
            Raw::Unset => return Some(default),
            Raw::Bad => return None,
            Raw::Value(value) => value,
        };
        if !value.bytes().all(|b| b.is_ascii_digit()) {
            self.errors.push(SettingsError::NotWholeNumber {
                var: var.into(),
                value,
            });
            return None;
        }
        // All digits, so a parse failure can only be an overflow, which is
        // outside the range too.
        match value.parse::<u64>() {
            Ok(n) if (min..=max).contains(&n) => Some(n),
            _ => {
                self.errors.push(SettingsError::OutOfRange {
                    var: var.into(),
                    value,
                    min,
                    max,
                });
                None
            }
        }
    }

    /// A required name, checked by its kind's rule.
    fn name(&mut self, var: &'static str, kind: NameKind) -> Option<String> {
        match self.raw(var) {
            Raw::Unset => {
                self.errors.push(SettingsError::Required { var });
                None
            }
            Raw::Bad => None,
            Raw::Value(value) => self.checked(var, kind, value),
        }
    }

    fn checked(&mut self, var: &'static str, kind: NameKind, value: String) -> Option<String> {
        let ok = match kind {
            NameKind::Host => is_host(&value),
            NameKind::Database | NameKind::User => value
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'_'),
        };
        if ok {
            Some(value)
        } else {
            self.errors
                .push(SettingsError::BadName { var, kind, value });
            None
        }
    }

    fn modules(&mut self) -> Option<Modules> {
        let value = match self.raw(ENABLE) {
            Raw::Unset => return Some(Modules(BTreeSet::from(Module::ALL))),
            Raw::Bad => return None,
            Raw::Value(value) => value,
        };
        let before = self.errors.len();
        let mut modules = BTreeSet::new();
        for (i, entry) in value.split(',').enumerate() {
            let entry = entry.trim_matches(|c: char| c.is_ascii_whitespace());
            if entry.is_empty() {
                self.errors
                    .push(SettingsError::EmptyModuleEntry { entry: i + 1 });
                continue;
            }
            let Some(module) = Module::ALL.into_iter().find(|m| m.name() == entry) else {
                self.errors.push(SettingsError::UnknownModule {
                    name: entry.to_owned(),
                });
                continue;
            };
            if !modules.insert(module) {
                self.errors.push(SettingsError::RepeatedModule {
                    name: entry.to_owned(),
                });
            }
        }
        (self.errors.len() == before).then_some(Modules(modules))
    }

    /// The database block, password and region included.
    fn db(&mut self) -> Option<Db> {
        let host = self.name(DB_HOST, NameKind::Host);
        let name = self.name(DB_NAME, NameKind::Database);
        let port = self.whole(DB_PORT, 5432, 1, u64::from(u16::MAX));
        let user = match self.raw(DB_USER) {
            Raw::Unset => Some("node".to_owned()),
            Raw::Bad => None,
            Raw::Value(value) => self.checked(DB_USER, NameKind::User, value),
        };
        // Wrapped on arrival; from here on it prints as redacted.
        let auth = match self.secret(DB_PASSWORD, |text| Ok(SecretString::from(text))) {
            Some(Some(password)) => Some(DbAuth::Password(password)),
            None => None,
            Some(None) => match self.raw(AWS_REGION) {
                Raw::Value(region) => Some(DbAuth::Iam { region }),
                Raw::Bad => None,
                Raw::Unset => {
                    self.errors.push(SettingsError::MissingRegion);
                    None
                }
            },
        };
        Some(Db {
            host: host?,
            port: u16::try_from(port?).ok()?,
            name: name?,
            user: user?,
            auth: auth?,
        })
    }

    /// The database by `DROPSET_NODE_DB_MODE`: `postgres`, the default,
    /// requires the database block as [`Reader::db`] reads it; `none` reads
    /// none of it, reporting each database variable that is set anyway, and
    /// yields `Some(None)`. `None` once reported.
    fn db_by_mode(&mut self) -> Option<Option<Db>> {
        match self.raw(DB_MODE) {
            Raw::Bad => None,
            Raw::Unset => self.db().map(Some),
            Raw::Value(mode) if mode == "postgres" => self.db().map(Some),
            Raw::Value(mode) if mode == "none" => {
                let before = self.errors.len();
                for var in [DB_HOST, DB_NAME, DB_PORT, DB_USER, DB_PASSWORD] {
                    if self.values.contains_key(var) {
                        self.errors.push(SettingsError::NoDatabase { var });
                    }
                }
                (self.errors.len() == before).then_some(None)
            }
            Raw::Value(value) => {
                self.errors.push(SettingsError::UnknownDbMode { value });
                None
            }
        }
    }

    /// The names that were set, for the start log's `set` or `default`.
    fn set(&self) -> BTreeSet<&'static str> {
        READ.into_iter()
            .filter(|var| self.values.contains_key(*var))
            .collect()
    }

    /// Every error, sorted by variable name; the sort is stable, so the
    /// errors of one variable keep the order they were found in.
    fn finish<T>(mut self, value: Option<T>) -> Result<T, Vec<SettingsError>> {
        match value {
            Some(value) if self.errors.is_empty() => Ok(value),
            _ => {
                // Every path that yields no value reports why first; an empty
                // list here would make the node exit 2 without a word.
                debug_assert!(!self.errors.is_empty(), "a None with no error");
                self.errors.sort_by(|a, b| a.var().cmp(b.var()));
                Err(self.errors)
            }
        }
    }
}

/// A host name or an IP address: no scheme, no port, no path. A name's
/// labels are letters, digits and hyphens, with no trailing dot. A name
/// whose last label is a number (`123`, `1.2.3`, `0x7f000001`) is refused
/// unless it is a valid IP address, since the system resolver reads those
/// legacy forms as an IPv4 address other than the one written.
fn is_host(value: &str) -> bool {
    if value.parse::<IpAddr>().is_ok() {
        return true;
    }
    let last = value.rsplit('.').next().unwrap_or_default();
    let hex = last.strip_prefix("0x").or_else(|| last.strip_prefix("0X"));
    let numeric = last.bytes().all(|b| b.is_ascii_digit())
        || hex.is_some_and(|h| h.bytes().all(|b| b.is_ascii_hexdigit()));
    !numeric
        && value.len() <= 253
        && value.split('.').all(|label| {
            (1..=63).contains(&label.len())
                && !label.starts_with('-')
                && !label.ends_with('-')
                && label
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'-')
        })
}

pub(super) fn settings<I>(snapshot: I) -> Result<Settings, Vec<SettingsError>>
where
    I: IntoIterator<Item = (OsString, OsString)>,
{
    let mut r = Reader::new(snapshot);
    let modules = r.modules();
    let queue_mb = r.whole(QUEUE_MB, 256, 16, 4096);
    let fee_refresh = r.whole(FEE_REFRESH_SECS, 3600, 60, 86_400);
    let heartbeat = r.whole(HEARTBEAT_SECS, 60, 1, 3600);
    let sample = r.whole(SAMPLE_SECS, 10, 1, 3600);
    // At least 2, so that once the runtime uses it, one task stuck in a
    // loop cannot stop the heartbeat.
    let worker_threads = r.whole(WORKER_THREADS, 4, 2, 64);
    let run_dir = run_dir(&mut r);
    let db = r.db_by_mode();
    let rpc = r.lists(RPC_PREFIX, secrets::parse_rpc);
    let geyser = r.lists(GEYSER_PREFIX, secrets::parse_geyser);
    let rpc_rps = r.rates();
    let kraken_key_id = r.secret(KRAKEN_KEY_ID, secrets::kraken_key_id);
    let kraken_secret = r.secret(KRAKEN_SECRET, secrets::kraken_secret);
    let kraken = r.pair(
        (KRAKEN_KEY_ID, kraken_key_id),
        (KRAKEN_SECRET, kraken_secret),
        secrets::KrakenCredentials::new,
    );
    let coinbase_key_id = r.secret(COINBASE_KEY_ID, secrets::coinbase_key_id);
    let coinbase_secret = r.secret(COINBASE_SECRET, secrets::coinbase_secret);
    let coinbase = r.pair(
        (COINBASE_KEY_ID, coinbase_key_id),
        (COINBASE_SECRET, coinbase_secret),
        secrets::CoinbaseCredentials::new,
    );
    let set = r.set();
    let settings = (|| {
        let enabled = modules?;
        let db = db?;
        let mut running = enabled.clone();
        // The record module stores to the database, so with none it does
        // not run, whatever the list says.
        if db.is_none() {
            running.0.remove(&Module::Record);
        }
        Some(Settings {
            modules: running,
            enabled,
            // At most 4096 MiB, which fits a 64-bit `usize`.
            queue_bytes: usize::try_from(queue_mb?).ok()? << 20,
            fee_refresh: Duration::from_secs(fee_refresh?),
            heartbeat: Duration::from_secs(heartbeat?),
            sample: Duration::from_secs(sample?),
            worker_threads: usize::try_from(worker_threads?).ok()?,
            run_dir: run_dir?,
            db,
            rpc: rpc?,
            geyser: geyser?,
            rpc_rps: rpc_rps?,
            kraken: kraken?,
            coinbase: coinbase?,
            set,
        })
    })();
    r.finish(settings)
}

/// The loader the database commands (`dropset-node db …` and
/// `dropset-node manifest …`) use: it requires only the database variables, and
/// still refuses an unknown `DROPSET_NODE_` name.
pub fn db_from_env<I>(snapshot: I) -> Result<Db, Vec<SettingsError>>
where
    I: IntoIterator<Item = (OsString, OsString)>,
{
    let mut r = Reader::new(snapshot);
    let db = r.db();
    r.finish(db)
}

/// The loader `dropset-node probe` uses: it reads only Solana's RPC list,
/// which it requires, and Solana's rate limit, and still refuses an unknown
/// `DROPSET_NODE_` name. No other variable's value is read.
pub fn solana_rpc_from_env<I>(snapshot: I) -> Result<(RpcEndpoints, u32), Vec<SettingsError>>
where
    I: IntoIterator<Item = (OsString, OsString)>,
{
    const LIST: &str = "DROPSET_NODE_RPC_SOLANA";
    const RATE: &str = "DROPSET_NODE_RPC_RPS_SOLANA";
    let mut r = Reader::new(snapshot);
    let list = match r.secret(LIST, |text| secrets::parse_rpc(LIST, text)) {
        Some(Some(list)) => Some(list),
        Some(None) => {
            r.errors.push(SettingsError::Required { var: LIST });
            None
        }
        None => None,
    };
    let rate = r
        .whole(RATE, u64::from(RPC_RPS_DEFAULT), 1, RPC_RPS_MAX)
        .and_then(|rate| u32::try_from(rate).ok());
    let found = list.zip(rate);
    r.finish(found)
}

/// The chains named by the `DROPSET_NODE_RPC_<CHAIN>` variables that are
/// set and not empty, for the manifest commands that validate. The values
/// are not parsed, checked or kept.
pub fn rpc_chains_from_env<I>(snapshot: I) -> BTreeSet<String>
where
    I: IntoIterator<Item = (OsString, OsString)>,
{
    snapshot
        .into_iter()
        .filter(|(_, value)| !value.to_string_lossy().trim().is_empty())
        .filter_map(|(name, _)| rpc_chain(&name.to_string_lossy()))
        .collect()
}

/// The run directory, `/tmp` when unset. Any path: whether it can be
/// written is learned by writing the pid file, and a failure there is a
/// warning, not a refusal to start.
fn run_dir(r: &mut Reader) -> Option<PathBuf> {
    match r.raw(RUN_DIR) {
        Raw::Unset => Some(PathBuf::from("/tmp")),
        Raw::Bad => None,
        Raw::Value(value) => Some(PathBuf::from(value)),
    }
}

/// The loader `dropset-node health` uses: it reads the run directory
/// and nothing else, so no other variable, unknown names included, can
/// make it fail.
pub fn run_dir_from_env<I>(snapshot: I) -> Result<PathBuf, Vec<SettingsError>>
where
    I: IntoIterator<Item = (OsString, OsString)>,
{
    let values = snapshot
        .into_iter()
        .filter(|(name, _)| name == RUN_DIR)
        .map(|(name, value)| (name.to_string_lossy().into_owned(), value))
        .collect();
    let mut r = Reader {
        values,
        errors: Vec::new(),
    };
    let dir = run_dir(&mut r);
    r.finish(dir)
}

#[cfg(test)]
mod tests {
    use std::time::UNIX_EPOCH;

    use base64::engine::general_purpose::STANDARD;
    use base64::Engine;

    use super::*;
    use crate::logger::{render, Line};

    fn snap(pairs: &[(&str, &str)]) -> Vec<(OsString, OsString)> {
        pairs
            .iter()
            .map(|(k, v)| (OsString::from(k), OsString::from(v)))
            .collect()
    }

    /// The least a node starts with: the two required database variables
    /// and a password, so no region is needed.
    const MINIMAL: [(&str, &str); 3] = [
        (DB_HOST, "db.internal"),
        (DB_NAME, "dropset"),
        (DB_PASSWORD, "hunter2"),
    ];

    fn with(extra: &[(&str, &str)]) -> Vec<(OsString, OsString)> {
        let mut pairs = snap(&MINIMAL);
        pairs.extend(snap(extra));
        pairs
    }

    fn errors(snapshot: Vec<(OsString, OsString)>) -> Vec<String> {
        Settings::from_env(snapshot)
            .expect_err("the snapshot is invalid")
            .iter()
            .map(ToString::to_string)
            .collect()
    }

    /// Each start-log line as `<name> <value or hosts> <from>`, the hosts
    /// joined by commas; the fixtures hold the lines' JSON.
    fn shown(lines: &[Line]) -> Vec<String> {
        lines
            .iter()
            .map(|line| match line {
                Line::Setting {
                    name,
                    value,
                    hosts,
                    from,
                } => {
                    let shown = value
                        .clone()
                        .or_else(|| hosts.as_ref().map(|h| h.join(",")));
                    match shown {
                        Some(shown) => format!("{name} {shown} {}", from.as_str()),
                        None => format!("{name} {}", from.as_str()),
                    }
                }
                Line::SettingUnused { name } => format!("{name} unused"),
                other => panic!("not a start-log line: {other:?}"),
            })
            .collect()
    }

    #[test]
    fn defaults_fill_every_unset_setting() {
        let s = Settings::from_env(with(&[])).expect("valid");
        assert!(s.modules.has(Module::Ingest) && s.modules.has(Module::Record));
        assert_eq!(s.queue_bytes, 256 * 1_048_576);
        assert_eq!(s.fee_refresh, Duration::from_secs(3600));
        assert_eq!(s.heartbeat(), Duration::from_secs(60));
        assert_eq!(s.sample, Duration::from_secs(10));
        assert_eq!(s.worker_threads(), 4);
        assert_eq!(s.run_dir(), Path::new("/tmp"));
        assert_eq!(s.db().expect("a database").port, 5432);
        assert_eq!(s.db().expect("a database").user, "node");
        // The password's text is checked where it is unwrapped, not here.
        assert!(matches!(
            s.db().expect("a database").auth,
            DbAuth::Password(_)
        ));
        assert!(s.rpc.chains().next().is_none());
        assert!(s.kraken.is_none() && s.coinbase.is_none());
    }

    #[test]
    fn values_are_trimmed_then_parsed() {
        let s = Settings::from_env(with(&[
            (ENABLE, " record , ingest "),
            (QUEUE_MB, " 16\n"),
            (HEARTBEAT_SECS, "\t5 "),
            (DB_PORT, "65535"),
        ]))
        .expect("valid");
        assert!(s.modules.has(Module::Record));
        assert_eq!(s.queue_bytes, 16 * 1_048_576);
        assert_eq!(s.heartbeat(), Duration::from_secs(5));
        assert_eq!(s.db().expect("a database").port, 65535);
    }

    #[test]
    fn one_module_can_be_enabled_alone() {
        let s = Settings::from_env(with(&[(ENABLE, "ingest")])).expect("valid");
        assert!(s.modules.has(Module::Ingest));
        assert!(!s.modules.has(Module::Record));
    }

    #[test]
    fn no_password_means_iam_in_the_hosts_region() {
        let s = Settings::from_env(snap(&[
            (DB_HOST, "10.0.0.5"),
            (DB_NAME, "dropset"),
            (AWS_REGION, "us-east-2"),
        ]))
        .expect("valid");
        match &s.db().expect("a database").auth {
            DbAuth::Iam { region } => assert_eq!(region, "us-east-2"),
            other => panic!("expected IAM, got {other:?}"),
        }
    }

    #[test]
    fn iam_without_a_region_is_an_error() {
        assert_eq!(
            errors(snap(&[(DB_HOST, "db"), (DB_NAME, "dropset")])),
            ["AWS_REGION is required when DROPSET_NODE_DB_PASSWORD is not set"]
        );
    }

    #[test]
    fn required_database_variables_must_be_set() {
        assert_eq!(
            errors(snap(&[(DB_PASSWORD, "x")])),
            [
                "DROPSET_NODE_DB_HOST is required and not set",
                "DROPSET_NODE_DB_NAME is required and not set",
            ]
        );
    }

    #[test]
    fn set_but_empty_is_an_error_even_for_an_optional_setting() {
        assert_eq!(
            errors(with(&[(SAMPLE_SECS, "  "), (DB_USER, "")])),
            [
                "DROPSET_NODE_DB_USER is set but empty",
                "DROPSET_NODE_SAMPLE_SECS is set but empty",
            ]
        );
    }

    #[cfg(unix)]
    #[test]
    fn a_value_that_is_not_utf8_is_an_error() {
        use std::os::unix::ffi::OsStringExt;
        let mut snapshot = with(&[]);
        snapshot.push((OsString::from(QUEUE_MB), OsString::from_vec(vec![0xff])));
        assert_eq!(
            errors(snapshot),
            ["DROPSET_NODE_QUEUE_MB is not valid UTF-8"]
        );
    }

    #[test]
    fn unknown_names_are_errors_and_known_ones_pass() {
        assert_eq!(
            errors(with(&[
                ("DROPSET_NODE_HEARTBEAT", "60"),
                ("DROPSET_NODE_RPC_", "x"),
                ("DROPSET_NODE_RPC_base", "x"),
                ("OTHER_TOOL_SETTING", "ignored"),
            ])),
            [
                "DROPSET_NODE_HEARTBEAT is not a setting this node knows",
                "DROPSET_NODE_RPC_ is not a setting this node knows",
                "DROPSET_NODE_RPC_base is not a setting this node knows",
            ]
        );
        Settings::from_env(with(&[
            (BUILD, "abc1234"),
            ("DROPSET_NODE_RPC_BASE", "https://a|wss://a"),
            ("DROPSET_NODE_RPC_L2CHAIN9", "https://b|wss://b"),
            (KRAKEN_KEY_ID, "k"),
            (KRAKEN_SECRET, "a2V5"),
        ]))
        .expect("build, RPC and exchange names are known");
    }

    #[test]
    fn a_chains_rate_limit_is_read_by_its_name_or_defaults() {
        let settings = Settings::from_env(with(&[
            ("DROPSET_NODE_RPC_RPS_SOLANA", "200"),
            ("DROPSET_NODE_RPC_SOLANA", "https://a|wss://a"),
        ]))
        .expect("valid");
        assert_eq!(settings.rpc_rps("solana"), 200);
        assert_eq!(settings.rpc_rps("base"), RPC_RPS_DEFAULT);
        assert_eq!(settings.rpc_chains(), BTreeSet::from(["solana".to_owned()]));
        assert_eq!(
            errors(with(&[
                ("DROPSET_NODE_RPC_RPS_SOLANA", "0"),
                ("DROPSET_NODE_RPC_RPS_BASE", "fast"),
            ])),
            [
                "DROPSET_NODE_RPC_RPS_BASE: expected a whole number, got \"fast\"",
                "DROPSET_NODE_RPC_RPS_SOLANA: 0 is outside 1 to 10000",
            ]
        );
    }

    #[test]
    fn the_probe_loader_needs_only_the_solana_list() {
        let found = solana_rpc_from_env(snap(&[
            ("DROPSET_NODE_RPC_SOLANA", "https://a|wss://a"),
            ("DROPSET_NODE_RPC_RPS_SOLANA", "7"),
            // Another chain's value is not read, so not judged.
            ("DROPSET_NODE_RPC_RPS_BASE", "fast"),
        ]))
        .expect("valid");
        assert_eq!(found.1, 7);
        let missing = solana_rpc_from_env(snap(&[("DROPSET_NODE_RPC_BASE", "https://a|wss://a")]))
            .expect_err("no Solana list");
        let missing: Vec<String> = missing.iter().map(ToString::to_string).collect();
        assert_eq!(missing, ["DROPSET_NODE_RPC_SOLANA is required and not set"]);
    }

    /// A Coinbase key, base64 of 64 bytes.
    fn coinbase_secret() -> String {
        STANDARD.encode([9u8; 64])
    }

    const UUID: &str = "3f9c2b71-0d4e-4a8b-9c1f-6e2d7a5b8c90";

    #[test]
    fn rpc_lists_and_credentials_load_together() {
        let secret = coinbase_secret();
        let s = Settings::from_env(with(&[
            (
                "DROPSET_NODE_RPC_BASE",
                "https://one.example/K1|wss://one.example/K1,https://two.example/K2|wss://two.example/K2",
            ),
            ("DROPSET_NODE_RPC_SOLANA", "wss://sol.example/K|https://sol.example/K"),
            (KRAKEN_KEY_ID, "kid"),
            (KRAKEN_SECRET, " a2V5\n"),
            (COINBASE_KEY_ID, UUID),
            (COINBASE_SECRET, &secret),
        ]))
        .expect("valid");
        let base: Vec<String> = s
            .rpc
            .for_chain("base")
            .expect("base has a list")
            .iter()
            .map(|e| e.http.to_string())
            .collect();
        assert_eq!(base, ["one.example", "two.example"]);
        assert!(s.rpc.for_chain("solana").is_some());
        assert!(s.rpc.for_chain("ethereum").is_none());
        assert!(s.kraken.is_some() && s.coinbase.is_some());
    }

    #[test]
    fn every_rpc_and_credential_error_is_collected() {
        assert_eq!(
            errors(with(&[
                ("DROPSET_NODE_RPC_BASE", "https://a.example|wss://a.example,"),
                ("DROPSET_NODE_RPC_SOLANA", " "),
                (KRAKEN_KEY_ID, "has space"),
                (KRAKEN_SECRET, "!!"),
                (COINBASE_KEY_ID, "nope"),
                (COINBASE_SECRET, "AAAA"),
            ])),
            [
                "DROPSET_NODE_COINBASE_KEY_ID is neither organizations/<id>/apiKeys/<id> nor a UUID",
                "DROPSET_NODE_COINBASE_SECRET is not a 64-byte Ed25519 key in base64",
                "DROPSET_NODE_KRAKEN_KEY_ID is not printable ASCII without spaces",
                "DROPSET_NODE_KRAKEN_SECRET is not base64",
                "DROPSET_NODE_RPC_BASE: entry 2 of 2 is empty",
                "DROPSET_NODE_RPC_SOLANA is set but empty",
            ]
        );
    }

    #[test]
    fn half_a_credential_pair_names_both_halves() {
        assert_eq!(
            errors(with(&[(KRAKEN_SECRET, "a2V5"), (COINBASE_KEY_ID, "bad")])),
            [
                "DROPSET_NODE_COINBASE_KEY_ID is neither organizations/<id>/apiKeys/<id> nor a UUID",
                "DROPSET_NODE_COINBASE_KEY_ID is set without DROPSET_NODE_COINBASE_SECRET",
                "DROPSET_NODE_KRAKEN_SECRET is set without DROPSET_NODE_KRAKEN_KEY_ID",
            ]
        );
    }

    #[test]
    fn an_active_chain_without_a_list_is_an_error_and_a_stray_list_a_log_line() {
        let s = Settings::from_env(with(&[
            ("DROPSET_NODE_RPC_BASE", "https://a.example|wss://a.example"),
            (
                "DROPSET_NODE_RPC_BASES",
                "https://b.example|wss://b.example",
            ),
            (
                "DROPSET_NODE_RPC_SOLANA",
                "https://s.example|wss://s.example",
            ),
            ("DROPSET_NODE_GEYSER_SOLANA", "https://g.example/?x-token=K"),
            ("DROPSET_NODE_GEYSER_SOL", "https://g.example/?x-token=K"),
        ]))
        .expect("valid");
        assert_eq!(s.check_chains(&["base", "solana"], &["solana"]), Ok(()));
        let errors = |active: &[&str], streamed: &[&str]| -> Vec<String> {
            s.check_chains(active, streamed)
                .expect_err("a chain has no list")
                .iter()
                .map(ToString::to_string)
                .collect()
        };
        assert_eq!(
            errors(&["arbitrum", "base", "ethereum", "arbitrum"], &[]),
            [
                "DROPSET_NODE_RPC_ARBITRUM is required: chain \"arbitrum\" has an active market",
                "DROPSET_NODE_RPC_ETHEREUM is required: chain \"ethereum\" has an active market",
            ]
        );
        // A streamed chain needs both lists; one with only an RPC list is
        // refused for its Geyser list alone.
        assert_eq!(
            errors(&["base", "eclipse"], &["eclipse", "base"]),
            [
                "DROPSET_NODE_GEYSER_BASE is required: chain \"base\" has an active market",
                "DROPSET_NODE_GEYSER_ECLIPSE is required: chain \"eclipse\" has an active market",
                "DROPSET_NODE_RPC_ECLIPSE is required: chain \"eclipse\" has an active market",
            ]
        );
        assert_eq!(
            shown(&s.unmatched_rpc_lines(&["base", "solana"])),
            [
                "DROPSET_NODE_GEYSER_SOL unused",
                "DROPSET_NODE_RPC_BASES unused"
            ]
        );
    }

    #[test]
    fn a_geyser_list_loads_and_logs_its_hosts_only() {
        let s = Settings::from_env(with(&[(
            "DROPSET_NODE_GEYSER_SOLANA",
            "https://ewr.example/?x-token=GEYSER_KEY_Z4,https://fra.example:2053/?x-api-key=K",
        )]))
        .expect("valid");
        let lines = shown(&s.log_lines());
        assert!(
            lines.contains(
                &"DROPSET_NODE_GEYSER_SOLANA ewr.example,fra.example:2053 set".to_owned()
            ),
            "{lines:?}"
        );
        let debug = format!("{s:?}");
        assert!(!debug.contains("GEYSER_KEY_Z4"), "{debug}");
        assert_eq!(
            errors(with(&[(
                "DROPSET_NODE_GEYSER_SOLANA",
                "https://ewr.example/?authorization=K"
            )])),
            [
                "DROPSET_NODE_GEYSER_SOLANA: entry 1 of 1 must end in one query pair, \
                 x-token=<token> or x-api-key=<token>"
            ]
        );
    }

    #[test]
    fn a_fully_populated_debug_prints_no_secret_input() {
        let secret =
            STANDARD.encode(*b"0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ+-");
        let inputs = [
            (
                "DROPSET_NODE_RPC_BASE",
                "https://rpc.example/RPC_KEY_Z1|wss://rpc.example/RPC_KEY_Z1",
            ),
            (KRAKEN_KEY_ID, "KRAKEN_ID_Z2"),
            (KRAKEN_SECRET, "S1JBS0VOU0VDUkVUWjM="),
            (COINBASE_KEY_ID, UUID),
            (COINBASE_SECRET, &secret),
        ];
        let s = Settings::from_env(with(&inputs)).expect("valid");
        let debug = format!("{s:?}");
        for secret in [
            "hunter2",
            "RPC_KEY_Z1",
            "KRAKEN_ID_Z2",
            "S1JBS0VOU0VDUkVUWjM=",
            UUID,
            &secret,
        ] {
            assert!(!debug.contains(secret), "{secret} in {debug}");
        }
        assert!(debug.contains("rpc.example"), "an RPC URL prints its host");
    }

    #[test]
    fn whole_numbers_are_ascii_digits_in_range() {
        assert_eq!(
            errors(with(&[
                (QUEUE_MB, "+256"),
                (FEE_REFRESH_SECS, "1_000"),
                (HEARTBEAT_SECS, "0"),
                (SAMPLE_SECS, "99999999999999999999999"),
                (DB_PORT, "54 32"),
            ])),
            [
                "DROPSET_NODE_DB_PORT: expected a whole number, got \"54 32\"",
                "DROPSET_NODE_FEE_REFRESH_SECS: expected a whole number, got \"1_000\"",
                "DROPSET_NODE_HEARTBEAT_SECS: 0 is outside 1 to 3600",
                "DROPSET_NODE_QUEUE_MB: expected a whole number, got \"+256\"",
                "DROPSET_NODE_SAMPLE_SECS: 99999999999999999999999 is outside 1 to 3600",
            ]
        );
        assert_eq!(
            errors(with(&[(QUEUE_MB, "4097"), (FEE_REFRESH_SECS, "10s")])),
            [
                "DROPSET_NODE_FEE_REFRESH_SECS: expected a whole number, got \"10s\"",
                "DROPSET_NODE_QUEUE_MB: 4097 is outside 16 to 4096",
            ]
        );
    }

    #[test]
    fn every_range_holds_at_both_ends() {
        // (variable, lowest valid, highest valid)
        let ranges = [
            (QUEUE_MB, 16, 4096),
            (FEE_REFRESH_SECS, 60, 86_400),
            (HEARTBEAT_SECS, 1, 3600),
            (SAMPLE_SECS, 1, 3600),
            (WORKER_THREADS, 2, 64),
            (DB_PORT, 1, 65_535),
        ];
        for (var, min, max) in ranges {
            for ok in [min, max] {
                let value = ok.to_string();
                Settings::from_env(with(&[(var, &value)]))
                    .unwrap_or_else(|e| panic!("{var}={value} must be valid: {e:?}"));
            }
            for bad in [min - 1, max + 1] {
                let value = bad.to_string();
                assert_eq!(
                    errors(with(&[(var, &value)])),
                    [format!("{var}: {bad} is outside {min} to {max}")]
                );
            }
        }
    }

    #[test]
    fn the_worker_thread_count_is_read_or_refused_by_name() {
        let s = Settings::from_env(with(&[(WORKER_THREADS, " 8 ")])).expect("valid");
        assert_eq!(s.worker_threads(), 8);
        for (bad, line) in [
            ("0", "DROPSET_NODE_WORKER_THREADS: 0 is outside 2 to 64"),
            (
                "four",
                "DROPSET_NODE_WORKER_THREADS: expected a whole number, got \"four\"",
            ),
            ("65", "DROPSET_NODE_WORKER_THREADS: 65 is outside 2 to 64"),
        ] {
            assert_eq!(errors(with(&[(WORKER_THREADS, bad)])), [line]);
        }
    }

    #[test]
    fn the_health_loader_reads_the_run_directory_alone() {
        // No database variable, and an unknown name, refuse nothing.
        let unknown = snap(&[("DROPSET_NODE_NOPE", "x")]);
        assert_eq!(run_dir_from_env(unknown).unwrap(), Path::new("/tmp"));
        let set = snap(&[(RUN_DIR, " /run/dropset \n"), ("DROPSET_NODE_NOPE", "x")]);
        assert_eq!(run_dir_from_env(set).unwrap(), Path::new("/run/dropset"));
        let empty = run_dir_from_env(snap(&[(RUN_DIR, " ")])).unwrap_err();
        let lines: Vec<String> = empty.iter().map(ToString::to_string).collect();
        assert_eq!(lines, ["DROPSET_NODE_RUN_DIR is set but empty"]);
    }

    #[test]
    fn the_manifest_commands_take_only_the_chain_names_set() {
        let chains = rpc_chains_from_env(snap(&[
            ("DROPSET_NODE_RPC_BASE", "not a URL, never parsed"),
            ("DROPSET_NODE_RPC_SOLANA", " "),
            ("DROPSET_NODE_RPC_L2CHAIN9", "x"),
            ("DROPSET_NODE_RPC_base", "x"),
            ("DROPSET_NODE_RPC_", "x"),
            (RUN_DIR, "/run/dropset"),
        ]));
        let names: Vec<&str> = chains.iter().map(String::as_str).collect();
        assert_eq!(names, ["base", "l2chain9"]);
    }

    #[test]
    fn the_run_directory_is_any_path_trimmed_and_never_empty() {
        let s = Settings::from_env(with(&[(RUN_DIR, " /run/dropset node \n")])).expect("valid");
        assert_eq!(s.run_dir(), Path::new("/run/dropset node"));
        assert!(shown(&s.log_lines())
            .contains(&"DROPSET_NODE_RUN_DIR /run/dropset node set".to_owned()));
        assert_eq!(
            errors(with(&[(RUN_DIR, " ")])),
            ["DROPSET_NODE_RUN_DIR is set but empty"]
        );
    }

    #[test]
    fn module_list_errors_are_all_reported_in_order() {
        assert_eq!(
            errors(with(&[(ENABLE, "record,,trade,record")])),
            [
                "DROPSET_NODE_ENABLE: entry 2 is empty",
                "DROPSET_NODE_ENABLE: unknown module \"trade\"; this build has: ingest, record",
                "DROPSET_NODE_ENABLE: module \"record\" is listed twice",
            ]
        );
    }

    #[test]
    fn database_names_follow_their_rules() {
        assert_eq!(
            errors(snap(&[
                (DB_HOST, "postgres://db"),
                (DB_NAME, "drop-set"),
                (DB_USER, "node user"),
                (DB_PASSWORD, "x"),
            ])),
            [
                "DROPSET_NODE_DB_HOST: not a host name: \"postgres://db\"",
                "DROPSET_NODE_DB_NAME: not a database name: \"drop-set\"",
                "DROPSET_NODE_DB_USER: not a user name: \"node user\"",
            ]
        );
        for bad in [
            "db:5432",
            "db/x",
            "-db",
            "a..b",
            "db.internal.",
            "",
            "123",
            "1.2.3",
            "010.0.0.1",
            "0x7f000001",
            "0x7f.0.0.1",
            "db.0x",
        ] {
            assert!(!is_host(bad), "{bad} must not be a host");
        }
        for good in [
            "db",
            "db-1.internal",
            "1db.internal",
            "db.x1",
            "127.0.0.1",
            "::1",
        ] {
            assert!(is_host(good), "{good} must be a host");
        }
    }

    #[test]
    fn a_password_error_never_quotes_the_password() {
        let lines = errors(snap(&[(DB_HOST, "db"), (DB_NAME, "x"), (DB_PASSWORD, " ")]));
        assert_eq!(lines, ["DROPSET_NODE_DB_PASSWORD is set but empty"]);
    }

    #[test]
    fn the_start_log_names_each_setting_and_hides_the_password() {
        let s = Settings::from_env(with(&[
            (HEARTBEAT_SECS, "5"),
            (
                "DROPSET_NODE_RPC_BASE",
                "https://one.example/K|wss://ws.one.example/K,https://two.example:8443/K|wss://two.example/K",
            ),
            (KRAKEN_KEY_ID, "kid"),
            (KRAKEN_SECRET, "a2V5"),
        ]))
        .expect("valid");
        let lines = s.log_lines();
        assert_eq!(
            shown(&lines),
            [
                "DROPSET_NODE_COINBASE_KEY_ID unset",
                "DROPSET_NODE_COINBASE_SECRET unset",
                "DROPSET_NODE_DB_HOST db.internal set",
                "DROPSET_NODE_DB_MODE postgres default",
                "DROPSET_NODE_DB_NAME dropset set",
                "DROPSET_NODE_DB_PASSWORD set",
                "DROPSET_NODE_DB_PORT 5432 default",
                "DROPSET_NODE_DB_USER node default",
                "DROPSET_NODE_ENABLE ingest,record default",
                "DROPSET_NODE_FEE_REFRESH_SECS 3600 default",
                "DROPSET_NODE_HEARTBEAT_SECS 5 set",
                "DROPSET_NODE_KRAKEN_KEY_ID set",
                "DROPSET_NODE_KRAKEN_SECRET set",
                "DROPSET_NODE_QUEUE_MB 256 default",
                "DROPSET_NODE_RPC_BASE one.example,two.example:8443 set",
                "DROPSET_NODE_RUN_DIR /tmp default",
                "DROPSET_NODE_SAMPLE_SECS 10 default",
                "DROPSET_NODE_WORKER_THREADS 4 default",
            ]
        );
        // A secret and an RPC list carry no `value`; only a list has `hosts`.
        for line in &lines {
            let Line::Setting {
                name, value, hosts, ..
            } = line
            else {
                panic!("not a setting line: {line:?}");
            };
            let secret = name.ends_with("_SECRET")
                || name.ends_with("_KEY_ID")
                || name.ends_with("_PASSWORD");
            let list = name.starts_with(crate::secrets::RPC_PREFIX);
            assert_eq!(value.is_none(), secret || list, "{name}");
            assert_eq!(hosts.is_some(), list, "{name}");
        }
        let rendered: String = lines.iter().map(|l| render(l, UNIX_EPOCH)).collect();
        for leak in ["hunter2", "kid", "a2V5", "/K", "ws.one.example"] {
            assert!(!rendered.contains(leak), "{leak} reached the start log");
        }
        assert!(!format!("{s:?}").contains("hunter2"));
    }

    #[test]
    fn the_iam_start_log_names_the_region() {
        let s = Settings::from_env(snap(&[
            (DB_HOST, "db"),
            (DB_NAME, "dropset"),
            (AWS_REGION, "us-east-2"),
        ]))
        .expect("valid");
        let lines = shown(&s.log_lines());
        assert_eq!(lines[0], "AWS_REGION us-east-2 set");
        assert!(lines.contains(&"DROPSET_NODE_DB_PASSWORD unset".to_owned()));
    }

    #[test]
    fn mode_none_starts_with_no_database_and_no_record_module() {
        let s = Settings::from_env(snap(&[(DB_MODE, " none ")])).expect("valid");
        assert!(s.db().is_none());
        assert!(s.modules().has(Module::Ingest));
        assert!(!s.modules().has(Module::Record));
        let lines = shown(&s.log_lines());
        // No database line, and no region: only the mode, and the module
        // list as set or defaulted.
        assert!(lines.contains(&"DROPSET_NODE_DB_MODE none set".to_owned()));
        assert!(lines.contains(&"DROPSET_NODE_ENABLE ingest,record default".to_owned()));
        for line in &lines {
            let db = line.starts_with("DROPSET_NODE_DB_") && !line.starts_with(DB_MODE);
            assert!(!db && !line.starts_with(AWS_REGION), "{line}");
        }
    }

    #[test]
    fn mode_none_refuses_every_database_variable_set() {
        let lines = errors(snap(&[
            (DB_MODE, "none"),
            (DB_HOST, "db"),
            (DB_NAME, "dropset"),
            (DB_PORT, "5432"),
            (DB_USER, "node"),
            (DB_PASSWORD, "hunter2"),
            (AWS_REGION, "us-east-2"),
        ]));
        assert_eq!(
            lines,
            [
                "DROPSET_NODE_DB_HOST is set, but DROPSET_NODE_DB_MODE is none",
                "DROPSET_NODE_DB_NAME is set, but DROPSET_NODE_DB_MODE is none",
                "DROPSET_NODE_DB_PASSWORD is set, but DROPSET_NODE_DB_MODE is none",
                "DROPSET_NODE_DB_PORT is set, but DROPSET_NODE_DB_MODE is none",
                "DROPSET_NODE_DB_USER is set, but DROPSET_NODE_DB_MODE is none",
            ]
        );
        assert!(!lines.concat().contains("hunter2"));
    }

    #[test]
    fn mode_postgres_requires_the_database_as_unset_does() {
        for mode in [None, Some("postgres")] {
            let mut pairs = vec![(DB_PASSWORD, "x")];
            pairs.extend(mode.map(|m| (DB_MODE, m)));
            assert_eq!(
                errors(snap(&pairs)),
                [
                    "DROPSET_NODE_DB_HOST is required and not set",
                    "DROPSET_NODE_DB_NAME is required and not set",
                ],
                "{mode:?}"
            );
            let mut pairs = MINIMAL.to_vec();
            pairs.extend(mode.map(|m| (DB_MODE, m)));
            let s = Settings::from_env(snap(&pairs)).expect("valid");
            assert_eq!(s.db().map(Db::host), Some("db.internal"));
            assert!(s.modules().has(Module::Record));
        }
    }

    #[test]
    fn an_unknown_database_mode_is_an_error() {
        assert_eq!(
            errors(snap(&[(DB_MODE, "None")])),
            ["DROPSET_NODE_DB_MODE: expected postgres or none, got \"None\""]
        );
        assert_eq!(
            errors(snap(&[(DB_MODE, " ")])),
            ["DROPSET_NODE_DB_MODE is set but empty"]
        );
    }

    #[test]
    fn the_manifest_loader_needs_only_the_database() {
        let db = db_from_env(with(&[(QUEUE_MB, "not read")])).expect("valid");
        assert_eq!(db.host, "db.internal");
        assert_eq!(
            db_from_env(with(&[("DROPSET_NODE_TYPO", "1")]))
                .expect_err("unknown name")
                .iter()
                .map(ToString::to_string)
                .collect::<Vec<_>>(),
            ["DROPSET_NODE_TYPO is not a setting this node knows"]
        );
    }
}
