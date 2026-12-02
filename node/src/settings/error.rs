//! What can be wrong with the node's environment. Each variant is one line
//! the node prints before it refuses to start. A variant names its
//! variable, by a field or by its kind (the module errors are always
//! `DROPSET_NODE_ENABLE`'s), and, for a plain setting only, carries the
//! trimmed value. No variant has a field that could hold a secret's text.

use std::fmt;

use super::{Module, ENABLE};

/// The prefix of every line the node prints for a settings error.
pub const LINE_PREFIX: &str = "dropset-node: settings: ";

/// Which name rule a database value broke.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NameKind {
    Host,
    Database,
    User,
}

/// One thing wrong with the environment; its `Display` is the line printed.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SettingsError {
    /// A required variable is not set.
    Required { var: &'static str },
    /// A variable is set, but nothing is left once it is trimmed.
    Empty { var: &'static str },
    /// A variable's value is not valid UTF-8.
    NotUtf8 { var: &'static str },
    /// A `DROPSET_NODE_` name the node does not know.
    Unknown { var: String },
    /// A whole-number setting holds something other than ASCII digits.
    NotWholeNumber { var: &'static str, value: String },
    /// A whole number outside its setting's range.
    OutOfRange {
        var: &'static str,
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
}

impl SettingsError {
    /// The variable the error is about, the key errors are sorted by.
    pub fn var(&self) -> &str {
        match self {
            Self::Required { var }
            | Self::Empty { var }
            | Self::NotUtf8 { var }
            | Self::NotWholeNumber { var, .. }
            | Self::OutOfRange { var, .. }
            | Self::BadName { var, .. } => var,
            Self::Unknown { var } => var,
            Self::UnknownModule { .. }
            | Self::RepeatedModule { .. }
            | Self::EmptyModuleEntry { .. } => ENABLE,
            Self::MissingRegion => "AWS_REGION",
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
                SettingsError::Empty { var: v },
                "DROPSET_NODE_QUEUE_MB is set but empty",
            ),
            (
                SettingsError::NotUtf8 { var: v },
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
                    var: v,
                    value: "1e3".into(),
                },
                "DROPSET_NODE_QUEUE_MB: expected a whole number, got \"1e3\"",
            ),
            (
                SettingsError::OutOfRange {
                    var: v,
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
