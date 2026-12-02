//! The pure loader: an environment snapshot in, settings or every error
//! out. Each value is trimmed of ASCII whitespace, then judged: unset
//! means the default (or an error, if required), set but empty is always
//! an error, and a `DROPSET_NODE_` name the node does not know is an error.

use std::collections::{BTreeMap, BTreeSet};
use std::ffi::OsString;
use std::net::IpAddr;
use std::time::Duration;

use secrecy::SecretString;

use super::error::{NameKind, SettingsError};
use super::*;

const PREFIX: &str = "DROPSET_NODE_";

/// The build stamp, baked in at compile time. An image that also exports
/// it must not trip the unknown-name check, so it is known and ignored.
const BUILD: &str = "DROPSET_NODE_BUILD";

/// The exchange credentials. Known here so the unknown-name check passes
/// them; their values are read and validated by the secrets module.
const EXCHANGE: [&str; 4] = [
    "DROPSET_NODE_KRAKEN_KEY_ID",
    "DROPSET_NODE_KRAKEN_SECRET",
    "DROPSET_NODE_COINBASE_KEY_ID",
    "DROPSET_NODE_COINBASE_SECRET",
];

/// Every plain and database variable this loader reads.
const READ: [&str; 10] = [
    ENABLE,
    QUEUE_MB,
    FEE_REFRESH_SECS,
    HEARTBEAT_SECS,
    SAMPLE_SECS,
    DB_HOST,
    DB_NAME,
    DB_PORT,
    DB_USER,
    DB_PASSWORD,
];

/// Whether `name` is a `DROPSET_NODE_` variable the node knows. One RPC
/// list per chain, `DROPSET_NODE_RPC_<CHAIN>` with the chain's name in
/// capitals and digits, is known whatever the chain; its value is
/// validated by the secrets module.
fn known(name: &str) -> bool {
    if READ.contains(&name) || name == BUILD || EXCHANGE.contains(&name) {
        return true;
    }
    name.strip_prefix("DROPSET_NODE_RPC_").is_some_and(|chain| {
        !chain.is_empty()
            && chain
                .bytes()
                .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit())
    })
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

    fn raw(&mut self, var: &'static str) -> Raw {
        let Some(value) = self.values.get(var) else {
            return Raw::Unset;
        };
        let Some(text) = value.to_str() else {
            self.errors.push(SettingsError::NotUtf8 { var });
            return Raw::Bad;
        };
        let text = text.trim_matches(|c: char| c.is_ascii_whitespace());
        if text.is_empty() {
            self.errors.push(SettingsError::Empty { var });
            return Raw::Bad;
        }
        Raw::Value(text.to_owned())
    }

    /// A whole number in `min..=max`: ASCII digits only, no sign, no
    /// spaces inside, no underscores, no unit. `None` once reported.
    fn whole(&mut self, var: &'static str, default: u64, min: u64, max: u64) -> Option<u64> {
        let value = match self.raw(var) {
            Raw::Unset => return Some(default),
            Raw::Bad => return None,
            Raw::Value(value) => value,
        };
        if !value.bytes().all(|b| b.is_ascii_digit()) {
            self.errors
                .push(SettingsError::NotWholeNumber { var, value });
            return None;
        }
        // All digits, so a parse failure can only be an overflow, which is
        // outside the range too.
        match value.parse::<u64>() {
            Ok(n) if (min..=max).contains(&n) => Some(n),
            _ => {
                self.errors.push(SettingsError::OutOfRange {
                    var,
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
        let auth = match self.raw(DB_PASSWORD) {
            Raw::Value(password) => Some(DbAuth::Password(SecretString::from(password))),
            Raw::Bad => None,
            Raw::Unset => match self.raw(AWS_REGION) {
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
    let db = r.db();
    let set = r.set();
    let settings = (|| {
        Some(Settings {
            modules: modules?,
            // At most 4096 MiB, which fits a 64-bit `usize`.
            queue_bytes: usize::try_from(queue_mb?).ok()? << 20,
            fee_refresh: Duration::from_secs(fee_refresh?),
            heartbeat: Duration::from_secs(heartbeat?),
            sample: Duration::from_secs(sample?),
            db: db?,
            rpc: RpcMap {},
            kraken: None,
            coinbase: None,
            set,
        })
    })();
    r.finish(settings)
}

/// The loader a `dropset-node manifest …` command uses: it requires only
/// the database variables, and still refuses an unknown `DROPSET_NODE_`
/// name.
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "called by the manifest command")
)]
pub fn db_from_env<I>(snapshot: I) -> Result<Db, Vec<SettingsError>>
where
    I: IntoIterator<Item = (OsString, OsString)>,
{
    let mut r = Reader::new(snapshot);
    let db = r.db();
    r.finish(db)
}

#[cfg(test)]
mod tests {
    use secrecy::ExposeSecret;

    use super::*;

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

    #[test]
    fn defaults_fill_every_unset_setting() {
        let s = Settings::from_env(with(&[])).expect("valid");
        assert!(s.modules.has(Module::Ingest) && s.modules.has(Module::Record));
        assert_eq!(s.queue_bytes, 256 * 1_048_576);
        assert_eq!(s.fee_refresh, Duration::from_secs(3600));
        assert_eq!(s.heartbeat(), Duration::from_secs(60));
        assert_eq!(s.sample, Duration::from_secs(10));
        assert_eq!(s.db.port, 5432);
        assert_eq!(s.db.user, "node");
        match &s.db.auth {
            DbAuth::Password(p) => assert_eq!(p.expose_secret(), "hunter2"),
            other => panic!("expected a password, got {other:?}"),
        }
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
        assert_eq!(s.db.port, 65535);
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
        match &s.db.auth {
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
            ("DROPSET_NODE_KRAKEN_KEY_ID", "k"),
            ("DROPSET_NODE_COINBASE_SECRET", "s"),
        ]))
        .expect("build, RPC and exchange names are known");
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
        let s = Settings::from_env(with(&[(HEARTBEAT_SECS, "5")])).expect("valid");
        assert_eq!(
            s.log_lines(),
            [
                "dropset-node setting DROPSET_NODE_DB_HOST db.internal set",
                "dropset-node setting DROPSET_NODE_DB_NAME dropset set",
                "dropset-node setting DROPSET_NODE_DB_PASSWORD set",
                "dropset-node setting DROPSET_NODE_DB_PORT 5432 default",
                "dropset-node setting DROPSET_NODE_DB_USER node default",
                "dropset-node setting DROPSET_NODE_ENABLE ingest,record default",
                "dropset-node setting DROPSET_NODE_FEE_REFRESH_SECS 3600 default",
                "dropset-node setting DROPSET_NODE_HEARTBEAT_SECS 5 set",
                "dropset-node setting DROPSET_NODE_QUEUE_MB 256 default",
                "dropset-node setting DROPSET_NODE_SAMPLE_SECS 10 default",
            ]
        );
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
        let lines = s.log_lines();
        assert_eq!(lines[0], "dropset-node setting AWS_REGION us-east-2 set");
        assert!(lines.contains(&"dropset-node setting DROPSET_NODE_DB_PASSWORD unset".to_owned()));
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
