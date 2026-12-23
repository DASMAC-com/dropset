//! What can be wrong with the node's environment. Each variant is one line
//! the node prints before it refuses to start. A variant names its
//! variable, by a field or by its kind (the module errors are always
//! `DROPSET_NODE_ENABLE`'s), and, for a plain setting only, carries the
//! trimmed value. No variant has a field that could hold a secret's text.

use std::fmt;

use super::{
    Module, COINBASE_KEY_ID, COINBASE_SECRET, DB_MODE, ENABLE, KRAKEN_KEY_ID, KRAKEN_SECRET,
};

/// The prefix of every line the node prints for a settings error.
pub const LINE_PREFIX: &str = "dropset-node: settings: ";

/// Which name rule a database value broke.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NameKind {
    Host,
    Database,
    User,
}

/// What is wrong with one Geyser entry.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum GeyserFault {
    Empty,
    /// The URL does not parse or carries a fragment.
    NotUrl,
    /// Not `https`, outside the local hosts that may use `http`.
    Scheme,
    NoHost,
    /// A user name, a password or a path other than `/`, none of which the
    /// connect would use.
    Origin,
    /// The query is not exactly one pair, a known header name and a token
    /// written as is: printable ASCII with no space, `%`, `+` or `&`.
    Query,
    /// Identical to the earlier entry `first`.
    Repeats {
        first: usize,
    },
}

