// cspell:word AKIDEXAMPLE
// cspell:word Faws
// cspell:word Frds

use std::collections::HashSet;
use std::ffi::OsString;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use aws_credential_types::provider::error::CredentialsError;
use aws_credential_types::provider::{future, ProvideCredentials};
use aws_credential_types::Credentials;
use aws_smithy_async::time::StaticTimeSource;
use sqlx::migrate::MigrateError;

use super::*;
use crate::secrets::endpoint::reveal;
use crate::settings::{self, DB_HOST, DB_NAME, DB_PASSWORD, DB_PORT, DB_USER};

const PASSWORD: &str = "MARKED-PASSWORD-7f3a";

/// A database block from the given variables, through the real loader.
fn db(pairs: &[(&str, &str)]) -> Db {
    let snapshot = pairs
        .iter()
        .map(|(k, v)| (OsString::from(k), OsString::from(v)));
    settings::db_from_env(snapshot).expect("valid database settings")
}

fn iam_db() -> Db {
    db(&[
        (DB_HOST, "db.example.internal"),
        (DB_NAME, "dropset"),
        (settings::AWS_REGION, "us-east-1"),
    ])
}

pub(crate) fn password_db(host: &str, port: u16) -> Db {
    db(&[
        (DB_HOST, host),
        (DB_PORT, &port.to_string()),
        (DB_NAME, "postgres"),
        (DB_USER, "postgres"),
        (DB_PASSWORD, PASSWORD),
    ])
}

/// The IAM block pointed at a local port nothing listens on: a connect signs
/// a token, then is refused before TLS.
fn local_iam_db() -> Db {
    db(&[
        (DB_HOST, "127.0.0.1"),
        (DB_PORT, "1"),
        (DB_NAME, "dropset"),
        (settings::AWS_REGION, "us-east-1"),
    ])
}

/// The fixed test credentials; the secret is marked for the leak test.
fn fixed_credentials() -> Credentials {
    Credentials::new("AKIDEXAMPLE", "MARKED-AWS-SECRET-2b8d", None, None, "test")
}

/// The fixed clock's time: 2024-08-26 22:00:00 UTC.
fn fixed_now() -> SystemTime {
    UNIX_EPOCH + Duration::from_secs(1_724_709_600)
}

/// `provider`'s credentials and the fixed clock.
fn fixed_sdk_with(provider: SharedCredentialsProvider) -> SdkConfig {
    SdkConfig::builder()
        .credentials_provider(provider)
        .time_source(StaticTimeSource::new(fixed_now()))
        .build()
}

/// Fixed credentials and a fixed clock.
fn fixed_sdk() -> SdkConfig {
    fixed_sdk_with(SharedCredentialsProvider::new(fixed_credentials()))
}

#[tokio::test]
async fn token_has_the_documented_shape_without_aws() {
    let token = token(&iam_db(), &fixed_sdk()).await.expect("signed");
    let text = reveal(&token);
    let head = "db.example.internal:5432/?Action=connect&DBUser=node\
                &X-Amz-Algorithm=AWS4-HMAC-SHA256\
                &X-Amz-Credential=AKIDEXAMPLE%2F20240826%2Fus-east-1%2Frds-db%2Faws4_request\
                &X-Amz-Date=20240826T220000Z&X-Amz-Expires=900\
                &X-Amz-SignedHeaders=host&X-Amz-Signature=";
    let signature = text
        .strip_prefix(head)
        .unwrap_or_else(|| panic!("shape: {text}"));
    assert_eq!(signature.len(), 64, "a SHA-256 signature in hex");
    assert!(signature.bytes().all(|b| b.is_ascii_hexdigit()));
    assert!(!text.contains("MARKED-AWS-SECRET"));
    assert!(!format!("{token:?}").contains(text), "prints redacted");
}

#[test]
fn the_token_path_requires_tls_and_the_password_path_does_not() {
    let secret = SecretString::from("unused");
    let iam = options(&iam_db(), &secret, STATEMENT_TIMEOUT);
    assert!(matches!(iam.get_ssl_mode(), PgSslMode::Require));
    let password = options(&password_db("localhost", 5432), &secret, STATEMENT_TIMEOUT);
    assert!(matches!(password.get_ssl_mode(), PgSslMode::Prefer));
}

