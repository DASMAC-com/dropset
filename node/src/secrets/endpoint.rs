//! Site 2 of the two unwrap sites: connecting. This is the only file that
//! turns an [`RpcUrl`] or a [`GeyserUrl`] into a live client or request
//! ([`rpc_post`] sends each JSON-RPC request to an entry's HTTP side).
//! Each task that brings a client crate adds its constructor here, taking
//! an endpoint and returning a connected client whose errors are already
//! passed through [`redact`].
//! There is deliberately no method handing the URL out as a string: a caller
//! could log it.
//!
//! The database is the one exception: [`db_login`] only sets the password
//! or IAM token on SQLx's connect options. The connect itself is in
//! `node/src/db/`, and its errors are `DbError`s, which never carry the
//! login.

use std::time::Duration;

use secrecy::zeroize::Zeroizing;
use secrecy::{ExposeSecret, SecretString};
use sqlx::postgres::PgConnectOptions;
use tonic::metadata::AsciiMetadataValue;
use tonic::service::interceptor::InterceptedService;
use tonic::service::Interceptor;
use tonic::transport::{Channel, ClientTlsConfig, Endpoint};
use tonic::{Request, Status};
use url::Url;
use yellowstone_grpc_proto::geyser::geyser_client;

use super::failover::FailoverCause;
use super::{host_port, GeyserUrl, RpcUrl};

/// How long a Geyser stream's TCP connect may take. Tonic applies it to
/// that alone, never the TLS handshake, so a caller bounds the whole.
const GEYSER_CONNECT: Duration = Duration::from_secs(10);

/// The largest update a Geyser stream takes: over the largest account, 10
/// MiB, whose write tonic's default of 4 MiB would fail the stream on.
const GEYSER_UPDATE_MAX: usize = 32 << 20;

/// The Geyser token, sent on every request under the header its URL names.
/// Flagged sensitive, and with no `Debug`, so it never prints. `Clone` only
/// because tonic clones its interceptor per call.
#[derive(Clone)]
pub struct GeyserToken {
    header: &'static str,
    value: AsciiMetadataValue,
}

impl Interceptor for GeyserToken {
    fn call(&mut self, mut request: Request<()>) -> Result<Request<()>, Status> {
        request
            .metadata_mut()
            .insert(self.header, self.value.clone());
        Ok(request)
    }
}

/// A connected Geyser client: the generated gRPC client, its every request
/// carrying the token.
pub type GeyserClient = geyser_client::GeyserClient<InterceptedService<Channel, GeyserToken>>;

/// Connects to one Geyser endpoint over rustls (plain HTTP/2 on a local
/// host), sending its token under the header the URL names. The channel is
/// opened here, so a refused connect, a timeout or a failed handshake is
/// this call's error. Every error names the host and no more of the URL.
pub async fn geyser_connect(url: &GeyserUrl) -> Result<GeyserClient, String> {
    let fail = |what: &str| format!("geyser connect to {url} failed: {what}");
    let (full, token) = geyser_token(url).map_err(fail)?;
    // The origin alone: the scheme, host and port, none of which is secret.
    let origin = format!("{}://{}", full.scheme(), host_port(&full));
    let mut endpoint = Endpoint::from_shared(origin)
        .map_err(|error| fail(&chain(&error)))?
        .connect_timeout(GEYSER_CONNECT)
        .http2_adaptive_window(true);
    if full.scheme() == "https" {
        endpoint = endpoint
            .tls_config(ClientTlsConfig::new().with_webpki_roots())
            .map_err(|error| fail(&chain(&error)))?;
    }
    let channel = endpoint
        .connect()
        .await
        .map_err(|error| fail(&chain(&error)))?;
    Ok(
        geyser_client::GeyserClient::with_interceptor(channel, token)
            .max_decoding_message_size(GEYSER_UPDATE_MAX),
    )
}

/// The entry's URL, parsed, and its token under the header it names. The
/// parse already checked the query is exactly that one pair, written as is.
fn geyser_token(url: &GeyserUrl) -> Result<(Url, GeyserToken), &'static str> {
    let full = Url::parse(url.url.expose_secret()).map_err(|_| "not a URL")?;
    let token = Zeroizing::new(
        full.query_pairs()
            .next()
            .map(|(_, token)| token.into_owned())
            .unwrap_or_default(),
    );
    let mut value = AsciiMetadataValue::try_from(token.as_str()).map_err(|_| "bad token")?;
    value.set_sensitive(true);
    let token = GeyserToken {
        header: url.header,
        value,
    };
    Ok((full, token))
}

