//! The credentials an IAM login signs with, held between connects.
//!
//! The RDS token generator calls its config's credentials provider directly,
//! skipping the config's identity cache, and the provider `aws-config` builds
//! is the bare default chain. Unwrapped, every IAM connect would call the
//! container's credential endpoint inside its connect limit. `Held` sits
//! between the two: it keeps the last credentials it fetched and hands them
//! out until shortly before they expire.

use std::fmt;
use std::time::Duration;

use aws_credential_types::provider::{future, ProvideCredentials, SharedCredentialsProvider};
use aws_credential_types::Credentials;
use aws_smithy_async::time::SharedTimeSource;
use tokio::sync::Mutex;

/// How long before their expiry held credentials are fetched again. A token
/// signed with them is checked at the connect, so this need only outlast one
/// connect; the margin covers a clock a little behind the endpoint's.
pub(super) const REFRESH_BEFORE: Duration = Duration::from_secs(5 * 60);

/// A provider that fetches from `inner` only when it holds nothing fresh.
/// A failed fetch is returned and not held, so the next connect asks again.
/// Credentials with no expiry (a static key) are held for good.
///
/// A refused connect does not drop what is held, just as the SDK's own
/// identity cache keeps it: credentials revoked before their expiry keep
/// failing connects until the refresh margin. That fails closed, and clearing on
/// every failure would put the endpoint call back into each reconnect.
pub(super) struct Held {
    inner: SharedCredentialsProvider,
    clock: SharedTimeSource,
    held: Mutex<Option<Credentials>>,
}

impl Held {
    /// Holds what `inner` provides, judging expiry by `clock`, the clock the
    /// token is signed with.
    pub(super) fn new(inner: SharedCredentialsProvider, clock: SharedTimeSource) -> Self {
        Self {
            inner,
            clock,
            held: Mutex::new(None),
        }
    }

    async fn fetch(&self) -> aws_credential_types::provider::Result {
        // The lock is kept across the fetch, so connects racing a refresh
        // wait for it rather than each calling the endpoint.
        let mut held = self.held.lock().await;
        if let Some(credentials) = held.as_ref().filter(|c| self.fresh(c)) {
            return Ok(credentials.clone());
        }
        let fetched = self.inner.provide_credentials().await?;
        *held = Some(fetched.clone());
        Ok(fetched)
    }

    fn fresh(&self, credentials: &Credentials) -> bool {
        credentials
            .expiry()
            .is_none_or(|expiry| self.clock.now() + REFRESH_BEFORE < expiry)
    }
}

// The derived form would print the held credentials' structure; their own
// `Debug` redacts the secret, but nothing here needs to show them at all.
impl fmt::Debug for Held {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Held").finish_non_exhaustive()
    }
}

impl ProvideCredentials for Held {
    fn provide_credentials<'a>(&'a self) -> future::ProvideCredentials<'a>
    where
        Self: 'a,
    {
        future::ProvideCredentials::new(self.fetch())
    }
}