#[test]
fn the_options_name_the_connection_and_limit_each_statement() {
    let secret = SecretString::from("unused");
    let opts = options(&iam_db(), &secret, STATEMENT_TIMEOUT);
    assert_eq!(opts.get_application_name(), Some("dropset-node"));
    assert_eq!(opts.get_host(), "db.example.internal");
    assert_eq!(opts.get_username(), "node");
    assert_eq!(opts.get_database(), Some("dropset"));
    assert!(opts
        .get_options()
        .is_some_and(|o| o.contains("statement_timeout=10s")));
    let opts = options(&iam_db(), &secret, migrate::MIGRATION_STATEMENT_TIMEOUT);
    assert!(opts
        .get_options()
        .is_some_and(|o| o.contains("statement_timeout=60s")));
}

/// Fails to compile when a variant is added, so the redaction test below
/// must be taught it.
fn covered(error: &DbError) {
    match error {
        DbError::Token { .. }
        | DbError::ConnectTimeout { .. }
        | DbError::Connect { .. }
        | DbError::Changed { .. }
        | DbError::Ahead { .. }
        | DbError::Migrate { .. }
        | DbError::Revert { .. }
        | DbError::Read { .. }
        | DbError::Unreadable { .. }
        | DbError::Write { .. } => {}
    }
}

#[tokio::test]
async fn no_error_prints_a_password_or_a_token() {
    let iam = iam_db();
    let token = token(&iam, &fixed_sdk()).await.expect("signed");
    let token = reveal(&token).to_owned();
    // Nothing listens on port 1, so this is a real refusal of a connect
    // carrying the marked password.
    let refused = connect(&Opener::load(password_db("127.0.0.1", 1)).await)
        .await
        .expect_err("refused");
    // No clock in the config: a real signing failure on the token path.
    let unsigned = super::token(&iam, &SdkConfig::builder().build())
        .await
        .expect_err("no clock");
    // A real connect error from options carrying a signed token: the IAM
    // block pointed at a port nothing listens on. The refusal comes before
    // TLS, so the required TLS does not get in the way.
    let local_iam = local_iam_db();
    let signed = super::token(&local_iam, &fixed_sdk())
        .await
        .expect("signed");
    let carried = reveal(&signed).to_owned();
    let refused_with_token = options(&local_iam, &signed, STATEMENT_TIMEOUT)
        .connect()
        .await
        .map(drop)
        .map_err(|source| DbError::Connect {
            target: target(&local_iam),
            source,
        })
        .expect_err("refused");

    let target = target(&password_db("localhost", 5432));
    let errors = [
        refused,
        unsigned,
        DbError::ConnectTimeout {
            target: target.clone(),
            secs: 10,
        },
        DbError::Changed {
            target: target.clone(),
            version: 1,
        },
        DbError::Ahead {
            target: target.clone(),
            database: 7,
            binary: 6,
        },
        DbError::Migrate {
            target: target.clone(),
            source: MigrateError::Dirty(1),
        },
        DbError::Revert {
            target,
            version: 1,
            above: vec![2],
            source: Box::new(MigrateError::VersionMissing(1)),
        },
        refused_with_token,
        DbError::Read {
            what: "manifest_asset",
            source: sqlx::Error::RowNotFound,
        },
        DbError::Unreadable {
            table: "manifest_fee",
            key: "kraken".to_owned(),
            what: "created_at is before 1970".to_owned(),
        },
        DbError::Write {
            table: "fee",
            key: "kraken".to_owned(),
            source: sqlx::Error::RowNotFound,
        },
    ];
    assert!(
        matches!(errors[0], DbError::Connect { .. }),
        "{:?}",
        errors[0]
    );
    assert!(
        matches!(errors[1], DbError::Token { .. }),
        "{:?}",
        errors[1]
    );
    let kinds: HashSet<_> = errors.iter().map(std::mem::discriminant).collect();
    assert_eq!(kinds.len(), 10, "every variant once");
    for error in &errors {
        covered(error);
        for text in [error.to_string(), format!("{error:?}")] {
            assert!(!text.contains(PASSWORD), "password in {text}");
            assert!(!text.contains(&token), "token in {text}");
            assert!(!text.contains(&carried), "carried token in {text}");
            assert!(!text.contains("MARKED-AWS-SECRET"), "AWS secret in {text}");
        }
    }
}

