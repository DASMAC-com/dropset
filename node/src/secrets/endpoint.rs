//! Site 2 of the two unwrap sites: connecting. This is the only file that
//! turns an [`RpcUrl`] into a live client. Each task that brings a client
//! crate adds its constructor here, taking an endpoint and returning a
//! connected client whose errors are already passed through [`redact`].
//! There is deliberately no method handing the URL out as a string: a caller
//! could log it.
//!
//! The database is the one exception: [`db_login`] only sets the password
//! or IAM token on SQLx's connect options. The connect itself is in
//! `node/src/db/`, and its errors are `DbError`s, which never carry the
//! login.

use secrecy::{ExposeSecret, SecretString};
use sqlx::postgres::PgConnectOptions;

use super::{host_port, RpcUrl};

/// The database connect options with the login set: the password, or the
/// IAM token, which works as one. The options' `Debug` shows it, so they are
/// handed straight to the connect and never printed.
pub fn db_login(options: PgConnectOptions, password: &SecretString) -> PgConnectOptions {
    options.password(password.expose_secret())
}

/// A secret's text, for a test that must check its shape. Test builds only.
#[cfg(test)]
pub fn reveal(secret: &SecretString) -> &str {
    secret.expose_secret()
}

impl RpcUrl {
    /// The full URL, for a client library and nothing else. Private to this
    /// file, so only a constructor here can reach it.
    #[cfg_attr(
        not(test),
        expect(dead_code, reason = "called by each client constructor")
    )]
    fn full(&self) -> &str {
        self.url.expose_secret()
    }
}

/// A client error made safe to log or return. `reqwest` prints the URL it
/// failed on, key and all; this strips it and names the host in its place.
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "called by each client constructor")
)]
pub fn redact(error: reqwest::Error) -> String {
    let host = error.url().map(host_port);
    let error = error.without_url();
    match host {
        Some(host) => format!("{error} (host {host})"),
        None => error.to_string(),
    }
}

/// A real `reqwest` error carrying `url`, built without a network call: a
/// 500 response converted from `http`, then turned into an error.
#[cfg(test)]
pub(super) fn client_error(url: &str) -> reqwest::Error {
    use reqwest::ResponseBuilderExt;
    let response = http::Response::builder()
        .status(500)
        .url(url.parse().expect("a valid URL"))
        .body("")
        .expect("a valid response");
    reqwest::Response::from(response)
        .error_for_status()
        .expect_err("a 500 is an error")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::secrets::parse_rpc;

    #[test]
    fn the_full_url_reaches_only_this_file() {
        let list = parse_rpc(
            "DROPSET_NODE_RPC_BASE",
            "https://a.example/KEY|wss://a.example/KEY",
        )
        .expect("valid");
        let endpoint = list.iter().next().expect("one entry");
        assert_eq!(endpoint.http.full(), "https://a.example/KEY");
        assert_eq!(endpoint.ws.full(), "wss://a.example/KEY");
    }

    #[test]
    fn redact_strips_the_url_and_keeps_the_host() {
        let error = client_error("https://rpc.example:8443/v2/SECRET_KEY?k=SECRET_KEY");
        assert!(
            error.to_string().contains("SECRET_KEY"),
            "the raw error leaks"
        );
        let line = redact(error);
        assert!(!line.contains("SECRET_KEY"), "{line}");
        assert!(line.ends_with("(host rpc.example:8443)"), "{line}");
    }
}