/// One thing wrong with the environment; its `Display` is the line printed.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SettingsError {
    /// A required variable is not set.
    Required { var: &'static str },
    /// A variable is set, but nothing is left once it is trimmed. Owned,
    /// since an RPC list's name is the chain's.
    Empty { var: String },
    /// A variable's value is not valid UTF-8.
    NotUtf8 { var: String },
    /// A `DROPSET_NODE_` name the node does not know.
    Unknown { var: String },
    /// A whole-number setting holds something other than ASCII digits.
    /// Owned, since a rate limit's name is the chain's.
    NotWholeNumber { var: String, value: String },
    /// A whole number outside its setting's range.
    OutOfRange {
        var: String,
        value: String,
        min: u64,
        max: u64,
    },
    /// `DROPSET_NODE_ENABLE` names a module this build does not contain.
    UnknownModule { name: String },
    /// `DROPSET_NODE_ENABLE` names the same module twice.
    RepeatedModule { name: String },
    /// `DROPSET_NODE_ENABLE` has an empty entry; `entry` counts from 1.
    EmptyModuleEntry { entry: usize },
    /// A database host, name or user that breaks its rule.
    BadName {
        var: &'static str,
        kind: NameKind,
        value: String,
    },
    /// The IAM login is chosen and the host gave no region.
    MissingRegion,
    /// `DROPSET_NODE_DB_MODE` is neither `postgres` nor `none`.
    UnknownDbMode { value: String },
    /// A database variable is set while `DROPSET_NODE_DB_MODE` is `none`.
    /// Names the variable alone, so a set password's text is never near it.
    NoDatabase { var: &'static str },
    // The RPC list errors. `entry` counts from 1 and `of` is the number of
    // entries; neither says anything about a URL's text.
    /// An RPC entry with nothing in it.
    RpcEmpty {
        var: String,
        entry: usize,
        of: usize,
    },
    /// An RPC entry whose URL does not parse or carries a fragment.
    RpcNotUrl {
        var: String,
        entry: usize,
        of: usize,
    },
    /// An RPC entry using a scheme other than `https` and `wss`, outside the
    /// local hosts that may use `http` and `ws`.
    RpcScheme {
        var: String,
        entry: usize,
        of: usize,
    },
    /// An RPC entry whose URL has no host.
    RpcNoHost {
        var: String,
        entry: usize,
        of: usize,
    },
    /// An RPC entry identical to the earlier entry `first`.
    RpcRepeats {
        var: String,
        entry: usize,
        of: usize,
        first: usize,
    },
    /// An RPC entry that is not one HTTP URL and one websocket URL.
    RpcShape {
        var: String,
        entry: usize,
        of: usize,
    },
    /// A chain with an active market and no RPC list, or a streamed chain
    /// with no Geyser list; `var` names which.
    RpcMissing { var: String, chain: String },
    /// A Geyser entry that breaks a rule; `entry` and `of` count as an RPC
    /// entry's do, and `fault` says nothing of the URL's text.
    GeyserEntry {
        var: String,
        entry: usize,
        of: usize,
        fault: GeyserFault,
    },
    /// One half of an exchange's credential pair is set without the other.
    HalfPair {
        var: &'static str,
        other: &'static str,
    },
    /// Kraken's key id holds a space or a character that is not printable
    /// ASCII, so it cannot be a header value.
    KrakenKeyId,
    /// Kraken's secret is not standard base64 of at least one byte.
    KrakenSecret,
    /// Coinbase's key id is neither the long form nor a bare UUID.
    CoinbaseKeyId,
    /// Coinbase's secret is not base64 of a 64-byte Ed25519 key; a PEM block
    /// (an EC key) lands here too.
    CoinbaseSecret,
}

impl SettingsError {
    /// The variable the error is about, the key errors are sorted by.
    pub fn var(&self) -> &str {
        match self {
            Self::Required { var }
            | Self::BadName { var, .. }
            | Self::NoDatabase { var }
            | Self::HalfPair { var, .. } => var,
            Self::Unknown { var }
            | Self::NotWholeNumber { var, .. }
            | Self::OutOfRange { var, .. }
            | Self::Empty { var }
            | Self::NotUtf8 { var }
            | Self::RpcEmpty { var, .. }
            | Self::RpcNotUrl { var, .. }
            | Self::RpcScheme { var, .. }
            | Self::RpcNoHost { var, .. }
            | Self::RpcRepeats { var, .. }
            | Self::RpcShape { var, .. }
            | Self::RpcMissing { var, .. }
            | Self::GeyserEntry { var, .. } => var,
            Self::UnknownModule { .. }
            | Self::RepeatedModule { .. }
            | Self::EmptyModuleEntry { .. } => ENABLE,
            Self::MissingRegion => "AWS_REGION",
            Self::UnknownDbMode { .. } => DB_MODE,
            Self::KrakenKeyId => KRAKEN_KEY_ID,
            Self::KrakenSecret => KRAKEN_SECRET,
            Self::CoinbaseKeyId => COINBASE_KEY_ID,
            Self::CoinbaseSecret => COINBASE_SECRET,
        }
    }
}

impl fmt::Display for SettingsError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Required { var } => write!(f, "{var} is required and not set"),
            Self::Empty { var } => write!(f, "{var} is set but empty"),
            Self::NotUtf8 { var } => write!(f, "{var} is not valid UTF-8"),
            Self::Unknown { var } => write!(f, "{var} is not a setting this node knows"),
            Self::NotWholeNumber { var, value } => {
                write!(f, "{var}: expected a whole number, got \"{value}\"")
            }
            Self::OutOfRange {
                var,
                value,
                min,
                max,
            } => write!(f, "{var}: {value} is outside {min} to {max}"),
            Self::UnknownModule { name } => {
                let known: Vec<&str> = Module::ALL.iter().map(|m| m.name()).collect();
                write!(
                    f,
                    "{ENABLE}: unknown module \"{name}\"; this build has: {}",
                    known.join(", ")
                )
            }
            Self::RepeatedModule { name } => {
                write!(f, "{ENABLE}: module \"{name}\" is listed twice")
            }
            Self::EmptyModuleEntry { entry } => write!(f, "{ENABLE}: entry {entry} is empty"),
            Self::BadName { var, kind, value } => {
                let what = match kind {
                    NameKind::Host => "a host name",
                    NameKind::Database => "a database name",
                    NameKind::User => "a user name",
                };
                write!(f, "{var}: not {what}: \"{value}\"")
            }
            Self::MissingRegion => write!(
                f,
                "AWS_REGION is required when DROPSET_NODE_DB_PASSWORD is not set"
            ),
            Self::UnknownDbMode { value } => {
                write!(f, "{DB_MODE}: expected postgres or none, got \"{value}\"")
            }
            Self::NoDatabase { var } => {
                write!(f, "{var} is set, but {DB_MODE} is none")
            }
            Self::RpcEmpty { var, entry, of } => write!(f, "{var}: entry {entry} of {of} is empty"),
            Self::RpcNotUrl { var, entry, of } => {
                write!(f, "{var}: entry {entry} of {of} is not a URL")
            }
            Self::RpcScheme { var, entry, of } => {
                write!(f, "{var}: entry {entry} of {of} must use https and wss")
            }
            Self::RpcNoHost { var, entry, of } => {
                write!(f, "{var}: entry {entry} of {of} has no host")
            }
            Self::RpcRepeats {
                var,
                entry,
                of,
                first,
            } => write!(f, "{var}: entry {entry} of {of} repeats entry {first}"),
            Self::RpcShape { var, entry, of } => write!(
                f,
                "{var}: entry {entry} of {of} must be one HTTP URL and one websocket URL joined by |"
            ),
            Self::RpcMissing { var, chain } => {
                write!(f, "{var} is required: chain \"{chain}\" has an active market")
            }
            Self::GeyserEntry {
                var,
                entry,
                of,
                fault,
            } => {
                write!(f, "{var}: entry {entry} of {of} ")?;
                match fault {
                    GeyserFault::Empty => f.write_str("is empty"),
                    GeyserFault::NotUrl => f.write_str("is not a URL"),
                    GeyserFault::Scheme => f.write_str("must use https"),
                    GeyserFault::NoHost => f.write_str("has no host"),
                    GeyserFault::Origin => f.write_str("must be a host with no user name or path"),
                    // The two names are `secrets::GEYSER_HEADERS`; a new one
                    // goes in both places.
                    GeyserFault::Query => {
                        f.write_str("must end in one query pair, x-token=<token> or x-api-key=<token>")
                    }
                    GeyserFault::Repeats { first } => write!(f, "repeats entry {first}"),
                }
            }
            Self::HalfPair { var, other } => write!(f, "{var} is set without {other}"),
            Self::KrakenKeyId => write!(
                f,
                "{KRAKEN_KEY_ID} is not printable ASCII without spaces"
            ),
            Self::KrakenSecret => write!(f, "{KRAKEN_SECRET} is not base64"),
            Self::CoinbaseKeyId => write!(
                f,
                "{COINBASE_KEY_ID} is neither organizations/<id>/apiKeys/<id> nor a UUID"
            ),
            Self::CoinbaseSecret => write!(
                f,
                "{COINBASE_SECRET} is not a 64-byte Ed25519 key in base64"
            ),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_line_is_the_specs_text() {
        let v = "DROPSET_NODE_QUEUE_MB";
        let cases = [
            (
                SettingsError::Required { var: v },
                "DROPSET_NODE_QUEUE_MB is required and not set",
            ),
            (
                SettingsError::Empty { var: v.into() },
                "DROPSET_NODE_QUEUE_MB is set but empty",
            ),
            (
                SettingsError::NotUtf8 { var: v.into() },
                "DROPSET_NODE_QUEUE_MB is not valid UTF-8",
            ),
            (
                SettingsError::Unknown {
                    var: "DROPSET_NODE_QUEUE".into(),
                },
                "DROPSET_NODE_QUEUE is not a setting this node knows",
            ),
            (
                SettingsError::NotWholeNumber {
                    var: v.into(),
                    value: "1e3".into(),
                },
                "DROPSET_NODE_QUEUE_MB: expected a whole number, got \"1e3\"",
            ),
            (
                SettingsError::OutOfRange {
                    var: v.into(),
                    value: "8".into(),
                    min: 16,
                    max: 4096,
                },
                "DROPSET_NODE_QUEUE_MB: 8 is outside 16 to 4096",
            ),
            (
                SettingsError::UnknownModule {
                    name: "trade".into(),
                },
                "DROPSET_NODE_ENABLE: unknown module \"trade\"; this build has: ingest, record",
            ),
            (
                SettingsError::RepeatedModule {
                    name: "record".into(),
                },
                "DROPSET_NODE_ENABLE: module \"record\" is listed twice",
            ),
            (
                SettingsError::EmptyModuleEntry { entry: 2 },
                "DROPSET_NODE_ENABLE: entry 2 is empty",
            ),
            (
                SettingsError::BadName {
                    var: "DROPSET_NODE_DB_HOST",
                    kind: NameKind::Host,
                    value: "db:5432".into(),
                },
                "DROPSET_NODE_DB_HOST: not a host name: \"db:5432\"",
            ),
            (
                SettingsError::BadName {
                    var: "DROPSET_NODE_DB_NAME",
                    kind: NameKind::Database,
                    value: "a-b".into(),
                },
                "DROPSET_NODE_DB_NAME: not a database name: \"a-b\"",
            ),
            (
                SettingsError::BadName {
                    var: "DROPSET_NODE_DB_USER",
                    kind: NameKind::User,
                    value: "a b".into(),
                },
                "DROPSET_NODE_DB_USER: not a user name: \"a b\"",
            ),
            (
                SettingsError::MissingRegion,
                "AWS_REGION is required when DROPSET_NODE_DB_PASSWORD is not set",
            ),
            (
                SettingsError::UnknownDbMode {
                    value: "sqlite".into(),
                },
                "DROPSET_NODE_DB_MODE: expected postgres or none, got \"sqlite\"",
            ),
            (
                SettingsError::NoDatabase {
                    var: "DROPSET_NODE_DB_PASSWORD",
                },
                "DROPSET_NODE_DB_PASSWORD is set, but DROPSET_NODE_DB_MODE is none",
            ),
        ];
        for (error, line) in cases {
            assert_eq!(error.to_string(), line);
        }
    }

    #[test]
    fn every_secret_line_is_the_specs_text() {
        let var = || "DROPSET_NODE_RPC_BASE".to_owned();
        let cases = [
            (
                SettingsError::RpcEmpty {
                    var: var(),
                    entry: 2,
                    of: 3,
                },
                "DROPSET_NODE_RPC_BASE: entry 2 of 3 is empty",
            ),
            (
                SettingsError::RpcNotUrl {
                    var: var(),
                    entry: 1,
                    of: 1,
                },
                "DROPSET_NODE_RPC_BASE: entry 1 of 1 is not a URL",
            ),
            (
                SettingsError::RpcScheme {
                    var: var(),
                    entry: 1,
                    of: 2,
                },
                "DROPSET_NODE_RPC_BASE: entry 1 of 2 must use https and wss",
            ),
            (
                SettingsError::RpcNoHost {
                    var: var(),
                    entry: 2,
                    of: 2,
                },
                "DROPSET_NODE_RPC_BASE: entry 2 of 2 has no host",
            ),
            (
                SettingsError::RpcRepeats {
                    var: var(),
                    entry: 3,
                    of: 3,
                    first: 1,
                },
                "DROPSET_NODE_RPC_BASE: entry 3 of 3 repeats entry 1",
            ),
            (
                SettingsError::RpcShape {
                    var: var(),
                    entry: 1,
                    of: 1,
                },
                "DROPSET_NODE_RPC_BASE: entry 1 of 1 must be one HTTP URL and one websocket URL joined by |",
            ),
            (
                SettingsError::RpcMissing {
                    var: var(),
                    chain: "base".into(),
                },
                "DROPSET_NODE_RPC_BASE is required: chain \"base\" has an active market",
            ),
            (
                SettingsError::GeyserEntry {
                    var: "DROPSET_NODE_GEYSER_SOLANA".into(),
                    entry: 2,
                    of: 2,
                    fault: GeyserFault::Query,
                },
                "DROPSET_NODE_GEYSER_SOLANA: entry 2 of 2 must end in one query pair, \
                 x-token=<token> or x-api-key=<token>",
            ),
            (
                SettingsError::GeyserEntry {
                    var: "DROPSET_NODE_GEYSER_SOLANA".into(),
                    entry: 1,
                    of: 2,
                    fault: GeyserFault::Origin,
                },
                "DROPSET_NODE_GEYSER_SOLANA: entry 1 of 2 must be a host with no user name or path",
            ),
            (
                SettingsError::HalfPair {
                    var: KRAKEN_SECRET,
                    other: KRAKEN_KEY_ID,
                },
                "DROPSET_NODE_KRAKEN_SECRET is set without DROPSET_NODE_KRAKEN_KEY_ID",
            ),
            (
                SettingsError::KrakenKeyId,
                "DROPSET_NODE_KRAKEN_KEY_ID is not printable ASCII without spaces",
            ),
            (
                SettingsError::KrakenSecret,
                "DROPSET_NODE_KRAKEN_SECRET is not base64",
            ),
            (
                SettingsError::CoinbaseKeyId,
                "DROPSET_NODE_COINBASE_KEY_ID is neither organizations/<id>/apiKeys/<id> nor a UUID",
            ),
            (
                SettingsError::CoinbaseSecret,
                "DROPSET_NODE_COINBASE_SECRET is not a 64-byte Ed25519 key in base64",
            ),
        ];
        for (error, line) in cases {
            assert_eq!(error.to_string(), line);
        }
    }

    #[test]
    fn module_errors_sort_under_enable_and_region_under_its_own_name() {
        assert_eq!(SettingsError::EmptyModuleEntry { entry: 1 }.var(), ENABLE);
        assert_eq!(SettingsError::MissingRegion.var(), "AWS_REGION");
    }
}