/// A server that completes the TCP handshake (from the listen backlog) and
/// then never answers: the connect waits on SQLx's startup reply until the
/// whole-connect limit ends it. The clock is paused, so the runtime jumps
/// to the limit as soon as it is idle, without waiting 10 real seconds.
#[tokio::test(start_paused = true)]
async fn a_silent_server_ends_in_the_connect_limit() {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").expect("bind");
    let port = listener.local_addr().expect("address").port();
    let started = tokio::time::Instant::now();
    let error = connect(&Opener::load(password_db("127.0.0.1", port)).await)
        .await
        .expect_err("silent");
    assert!(
        matches!(error, DbError::ConnectTimeout { secs: 10, .. }),
        "{error}"
    );
    assert!(
        started.elapsed() >= CONNECT_TIMEOUT,
        "{:?}",
        started.elapsed()
    );
    drop(listener);
}

/// Credentials that count how often they are asked for, expire `expires_in`
/// after the fixed clock, and fail the first `fail_first` asks.
#[derive(Debug)]
struct Counted {
    asked: Arc<AtomicUsize>,
    expires_in: Duration,
    fail_first: usize,
}

impl Counted {
    fn expiring(asked: &Arc<AtomicUsize>, expires_in: Duration) -> Self {
        Self {
            asked: asked.clone(),
            expires_in,
            fail_first: 0,
        }
    }
}

impl ProvideCredentials for Counted {
    fn provide_credentials<'a>(&'a self) -> future::ProvideCredentials<'a>
    where
        Self: 'a,
    {
        let before = self.asked.fetch_add(1, Ordering::SeqCst);
        if before < self.fail_first {
            return future::ProvideCredentials::ready(Err(CredentialsError::not_loaded(
                "the endpoint did not answer",
            )));
        }
        let fixed = fixed_credentials();
        let expiry = fixed_now() + self.expires_in;
        future::ProvideCredentials::ready(Ok(Credentials::new(
            fixed.access_key_id(),
            fixed.secret_access_key(),
            None,
            Some(expiry),
            "test",
        )))
    }
}

/// An IAM opener over `provider`, with the fixed clock.
async fn iam_opener(provider: Counted) -> Opener {
    let sdk = fixed_sdk_with(SharedCredentialsProvider::new(provider));
    Opener::load_with(local_iam_db(), |_| async move { sdk }).await
}

/// Connects `times` through `opener`, each refused after signing.
async fn refused_connects(opener: &Opener, times: usize) {
    for _ in 0..times {
        let error = connect(opener).await.expect_err("refused");
        assert!(matches!(error, DbError::Connect { .. }), "{error}");
    }
}

/// Two IAM connects through one opener load the AWS config once and ask its
/// credentials once: the second signs with the credentials the first held.
/// A config loaded per connect would carry other credentials and leave
/// `asked` at 0; credentials not held would take it to 2.
#[tokio::test]
async fn two_connects_share_one_config_and_one_fetch() {
    let loads = AtomicUsize::new(0);
    let asked = Arc::new(AtomicUsize::new(0));
    let provider = Counted::expiring(&asked, Duration::from_secs(3600));
    let sdk = fixed_sdk_with(SharedCredentialsProvider::new(provider));
    let opener = Opener::load_with(local_iam_db(), |region| {
        loads.fetch_add(1, Ordering::SeqCst);
        assert_eq!(region.as_ref(), "us-east-1");
        async move { sdk }
    })
    .await;
    refused_connects(&opener, 2).await;
    assert_eq!(loads.load(Ordering::SeqCst), 1);
    assert_eq!(asked.load(Ordering::SeqCst), 1, "held between connects");
}

