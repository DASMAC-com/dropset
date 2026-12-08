// cspell:word pgpass
// cspell:word PGOPTIONS

//! The node's database: the opener, the IAM token, and the migration runner
//! and its revert. See `docs/node.md`, "The database".
//!
//! Nothing here logs a token, a password or an AWS credential. A password
//! and a token travel only inside `SecretString` until the one call that
//! hands them to SQLx, `secrets::endpoint::db_login` (the connecting site of
//! the two-site rule), and the connect options are never printed: their
//! `Debug` would show the password.

mod error;
mod migrate;

use std::time::Duration;

use aws_config::{BehaviorVersion, Region, SdkConfig};
use aws_sdk_rds::auth_token::{AuthTokenGenerator, Config as TokenConfig};
use secrecy::SecretString;
use sqlx::postgres::{PgConnectOptions, PgSslMode};
use sqlx::{ConnectOptions, PgConnection};

use crate::secrets::endpoint::db_login;
use crate::settings::{Db, DbAuth};

pub use error::{DbError, Target};
pub use migrate::{revert, Reverted};
// Scaffolding, as in the settings module: the node's start sequence (the
// runtime build) calls these, and deletes each `expect` as it does.
#[cfg_attr(
    not(test),
    expect(unused_imports, reason = "called by the start sequence")
)]
pub use migrate::{migrate, schema_version, MIGRATOR};

/// The name the connection gives itself, seen in `pg_stat_activity`.
pub const APPLICATION_NAME: &str = "dropset-node";

/// The limit on the whole connect, token included.
pub const CONNECT_TIMEOUT: Duration = Duration::from_secs(10);

/// The limit on one statement of the node's own.
#[cfg_attr(not(test), expect(dead_code, reason = "called by the start sequence"))]
pub const STATEMENT_TIMEOUT: Duration = Duration::from_secs(10);

/// Opens one connection to the database `db` names, with the ordinary
/// statement limit.
#[cfg_attr(not(test), expect(dead_code, reason = "called by the start sequence"))]
pub async fn connect(db: &Db) -> Result<PgConnection, DbError> {
    connect_with(db, STATEMENT_TIMEOUT).await
}

/// Opens one connection with the given statement limit; the migration
/// runner uses a longer one.
async fn connect_with(db: &Db, statement: Duration) -> Result<PgConnection, DbError> {
    let target = target(db);
    let attempt = async {
        let password = match db.auth() {
            DbAuth::Password(password) => password.clone(),
            DbAuth::Iam { region } => {
                let sdk = aws_config::defaults(BehaviorVersion::latest())
                    .region(Region::new(region.clone()))
                    .load()
                    .await;
                token(db, &sdk).await?
            }
        };
        options(db, &password, statement)
            .connect()
            .await
            .map_err(|source| DbError::Connect {
                target: target.clone(),
                source,
            })
    };
    match tokio::time::timeout(CONNECT_TIMEOUT, attempt).await {
        Ok(result) => result,
        Err(_) => Err(DbError::ConnectTimeout {
            target,
            secs: CONNECT_TIMEOUT.as_secs(),
        }),
    }
}

/// A fresh IAM login token for `db`'s host, port and user, signed with the
/// credentials and clock in `sdk`. It is valid for 15 minutes and works as a
/// password, so it comes back as a secret and prints as redacted. Signing is
/// local; no call is made to AWS beyond whatever loading the credentials
/// takes.
pub async fn token(db: &Db, sdk: &SdkConfig) -> Result<SecretString, DbError> {
    let target = target(db);
    let fail = |source| DbError::Token {
        target: target.clone(),
        source,
    };
    let mut config = TokenConfig::builder()
        .hostname(db.host())
        .port(u64::from(db.port()))
        .username(db.user());
    if let DbAuth::Iam { region } = db.auth() {
        config = config.region(Region::new(region.clone()));
    }
    let generator = AuthTokenGenerator::new(config.build().map_err(fail)?);
    let token = generator.auth_token(sdk).await.map_err(fail)?;
    Ok(SecretString::from(token.as_str()))
}

/// The connect options, built field by field; no URL is ever assembled.
///
/// SQLx's constructor seeds the options from the `PG*` variables of the
/// environment. Every field the node relies on is set here, so none of
/// those can change where it connects, who it logs in as, or whether TLS is
/// required. One passes through: `PGOPTIONS`, which `options` appends to,
/// can still set other server settings (a `search_path`, say). The
/// statement limit, set after it, wins. Whoever sets the task's environment
/// already chooses its database.
fn options(db: &Db, password: &SecretString, statement: Duration) -> PgConnectOptions {
    let ssl_mode = match db.auth() {
        // A local container offers no TLS, so it is used when offered.
        DbAuth::Password(_) => PgSslMode::Prefer,
        // The token is a password for 15 minutes: never sent in the clear.
        // The server's certificate is not verified, and no certificate file
        // is carried (docs/node.md, "The database").
        DbAuth::Iam { .. } => PgSslMode::Require,
    };
    let options = PgConnectOptions::new_without_pgpass()
        .host(db.host())
        .port(db.port())
        .database(db.name())
        .username(db.user())
        .ssl_mode(ssl_mode)
        .application_name(APPLICATION_NAME)
        .options([("statement_timeout", format!("{}s", statement.as_secs()))]);
    db_login(options, password)
}

fn target(db: &Db) -> Target {
    Target {
        host: db.host().to_owned(),
        port: db.port(),
        user: db.user().to_owned(),
    }
}

#[cfg(test)]
mod tests;