/// An error and its sources, joined: tonic's own text is only "transport
/// error", and the cause is in the chain. No source carries the token,
/// which the channel never sees.
fn chain(error: &dyn std::error::Error) -> String {
    let mut text = error.to_string();
    let mut source = error.source();
    while let Some(cause) = source {
        text.push_str(": ");
        text.push_str(&cause.to_string());
        source = cause.source();
    }
    text
}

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
    fn full(&self) -> &str {
        self.url.expose_secret()
    }
}

/// How long one JSON-RPC request may take, a full block's answer included,
/// before it fails as a timeout.
const RPC_REQUEST: Duration = Duration::from_secs(30);

/// The largest answer read, far over a full block's: a larger one fails as
/// a server fault rather than filling memory.
const RPC_BODY_MAX: usize = 128 << 20;

/// The longest wait a `Retry-After` header is taken at.
const RETRY_AFTER_MAX: Duration = Duration::from_secs(60);

/// The HTTP client every JSON-RPC request goes through: rustls with the
/// bundled web roots, no proxy, and the request timeout. It holds no URL;
/// [`rpc_post`] is handed one per request.
pub fn rpc_http() -> Result<reqwest::Client, String> {
    reqwest::Client::builder()
        .no_proxy()
        .timeout(RPC_REQUEST)
        .build()
        .map_err(redact)
}

/// What one JSON-RPC request came back with.
#[derive(Debug)]
pub enum Posted {
    /// An HTTP answer, any status: its status, the wait a `Retry-After`
    /// header asks for in whole seconds, and its body.
    Answered {
        status: u16,
        retry_after: Option<Duration>,
        body: Vec<u8>,
    },
    /// No answer: the failure's cause, and the error naming the host only.
    Failed { cause: FailoverCause, error: String },
}

/// Posts one JSON-RPC `body` to the HTTP side of an RPC entry. A timeout
/// is `Timeout`; any other failure to get an answer, `Connect`; an answer
/// over 128 MiB, `Server`. A `Retry-After` is taken at 60 seconds at most.
/// Every error is passed through [`redact`].
pub async fn rpc_post(client: &reqwest::Client, url: &RpcUrl, body: Vec<u8>) -> Posted {
    let failed = |error: reqwest::Error| {
        let cause = if error.is_timeout() {
            FailoverCause::Timeout
        } else {
            FailoverCause::Connect
        };
        Posted::Failed {
            cause,
            error: redact(error),
        }
    };
    let sent = client
        .post(url.full())
        .header(reqwest::header::CONTENT_TYPE, "application/json")
        .body(body)
        .send()
        .await;
    let response = match sent {
        Ok(response) => response,
        Err(error) => return failed(error),
    };
    let status = response.status().as_u16();
    let retry_after = response
        .headers()
        .get(reqwest::header::RETRY_AFTER)
        .and_then(|value| value.to_str().ok())
        .and_then(|text| text.trim().parse::<u64>().ok())
        .map(|secs| Duration::from_secs(secs).min(RETRY_AFTER_MAX));
    let mut response = response;
    let mut body = Vec::new();
    loop {
        match response.chunk().await {
            Ok(Some(chunk)) if body.len().saturating_add(chunk.len()) > RPC_BODY_MAX => {
                return Posted::Failed {
                    cause: FailoverCause::Server,
                    error: format!("an answer over {} MiB", RPC_BODY_MAX >> 20),
                };
            }
            Ok(Some(chunk)) => body.extend_from_slice(&chunk),
            Ok(None) => break,
            Err(error) => return failed(error),
        }
    }
    Posted::Answered {
        status,
        retry_after,
        body,
    }
}

/// A client error made safe to log or return. `reqwest` prints the URL it
/// failed on, key and all; this strips it and names the host in its place.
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
    fn the_token_goes_under_the_header_its_url_names() {
        let list = crate::secrets::parse_geyser(
            "DROPSET_NODE_GEYSER_SOLANA",
            "https://a.example/?x-token=TOKEN_A,https://b.example/?x-api-key=TOKEN_B",
        )
        .expect("valid");
        let sent: Vec<(String, String, bool)> = list
            .iter()
            .map(|url| {
                let (_, mut token) = geyser_token(url).expect("a token");
                let request = token.call(Request::new(())).expect("intercepted");
                let metadata = request.metadata();
                assert_eq!(metadata.len(), 1, "one header and no other");
                let (header, other) = match url.header {
                    "x-token" => ("x-token", "x-api-key"),
                    _ => ("x-api-key", "x-token"),
                };
                assert!(metadata.get(other).is_none());
                let value = metadata.get(header).expect("the named header");
                let text = value.to_str().expect("ASCII").to_owned();
                (header.to_owned(), text, value.is_sensitive())
            })
            .collect();
        assert_eq!(
            sent,
            [
                ("x-token".to_owned(), "TOKEN_A".to_owned(), true),
                ("x-api-key".to_owned(), "TOKEN_B".to_owned(), true),
            ]
        );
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