/// Credentials inside the refresh margin of their expiry, or exactly at it,
/// are fetched again at the next connect.
#[tokio::test]
async fn credentials_near_expiry_are_fetched_again() {
    let margin = credentials::REFRESH_BEFORE;
    for near in [margin - Duration::from_secs(1), margin] {
        let asked = Arc::new(AtomicUsize::new(0));
        let opener = iam_opener(Counted::expiring(&asked, near)).await;
        refused_connects(&opener, 2).await;
        assert_eq!(asked.load(Ordering::SeqCst), 2, "{near:?}: asked again");
    }
}

/// A failed fetch fails its connect and is not held: the next connect asks
/// again, and the credentials it gets are then held.
#[tokio::test]
async fn a_failed_fetch_is_not_held() {
    let asked = Arc::new(AtomicUsize::new(0));
    let opener = iam_opener(Counted {
        fail_first: 1,
        ..Counted::expiring(&asked, Duration::from_secs(3600))
    })
    .await;
    let error = connect(&opener).await.expect_err("no credentials");
    assert!(matches!(error, DbError::Token { .. }), "{error}");
    refused_connects(&opener, 2).await;
    assert_eq!(asked.load(Ordering::SeqCst), 2, "the failure was not held");
}

#[tokio::test]
async fn a_password_opener_loads_no_config() {
    let opener = Opener::load_with(password_db("localhost", 5432), |_| async {
        panic!("a password login loads no AWS config")
    })
    .await;
    assert!(matches!(opener.login, Login::Password(_)));
}

#[test]
fn the_ahead_error_names_both_versions_and_the_revert_line() {
    let error = DbError::Ahead {
        target: target(&password_db("localhost", 5432)),
        database: 7,
        binary: 6,
    };
    assert_eq!(
        error.to_string(),
        "the database postgres@localhost:5432 is at 7, this binary knows up \
         to 6; run `dropset-node db revert --to 6` from the newer image"
    );
}

#[test]
fn only_a_first_line_comment_marks_a_down_file() {
    let marked = migrate::marked_rows_not_restored;
    assert!(marked("-- revert: rows not restored\nDROP TABLE t;"));
    assert!(marked("-- revert: rows not restored  \r\nDROP TABLE t;"));
    assert!(!marked("DROP TABLE t;\n-- revert: rows not restored"));
    assert!(!marked("-- revert: rows restored\nDROP TABLE t;"));
    assert!(!marked(""));
}

#[test]
fn a_failed_down_file_names_where_the_database_rests() {
    let target = target(&password_db("localhost", 5432));
    let error = DbError::Revert {
        target: target.clone(),
        version: 2,
        above: vec![4, 3],
        source: Box::new(MigrateError::VersionMissing(2)),
    };
    assert!(
        error.to_string().starts_with(
            "reverting migration 2 on postgres@localhost:5432 failed after \
             reverting 4, 3; the database rests at 2: "
        ),
        "{error}"
    );
    let first = DbError::Revert {
        target,
        version: 2,
        above: Vec::new(),
        source: Box::new(MigrateError::VersionMissing(2)),
    };
    assert!(
        first.to_string().starts_with(
            "reverting migration 2 on postgres@localhost:5432 failed; the \
             database rests at 2: "
        ),
        "{first}"
    );
}

#[test]
fn every_migration_is_a_pair_and_they_ascend() {
    let ups: Vec<i64> = MIGRATOR
        .iter()
        .filter(|m| !m.migration_type.is_down_migration())
        .map(|m| m.version)
        .collect();
    let downs: Vec<i64> = MIGRATOR
        .iter()
        .filter(|m| m.migration_type.is_down_migration())
        .map(|m| m.version)
        .collect();
    assert!(!ups.is_empty(), "no migration embedded");
    assert!(ups.windows(2).all(|w| w[0] < w[1]), "ascending: {ups:?}");
    assert_eq!(ups, downs, "every up file has its down file");
    assert_eq!(
        migrate::known_version_of(&MIGRATOR),
        *ups.last().expect("non-empty")
    );
}

pub(crate) mod container;
mod manifest_add;
mod manifest_change;
mod manifest_checks;
mod manifest_commands;
mod manifest_read;
mod manifest_store;
mod record_checks;
mod seeded;
