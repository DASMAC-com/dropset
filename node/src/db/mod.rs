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

mod credentials;
mod error;
mod migrate;

use std::time::Duration;

use aws_config::{BehaviorVersion, Region, SdkConfig};
use aws_credential_types::provider::SharedCredentialsProvider;
use aws_sdk_rds::auth_token::{AuthTokenGenerator, Config as TokenConfig};
use credentials::Held;
use secrecy::SecretString;
use sqlx::postgres::{PgConnectOptions, PgSslMode};
use sqlx::{ConnectOptions, PgConnection};

use crate::secrets::endpoint::db_login;
use crate::settings::{Db, DbAuth};

pub use error::{DbError, Target};
pub use migrate::{plan, revert, status, PlanStep, RevertDone, Status, Verdict};
// Named only by the tests; the binary reads it off a `RevertDone`.
#[cfg(test)]
pub use migrate::Reverted;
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
pub const STATEMENT_TIMEOUT: Duration = Duration::from_secs(10);

/// The database the settings name, with the AWS config its IAM login signs
/// with. The config is loaded once, when the opener is made, so a connect or
/// a reconnect does not reload it. Its credentials provider is wrapped in
/// `credentials::Held`, since the RDS token generator skips the config's
/// identity cache: a connect reuses the credentials last fetched until
/// `credentials::REFRESH_BEFORE` ahead of their expiry, so on AWS the
/// credential endpoint is called only when they near it. A password login
/// loads no config.
///
/// The start sequence is to make one opener and pass it to every connect
/// and reconnect; an opener made per connect would load the config and
/// fetch the credentials each time.
pub struct Opener {
    db: Db,
    login: Login,
}

/// What a connect logs in with.
enum Login {
    Password(SecretString),
    /// The loaded config each fresh token is signed with.
    Iam(Box<SdkConfig>),
}

impl Opener {
    /// The opener for `db`, loading the AWS config for an IAM login.
    pub async fn load(db: Db) -> Self {
        Self::load_with(db, |region| async move {
            aws_config::defaults(BehaviorVersion::latest())
                .region(region)
                .load()
                .await
        })
        .await
    }

    /// The opener for `db`; `load` makes the AWS config and is called only
    /// for an IAM login.
    async fn load_with<F, Fut>(db: Db, load: F) -> Self
    where
        F: FnOnce(Region) -> Fut,
        Fut: std::future::Future<Output = SdkConfig>,
    {
        let login = match db.auth() {
            DbAuth::Password(password) => Login::Password(password.clone()),
            DbAuth::Iam { region } => {
                Login::Iam(Box::new(held(load(Region::new(region.clone())).await)))
            }
        };
        Self { db, login }
    }

    /// The database settings this opener connects with.
    pub fn db(&self) -> &Db {
        &self.db
    }
}

/// `sdk` with its credentials provider, if it has one, wrapped so that what
/// it fetches is held between connects, judged by `sdk`'s own clock.
fn held(sdk: SdkConfig) -> SdkConfig {
    let Some(inner) = sdk.credentials_provider() else {
        return sdk;
    };
    let clock = sdk.time_source().unwrap_or_default();
    sdk.into_builder()
        .credentials_provider(SharedCredentialsProvider::new(Held::new(inner, clock)))
        .build()
}

/// Opens one connection to the database `opener` names, with the ordinary
/// statement limit.
pub async fn connect(opener: &Opener) -> Result<PgConnection, DbError> {
    connect_with(opener, STATEMENT_TIMEOUT).await
}

/// Opens one connection with the given statement limit; the migration
/// runner uses a longer one.
async fn connect_with(opener: &Opener, statement: Duration) -> Result<PgConnection, DbError> {
    let db = opener.db();
    let target = target(db);
    let attempt = async {
        let password = match &opener.login {
            Login::Password(password) => password.clone(),
            Login::Iam(sdk) => token(db, sdk).await?,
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
