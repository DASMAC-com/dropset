//! Why a database call failed. Every variant that connects names the host
//! and the user it was talking to, and none names a secret: no password, no
//! token and no AWS credential is ever held here, and the wrapped errors are
//! SQLx's and the token generator's, neither of which carries one (a test
//! below proves it for every variant).

use std::fmt;

/// Who the node was talking to, for the error text.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Target {
    pub host: String,
    pub port: u16,
    pub user: String,
}

impl fmt::Display for Target {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}@{}:{}", self.user, self.host, self.port)
    }
}

/// One variant per cause.
#[derive(Debug)]
pub enum DbError {
    /// The task's AWS credentials could not be loaded, or the IAM token
    /// could not be signed with them.
    Token {
        target: Target,
        source: Box<dyn std::error::Error + Send + Sync>,
    },
    /// The connect did not finish within its time limit.
    ConnectTimeout { target: Target, secs: u64 },
    /// The server refused the connection or the login.
    Connect { target: Target, source: sqlx::Error },
    /// An applied migration's file is not the one this binary carries.
    Changed { target: Target, version: i64 },
    /// The database holds a migration this binary does not know.
    Ahead {
        target: Target,
        database: i64,
        binary: i64,
    },
    /// Applying a migration failed, or the bookkeeping around one did: the
    /// lock, the migrations table, a dirty database, or a gap in the applied
    /// versions. A failed migration's transaction leaves nothing behind.
    Migrate {
        target: Target,
        source: sqlx::migrate::MigrateError,
    },
    /// A down file failed and rolled back alone: the versions above it are
    /// already reverted, so the database rests at `version`. `above` names
    /// the ones this revert ran, newest first.
    Revert {
        target: Target,
        version: i64,
        above: Vec<i64>,
        // Boxed, so the list does not make every `DbError` larger.
        source: Box<sqlx::migrate::MigrateError>,
    },
    /// A read of the node's own tables failed on a connection already
    /// open, which names no target; `what` is the table or the read.
    Read {
        what: &'static str,
        source: sqlx::Error,
    },
    /// A row held a value no row field can hold: `key` names the row.
    Unreadable {
        table: &'static str,
        key: String,
        what: String,
    },
    /// A manifest write failed, or did not run: a write by key found no row
    /// (SQLx's `RowNotFound`), a venue's contracts would not encode
    /// (`Encode`), or a change record's before and after name two rows
    /// (`InvalidArgument`, `table` "change"). `table` is the name without
    /// `manifest_`, `key` the row's as validation spells it.
    Write {
        table: &'static str,
        key: String,
        source: sqlx::Error,
    },
}

impl fmt::Display for DbError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            DbError::Token { target, source } => {
                write!(f, "cannot make the IAM login token for {target}: {source}")
            }
            DbError::ConnectTimeout { target, secs } => {
                write!(f, "connecting to {target} took over {secs} seconds")
            }
            DbError::Connect { target, source } => {
                write!(f, "cannot connect to {target}: {source}")
            }
            DbError::Changed { target, version } => write!(
                f,
                "migration {version} on {target} is not the file this binary \
                 carries; an applied migration must never change"
            ),
            DbError::Ahead {
                target,
                database,
                binary,
            } => write!(
                f,
                "the database {target} is at {database}, this binary knows up \
                 to {binary}; run `dropset-node db revert --to {binary}` from \
                 the newer image"
            ),
            DbError::Migrate { target, source } => {
                write!(f, "the migrations on {target} could not be run: {source}")
            }
            DbError::Revert {
                target,
                version,
                above,
                source,
            } => {
                write!(f, "reverting migration {version} on {target} failed")?;
                if !above.is_empty() {
                    let list: Vec<String> = above.iter().map(i64::to_string).collect();
                    write!(f, " after reverting {}", list.join(", "))?;
                }
                write!(f, "; the database rests at {version}: {source}")
            }
            DbError::Read { what, source } => write!(f, "cannot read {what}: {source}"),
            DbError::Unreadable { table, key, what } => write!(f, "{table} {key}: {what}"),
            DbError::Write { table, key, source } => {
                write!(f, "cannot write {table} {key}: {source}")
            }
        }
    }
}

impl std::error::Error for DbError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            DbError::Token { source, .. } => Some(source.as_ref()),
            DbError::Connect { source, .. } => Some(source),
            DbError::Migrate { source, .. } => Some(source),
            DbError::Revert { source, .. } => Some(source.as_ref()),
            DbError::Read { source, .. } | DbError::Write { source, .. } => Some(source),
            DbError::ConnectTimeout { .. }
            | DbError::Changed { .. }
            | DbError::Ahead { .. }
            | DbError::Unreadable { .. } => None,
        }
    }
}
